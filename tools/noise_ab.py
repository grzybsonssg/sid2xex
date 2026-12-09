#!/usr/bin/env python3
"""Reproduce the paired POKEY noise experiment from an existing SAP-R export."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import copyfile
from tempfile import TemporaryDirectory
import wave

import numpy as np

from sid2xex import asap_command, command
from src.reference import SamplingMethod, render
from src.sidload import capture, load_tune
from src.transcode5 import CALIBRATION, nearest_frames
from src.xex import ATARI_FRAME_TIME, assemble, emit, render_pokey, verify


RATE = 44100
FIRST_SECONDS = 29


def centroid(samples):
    samples = samples.astype(float)
    spectrum = np.abs(np.fft.rfft((samples - samples.mean()) * np.hanning(len(samples))))
    frequencies = np.fft.rfftfreq(len(samples), 1 / RATE)
    band = frequencies <= 5000
    return spectrum[band] @ frequencies[band] / max(spectrum[band].sum(), 1e-10)


def calibrate(dividers, mads, asap, lzss, work):
    rows = np.zeros((len(dividers), 9), dtype=np.uint8)
    rows[:, 0] = dividers & 255
    rows[:, 2] = dividers >> 8
    rows[:, 3] = 0x8F
    rows[:, 8] = 0x50
    stream = np.repeat(rows, 16, axis=0)
    emit(work, "calibration", stream, None, False, lzss)
    pcm = render_pokey(mads, asap, work, "calibration", len(stream))
    limits = np.rint(np.arange(len(stream) + 1) * ATARI_FRAME_TIME * RATE).astype(int)
    return np.array([
        np.median([centroid(pcm[limits[j]:limits[j + 1]]) for j in range(i + 4, i + 12)])
        for i in range(0, len(stream), 16)
    ])


def write_wave(path, pcm):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(np.asarray(pcm, dtype="<i2").tobytes())


def run(sid, baseline, output, frozen):
    if output == baseline:
        raise ValueError("Choose a separate output directory to preserve the baseline export")
    name = sid.stem
    data = (baseline / f"{name}_data.asm").read_text()
    a = np.fromfile(baseline / f"{name}_ref.sapr", dtype=np.uint8).reshape(-1, 9)
    loop = int(re.search(r"(?m)^LOOP_FRAME\s*=\s*(-?\d+)", data)[1])
    loop_start = None if loop < 0 else loop
    stereo = re.search(r"(?m)^MUSIC_STEREO\s*=\s*([01])", data)[1] == "1"
    if not len(a) or not np.all(a[:, 8] == 0x50):
        raise ValueError("This experiment expects AUDCTL=$50 with a pair on channels 1+2")
    report = (baseline / f"{name}_report.md").read_text()
    if "subsong 0 (zero-based)" not in report:
        raise ValueError("This experiment expects an export of subsong 0")
    sid_count = int(re.search(r"analyzed (\d+)", report)[1])
    sid_loop = int(re.search(r"SID loop — Starts at (\d+)", report)[1]) if loop >= 0 else sid_count
    voice = int(re.search(r"v([1-3]) → 1\+2", report)[1]) - 1
    sid_digest = sha256(sid.read_bytes()).hexdigest()

    lzss = command("lzss", "LZSS", "https://github.com/dmsc/lzss-sap")
    mads = command("mads", "MADS", "https://github.com/tebe6502/Mad-Assembler")
    tune = load_tune(sid, 0)
    sid_dt = tune.frame_cycles / tune.clock_hz
    indices = np.concatenate((
        nearest_frames(sid_loop, sid_dt, ATARI_FRAME_TIME),
        nearest_frames(sid_count - sid_loop, sid_dt, ATARI_FRAME_TIME) + sid_loop,
    ))
    if len(indices) != len(a) or (loop >= 0 and loop != np.count_nonzero(indices < sid_loop)):
        raise ValueError("Source and export frame boundaries disagree")

    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="sid2xex-noise-") as directory:
        work = Path(directory)
        asap = asap_command(work)
        if frozen is None:
            siddump = command("siddump", "SIDDUMP", "https://github.com/LTVA1/siddump")
            frames = capture(siddump, sid, 0, sid_count, work)
            registers = np.frombuffer(b"".join(frames), dtype=np.uint8).reshape(-1, 25)
            targets = np.fromiter((centroid(pcm) for pcm in
                                   render(frames, tune, RATE, SamplingMethod.RESAMPLE, voice)),
                                  dtype=float, count=sid_count)
            with np.load(CALIBRATION, allow_pickle=False) as table:
                dividers = table["noise_dividers"]
            calibration = calibrate(dividers, mads, asap, lzss, work)
            frozen = output / "noise-reference.npz"
            np.savez(frozen, dividers=dividers, calibration=calibration, targets=targets,
                     registers=registers, sid_digest=sid_digest, voice=voice)
            sid_pcm = np.concatenate(list(render(frames[:FIRST_SECONDS * 60], tune, RATE,
                                                 SamplingMethod.RESAMPLE)))
            write_wave(output / "sid-raw.wav", sid_pcm[:FIRST_SECONDS * RATE])
        else:
            with np.load(frozen, allow_pickle=False) as ref:
                if ref["sid_digest"] != sid_digest or ref["voice"] != voice:
                    raise ValueError("Frozen reference belongs to a different source or voice")
                dividers, calibration, targets = (ref[field] for field in
                                                  ("dividers", "calibration", "targets"))

        noise = (a[:, 3] >> 4 == 8) & (a[:, 3] & 15 != 0)
        distance = np.abs(np.log(np.maximum(targets[indices[noise]], 1))[:, None]
                          - np.log(calibration))
        chosen = np.argmin(distance, axis=1)
        b = a.copy()
        b[noise, 0] = dividers[chosen] & 255
        b[noise, 2] = dividers[chosen] >> 8
        differences = a != b
        forbidden = differences.copy()
        forbidden[noise, 0] = forbidden[noise, 2] = False
        if forbidden.any():
            raise ValueError("An output byte outside a paired noise divider changed")

        emit(output, name, b, loop_start, stereo, lzss)
        xex = output / f"{name}.xex"
        labels = assemble(mads, output, f"{name}_xex.asm", xex.name)
        checked = verify(xex, labels, b, loop_start, stereo)
        evidence = {
            "sid_sha256": sid_digest,
            "noise_reference_sha256": sha256(frozen.read_bytes()).hexdigest(),
            "sapr_sha256": sha256(b.tobytes()).hexdigest(),
            "xex_sha256": sha256(xex.read_bytes()).hexdigest(),
            "py65_frames_matched": checked.frames,
            "mean_cycles_per_frame": float(checked.cycles.mean()),
            "max_cycles_per_frame": int(checked.cycles.max()),
            "paired_noise_frames": int(noise.sum()),
            "changed_frames": int(differences.any(axis=1).sum()),
            "changed_bytes_by_register": differences.sum(axis=0).tolist(),
            "unique_noise_dividers": int(len(set(chosen))),
            "calibration_centroid_hz": [float(calibration.min()), float(calibration.max())],
            "centroid_outside_calibration": int(np.count_nonzero(
                (targets[indices[noise]] < calibration.min()) | (targets[indices[noise]] > calibration.max()))),
            "at_either_calibration_extreme": int(np.isin(chosen, [calibration.argmin(), calibration.argmax()]).sum()),
            "loop_frame": loop_start,
        }
        (output / "verification.json").write_text(json.dumps(evidence, indent=2) + "\n")
        # Render both streams with the same SAP wrapper.
        for path in baseline.glob(f"{name}_*"):
            if path.suffix in (".asm", ".lzss"):
                copyfile(path, work / path.name)
        render_count = len(a) + round(2 / ATARI_FRAME_TIME)
        write_wave(output / "pokey-A-raw.wav", render_pokey(mads, asap, work, name, render_count))
        for path in output.glob(f"{name}_*"):
            if path.suffix in (".asm", ".lzss"):
                copyfile(path, work / path.name)
        write_wave(output / "pokey-B-raw.wav", render_pokey(mads, asap, work, name, render_count))
        (output / f"{name}.xex.lab").unlink()
    print(json.dumps(evidence))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sid", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reference", type=Path, help="Reuse a frozen noise-reference.npz")
    args = parser.parse_args()
    run(args.sid.resolve(), args.baseline.resolve(), args.output.resolve(), args.reference)


if __name__ == "__main__":
    main()
