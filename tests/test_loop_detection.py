import unittest

from src.analyze import SID_CLOCK_HZ, analyze, find_loop


def sid_frame(pitch, pulse):
    row = bytearray(25)
    row[:2] = pitch.to_bytes(2, "little")
    row[2] = pulse
    row[4] = 0x41
    return bytes(row)


class LoopDetectionTests(unittest.TestCase):
    def setUp(self):
        self.pitches = (4000, 4200, 4600, 5300)
        self.song = [sid_frame(pitch, phase) for phase, pitch in enumerate(self.pitches)]

    def test_exact_loop_preserves_intro(self):
        frames = [sid_frame(4000, 9)] + self.song * 2
        self.assertEqual(find_loop(frames), {
            "start": 1, "period": 4, "overlap_frames": 4, "method": "exact",
        })

    def test_frequency_variation_can_loop_beyond_fallback_length(self):
        varied = [sid_frame(pitch + 40, phase) for phase, pitch in enumerate(self.pitches)]
        frames = [sid_frame(4000, 9)] + self.song + varied
        stats = analyze(frames, SID_CLOCK_HZ["pal"], fallback_frames=2)
        self.assertEqual(stats["loop"], {
            "start": 1, "period": 4, "overlap_frames": 4, "method": "pitch-tolerant",
        })
        self.assertEqual(stats["analyzed_frames"], 5)

    def test_matching_controls_with_different_pitches_do_not_loop(self):
        varied = [sid_frame(pitch * 2, phase) for phase, pitch in enumerate(self.pitches)]
        stats = analyze(self.song + varied, SID_CLOCK_HZ["pal"], fallback_frames=3)
        self.assertIsNone(stats["loop"])
        self.assertEqual(stats["analyzed_frames"], 3)

    def test_silence_and_short_overlap_do_not_confirm_a_loop(self):
        self.assertIsNone(find_loop(self.song + [bytes(25)] * 12))
        self.assertIsNone(find_loop(self.song + self.song[:2]))
