from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from stem_audio import export_mix, silence_state, stem_levels


class StemAudioTests(unittest.TestCase):
    def test_mix_level_and_alignment(self):
        with tempfile.TemporaryDirectory() as scratch:
            a, b, out = (Path(scratch) / name for name in ("a.wav", "b.wav", "mix.wav"))
            first = np.zeros((66000, 2), dtype=np.float32)
            first[-2] = .75
            for path in (a, b):
                sf.write(path, first, 44100, subtype="FLOAT")
            self.assertEqual(export_mix([a], out), 1)
            self.assertTrue(np.array_equal(sf.read(out, dtype="float32")[0], first))
            gain = export_mix([a, b], out)
            actual, rate = sf.read(out, dtype="float32")
            self.assertAlmostEqual(gain, .999 / 1.5)
            self.assertEqual(rate, 44100)
            self.assertTrue(np.array_equal(actual, first * (2 * gain)))
            self.assertTrue(np.array_equal(sf.read(a, dtype="float32")[0], first))
            sf.write(b, first[:-1], 44100, subtype="FLOAT")
            with self.assertRaisesRegex(ValueError, "帧数"):
                export_mix([a, b], out)

    def test_silence_and_local_activity(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "stem.wav"
            for signal, wanted in (
                (np.zeros(44100), "silent"), (np.full(44100, 1e-6), "quiet"),
                (np.full(44100, .08), "normal"),
                (np.r_[np.zeros(44100 * 9), np.full(220, .025)], "normal"),
            ):
                with self.subTest(wanted=wanted):
                    sf.write(path, signal, 44100, subtype="FLOAT")
                    self.assertEqual(silence_state(stem_levels(path), .1, quiet_db=-60), wanted)
