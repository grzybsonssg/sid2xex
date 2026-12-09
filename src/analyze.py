#!/usr/bin/env python3
"""Analyze a single-SID register dump without running a SID emulator."""

import argparse
import json
from itertools import islice, pairwise
from pathlib import Path
from statistics import median, quantiles


FRAME_SIZE = 25
VOICE_OFFSETS = (0, 7, 14)
SID_CLOCK_HZ = {"pal": 985248, "ntsc": 1022727}
POKEY_8BIT_FLOOR_HZ = 1773447 / (28 * 2 * 256)
SEMITONE_RATIO = 2 ** (1 / 12)


def read_frames(path):
    raw = path.read_bytes()
    if not raw or len(raw) % FRAME_SIZE:
        raise ValueError(f"{path}: expected whole {FRAME_SIZE}-byte SID frames")
    return [raw[i:i + FRAME_SIZE] for i in range(0, len(raw), FRAME_SIZE)]


def read_psid_timing(path, subsong):
    with path.open("rb") as sid:
        header = sid.read(124)
    if len(header) < 118 or header[:4] != b"PSID":
        raise ValueError(f"{path}: expected a PSID header")
    version = int.from_bytes(header[4:6], "big")
    if version not in range(1, 6) or (version > 1 and len(header) < 124):
        raise ValueError(f"{path}: unsupported or incomplete PSID version {version}")
    songs = int.from_bytes(header[14:16], "big")
    if not 0 <= subsong < songs:
        raise ValueError(f"{path}: subsong {subsong} outside 0..{songs - 1}")

    flags = int.from_bytes(header[118:120], "big") if version > 1 else 0
    clock = (None, "pal", "ntsc", None)[(flags >> 2) & 3]
    speed = int.from_bytes(header[18:22], "big")
    bit = subsong % 32 if version == 1 or flags & 2 else min(subsong, 31)
    return clock, "CIA" if speed & (1 << bit) else "VBI"


