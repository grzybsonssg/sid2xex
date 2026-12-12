from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from src.transcode5 import Mapping, paired_channels, tune_pair_noise_level


class PairNoiseLevelTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "pokey.npz"
        levels = np.array([3, 8, 13])
        np.savez(path, volume_rms=100 * np.arange(16), noise_dividers=[120, 200],
                 pair_noise_levels=levels,
                 pair_noise_rms=100 * np.array([0.5 * levels, levels]))
        calibration = patch("src.transcode5.CALIBRATION", path)
        calibration.start()
        self.addCleanup(calibration.stop)
        self.profile = {"voice_channels": paired_channels(2)}
        self.reference = SimpleNamespace(envelope=np.array([
            [300, 600, 1500], [100, 100, 1500], [600, 300, 1500],
        ]))

    def test_only_calibrated_audible_noise_on_pair_one_two_changes(self):
        frames = np.zeros((6, 9), dtype=np.uint8)
        frames[:, 0] = [160, 160, 160, 160, 119, 120]
        frames[:, 3] = [0x83, 0x80, 0xA3, 0x83, 0x83, 0x8E]
        frames[:, 8] = [0x50, 0x50, 0x50, 0x51, 0x50, 0x50]
        indices = np.array([1, 1, 1, 1, 1, 2])
        mapping = Mapping(frames, np.zeros((6, 3)), np.zeros((6, 3)), source_indices=indices)
        expected = frames.copy()
        expected[[0, 5], 3] = [0x84, 0x8F]

        updated, count = tune_pair_noise_level(mapping, self.reference, self.profile, 100)

        np.testing.assert_array_equal(updated.frames, expected)
        self.assertEqual(count, 2)
        self.assertEqual(mapping.frames[0, 3], 0x83)
        self.assertIs(updated.source_indices, indices)

    def test_adaptive_uses_the_owner_and_source_index_of_each_frame(self):
        frames = np.zeros((2, 9), dtype=np.uint8)
        frames[:, 0] = 160
        frames[:, 3] = 0x83
        frames[:, 8] = 0x50
        mapping = Mapping(frames, np.zeros((2, 3)), np.zeros((2, 3)),
                          layouts=np.array([4, 0]), source_indices=np.array([1, 0]))

        updated, count = tune_pair_noise_level(mapping, self.reference, self.profile, 100)

        np.testing.assert_array_equal(updated.frames[:, 3], [0x84, 0x84])
        self.assertEqual(count, 2)
