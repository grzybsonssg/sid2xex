"""Render the original SID mix and measure isolated voice envelopes."""

from dataclasses import dataclass
from hashlib import sha256
from importlib.metadata import version
from os import replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile

import numpy as np
from pyresidfp._pyresidfp import ChipModel, SamplingMethod, SID


NOISE_SAMPLE_RATE = 44100
NOISE_FFT = 1024
NOISE_FREQUENCIES = np.fft.rfftfreq(NOISE_FFT, 1 / NOISE_SAMPLE_RATE)
NOISE_BAND = (NOISE_FREQUENCIES > 0) & (NOISE_FREQUENCIES <= 12000)


@dataclass(frozen=True)
class Reference:
    envelope: np.ndarray
    centroid: np.ndarray
    mix_rms: np.ndarray | None
    cache_hit: bool


def render(frames, tune, sample_rate, method, only=None):
    chip = SID(getattr(ChipModel, tune.model), method, tune.clock_hz, sample_rate)
    for row in frames:
        for reg, value in enumerate(row):
            if only is not None and reg in (4, 11, 18) and reg // 7 != only:
                value = 0
            chip.write(reg, value)
        yield np.asarray(chip.clock(tune.frame_cycles), dtype=np.int16)


def reference_key(frames, tune, sid_hash, subsong):
    configuration = f"3:{sid_hash}:{subsong}:{tune.clock_hz}:{tune.frame_cycles}:{tune.model}:{version('pyresidfp')}"
    token = sha256(configuration.encode())
    token.update(b"".join(frames))
    return token.hexdigest()


def measure(frames, tune, sid_hash, subsong, cache, *, include_mix=True):
    key = reference_key(frames, tune, sid_hash, subsong)
    path = cache / f"{key}.npz"
    env = mix_rms = None
    if path.exists():
        try:
            with np.load(path, allow_pickle=False) as data:
                saved_env, saved_cen = data["env"], data["cen"]
                if saved_env.shape == saved_cen.shape == (3, len(frames)):
                    env, cen = saved_env, saved_cen
                    if include_mix and "mix_rms" in data:
                        saved_mix = data["mix_rms"]
                        if saved_mix.shape == (len(frames),):
                            mix_rms = saved_mix
        except (OSError, ValueError, KeyError, BadZipFile):
            pass

    cache_hit = env is not None
    if not cache_hit:
        env, cen = measure_voices(frames, tune)
        write_cache(path, env=env, cen=cen)
    if include_mix and mix_rms is None:
        mix_rms = measure_mix(frames, tune, cache / "mix" / path.name)
    return Reference(env, cen, mix_rms, cache_hit)


def measure_voices(frames, tune):
    env = np.zeros((3, len(frames)), dtype=np.float32)
    cen = np.zeros_like(env)
    sample_rate = 11025
    window = int(sample_rate * tune.frame_cycles / tune.clock_hz)
    hann = np.hanning(window)
    frequencies = np.fft.rfftfreq(window, 1 / sample_rate)
    for voice in range(3):
        for i, samples in enumerate(render(frames, tune, sample_rate, SamplingMethod.DECIMATE, voice)):
            pcm = samples.astype(np.float32)
            if pcm.size:
                env[voice, i] = np.sqrt(np.mean(pcm ** 2))
            if pcm.size >= window:
                spectrum = np.abs(np.fft.rfft(pcm[:window] * hann))
                cen[voice, i] = spectrum @ frequencies / (spectrum.sum() + 1e-9)
    return env, cen


def noise_centroid(pcm):
    signal = pcm.astype(float) - pcm.mean()
    spectrum = np.abs(np.fft.rfft(signal * np.hanning(len(signal)), NOISE_FFT))[NOISE_BAND]
    return spectrum @ NOISE_FREQUENCIES[NOISE_BAND] / max(spectrum.sum(), 1e-12)


def measure_short_noise(frames, tune, sid_hash, subsong, cache, selected):
    key = reference_key(frames, tune, sid_hash, subsong)
    selection = sha256(selected.tobytes()).hexdigest()
    path = cache / "short-noise" / f"1-{key}-{selection}.npz"
    if path.exists():
        try:
            with np.load(path, allow_pickle=False) as data:
                cached = data["centroids"]
                if cached.shape == selected.shape and np.isfinite(cached).all():
                    return cached
        except (OSError, ValueError, KeyError, BadZipFile):
            pass

    centroids = np.zeros(selected.shape)
    for voice, mask in enumerate(selected):
        indices = np.flatnonzero(mask)
        if not len(indices):
            continue
        # Preserve oscillator and filter history before the first selected frame.
        pcm_frames = render(frames[:indices[-1] + 1], tune, NOISE_SAMPLE_RATE, SamplingMethod.RESAMPLE, voice)
        for i, pcm in enumerate(pcm_frames):
            if mask[i] and pcm.size:
                centroids[voice, i] = noise_centroid(pcm)
    write_cache(path, centroids=centroids)
    return centroids


def measure_mix(frames, tune, path):
    if path.exists():
        try:
            with np.load(path, allow_pickle=False) as data:
                mix_rms = data["mix_rms"]
            if mix_rms.shape == (len(frames),):
                return mix_rms
        except (OSError, ValueError, KeyError, BadZipFile):
            pass
    # The binding's integer resampling ratio gives a slightly different sample
    # count than nominal 44100 Hz. Use each call's exact emulated frame boundary.
    mix_rms = np.fromiter((np.sqrt(np.mean(pcm.astype(float) ** 2)) if pcm.size else 0
                           for pcm in render(frames, tune, 44100, SamplingMethod.RESAMPLE)),
                          dtype=np.float64, count=len(frames))
    write_cache(path, mix_rms=mix_rms)
    return mix_rms


def write_cache(path, **arrays):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".npz", delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            np.savez(temporary, **arrays)
            temporary.close()
            replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)
