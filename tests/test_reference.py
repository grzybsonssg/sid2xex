from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from src.reference import measure, measure_short_noise


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.frames = [bytes(25)] * 2
        self.tune = SimpleNamespace(clock_hz=985248, frame_cycles=19656, model="MOS6581")

    def fake_render(self, frames, tune, rate, method, only=None):
        level = 9 if only is None else only + 1
        return (np.full(256, level, dtype=np.int16) for _ in frames)

    def test_audio_measurement_reuses_the_cached_voices(self):
        with TemporaryDirectory() as temp, patch("src.reference.render", side_effect=self.fake_render) as render:
            cache = Path(temp)
            plain = measure(self.frames, self.tune, "sid", 0, cache, include_mix=False)
            self.assertIsNone(plain.mix_rms)
            self.assertEqual(render.call_count, 3)
            self.assertFalse((cache / "mix").exists())

            render.reset_mock()
            audio = measure(self.frames, self.tune, "sid", 0, cache, include_mix=True)
            self.assertTrue(audio.cache_hit)
            render.assert_called_once()
            np.testing.assert_array_equal(audio.envelope, plain.envelope)
            np.testing.assert_array_equal(audio.centroid, plain.centroid)
            np.testing.assert_array_equal(audio.mix_rms, [9, 9])

            render.reset_mock()
            repeated = measure(self.frames, self.tune, "sid", 0, cache, include_mix=True)
            render.assert_not_called()
            np.testing.assert_array_equal(repeated.mix_rms, audio.mix_rms)

    def test_legacy_cache_supplies_the_mix_without_rerendering(self):
        with TemporaryDirectory() as temp, patch("src.reference.render", side_effect=self.fake_render) as render:
            cache = Path(temp)
            plain = measure(self.frames, self.tune, "sid", 0, cache, include_mix=False)
            path = next(cache.glob("*.npz"))
            np.savez(path, env=plain.envelope, cen=plain.centroid, mix_rms=np.array([4.0, 5.0]))
            render.reset_mock()

            audio = measure(self.frames, self.tune, "sid", 0, cache, include_mix=True)
            render.assert_not_called()
            np.testing.assert_array_equal(audio.mix_rms, [4.0, 5.0])

    def test_short_noise_keeps_voice_history_and_caches_the_selection(self):
        samples = np.rint(500 * np.sin(2 * np.pi * 3000 * np.arange(880) / 44100)).astype(np.int16)
        mask = np.array([[False, False], [False, True], [False, False]])
        with TemporaryDirectory() as temp, patch("src.reference.render", return_value=iter([samples, samples])) as render:
            cache = Path(temp)
            measured = measure_short_noise(self.frames, self.tune, "sid", 0, cache, mask)
            render.assert_called_once()
            self.assertEqual(render.call_args.args[0], self.frames)
            self.assertEqual(render.call_args.args[2], 44100)
            self.assertEqual(render.call_args.args[4], 1)
            self.assertAlmostEqual(measured[1, 1], 3000, delta=50)
            self.assertFalse(measured[~mask].any())

            render.reset_mock()
            cached = measure_short_noise(self.frames, self.tune, "sid", 0, cache, mask)
            render.assert_not_called()
            np.testing.assert_array_equal(cached, measured)
            self.assertFalse((cache / "mix").exists())
