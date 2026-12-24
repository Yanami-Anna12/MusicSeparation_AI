"""Local, generated silent fixtures for supported decoder integrations.

Container and cipher details follow Unlock Music CLI v0.2.20 (MIT).
No music recordings or user credentials are used by these tests.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from audio_formats import ENCRYPTED_EXTENSIONS, encrypted_extension
from decrypt_audio import UM, decrypt_audio

OPENSSL = ROOT / "runtime" / "Library" / "bin" / "openssl.exe"
os.environ["PATH"] = os.pathsep.join((str(ROOT / "tools" / "ffmpeg"), str(OPENSSL.parent), os.environ["PATH"]))


def encrypt_ncm(audio):
    def aes(data, key):
        return subprocess.run([str(OPENSSL), "enc", "-aes-128-ecb", "-K", key.hex(), "-nosalt"],
                              input=data, capture_output=True, check=True).stdout

    key = b"synthetic-fixture-key"
    encrypted_key = bytes(b ^ 0x64 for b in aes(b"neteasecloudmusic" + key, b"hzHRAmso5kInbaxW"))
    metadata = b"music:" + json.dumps({"format": "flac", "musicName": "Silence fixture",
                                        "artist": [], "album": "Test"}, separators=(",", ":")).encode()
    meta = b"163 key(Don't modify):" + bytes(b ^ 0x63 for b in
             base64.b64encode(aes(metadata, b"#14ljk_!\\]&0U<'(")))
    box = list(range(256))
    j = 0
    for i in range(256):
        j = (box[i] + j + key[i % len(key)]) & 255
        box[i], box[j] = box[j], box[i]
    mask = []
    for i in range(256):
        idx = (i+1) & 255
        si = box[idx]
        sj = box[(idx+si) & 255]
        mask.append(box[(si+sj) & 255])
    encrypted = bytes(b ^ mask[i & 255] for i,b in enumerate(audio))
    return (b"CTENFDAM" + bytes(2) + struct.pack("<I",len(encrypted_key)) + encrypted_key
            + struct.pack("<I",len(meta)) + meta + bytes(5) + struct.pack("<II",0,0) + encrypted)


def encrypt_kgm_v3(audio, vpr=False):
    def kugou_md5(data):
        digest = hashlib.md5(data).digest()
        return b"".join(digest[i:i+2] for i in range(14,-1,-2))

    magic = bytes.fromhex("0528bc96e9e45a4391aabdd07af53631" if vpr else
                          "7cd532eb86027f4ba8afa68e0fff9914")
    key = bytes(range(16))
    slot_box = kugou_md5(bytes.fromhex("6c2c2f27"))
    file_box = kugou_md5(key)+b"\x6b"
    encrypted = bytearray()
    for i,b in enumerate(audio):
        collapse = (i ^ (i>>8) ^ (i>>16) ^ (i>>24)) & 255
        b ^= slot_box[i%len(slot_box)] ^ collapse
        b ^= (b<<4)&255
        encrypted.append(b^file_box[i%len(file_box)])
    return magic + struct.pack("<III",60,3,1) + bytes(16) + key + encrypted


def encrypt_qmc_v1(audio):
    box = bytes.fromhex(
        "77483273def2c0c895ec30b251c3e1a09ee69dcffa7f14d1ceb8dcc34a6793d6"
        "28c29170ca8da2a4f00861907e6fa2e0ebae3eb667c792f491b5f66c5e8440f7"
        "f31b027fd5ab418928f425cc5211ad4368a6418b84b5ff2c924a26d8476a7c95"
        "61cce6cbbb3f47588975c375a1d9afcc087317dcaa9aa21641d8a206c68bfc66"
        "349fcf1823a00a74e72b277092e9af37e68ca7bc62659cc208c988b3f343ac74"
        "2c0fd4afa1c30164954e489ff43578957a39d66aa06d40e84fa8ef111df31b3f"
        "3f07dd6f5b193019fbef0e37f00ecd1649fe5347131abda4f14019600eed6809"
        "065f4dcf3d1afe2077e4d9daf9a42b761c71db00bcfd0c6ca547f7f600794a11"
    )
    return bytes(b ^ box[((i if i<=0x7fff else i%0x7fff)**2+27)&255] for i,b in enumerate(audio))


@unittest.skipUnless(UM.is_file(), "Unlock Music CLI not installed")
class DecoderIntegrationTests(unittest.TestCase):
    def test_registered_extensions(self):
        result = subprocess.run([str(UM), "--supported-ext"], capture_output=True, text=True,check=True)
        actual = {"."+line.split(":")[0].strip() for line in result.stdout.splitlines() if ":" in line}
        self.assertTrue(ENCRYPTED_EXTENSIONS <= actual)
        self.assertEqual(encrypted_extension("song.KGM.FLAC"),".kgm.flac")

    def run_fixture(self, extension, make_encrypted):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            data=np.zeros((4410,2),np.float32)
            audio=root/"silent.flac"
            sf.write(audio,data,44100,subtype="PCM_16")
            source=root/("fixture"+extension)
            source.write_bytes(make_encrypted(audio.read_bytes()))
            before=hashlib.sha256(source.read_bytes()).hexdigest()
            report=decrypt_audio(source,root/"output")
            self.assertEqual(report["format"],"flac")
            self.assertTrue(report["full_decode_passed"])
            restored,rate=sf.read(root/"output"/report["path"],dtype="float32",always_2d=True)
            self.assertEqual(rate,44100)
            np.testing.assert_array_equal(restored,data)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),before)

    @unittest.skipUnless(OPENSSL.is_file(), "OpenSSL fixture builder missing")
    def test_ncm(self):
        self.run_fixture(".ncm",encrypt_ncm)

    def test_kgm_v3(self):
        for extension in (".kgm",".kgma",".kgm.flac",".vpr",".vpr.flac"):
            with self.subTest(extension=extension):
                self.run_fixture(extension,lambda data:encrypt_kgm_v3(data,extension.startswith(".vpr")))

    def test_qmc_legacy(self):
        self.run_fixture(".qmcflac",encrypt_qmc_v1)


if __name__ == "__main__":
    unittest.main()
