import unittest
from unittest.mock import Mock

import numpy as np

from src.transcode5 import CALIBRATION, Mapping, paired_channels, retime, tune_short_noise


class ShortNoiseTests(unittest.TestCase):
    def setUp(self):
        self.frames = np.zeros((14, 9), dtype=np.uint8)
        self.frames[:, 8] = 0x50
        self.frames[:, [0, 2, 4, 6]] = 42
        self.profile = {"audctl": 0x50, "voice_channels": paired_channels(2)}

    def tune(self, loop=None, layouts=None):
        empty_stats = np.zeros((len(self.frames), 3))
        mapping, loop = retime(Mapping(self.frames, empty_stats, empty_stats, layouts), loop, 1, 1)
        with np.load(CALIBRATION, allow_pickle=False) as table:
            target = table["short_noise_centroids"][0, 0]
        measure = Mock(side_effect=lambda selected: selected * target)
        tuned, changes = tune_short_noise(mapping, self.profile, loop, len(self.frames), measure)
        return tuned.frames, changes, measure

    def test_retunes_only_short_noise_on_the_calibrated_channel(self):
        self.frames[1:3, 5] = 0x87
        self.frames[4:7, 5] = 0x87
        self.frames[8, 5] = 0x80  # Silence.
        self.frames[9, 5] = 0x87
        self.frames[9, 8] = 0x51  # Slow clock.
        self.frames[11, 3] = 0x87  # Paired channel.
        expected = self.frames.copy()
        expected[1:3, 4] = 0

        tuned, changes, measure = self.tune()

        np.testing.assert_array_equal(tuned, expected)
        self.assertEqual(changes, 2)
        selected = np.zeros((3, len(self.frames)), dtype=bool)
        selected[0, 1:3] = True
        np.testing.assert_array_equal(measure.call_args.args[0], selected)

    def test_uses_the_current_adaptive_voice_owner(self):
        layouts = np.full(len(self.frames), 4, dtype=np.uint8)  # SID voice 3 owns the pair.
        layouts[2:6] = 0  # SID voice 1 owns the pair.
        self.frames[2, 5] = 0x88
        self.frames[5, 3] = self.frames[6, 5] = 0x89  # One run that moves from the pair to channel 3.
        expected = self.frames.copy()
        expected[2, 4] = 0

        tuned, changes, measure = self.tune(layouts=layouts)

        np.testing.assert_array_equal(tuned, expected)
        self.assertEqual(changes, 1)
        self.assertTrue(measure.call_args.args[0][1, 2])

    def test_loop_boundary_does_not_turn_a_long_run_into_short_hits(self):
        self.frames[3:5, 5] = self.frames[-2:, 5] = 0x88

        tuned, changes, measure = self.tune(loop=3)

        np.testing.assert_array_equal(tuned, self.frames)
        self.assertEqual(changes, 0)
        measure.assert_not_called()

    def test_uncalibrated_layout_does_not_measure_a_reference(self):
        self.profile = {"audctl": 0, "voice_channels": [[1], [2], [3]]}
        self.frames[:, 8] = 0
        self.frames[1:3, 5] = 0x87

        tuned, changes, measure = self.tune()

        np.testing.assert_array_equal(tuned, self.frames)
        self.assertEqual(changes, 0)
        measure.assert_not_called()
