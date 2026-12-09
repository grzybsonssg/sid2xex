import unittest
from itertools import product
from types import SimpleNamespace

import numpy as np

from src.analyze import analyze
from src.transcode5 import LAYOUT_CHANGE_COST, audf16, choose_layouts, select_profile, transcode


def sid_frame(frequencies):
    row = bytearray(25)
    for offset, freq in zip((0, 7, 14), frequencies):
        row[offset:offset + 2] = freq.to_bytes(2, "little")
        row[offset + 4] = 0x21
    return bytes(row)


class PokeyLayoutTests(unittest.TestCase):
    def setUp(self):
        self.clock = 985248
        self.frequencies = (800, 7000, 22000)
        self.frames = [sid_frame(self.frequencies)]
        self.analysis = analyze(self.frames, self.clock)

    def test_lead_can_take_the_only_pair(self):
        automatic = select_profile(self.analysis, "auto")
        lead = select_profile(self.analysis, "auto", lead_voice=3)

        self.assertEqual(automatic["voice_channels"], [[1, 2], [3], [4]])
        self.assertEqual(lead["voice_channels"], [[3], [4], [1, 2]])
        self.assertEqual(lead["audctl"], 0x50)

    def test_lead_on_second_pair_with_middle_voice_omitted(self):
        profile = select_profile(self.analysis, "2x16", lead_voice=3, drop_voice=2)
        reference = SimpleNamespace(envelope=np.array([[300.0], [1e6], [500.0]]), centroid=np.zeros((3, 1)))
        result = transcode(self.frames, reference, self.clock, profile, 98)
        row = result.frames[0].tolist()

        self.assertEqual(profile["voice_channels"], [[1, 2], [], [3, 4]])
        self.assertEqual(profile, select_profile(self.analysis, "auto", lead_voice=3, drop_voice=2))
        self.assertEqual(row[8], 0x78)
        self.assertEqual((row[1], row[5]), (0, 0))
        for voice, low, high in ((0, 0, 2), (2, 4, 6)):
            frequency = self.frequencies[voice] * self.clock / (1 << 24)
            self.assertEqual(row[low] | row[high] << 8, audf16(frequency))
            self.assertGreater(row[high + 1] & 15, 0)
        self.assertTrue(np.isnan(result.cents[0, 1]))

    def test_conflicting_options_raise_an_error(self):
        for layout, lead, drop, message in (("2x16", None, None, "requires --drop-voice"),
                                            ("4x8", 3, None, "requires a 16-bit pair"),
                                            ("16+2", None, 2, "requires --pokey-layout auto or 2x16"),
                                            ("auto", 2, 2, "different voices")):
            with self.subTest(layout=layout, lead=lead, drop=drop):
                with self.assertRaisesRegex(ValueError, message):
                    select_profile(self.analysis, layout, lead, drop)

    def test_startup_noise_is_muted_until_the_first_note(self):
        attack = self.frames[0]
        gate_off = bytearray(attack)
        test_bit = bytearray(attack)
        restart = bytearray(attack)
        for offset in (0, 7, 14):
            gate_off[offset + 4] &= ~1
            test_bit[offset + 4] |= 8
            restart[offset:offset + 2] = b"\0\0"
        frames = [bytes(gate_off), bytes(test_bit), bytes(restart), attack, bytes(gate_off)]
        profile = select_profile(self.analysis, "auto")
        reference = SimpleNamespace(envelope=np.full((3, len(frames)), 1000.0),
                                    centroid=np.zeros((3, len(frames))))

        one_shot = transcode(frames, reference, self.clock, profile, 98)
        intro = transcode(frames, reference, self.clock, profile, 98, loop_start=1)
        loop = transcode(frames, reference, self.clock, profile, 98, loop_start=0)

        self.assertFalse(one_shot.frames[:3, 1:8:2].any())
        self.assertTrue(np.isnan(one_shot.cents[:3]).all())
        self.assertFalse(one_shot.octave_shifts[:3].any())
        np.testing.assert_array_equal(one_shot.frames[:, ::2], loop.frames[:, ::2])
        np.testing.assert_array_equal(one_shot.frames[3:], loop.frames[3:])
        self.assertTrue(np.all(one_shot.frames[3:, [3, 5, 7]] & 15))
        self.assertFalse(intro.frames[0, 1:8:2].any())
        np.testing.assert_array_equal(intro.frames[1:], loop.frames[1:])
        self.assertTrue(loop.frames[0, 1:8:2].any())

    def test_adaptive_gives_the_pair_to_a_high_glide_without_raising_the_bass(self):
        def pitch_frame(hz):
            return sid_frame([round(freq * (1 << 24) / self.clock) for freq in hz])

        frames = [pitch_frame((70, 430, 850))] * 200
        frames += [pitch_frame((100, 3200 - 15 * i, 60)) for i in range(96)]
        frames += frames[:200]
        reference = SimpleNamespace(envelope=np.full((3, len(frames)), 1000.0),
                                    centroid=np.zeros((3, len(frames))))
        analysis = analyze(frames, self.clock)
        static = transcode(frames, reference, self.clock, select_profile(analysis, "16+2"), 98)
        adaptive = transcode(frames, reference, self.clock, select_profile(analysis, "adaptive"), 98)
        pinned = transcode(frames, reference, self.clock, select_profile(analysis, "adaptive", lead_voice=1), 98)

        phrase = slice(200, 296)
        np.testing.assert_array_equal(adaptive.frames[phrase, 8], np.full(96, 0x51))
        np.testing.assert_array_equal(adaptive.layouts[phrase], np.full(96, 3))
        np.testing.assert_array_equal(adaptive.frames[phrase][:, [5, 3, 7]], static.frames[phrase][:, [3, 5, 7]])
        np.testing.assert_array_equal(adaptive.frames[:200], static.frames[:200])
        self.assertTrue(static.octave_shifts[phrase, 2].all())
        self.assertFalse(adaptive.octave_shifts[phrase].any())
        self.assertLess(adaptive.cents[phrase, 1].max(), 4)
        self.assertTrue((pinned.layouts // 2 == 0).all())

    def test_adaptive_path_accounts_for_intro_and_loop_seam(self):
        cost = np.array([[0, 4000], [3000, 0], [700, 0], [0, 4200], [900, 0]])
        for loop_start in (None, 0, 1, 3):
            def total(path):
                changes = sum(a != b for a, b in zip(path, path[1:]))
                if loop_start is not None:
                    changes += path[-1] != path[loop_start]
                return cost[np.arange(len(cost)), path].sum() + changes * LAYOUT_CHANGE_COST

            with self.subTest(loop_start=loop_start):
                actual = choose_layouts(cost, loop_start)
                self.assertEqual(total(actual), min(map(total, product(range(2), repeat=len(cost)))))
