#!/usr/bin/env python3
"""Convert a single-SID PSID to a verified Atari PAL executable and player."""

import argparse
from hashlib import sha256
import os
from pathlib import Path
import platform
import re
from shutil import which
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from src.analyze import analyze
from src.sidload import capture, load_tune


MAX_CAPTURE_SECONDS = 65535 // 60


def command(name, env, source):
    found = which(os.environ.get(env) or name)
    if found is None:
        raise ValueError(f"Set {env} or put {name} on PATH. Source: {source}")
    return str(Path(found).resolve())


def asap_command(directory):
    installed = os.environ.get("ASAPCONV") or which("asapconv")
    if installed:
        return command("asapconv", "ASAPCONV", "https://github.com/pfusik/asap")
    archive = Path(__file__).resolve().parent / "archives" / "jt42-sid-pokey.zip"
    if platform.system() == "Linux" and platform.machine() == "x86_64" and archive.is_file():
        executable = directory / "asapconv"
        with ZipFile(archive) as source:
            executable.write_bytes(source.read("asapconv8"))
        executable.chmod(0o700)
        return str(executable)
    return command("asapconv", "ASAPCONV", "https://github.com/pfusik/asap")


def rms(samples, frames, seconds, np):
    limits = np.rint(np.arange(frames + 1) * seconds * 44100).astype(int)
    limits = np.minimum(limits, len(samples))
    energy = np.concatenate(([0.0], np.cumsum(samples.astype(np.float64) ** 2)))
    lengths = np.diff(limits)
    return np.sqrt(np.diff(energy[limits]) / np.maximum(lengths, 1))


def envelope_correlation(original, pokey, pokey_frames, sid_dt, pokey_dt, np):
    converted = rms(pokey, pokey_frames, pokey_dt, np)
    if not original.max() or not converted.max():
        return None, 0
    original_t = (np.arange(len(original)) + 0.5) * sid_dt
    converted_t = (np.arange(pokey_frames) + 0.5) * pokey_dt
    converted = np.interp(original_t, converted_t, converted)
    original = 20 * np.log10(original / original.max() + 1e-9)
    converted = 20 * np.log10(converted / converted.max() + 1e-9)
    common = (original > -40) & (converted > -40) & (original_t <= converted_t[-1])
    count = int(common.sum())
    a, b = original[common], converted[common]
    if count < 2 or not a.std() or not b.std():
        return None, count
    return float(np.corrcoef(a, b)[0, 1]), count


