from dataclasses import replace
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from model_manager import MODELS, ModelCancelled, ModelStore, download_weight


DATA = b"model fixture\n" * 52000
DIGEST = hashlib.sha256(DATA).hexdigest()


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        received = self.headers.get("Range")
        self.server.ranges.append(received)
        offset = int(received[6:-1]) if received and self.path != "/no-range" else 0
        self.send_response(206 if offset else 200)
        self.send_header("Content-Length", str(len(DATA) - offset))
        if offset:
            self.send_header("Content-Range", f"bytes {offset}-{len(DATA) - 1}/{len(DATA)}")
        self.end_headers()
        try:
            if self.path == "/interrupt" and not received:
                self.wfile.write(DATA[:300000])
                self.connection.shutdown(socket.SHUT_WR)
            else:
                self.wfile.write(DATA[offset:])
        except (ConnectionResetError, BrokenPipeError):
            pass


class ModelManagerTests(unittest.TestCase):
    def setUp(self):
        validator = patch("model_manager.validate_model_payload")
        validator.start()
        self.addCleanup(validator.stop)
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.model = replace(MODELS["two"], filename="fixture.ckpt", size=len(DATA), sha256=DIGEST,
                             config_sha256=hashlib.sha256(b"fixture").hexdigest())
        specs = patch.dict(MODELS, {"two": self.model})
        specs.start()
        self.addCleanup(specs.stop)
        self.store = ModelStore(self.root)
        self.store.assets.mkdir()
        for name in (self.model.config, "download_checks.json"):
            (self.store.assets / name).write_text("fixture", encoding="utf-8")

    def web_fixture(self, path):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        server.ranges = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, replace(self.model, download_url=f"http://127.0.0.1:{server.server_port}/{path}")

    def test_missing_import_reuse_corruption_and_independent_modes(self):
        folder = self.root / "缓存 with space"
        self.store.configure(str(folder), "http://127.0.0.1:9821")
        self.assertEqual(self.store.status("two")["status"], "missing")
        self.assertEqual(self.store.status("six")["status"], "missing")
        self.store.import_weight("two", io.BytesIO(DATA), len(DATA))
        reopened = ModelStore(self.root)
        self.assertEqual(reopened.status("two")["status"], "ready")
        self.assertEqual(reopened.proxy, "http://127.0.0.1:9821")
        reopened.import_weight("two", io.BytesIO(), len(DATA))
        target = folder / self.model.filename
        self.assertEqual(target.read_bytes(), DATA)
        target.write_bytes(bytes(len(DATA)))
        self.assertEqual(reopened.status("two")["status"], "invalid")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            reopened.import_weight("two", io.BytesIO(bytes(len(DATA))), len(DATA))
        self.assertEqual(target.read_bytes(), bytes(len(DATA)))
        self.assertFalse(list(folder.glob("*.part")))
        self.assertEqual(reopened.status("six")["status"], "missing")

    def test_preset_requires_verified_source_and_notice(self):
        with self.assertRaisesRegex(ValueError, "再分发许可"):
            self.store.download("two")
        with self.assertRaisesRegex(ValueError, "科学研究"):
            self.store.download("six")
        with self.assertRaisesRegex(ValueError, "原始权利来源"):
            self.store.download("six_sw")

    def test_interrupted_http_resumes_and_verifies(self):
        server, model = self.web_fixture("interrupt")
        part = self.root / "fixture.ckpt.download.part"
        class LocalFixtureSession:
            def get(self, _url, **kwargs):
                return requests.get(model.download_url, **kwargs)
        preset = replace(model, download_url="https://fixture.test/interrupt")
        with patch.dict(MODELS, {"two": preset}), patch("model_manager.PublicHTTPS", LocalFixtureSession):
            self.store.download("two", acknowledged=True)
            end = time.monotonic() + 8
            while "two" in self.store.events and time.monotonic() < end:
                time.sleep(.05)
            self.assertEqual(self.store.status("two")["status"], "ready")
            self.assertEqual(self.store.status("two")["transfer"]["status"], "completed")
            self.assertEqual(server.ranges, [None, "bytes=262144-"])
            self.assertFalse(part.exists())

    def test_cancel_and_retry_without_range_support(self):
        server, model = self.web_fixture("no-range")
        cancel = threading.Event()
        part = self.root / "fixture.part"
        def stop(received, *_):
            if received:
                cancel.set()
        with self.assertRaises(ModelCancelled):
            download_weight(model, part, "", cancel, stop)
        self.assertGreater(part.stat().st_size, 0)
        cancel.clear()
        download_weight(model, part, "", cancel, lambda *_: None)
        self.assertEqual(part.read_bytes(), DATA)
        self.assertIsNotNone(server.ranges[1])

    def test_wrong_download_hash_and_offline_error(self):
        server, model = self.web_fixture("normal")
        part = self.root / "fixture.part"
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            download_weight(replace(model, sha256="0" * 64), part, "", threading.Event(), lambda *_: None)
        self.assertFalse(part.exists())
        server.shutdown()
        server.server_close()
        event = threading.Event()
        with patch.object(event, "wait", return_value=False):
            with self.assertRaisesRegex(ValueError, "连接模型来源失败"):
                download_weight(model, part, "", event, lambda *_: None)


if __name__ == "__main__":
    unittest.main()
