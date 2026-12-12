"""Map measured envelopes and SID frequencies onto a selected POKEY profile."""

from dataclasses import dataclass, replace
from math import log2
from pathlib import Path

import numpy as np

from .analyze import POKEY_8BIT_FLOOR_HZ, VOICE_OFFSETS


POKEY_CLOCK = 1773447
STANDARD_DIVISOR = 28
SLOW_DIVISOR = 114
B64 = POKEY_CLOCK / STANDARD_DIVISOR
SILENCE = 25.0
CALIBRATION = Path(__file__).with_name("pokey_calibration.npz")
SHORT_NOISE_TABLES = {0x50: "short_noise_centroids", 0x51: "short_noise_15k_centroids"}
# Costs are in cents per frame, weighted by the POKEY volume nibble.
LAYOUT_CHANGE_COST = 2400
ALTERNATE_LAYOUT_COST = 25
MAX_TUNING_COST = 1200


@dataclass(frozen=True)
class Mapping:
    frames: np.ndarray
    cents: np.ndarray
    octave_shifts: np.ndarray
    layouts: np.ndarray | None = None
    source_indices: np.ndarray | None = None


def nearest_frames(count, source_frame_time, target_frame_time):
    target_count = max(1, round(count * source_frame_time / target_frame_time)) if count else 0
    timestamps = np.arange(target_count) * target_frame_time
    indices = np.rint(timestamps / source_frame_time).astype(np.intp)
    return np.minimum(indices, count - 1)


def retime(mapping, loop_start, source_frame_time, target_frame_time):
    """Resample each segment independently to keep its original first frame."""
    count = len(mapping.frames)
    split = count if loop_start is None else loop_start
    intro = nearest_frames(split, source_frame_time, target_frame_time)
    body = nearest_frames(count - split, source_frame_time, target_frame_time) + split
    indices = np.concatenate((intro, body))
    loop_frame = None if loop_start is None else len(intro)
    layouts = None if mapping.layouts is None else mapping.layouts[indices]
    return Mapping(mapping.frames[indices], mapping.cents[indices], mapping.octave_shifts[indices],
                   layouts, indices), loop_frame