def write_report(path, args, tune, stats, profile, reference, mapping,
                 verification, measurements, sizes, short_noise_changes, pair_level_changes):
    import numpy as np
    from src.xex import ATARI_FRAME_CYCLES, ATARI_FRAME_TIME

    sid_loop, xex_loop, correlation, correlation_frames = measurements
    absolute = mapping.cents[np.isfinite(mapping.cents)]
    tuning = "undefined (no audible pitched frames)"
    if absolute.size:
        p50, p90, maximum = np.percentile(absolute, [50, 90, 100])
        tuning = f"{p50:.2f} / {p90:.2f} / {maximum:.2f} cents across {len(absolute)} voice-frames"
    envelope = "undefined (insufficient nonconstant audible data)"
    if correlation is not None:
        envelope = f"{correlation:.3f} across {correlation_frames} audible frames"
    cycle_mean = verification.cycles.mean()
    cycle_p95 = np.percentile(verification.cycles, 95)
    cycle_max = verification.cycles.max()
    channels = ", ".join(f"v{i} → {'+'.join(map(str, group)) if group else 'omitted'}"
                         for i, group in enumerate(profile["voice_channels"], 1))
    layout = f"- POKEY layout `{profile['name']}`, `AUDCTL=${profile['audctl']:02X}`, {channels}"
    if mapping.layouts is not None:
        settings, frame_counts = np.unique(mapping.layouts, return_counts=True)
        usage = ", ".join(f"v{setting // 2 + 1} paired at {15 if setting % 2 else 64} kHz for the other channels"
                          f" ({count} frames)" for setting, count in zip(settings, frame_counts))
        changes = np.count_nonzero(mapping.layouts[1:] != mapping.layouts[:-1])
        layout = f"- POKEY layout `adaptive`, {changes} in-stream changes — {usage}"
    ranges = ", ".join(f"`${lo:04X}–${hi:04X}`" for lo, hi in verification.ranges)
    intro_size, loop_size, xex_size = sizes
    loop_text = "No verified periodic suffix in this capture"
    if sid_loop:
        loop_text = f"Starts at {sid_loop['start']}, period {sid_loop['period']} frames"
        overlap = sid_loop["overlap_frames"]
        if sid_loop["method"] == "exact":
            loop_text += f", {overlap} byte-identical register frames in the overlap"
        else:
            loop_text += (f", automatic match across {overlap} frames with exact non-pitch registers "
                          "and at least 99% of gated tonal frames within a semitone per voice")
    emitted_loop = "one-shot"
    if xex_loop is not None:
        emitted_loop = f"loop at frame {xex_loop}, period {len(mapping.frames) - xex_loop} frames"
    source_rate = tune.clock_hz / tune.frame_cycles

    lines = [
        f"# {args.sid.stem} — SID → POKEY", "",
        f"- Source `{args.sid.name}`, subsong {args.subsong} (zero-based), {tune.clock.upper()}, {tune.model}",
        f"- Capture {stats['dump_frames']} frames (one snapshot per declared VBI), analyzed {stats['analyzed_frames']}",
        f"- SID loop — {loop_text}",
        f"- Output {len(mapping.frames)} Atari PAL frames, {emitted_loop}",
        f"- Playback resampled from {source_rate:.3f} Hz to {1 / ATARI_FRAME_TIME:.3f} Hz",
        layout,
        f"- Loudness percentile {args.loudness:g}, {'two mirrored POKEY targets' if args.stereo else 'one POKEY target'}",
        f"- Noise mapping `{args.noise_map}` changed {short_noise_changes} short 8-bit noise dividers at 64 kHz",
        f"- Paired-noise calibration changed AUDC2 in {pair_level_changes} frames",
        f"- XEX {xex_size} B, intro LZSS {intro_size} B, loop LZSS {loop_size} B", "",
        "## Verification and measurements", "",
        f"- py65 register equality — **{verification.frames}/{verification.frames} frames** "
        f"({'intro and two full loop passes' if xex_loop is not None else 'one pass and silence on return'})",
        f"- `RUNAD=${verification.runad:04X}`, loaded program range {ranges}, buffer `$2000–$28FF`",
        f"- Measured cycles per frame (mean / p95 / max) — {cycle_mean:.1f} / {cycle_p95:.0f} / {cycle_max} "
        f"({100 * cycle_mean / ATARI_FRAME_CYCLES:.2f}% of a PAL frame on average)",
        f"- `music_play` alone (mean / max) — {verification.play_cycles.mean():.1f} / "
        f"{verification.play_cycles.max()} CPU cycles",
        f"- Absolute tuning error (p50 / p90 / max) — {tuning}",
        f"- Octave shifts in 8-bit channels — {mapping.octave_shifts.sum()} audible voice-frames",
    ]
    if args.measure_audio:
        lines += [f"- Pearson correlation of reSIDfp and ASAP envelopes — {envelope}",
                  "- Envelope RMS uses fractional PAL frame boundaries and a common time grid"]
    else:
        lines.append("- Audio envelope comparison available with `--measure-audio`")
    lines += [
        f"- reSIDfp reference cache {'hit' if reference.cache_hit else 'miss'}", "",
        "## SID register measurements", "",
        "| Voice | Min Hz | P01 Hz | Max Hz | Below 8-bit floor | Above 1 kHz | PWM changes |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for voice in stats["voices"]:
        frequency = [f"{voice[key]:.2f}" if voice[key] is not None else "—"
                     for key in ("min_hz", "p01_hz", "max_hz")]
        lines.append(f"| {voice['number']} | {' | '.join(frequency)} | {voice['below_8bit_frames']} | "
                     f"{voice['above_1khz_frames']} | {voice['pulse_width_change_pct']:.2f}% |")
    effects = stats["effects"]
    lines.extend(["", f"- Filter registers {effects['filter_register_pct']:.2f}%, "
                  f"sync {effects['sync_pct']:.2f}%, ring modulation {effects['ring_mod_pct']:.2f}%, "
                  f"noise waveform {effects['noise_pct']:.2f}%",
                  f"- Changes in the volume nibble of `$D418` — {effects['d418_volume_changes']}"])
    trace = stats.get("c64_trace")
    if trace:
        rate = trace["median_sid_irq_hz"]
        if rate is not None:
            lines.append(f"- C64 trace median rate of interrupts associated with SID activity — {rate:.3f} Hz "
                         f"({trace['irq_intervals_with_sid_writes']} intervals)")
        if trace["last_event_seconds"] is not None:
            lines.append(f"- Last event in the C64 trace — {trace['last_event_seconds']:.2f} s")
        lines.append(f"- C64 trace `$D418` writes — {trace['d418_writes']}, "
                     f"volume changes — {trace['d418_volume_changes']} "
                     f"({trace['d418_volume_changes_after_first_second']} after the first second)")
    else:
        lines.append("- Actual interrupt rate and writes between snapshots require a C64 execution trace")
    for warning in (*tune.warnings, *stats["warnings"]):
        lines.append(f"- {warning}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def convert(args):
    import numpy as np

    from src.reference import measure, measure_short_noise
    from src.transcode5 import retime, select_profile, transcode, tune_pair_noise_level, tune_short_noise
    from src.xex import ATARI_FRAME_TIME, assemble, emit, render_pokey, verify, write_sap

    sid_path = args.sid.resolve(strict=True)
    tune = load_tune(sid_path, args.subsong)
    sid_dt = tune.frame_cycles / tune.clock_hz
    siddump = command("siddump", "SIDDUMP", "https://github.com/LTVA1/siddump")
    lzss = command("lzss", "LZSS", "https://github.com/dmsc/lzss-sap")
    mads = command("mads", "MADS", "https://github.com/tebe6502/Mad-Assembler")
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", sid_path.stem).strip(".-") or "sid"
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".sid2xex-", dir=out) as temporary:
        directory = Path(temporary)
        asapconv = asap_command(directory) if args.measure_audio else None
        capture_rate = 50 if tune.clock == "pal" else 60
        frames = capture(siddump, sid_path, args.subsong, MAX_CAPTURE_SECONDS * capture_rate, directory)
        print(f"Looking for a loop in {len(frames)} SID frames", flush=True)
        stats = analyze(frames, tune.clock_hz, fallback_frames=args.seconds * capture_rate)
        if stats["loop"] is None and not args.no_loop:
            print(f"No verified loop in the analysis window. The XEX will play the first "
                  f"{stats['analyzed_frames']} SID frames once.", flush=True)
        if args.trace:
            from src.sidtrace import trace_stats

            stats["c64_trace"] = trace_stats(args.trace, tune.clock)
            if stats["c64_trace"]["stable_faster_than_video"]:
                raise ValueError("C64 trace shows SID updates faster than the video clock. "
                                 "A once-per-frame conversion loses updates.")
            if stats["c64_trace"]["d418_subframe_volume_changes_after_first_second"]:
                stats["warnings"].append("Sub-frame D418 volume changes during playback can indicate digi samples.")
        profile = select_profile(stats, args.pokey_layout, args.lead_voice, args.drop_voice)
        frames = frames[:stats["analyzed_frames"]]
        sid_loop = stats["loop"]
        loop_start = sid_loop["start"] if sid_loop and not args.no_loop else None
        print(f"Measuring reference for {len(frames)} frames", flush=True)
        sid_hash = sha256(sid_path.read_bytes()).hexdigest()
        ref = measure(frames, tune, sid_hash, args.subsong, args.cache_dir, include_mix=args.measure_audio)
        mapping = transcode(frames, ref, tune.clock_hz, profile, args.loudness, loop_start=loop_start)
        mapping, loop_start = retime(mapping, loop_start, sid_dt, ATARI_FRAME_TIME)

        def short_noise_reference(selected):
            print(f"Measuring short noise in {np.count_nonzero(selected)} SID voice-frames", flush=True)
            return measure_short_noise(frames, tune, sid_hash, args.subsong, args.cache_dir, selected)

        short_noise_changes = 0
        if args.noise_map == "table":
            mapping, short_noise_changes = tune_short_noise(
                mapping, profile, loop_start, len(frames), short_noise_reference)
        mapping, pair_level_changes = tune_pair_noise_level(mapping, ref, profile, args.loudness)

        print("Packing, assembling and verifying the XEX", flush=True)
        emit(directory, name, mapping.frames, loop_start, args.stereo, lzss,
             metadata=tune.metadata, subsong=args.subsong)
        executable = directory / f"{name}.xex"
        labels = assemble(mads, directory, f"{name}_xex.asm", executable.name)
        result = verify(executable, labels, mapping.frames, loop_start, args.stereo)
        corr, count = None, 0
        if asapconv is not None:
            print("Comparing SID and POKEY audio envelopes", flush=True)
            pcm = render_pokey(mads, asapconv, directory, name, len(mapping.frames))
            corr, count = envelope_correlation(ref.mix_rms, pcm, len(mapping.frames), sid_dt, ATARI_FRAME_TIME, np)
        data_suffixes = ("_intro.lzss", "_loop.lzss", "_player.asm", "_data.asm", "_ref.sapr", "_xex.asm")
        sizes = tuple((directory / f"{name}{suffix}").stat().st_size
                      for suffix in (*data_suffixes[:2], ".xex"))
        report = directory / f"{name}_report.md"
        write_report(report, args, tune, stats, profile, ref, mapping, result,
                     (sid_loop, loop_start, corr, count), sizes, short_noise_changes, pair_level_changes)
        output_suffixes = (*data_suffixes, ".xex", "_report.md")
        if args.sap:
            write_sap(mads, directory, name, f"{name}.sap", frames=len(mapping.frames),
                      loop=loop_start is not None, stereo=args.stereo, metadata=tune.metadata)
            output_suffixes += (".sap",)
        for suffix in output_suffixes:
            filename = f"{name}{suffix}"
            os.replace(directory / filename, out / filename)
        print(f"{out / executable.name} ({sizes[2]} B), verified {result.frames} frames")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("sid", type=Path, help="Input PSID file")
    parser.add_argument("-o", "--output", type=Path, default=Path("build"), help="Output directory")
    parser.add_argument("--subsong", type=int, default=0, help="Zero-based subsong index")
    parser.add_argument("--seconds", type=int, default=200, help="Length to export when no loop is detected")
    parser.add_argument("--loudness", type=float, default=98, help="Percentile for scaling SID envelopes")
    parser.add_argument("--noise-map", choices=("table", "heuristic"), default="table",
                        help="Divider mapping for short 8-bit noise at 64 kHz")
    parser.add_argument("--stereo", action=argparse.BooleanOptionalAction, default=True,
                        help="Mirror audio writes to the second POKEY address")
    parser.add_argument("--no-loop", action="store_true", help="Play the output once and return to DOS")
    parser.add_argument("--sap", action="store_true", help="Also export a playable SAP Type B file")
    parser.add_argument("--pokey-layout", choices=("auto", "16+2", "4x8", "2x16", "adaptive"), default="auto",
                        help="POKEY channel layout")
    parser.add_argument("--lead-voice", type=int, choices=(1, 2, 3),
                        help="Give this SID voice a 16-bit pair")
    parser.add_argument("--drop-voice", type=int, choices=(1, 2, 3),
                        help="Omit this SID voice and use two 16-bit pairs")
    parser.add_argument("--trace", type=Path, help="Cycle-stamped C64 trace of this SID and subsong")
    parser.add_argument("--measure-audio", action="store_true",
                        help="Compare SID and POKEY audio envelopes in the report (requires asapconv)")
    cache_base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    parser.add_argument("--cache-dir", type=Path, default=cache_base / "sid2xex", help="reSIDfp reference cache")
    args = parser.parse_args()
    if not 1 <= args.seconds <= MAX_CAPTURE_SECONDS:
        parser.error(f"--seconds must be between 1 and {MAX_CAPTURE_SECONDS}")
    if not 0 <= args.loudness <= 100:
        parser.error("--loudness must be a percentile between 0 and 100")
    try:
        convert(args)
    except ModuleNotFoundError as error:
        parser.exit(1, f"sid2xex: {error}. Install the packages in requirements.txt.\n")
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"sid2xex: {error}\n")


if __name__ == "__main__":
    main()
