"""Summarize cycle-stamped IRQ and SID register events from a C64 emulator."""

import argparse
import json
from pathlib import Path
from statistics import median

from .analyze import SID_CLOCK_HZ


FRAME_CYCLES = {"pal": 19656, "ntsc": 17095}


def trace_stats(path, clock):
    hz = SID_CLOCK_HZ[clock]
    frame_cycles = FRAME_CYCLES[clock]
    last_tick = -1
    last_irq = None
    last_volume = None
    activity_irqs = []
    volume_writes = volume_changes = steady_volume_changes = subframe_changes = 0
    with path.open(encoding="ascii") as events:
        for line_no, line in enumerate(events, 1):
            try:
                kind, timestamp, target, value = line.split()
                tick, target, value = map(int, (timestamp, target, value))
                if tick < 0 or tick < last_tick or kind not in ("I", "W"):
                    raise ValueError
                if kind == "W" and not (0 <= target < 32 and 0 <= value <= 255):
                    raise ValueError
            except ValueError:
                raise ValueError(f"{path}:{line_no}: expected a chronological I/W event") from None
            last_tick = tick
            if kind == "I":
                if target in (0xFFFA, 0xFFFE):
                    last_irq = tick
                continue
            if target < 25 and last_irq is not None and tick >= hz:
                if not activity_irqs or activity_irqs[-1] != last_irq:
                    activity_irqs.append(last_irq)
            if target == 0x18:
                volume = value & 15
                volume_writes += 1
                if last_volume is not None and volume != last_volume[1]:
                    volume_changes += 1
                    if tick >= hz:
                        steady_volume_changes += 1
                        subframe_changes += tick - last_volume[0] < frame_cycles
                last_volume = tick, volume

    intervals = [b - a for a, b in zip(activity_irqs, activity_irqs[1:])]
    middle = median(intervals) if intervals else None
    rate = hz / middle if middle else None
    # A stable cadence faster than video refresh is evidence of multispeed.
    # Accept CPU/IRQ jitter only when it stays within 1% of the median.
    regular = middle and sum(abs(dt - middle) <= middle / 100 for dt in intervals)
    measured = len(intervals) >= 8 and regular >= 0.9 * len(intervals)
    return {
        "clock": clock,
        "last_event_seconds": last_tick / hz if last_tick >= 0 else None,
        "irq_intervals_with_sid_writes": len(intervals),
        "median_cycles_between_sid_irqs": middle,
        "median_sid_irq_hz": rate,
        "stable_faster_than_video": middle < 0.99 * frame_cycles if measured else None,
        "d418_writes": volume_writes,
        "d418_volume_changes": volume_changes,
        "d418_volume_changes_after_first_second": steady_volume_changes,
        "d418_subframe_volume_changes_after_first_second": subframe_changes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--clock", choices=FRAME_CYCLES, default="pal")
    args = parser.parse_args()
    try:
        print(json.dumps(trace_stats(args.trace, args.clock), indent=2))
    except (OSError, ValueError) as error:
        parser.exit(1, f"sidtrace: {error}\n")


if __name__ == "__main__":
    main()