def short_noise_columns(mapping, profile, loop_frame):
    """Locate per-voice runs of up to two audible frames at the calibrated POKEY setting."""
    frames = mapping.frames
    columns = np.full((3, len(frames)), -1, dtype=np.int8)
    if not len(frames) or (mapping.layouts is None and profile["audctl"] not in SHORT_NOISE_TABLES):
        return columns

    if mapping.layouts is None:
        static = [2 * (channels[-1] - 1) for channels in profile["voice_channels"]]
        dividers = np.broadcast_to(static, (len(frames), len(static)))
    else:
        by_pair = np.array([[2 * (group[-1] - 1) for group in paired_channels(pair)] for pair in range(3)])
        dividers = by_pair[mapping.layouts // 2]

    rows = np.arange(len(frames))
    for voice, divider in enumerate(dividers.T):
        audc = frames[rows, divider + 1]
        noise = ((audc >> 4) == 8) & ((audc & 15) > 0)
        edges = np.flatnonzero(np.diff(np.r_[False, noise, False]))
        wraps = loop_frame is not None and loop_frame < len(frames) and noise[-1] and noise[loop_frame]
        for start, end in edges.reshape(-1, 2):
            column = divider[start]
            clock = frames[start, 8]
            if end - start > 2 or column not in (4, 6) or clock not in SHORT_NOISE_TABLES:
                continue
            # A run at this seam can have different lengths on the first and later passes.
            if wraps and (start <= loop_frame < end or end == len(frames)):
                continue
            if np.all(divider[start:end] == column) and np.all(frames[start:end, 8] == clock):
                columns[voice, start:end] = column
    return columns


def tune_short_noise(mapping, profile, loop_frame, source_count, measure_centroids):
    columns = short_noise_columns(mapping, profile, loop_frame)
    if not np.any(columns >= 0):
        return mapping, 0

    output = mapping.frames.copy()
    changed = 0
    with np.load(CALIBRATION, allow_pickle=False) as table:
        for clock, key in SHORT_NOISE_TABLES.items():
            voices, rows = np.nonzero((columns >= 0) & (mapping.frames[:, 8] == clock))
            if not len(rows):
                continue
            indices = mapping.source_indices[rows]
            # Keep each clock's source selection separate to reuse its cached SID measurements.
            selected = np.zeros((3, source_count), dtype=bool)
            selected[voices, indices] = True
            centroids = measure_centroids(selected)[voices, indices]
            calibrated = np.log2(np.maximum(table[key], 1))
            for voice, row, centroid in zip(voices, rows, centroids):
                if not np.isfinite(centroid) or centroid <= 0:
                    continue
                column = columns[voice, row]
                old = int(output[row, column])
                distance = np.abs(calibrated[(column - 4) // 2] - np.log2(centroid))
                closest = np.flatnonzero(distance == distance.min())
                divider = closest[np.argmin(np.abs(closest - old))]
                output[row, column] = divider
                changed += int(divider != old)
    return replace(mapping, frames=output), changed


def volume_ceiling(reference, retained, percentile):
    envelope = reference.envelope[retained]
    audible = envelope[envelope > SILENCE]
    return np.percentile(audible, percentile) if len(audible) else 1


def tune_pair_noise_level(mapping, reference, profile, loudness):
    """Requantize audible noise on pair 1+2 at the calibrated POKEY setting."""
    frames = mapping.frames
    audc = frames[:, 3]
    rows = np.flatnonzero((frames[:, 8] == 0x50) & (audc > 0x80) & (audc <= 0x8F))
    if not len(rows):
        return mapping, 0

    with np.load(CALIBRATION, allow_pickle=False) as table:
        legacy = table["volume_rms"]
        dividers = table["noise_dividers"]
        anchors = table["pair_noise_levels"]
        gains = table["pair_noise_rms"] / legacy[anchors]

    words = frames[rows, 0].astype(int) | (frames[rows, 2].astype(int) << 8)
    calibrated = (words >= dividers[0]) & (words <= dividers[-1])
    rows, words = rows[calibrated], words[calibrated]
    if not len(rows):
        return mapping, 0

    if mapping.layouts is None:
        voice = profile["voice_channels"].index([1, 2])
    else:
        voice = mapping.layouts[rows] // 2
    retained = [i for i, channels in enumerate(profile["voice_channels"]) if channels]
    ceiling = volume_ceiling(reference, retained, loudness)
    rms = reference.envelope[voice, mapping.source_indices[rows]]
    targets = legacy[-1] * np.minimum(rms / ceiling, 1)

    levels = np.arange(1, 16)
    curves = np.array([np.interp(levels, anchors, gain) for gain in gains]) * legacy[1:]
    measured = np.column_stack([np.interp(words, dividers, curve) for curve in curves.T])
    chosen = 0x80 | (np.argmin(np.abs(measured - targets[:, None]), axis=1) + 1)
    count = int(np.count_nonzero(audc[rows] != chosen))
    if not count:
        return mapping, 0
    output = frames.copy()
    output[rows, 3] = chosen
    return replace(mapping, frames=output), count


def select_profile(analysis, requested, lead_voice=None, drop_voice=None):
    if drop_voice is not None:
        if requested not in ("auto", "2x16"):
            raise ValueError("--drop-voice requires --pokey-layout auto or 2x16")
        if lead_voice == drop_voice:
            raise ValueError("--lead-voice and --drop-voice must name different voices")
        retained = [voice for voice in range(1, 4) if voice != drop_voice]
        if lead_voice is not None:
            retained.remove(lead_voice)
            retained.append(lead_voice)
        channels = [[], [], []]
        channels[retained[0] - 1] = [1, 2]
        channels[retained[1] - 1] = [3, 4]
        return {"name": "2x16", "audctl": 0x78, "voice_channels": channels}
    if requested == "2x16":
        raise ValueError("--pokey-layout 2x16 requires --drop-voice 1, 2 or 3")
    if requested == "4x8":
        if lead_voice is not None:
            raise ValueError("--lead-voice requires a 16-bit pair. Use --pokey-layout auto, 16+2 or adaptive")
        return {"name": "4x8", "audctl": 0, "voice_channels": [[1], [2], [3]]}
    if requested == "auto" and lead_voice is None:
        if analysis["profile"] is None:
            raise ValueError(" ".join(analysis["warnings"]) + " Select --pokey-layout 16+2 or 4x8 to allow octave shifts.")
        return analysis["profile"]
    pinned = lead_voice is not None
    if lead_voice is None:
        priority = max(analysis["voices"], key=lambda voice: (voice["below_8bit_frames"], voice["above_1khz_frames"]))
        lead_voice = priority["number"]
    profile = {"name": "16+2", "audctl": 0x50, "voice_channels": paired_channels(lead_voice - 1)}
    if requested == "adaptive":
        profile.update(name="adaptive", pinned_pair=pinned)
    return profile


def paired_channels(voice):
    channels = [[3], [4]]
    channels.insert(voice, [1, 2])
    return channels


def audf8(hz):
    while hz < POKEY_8BIT_FLOOR_HZ:
        hz *= 2
    return max(0, min(255, round(B64 / (2 * hz) - 1)))


def audf16(hz):
    return max(0, min(65535, round(POKEY_CLOCK / (2 * hz) - 7)))


def leading_silence(frames, loop_start):
    """Count initial frames before the first SID note in the one-shot region."""
    end = len(frames) if loop_start is None else loop_start
    for i, row in enumerate(frames[:end]):
        for base in VOICE_OFFSETS:
            control = row[base + 4]
            if (control & 1 and control & 0xF0 and not control & 8
                    and (row[base] or row[base + 1])):
                return i
    return end


def transcode(frames, reference, clock_hz, profile, loudness, *, loop_start=None):
    with np.load(CALIBRATION, allow_pickle=False) as table:
        volume_rms = table["volume_rms"]
        noise_dividers = table["noise_dividers"]
        noise_centroids = np.log2(np.maximum(table["noise_centroids"], 1))

    channel_map = profile["voice_channels"]
    retained = [voice for voice, channels in enumerate(channel_map) if channels]
    ceiling = volume_ceiling(reference, retained, loudness)
    output = np.zeros((len(frames), 9), dtype=np.uint8)
    output[:, 8] = profile["audctl"]
    last = [0, 0, 0]
    cents = np.full((len(frames), 3), np.nan)
    octaves = np.zeros_like(cents, dtype=bool)

    for i, row in enumerate(frames):
        for voice in retained:
            base, channels = VOICE_OFFSETS[voice], channel_map[voice]
            freq_word = row[base] | (row[base + 1] << 8)
            control = row[base + 4]
            pitch = freq_word * clock_hz / (1 << 24)
            paired = len(channels) == 2
            distortion = 0x80 if control & 0x80 else 0xA0
            volume = 0
            divider = last[voice]
            rms = reference.envelope[voice, i]
            if rms >= SILENCE and not (freq_word == 0 and control & 1):
                target = volume_rms[-1] * min(rms / ceiling, 1)
                volume = int(np.argmin(np.abs(volume_rms - target)))
            if volume and distortion == 0x80:
                if paired:
                    centroid = reference.centroid[voice, i]
                    divider = 12000 if centroid <= 0 else int(noise_dividers[np.argmin(
                        np.abs(noise_centroids - log2(centroid)))])
                else:
                    divider = audf8(max(pitch / 8, 60))
            elif volume and pitch > 0:
                if paired:
                    divider = audf16(pitch)
                    actual = POKEY_CLOCK / (2 * (divider + 7))
                else:
                    divider = audf8(pitch)
                    actual = B64 / (2 * (divider + 1))
                    octaves[i, voice] = pitch < POKEY_8BIT_FLOOR_HZ
                cents[i, voice] = abs(1200 * log2(actual / pitch))

            last[voice] = divider
            output[i, 2 * (channels[0] - 1)] = divider & 255
            high = 2 * (channels[-1] - 1)
            if paired:
                output[i, high] = divider >> 8
            output[i, high + 1] = (distortion | volume) if volume else 0

    # Startup PCM can have nonzero RMS before any oscillator plays a note.
    # Keep the divider history and suppress only the resulting audible output.
    silent = leading_silence(frames, loop_start)
    output[:silent, 1:8:2] = 0
    cents[:silent] = np.nan
    octaves[:silent] = False
    mapping = Mapping(output, cents, octaves)
    if profile.get("name") == "adaptive":
        return adapt_tuning(frames, mapping, clock_hz, profile, loop_start)
    return mapping


def layout_scores(cost, transitions, initial):
    """Keep the best predecessor for each allowed start and current layout."""
    scores = initial + cost[0]
    previous = np.empty((len(cost), *scores.shape), dtype=np.uint8)
    for frame in range(1, len(cost)):
        choices = scores[:, :, None] + transitions
        previous[frame] = choices.argmin(axis=1)
        scores = choices.min(axis=1) + cost[frame]
    return scores, previous


def recover_layouts(previous, start, end):
    path = np.empty(len(previous), dtype=np.uint8)
    for frame in range(len(path) - 1, 0, -1):
        path[frame] = end
        end = previous[frame, start, end]
    path[0] = end
    return path


def choose_layouts(cost, loop_start):
    if not len(cost):
        return np.empty(0, dtype=np.uint8)
    count = cost.shape[1]
    transitions = (1 - np.eye(count)) * LAYOUT_CHANGE_COST
    split = len(cost) if loop_start is None else loop_start
    intro_scores = np.zeros((1, count))
    if split:
        intro_scores, intro_previous = layout_scores(cost[:split], transitions, intro_scores)
    if split == len(cost):
        return recover_layouts(intro_previous, 0, intro_scores.argmin())

    # Evaluate each possible first layout in the loop. The seam counts as
    # a transition even when there is also an intro-to-loop transition.
    entry = intro_scores.T + transitions if split else transitions
    initial = entry.min(axis=0)[:, None] + np.where(np.eye(count), 0, np.inf)
    body_scores, body_previous = layout_scores(cost[split:], transitions, initial)
    start, end = np.unravel_index((body_scores + transitions.T).argmin(), body_scores.shape)
    body = recover_layouts(body_previous, start, end)
    if not split:
        return body
    intro = recover_layouts(intro_previous, 0, entry[:, start].argmin())
    return np.concatenate((intro, body))


def adapt_tuning(frames, baseline, clock_hz, profile, loop_start):
    """Choose a pair owner and 8-bit clock without changing any voice's AUDC."""
    if not len(frames):
        return Mapping(baseline.frames, baseline.cents, baseline.octave_shifts, np.empty(0, dtype=np.uint8))
    base_pair = profile["voice_channels"].index([1, 2])
    clocks = (STANDARD_DIVISOR, SLOW_DIVISOR)
    settings = [(base_pair, divisor) for divisor in clocks]
    if not profile["pinned_pair"]:
        settings.extend((voice, divisor) for voice in range(3) if voice != base_pair
                        for divisor in clocks)
    sid = np.frombuffer(b"".join(frames), dtype=np.uint8).reshape(len(frames), -1).astype(int)
    pitch = (sid[:, VOICE_OFFSETS] + 256 * sid[:, [i + 1 for i in VOICE_OFFSETS]]) * clock_hz / (1 << 24)
    base = baseline.frames.astype(int)
    base_outputs = [2 * (group[-1] - 1) for group in profile["voice_channels"]]
    controls = base[:, np.array(base_outputs) + 1]
    volume = (controls & 15) / 15
    tonal = np.isfinite(baseline.cents)
    noise = controls >> 4 == 8
    original_periods = (base[:, base_outputs] + 1) * STANDARD_DIVISOR
    original_periods[:, base_pair] = base[:, 0] + 256 * base[:, 2] + 7
    target_periods = np.divide(POKEY_CLOCK, 2 * pitch, out=original_periods.astype(float), where=tonal)

    costs = [np.sum(np.nan_to_num(baseline.cents).clip(0, MAX_TUNING_COST) * volume, axis=1)]
    candidates = [baseline]
    for pair, divisor in settings[1:]:
        output = np.zeros_like(baseline.frames)
        output[:, 8] = 0x50 | (divisor == SLOW_DIVISOR)
        periods = np.empty_like(original_periods)
        octaves = np.zeros_like(tonal)
        for voice, channels in enumerate(paired_channels(pair)):
            target = target_periods[:, voice]
            register = 2 * (channels[-1] - 1)
            if voice == pair:
                divider = (np.rint(target).astype(int) - 7).clip(0, 65535)
                output[:, 0] = divider & 255
                output[:, register] = divider >> 8
                periods[:, voice] = divider + 7
            else:
                shifts = np.maximum(0, np.ceil(np.log2(target / (256 * divisor)))) * tonal[:, voice]
                octaves[:, voice] = shifts > 0
                divider = (np.rint(target / (divisor * np.exp2(shifts))).astype(int) - 1).clip(0, 255)
                output[:, register] = divider
                periods[:, voice] = (divider + 1) * divisor
            output[:, register + 1] = controls[:, voice]

        error = 1200 * np.abs(np.log2(periods / target_periods))
        # A near-zero SID oscillator can be several octaves out of range.
        # Its error must not dominate the arrangement of the rest of the phrase.
        # For noise, the error is the change in its existing clock rate.
        tuning_cost = np.where(tonal, error.clip(0, MAX_TUNING_COST), error * noise)
        costs.append(np.sum((tuning_cost + ALTERNATE_LAYOUT_COST) * volume, axis=1))
        candidates.append(Mapping(output, np.where(tonal, error, np.nan), octaves))

    choice = choose_layouts(np.column_stack(costs), loop_start)
    layouts = np.empty_like(choice)
    result = Mapping(baseline.frames.copy(), baseline.cents.copy(), baseline.octave_shifts.copy(), layouts)
    for i, ((pair, divisor), candidate) in enumerate(zip(settings, candidates)):
        selected = choice == i
        result.frames[selected] = candidate.frames[selected]
        result.cents[selected] = candidate.cents[selected]
        result.octave_shifts[selected] = candidate.octave_shifts[selected]
        result.layouts[selected] = 2 * pair + (divisor == SLOW_DIVISOR)
    return result
