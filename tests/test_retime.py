import unittest

import numpy as np

from src.transcode5 import Mapping, retime
from src.xex import ATARI_FRAME_TIME


def mapping(count):
    indices = np.arange(count)
    return Mapping(indices, indices + 1, indices % 2 == 0)


class RetimeTests(unittest.TestCase):
    def test_jt42_converts_both_pal_segments(self):
        sid_frame_time = 19656 / 985248
        output, loop = retime(mapping(7705), 793, sid_frame_time, ATARI_FRAME_TIME)

        self.assertEqual(len(output.frames), 7665)
        self.assertEqual(loop, 789)
        self.assertEqual(output.frames[0], 0)
        self.assertEqual(output.frames[loop], 793)
        np.testing.assert_array_equal(output.cents, output.frames + 1)
        np.testing.assert_array_equal(output.octave_shifts, output.frames % 2 == 0)
        self.assertLess(abs(loop * ATARI_FRAME_TIME - 793 * sid_frame_time), ATARI_FRAME_TIME / 2)
        self.assertLess(abs((len(output.frames) - loop) * ATARI_FRAME_TIME - 6912 * sid_frame_time),
                        ATARI_FRAME_TIME / 2)

    def test_ntsc_one_shot_keeps_rounded_duration(self):
        output, loop = retime(mapping(60), None, 17095 / 1022727, ATARI_FRAME_TIME)

        self.assertIsNone(loop)
        self.assertEqual(len(output.frames), 50)
        self.assertEqual(output.frames[0], 0)
        self.assertLess(output.frames[-1], 60)

    def test_loop_without_intro_keeps_single_frame(self):
        output, loop = retime(mapping(1), 0, 17095 / 1022727, ATARI_FRAME_TIME)

        self.assertEqual(loop, 0)
        np.testing.assert_array_equal(output.frames, [0])
