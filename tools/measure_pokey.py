#!/usr/bin/env python3
"""Regenerate the shipped POKEY calibration using ASAP and the real player."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from src.reference import NOISE_SAMPLE_RATE, noise_centroid
from src.transcode5 import CALIBRATION
from src.xex import ATARI_FRAME_TIME, emit, render_pokey


# ASAP 8.0.0 sample timing measured with separate marker renders for the
# 15 kHz audition. Use the same windows when regenerating that table.
ASAP_15K_TIMING = ((884.5054317502422, 19.935928304944547),
                   (884.5054349364414, 23.794097493841313))


def measure(rows, tools):
    hold = 16
    stream = np.repeat(rows, hold, axis=0)
    with TemporaryDirectory(prefix="pokeycal-") as temporary:
        root = Path(temporary)
        emit(root, "cal", stream, None, False, tools.lzss)
        pcm = render_pokey(tools.mads, tools.asapconv, root, "cal", len(stream))

    rms, centroid = [], []
    for i in range(len(rows)):
        # Sample only the middle of the hold, away from both transitions.
        lo = round((i * hold + 4) * ATARI_FRAME_TIME * 44100)
        hi = round((i * hold + 12) * ATARI_FRAME_TIME * 44100)
        samples = pcm[lo:hi].astype(float)
        if len(samples) != hi - lo:
            raise ValueError(f"POKEY render stopped during combination {i}")
        spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
        frequencies = np.fft.rfftfreq(len(samples), 1 / 44100)
        rms.append(np.sqrt(np.mean(samples ** 2)))
        centroid.append(spectrum @ frequencies / (spectrum.sum() + 1e-9))
    return np.asarray(rms), np.asarray(centroid)


def measure_short_noise(tools, audctl=0x50):
    rows = np.zeros((256, 9), dtype=np.uint8)
    rows[:, 4] = rows[:, 6] = np.arange(256)
    rows[:, 5] = rows[:, 7] = 0x88
    rows[:, 8] = audctl
    hold = 16
    stream = np.repeat(rows, hold, axis=0)
    frame_indices = np.arange(len(stream) + 1)
    centroids = []
    with TemporaryDirectory(prefix="pokeycal-short-noise-") as temporary:
        root = Path(temporary)
        emit(root, "cal", stream, None, False, tools.lzss)
        for lane, mute in enumerate(((1, 2, 4), (1, 2, 3))):
            step, offset = ASAP_15K_TIMING[lane] if audctl == 0x51 else (ATARI_FRAME_TIME * NOISE_SAMPLE_RATE, 0)
            limits = np.rint(frame_indices * step + offset).astype(int)
            pcm = render_pokey(tools.mads, tools.asapconv, root, "cal", len(stream), mute=mute)
            if len(pcm) < limits[-1]:
                raise ValueError("POKEY render stopped during short-noise calibration")
            centroids.append([
                np.median([noise_centroid(pcm[limits[i]:limits[i + 1]]) for i in range(base + 4, base + 12)])
                for base in range(0, len(stream), hold)
            ])
    return np.array(centroids)


def measure_pair_noise_levels(dividers, levels, tools):
    """Measure steady RMS at several phases for each divider and volume on pair 1+2."""
    hold = 16
    before = 16
    block_size = before + hold
    combinations = np.array([(divider, level) for divider in dividers for level in levels])
    results = []
    rng = np.random.default_rng(42)
    with TemporaryDirectory(prefix="pokeycal-pair-levels-") as temporary:
        root = Path(temporary)
        for repetition in range(8):
            order = rng.permutation(len(combinations))
            pairs = combinations[order]
            blocks = np.zeros((len(pairs), block_size, 9), dtype=np.uint8)
            blocks[:, :, 0] = (pairs[:, 0] & 255)[:, None]
            blocks[:, :, 2] = (pairs[:, 0] >> 8)[:, None]
            blocks[:, :, 8] = 0x50
            blocks[:, before:, 3] = (0x80 | pairs[:, 1])[:, None]
            if repetition % 2:
                blocks[:, :before, 3] = (0xA0 | pairs[:, 1])[:, None]
            stream = blocks.reshape(-1, 9)
            emit(root, "cal", stream, None, False, tools.lzss)
            pcm = render_pokey(tools.mads, tools.asapconv, root, "cal", len(stream))
            start = np.arange(len(pairs)) * block_size + before
            lo = np.rint((start + 4) * ATARI_FRAME_TIME * NOISE_SAMPLE_RATE).astype(int)
            hi = np.rint((start + 12) * ATARI_FRAME_TIME * NOISE_SAMPLE_RATE).astype(int)
            if len(pcm) < hi[-1]:
                raise ValueError("POKEY render stopped during paired-noise level calibration")
            rms = np.empty(len(pairs))
            rms[order] = [np.std(pcm[first:last], dtype=float) for first, last in zip(lo, hi)]
            results.append(rms)
    return np.median(results, axis=0).reshape(len(dividers), len(levels))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mads", default="mads")
    parser.add_argument("--lzss", default="lzss")
    parser.add_argument("--asapconv", default="asapconv")
    parser.add_argument("-o", type=Path, default=CALIBRATION)
    tools = parser.parse_args()

    volume = np.zeros((16, 9), dtype=np.uint8)
    volume[:, 6] = 71
    volume[1:, 7] = 0xA0 | np.arange(1, 16, dtype=np.uint8)
    volume[:, 8] = 0x50
    response, _ = measure(volume, tools)

    dividers = np.unique(np.round(np.geomspace(120, 21000, 64)).astype(int))
    noise = np.zeros((len(dividers), 9), dtype=np.uint8)
    noise[:, 0] = dividers & 255
    noise[:, 2] = dividers >> 8
    noise[:, 3] = 0x8F
    noise[:, 8] = 0x50
    _, centroids = measure(noise, tools)
    short_noise = measure_short_noise(tools)
    short_noise_15k = measure_short_noise(tools, 0x51)
    pair_levels = np.array([3, 8, 13])
    pair_noise_rms = measure_pair_noise_levels(dividers, pair_levels, tools)
    np.savez(tools.o, volume_rms=response, noise_dividers=dividers, noise_centroids=centroids,
             short_noise_centroids=short_noise, short_noise_15k_centroids=short_noise_15k,
             pair_noise_levels=pair_levels, pair_noise_rms=pair_noise_rms)
    print("Volume RMS:", response.round(1))
    print(f"Noise centroid range: {centroids.min():.0f}–{centroids.max():.0f} Hz")


if __name__ == "__main__":
    main()
