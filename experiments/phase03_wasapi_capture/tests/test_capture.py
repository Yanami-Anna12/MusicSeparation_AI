import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from audio_capture import AudioCapture
from capture_buffer import CaptureBuffer
from capture_validation import test_signal, reference_check, validate
from device_inspector import pa


class BufferTests(unittest.TestCase):
    def test_continuity_and_limit(self):
        buffer = CaptureBuffer(10,2,"float32",1,64)
        data = np.arange(20,dtype=np.float32).reshape(10,2)
        self.assertTrue(buffer.append(data[:3].tobytes()))
        self.assertFalse(buffer.append(data[3:].tobytes()))
        np.testing.assert_array_equal(buffer.array(),data[:8])
        self.assertEqual(buffer.nbytes,64)
        self.assertEqual(buffer.rejected_frames,2)

    def test_malformed_pcm(self):
        buffer = CaptureBuffer(10,2,"float32",1,100)
        with self.assertRaises(ValueError):
            buffer.append(b"x")
        self.assertEqual(buffer.frames,0)

    def test_integer_conversion(self):
        buffer = CaptureBuffer(10,1,"int16",1,100)
        buffer.append(np.array([-32768,0,16384],np.int16).tobytes())
        np.testing.assert_array_equal(buffer.float32().ravel(),[-1,0,.5])

    def test_callback_overflow_and_malformed(self):
        capture = AudioCapture()
        capture.buffer = CaptureBuffer(10,2,"float32",1,100)
        self.assertEqual(capture._callback(bytes(8),1,{},pa.paInputOverflow)[1],pa.paContinue)
        self.assertEqual(capture.metadata["overflow_events"],1)
        self.assertEqual(capture._callback(b"x",1,{},0)[1],pa.paAbort)
        self.assertEqual(capture.metadata["read_errors"],1)
        self.assertTrue(capture.done.is_set())


class ValidationTests(unittest.TestCase):
    def test_float_wav_roundtrip(self):
        data = test_signal(8000,2)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"test.wav"
            sf.write(path,data,8000,subtype="FLOAT")
            result=validate(path,data,8000)
            self.assertEqual(result["status"],"PASS")
            self.assertTrue(result["exact_pcm_match"])

    def test_channel_order(self):
        ref = test_signal(8000,3)
        data = np.concatenate((np.zeros((1600,2),np.float32),ref))
        self.assertEqual(reference_check(data,ref,8000)["status"],"PASS")
        self.assertTrue(reference_check(data[:,::-1],ref,8000)["channel_swap"])

    def test_missing_marker(self):
        ref = test_signal(8000,3)
        data = ref.copy()
        data[8000:8640] = 0
        self.assertEqual(reference_check(data,ref,8000)["status"],"FAIL")


if __name__ == "__main__":
    unittest.main()