def repeated_suffix(frames, min_period, max_period):
    """Find the best repeated suffix containing two full, nonconstant periods."""
    count = len(frames)
    if count < 2:
        return None

    # Z matches on the reversed dump give the exact suffix overlap at
    # each possible period without comparing each pair from scratch.
    reverse = frames[::-1]
    matches = [0] * count
    left = right = 0
    last_period = min(count // 2, max_period) if max_period is not None else count // 2
    constant_tail = next((i for i, frame in enumerate(reverse) if frame != reverse[0]), count)
    best = None
    for period in range(1, last_period + 1):
        if period < right:
            matches[period] = min(right - period, matches[period - left])
        while period + matches[period] < count and reverse[matches[period]] == reverse[period + matches[period]]:
            matches[period] += 1
        if period + matches[period] > right:
            left, right = period, period + matches[period]
        overlap = matches[period]
        if period >= min_period and overlap >= period > constant_tail:
            start = count - period - overlap
            candidate = (-overlap, start, period)
            if best is None or candidate < best:
                best = candidate

    if best is not None:
        overlap, start, period = best
        return {"start": start, "period": period, "overlap_frames": -overlap}
    return None


def pitch_compatible(frames, start, period):
    """Require 99% of gated tonal frames to be within a semitone per voice."""
    has_tones = False
    for offset in VOICE_OFFSETS:
        tones = outside = 0
        for row, later in zip(islice(frames, start, None), islice(frames, start + period, None)):
            control = row[offset + 4]
            frequency = row[offset] | (row[offset + 1] << 8)
            if not (control & 1 and control & 0x70 and frequency):
                continue
            next_frequency = later[offset] | (later[offset + 1] << 8)
            tones += 1
            outside += max(frequency, next_frequency) > min(frequency, next_frequency) * SEMITONE_RATIO
        if outside * 100 > tones:
            return False
        has_tones |= bool(tones)
    return has_tones


def find_loop(frames, min_period=1, max_period=None):
    loop = repeated_suffix(frames, min_period, max_period)
    if loop is not None:
        return {**loop, "method": "exact"}

    # Ignore the magnitude of the three frequency words for the second
    # search. Keep their zero transitions and every other register exact.
    signatures = [
        row[2:7] + row[9:14] + row[16:] + bytes(bool(row[i] | row[i + 1]) for i in VOICE_OFFSETS)
        for row in frames
    ]
    loop = repeated_suffix(signatures, min_period, max_period)
    if loop is not None and pitch_compatible(frames, loop["start"], loop["period"]):
        return {**loop, "method": "pitch-tolerant"}
    return None


def percentage(count, total):
    return 100 * count / total if total else 0.0


def voice_stats(frames, offset, clock_hz):
    pitches = []
    noise = hard_restarts = pwm_changes = 0
    previous_pw = None
    for frame in frames:
        pw = frame[offset + 2] | ((frame[offset + 3] & 15) << 8)
        pwm_changes += previous_pw is not None and pw != previous_pw
        previous_pw = pw
        control = frame[offset + 4]
        if not (control & 1 and control & 0xF0):
            continue
        freq = frame[offset] | (frame[offset + 1] << 8)
        noise += bool(control & 0x80)
        hard_restarts += freq == 0
        if freq and control & 0x70:
            pitches.append(freq * clock_hz / (1 << 24))

    p01 = next(iter(pitches), None)
    if len(pitches) > 1:
        p01 = quantiles(pitches, n=100, method="inclusive")[0]
    return {
        "number": offset // 7 + 1,
        "tonal_frames": len(pitches),
        "min_hz": min(pitches, default=None),
        "p01_hz": p01,
        "median_hz": median(pitches) if pitches else None,
        "max_hz": max(pitches, default=None),
        "below_8bit_frames": sum(hz < POKEY_8BIT_FLOOR_HZ for hz in pitches),
        "above_1khz_frames": sum(hz > 1000 for hz in pitches),
        "gate_on_noise_frames": noise,
        "gate_on_zero_freq_frames": hard_restarts,
        "pulse_width_change_pct": percentage(pwm_changes, len(frames) - 1),
    }


def choose_profile(voices):
    low = [voice["number"] for voice in voices if voice["below_8bit_frames"]]
    if len(low) > 1:
        return None, [f"Voices {', '.join(map(str, low))} need 16-bit channels. "
                      "One POKEY has only one pair when all three voices are kept."]
    channels = [[1], [2], [3]]
    if low:
        channels = [[3], [4]]
        channels.insert(low[0] - 1, [1, 2])
        return {"name": "16+2", "audctl": 0x50, "voice_channels": channels}, []
    return {"name": "4x8", "audctl": 0x00, "voice_channels": channels}, []


def analyze(frames, clock_hz, min_period=1, max_period=None, *, fallback_frames=None):
    loop = find_loop(frames, min_period, max_period)
    end = loop["start"] + loop["period"] if loop else fallback_frames
    unique = frames[:end]
    count = len(unique)
    voices = [voice_stats(unique, offset, clock_hz) for offset in VOICE_OFFSETS]
    profile, warnings = choose_profile(voices)

    filter_frames = sum(bool((row[21] & 7) or row[22] or row[23]) for row in unique)
    effects = {"filter_register_pct": percentage(filter_frames, count)}
    for name, mask in (("sync", 0x02), ("ring_mod", 0x04), ("noise", 0x80)):
        enabled = sum(any(row[offset + 4] & mask for offset in VOICE_OFFSETS) for row in unique)
        effects[f"{name}_pct"] = percentage(enabled, count)
    volume_changes = sum((a[24] & 15) != (b[24] & 15) for a, b in pairwise(unique))
    effects["d418_volume_changes"] = volume_changes
    if effects["filter_register_pct"]:
        warnings.append(f"Filter registers are nonzero in {effects['filter_register_pct']:.2f}% of frames. "
                        "Expect a change in timbre on POKEY.")
    if volume_changes:
        warnings.append("D418 volume changes may indicate digi or master volume control. "
                        "Writes within a frame are unavailable in this dump.")
    return {
        "dump_frames": len(frames),
        "analyzed_frames": count,
        "loop": loop,
        "sid_clock_hz": clock_hz,
        "pokey_8bit_floor_hz": POKEY_8BIT_FLOOR_HZ,
        "voices": voices,
        "profile": profile,
        "effects": effects,
        "warnings": warnings,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dump", type=Path, help="Raw 25-byte frames from siddump")
    parser.add_argument("--sid", type=Path, help="PSID used to produce the dump")
    parser.add_argument("--subsong", type=int, default=0, help="Zero-based subsong used for the dump")
    parser.add_argument("--clock", choices=SID_CLOCK_HZ, help="Override the PSID clock (fallback: PAL)")
    parser.add_argument("--min-period", type=int, default=1, help="Minimum loop period in frames")
    parser.add_argument("--max-period", type=int, help="Maximum loop period in frames")
    args = parser.parse_args()
    if args.min_period < 1 or (args.max_period is not None and args.max_period < args.min_period):
        parser.error("expected 1 <= min-period <= max-period")
    if args.subsong < 0 or (args.subsong and args.sid is None):
        parser.error("--subsong requires a nonnegative index and a PSID")
    try:
        frames = read_frames(args.dump)
        header_clock, timing = read_psid_timing(args.sid, args.subsong) if args.sid else (None, None)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    clock = args.clock or header_clock or "pal"
    report = analyze(frames, SID_CLOCK_HZ[clock], args.min_period, args.max_period)
    report["timing"] = {"psid": timing, "multispeed": None}
    if timing == "CIA":
        report["warnings"].append("PSID declares CIA timing. Measure the interrupt rate to check for multispeed.")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
