import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from common import sha256_file
from verify_outputs import verify

os.environ["PATH"] = os.pathsep.join((str(ROOT / "tools/ffmpeg"), os.environ["PATH"]))


@unittest.skipUnless(shutil.which("ffprobe"), "FFprobe required by independent validator")
class TwoStemValidationTests(unittest.TestCase):
    def check_tracks(self, vocals, instrumental, *, source=None, corruption=False):
        with tempfile.TemporaryDirectory() as scratch:
            folder = Path(scratch)
            original = folder / "input.wav"
            decoded = folder / "source_decoded.wav"
            signal = vocals + instrumental if source is None else source
            sf.write(original, signal, 44100, subtype="FLOAT")
            shutil.copyfile(original, decoded)
            digest = sha256_file(original)
            metadata = {
                "status": "PASS", "run_directory": str(folder),
                "input": {"path": str(original), "sha256_before": digest, "sha256_after": digest, "unchanged": True},
                "decoded_source": {"path": str(decoded)},
                "gpu_evidence": {"selected_device": "cpu", "model_parameter_device": "cpu", "model_parameter_count": 1},
                "outputs": {},
            }
            for stem, data in (("vocals", vocals), ("instrumental", instrumental)):
                output = folder / (stem + ".wav")
                sf.write(output, data, 44100, subtype="FLOAT")
                if corruption and stem == "vocals":
                    output.write_bytes(b"corrupt WAV")
                metadata["outputs"][stem] = {"path": str(output), "sha256": sha256_file(output)}
            (folder / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
            return verify(folder)

    def setUp(self):
        t = np.arange(4410) / 44100
        self.voice = np.column_stack([.10 * np.sin(2*np.pi*431*t)] * 2)
        self.background = np.column_stack([.06 * np.sin(2*np.pi*601*t)] * 2)
        self.zero = np.zeros_like(self.voice)

    def test_mixed_only_instrumental_only_voice_and_silence(self):
        for vocal, instrumental, silent_stems in (
            (self.voice, self.background, []), (self.zero, self.background, ["vocals"]),
            (self.voice, self.zero, ["instrumental"]), (self.zero, self.zero, ["vocals", "instrumental"]),
        ):
            with self.subTest(silent_stems=silent_stems):
                result, _ = self.check_tracks(vocal, instrumental)
                self.assertEqual(result["status"], "PASS")
                self.assertEqual(result["details"]["near_silent_stems"], silent_stems)

    def test_extremely_short_nonempty_audio(self):
        result, _ = self.check_tracks(self.voice[:220], self.background[:220])
        self.assertEqual(result["status"], "PASS")

    def test_corruption_nonfinite_clipping_and_lost_signal_fail(self):
        broken = [
            (self.voice, self.background, {"corruption": True}, "vocals_readable"),
            (self.voice * np.nan, self.background, {"source": self.voice}, "vocals_finite"),
            (np.full_like(self.voice, np.inf), self.background, {"source": self.voice}, "vocals_finite"),
            (self.voice * 20, self.background, {"source": self.voice}, "vocals_no_clipping"),
            (self.zero, self.zero, {"source": self.voice}, "silence_consistent_with_input"),
            (self.voice[:-1], self.background, {"source": self.voice}, "stems_match_source_frames"),
        ]
        for vocal, instrumental, options, key in broken:
            with self.subTest(key=key):
                result, checks = self.check_tracks(vocal, instrumental, **options)
                self.assertEqual(result["status"], "FAIL")
                self.assertFalse(checks[key])
