import hashlib
import io
import socket
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from model_manager import MODELS, ModelStore, PublicHTTPS


def sw_model(weight, config):
    return replace(MODELS["six_sw"], size=len(weight), sha256=hashlib.sha256(weight).hexdigest(),
                   config_size=len(config), config_sha256=hashlib.sha256(config).hexdigest())


class ModelCenterTests(unittest.TestCase):
    def setUp(self):
        validator = patch("model_manager.validate_model_payload")
        validator.start()
        self.addCleanup(validator.stop)

    def test_cancel_paused_removes_only_transfer_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ModelStore(Path(tmp))
            model = MODELS["six"]
            folder = store.model_dir("six")
            folder.mkdir(parents=True)
            installed = folder / model.filename
            installed.write_bytes(b"existing")
            partial = folder / (model.filename + ".download.part")
            partial.write_bytes(b"partial")
            store._save_journal("six", {"weight_url": model.download_url})
            self.assertTrue(store.status("six")["resumable"])
            store.cancel("six")
            self.assertFalse(partial.exists())
            self.assertFalse(store._journal("six").exists())
            self.assertEqual(installed.read_bytes(), b"existing")

    def test_default_download_api_without_url(self):
        from web.server import WebServer
        data = b"fixture-model"
        model = replace(MODELS["six"], size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                        config_sha256=hashlib.sha256(b"fixture").hexdigest())
        calls = []
        class Response:
            status_code = 200
            headers = {}
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def raise_for_status(self): pass
            def iter_content(self, _): yield data
        class Session:
            def get(self, url, **kwargs):
                calls.append((url, kwargs["proxies"]))
                return Response()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(MODELS, {"six": model}), \
                patch("model_manager.PublicHTTPS", Session), \
                patch("model_manager.getproxies", return_value={"https": "http://proxy.example:8080"}):
            root = Path(tmp)
            assets = root / "models" / model.folder
            assets.mkdir(parents=True)
            for name in (model.config, "download_checks.json"):
                (assets / name).write_text("fixture", encoding="utf-8")
            server = WebServer(("127.0.0.1", 0), root / "jobs")
            server.models = ModelStore(root)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                response = requests.post(f"http://127.0.0.1:{server.server_port}/api/models/six/download",
                    headers={"X-MusicSep-Upload": "1"}, json={"network": "system", "acknowledged": True}, timeout=10)
                self.assertEqual(response.status_code, 200, response.text)
                deadline = time.monotonic() + 5
                while "six" in server.models.events and time.monotonic() < deadline: time.sleep(.01)
                self.assertEqual(server.models.status("six")["status"], "ready")
                self.assertEqual(calls, [(model.download_url, {"http": "http://proxy.example:8080", "https": "http://proxy.example:8080"})])
            finally:
                server.shutdown()
                server.server_close()

    def test_preset_pause_restart_and_resume_with_selected_network(self):
        data = b"audio-model-fixture" * 100
        model = replace(MODELS["six"], size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                        config_sha256=hashlib.sha256(b"fixture").hexdigest())
        first_chunk, release = threading.Event(), threading.Event()
        calls = []

        class Response:
            def __init__(self, offset):
                self.offset = offset
                self.status_code = 206 if offset else 200
                self.headers = {"Content-Range": f"bytes {offset}-{len(data)-1}/{len(data)}"}
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def raise_for_status(self): pass
            def iter_content(self, _):
                if not self.offset:
                    yield data[:100]
                    first_chunk.set()
                    release.wait(5)
                    yield data[100:]
                else:
                    yield data[self.offset:]

        class Session:
            def get(self, url, headers, proxies, **_):
                calls.append((url, headers.get("Range"), proxies))
                return Response(int(headers["Range"][6:-1]) if "Range" in headers else 0)

        with tempfile.TemporaryDirectory() as tmp, patch.dict(MODELS, {"six": model}), \
                patch("model_manager.PublicHTTPS", Session), \
                patch("model_manager.getproxies", return_value={"https": "http://proxy.example:8080"}):
            root = Path(tmp)
            assets = root / "models" / model.folder
            assets.mkdir(parents=True)
            for name in (model.config, "download_checks.json"):
                (assets / name).write_text("fixture", encoding="utf-8")
            store = ModelStore(root)
            store.download("six", network="system", acknowledged=True)
            self.assertTrue(first_chunk.wait(5))
            store.cancel("six", pause=True)
            release.set()
            deadline = time.monotonic() + 5
            while "six" in store.events and time.monotonic() < deadline: time.sleep(.01)
            self.assertEqual(store.status("six")["transfer"]["status"], "paused")
            reopened = ModelStore(root)
            self.assertTrue(reopened.status("six")["resumable"])
            self.assertEqual(reopened.status("six")["transfer"]["received"], 100)
            reopened.resume("six")
            deadline = time.monotonic() + 5
            while "six" in reopened.events and time.monotonic() < deadline: time.sleep(.01)
            self.assertEqual((assets / model.filename).read_bytes(), data)
            self.assertEqual(calls[1][1], "bytes=100-")
            self.assertEqual(calls[1][2]["https"], "http://proxy.example:8080")
            self.assertFalse(reopened.status("six")["resumable"])

    def test_private_dns_and_invalid_urls(self):
        session = PublicHTTPS()
        args = dict(headers={}, proxies=None, stream=True, timeout=(1, 1))
        with patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]):
            with self.assertRaisesRegex(ValueError, "内网"):
                session.get("https://example.test/model", **args)
        for url in ("http://example.com/x", "https://user:pass@example.com/x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                session.get(url, **args)

    def test_default_downloads_are_registered_for_all_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ModelStore(Path(tmp))
            for kind in ("two", "six", "six_sw"):
                with self.subTest(kind=kind):
                    status = store.status(kind)
                    self.assertTrue(status["can_download"])
                    self.assertEqual(status["download_block_reason"], "")
                    self.assertTrue(status["download_notice"])
            for kind in ("two", "six_sw"):
                with self.subTest(source=kind):
                    self.assertTrue(MODELS[kind].download_url.startswith("https://"))
            self.assertTrue(MODELS["six_sw"].config_url.startswith("https://"))

    def test_sw_pair_success(self):
        weight = b"weights" * 100
        config = b"x" * 4852
        model = replace(MODELS["six_sw"], size=len(weight), sha256=hashlib.sha256(weight).hexdigest(),
                        config_sha256=hashlib.sha256(config).hexdigest())
        class Response:
            status_code = 200
            headers = {}
            def __init__(self, data): self.data = data
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def raise_for_status(self): pass
            def iter_content(self, _): yield self.data
        class Session:
            def get(self, url, **_): return Response(config if url.endswith("config") else weight)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(MODELS, {"six_sw": model}), patch("model_manager.PublicHTTPS", Session):
            store = ModelStore(Path(tmp))
            store.download_custom("six_sw", "https://example.test/weight", "https://example.test/config")
            deadline = time.monotonic() + 5
            while "six_sw" in store.events and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(store.status("six_sw")["status"], "ready")
            self.assertEqual((store.model_dir("six_sw") / model.config).read_bytes(), config)
            store.download_custom("six_sw", "https://example.test/weight", "https://example.test/config")
            self.assertNotIn("six_sw", store.events)

    def test_sw_default_download_uses_registered_pair(self):
        weight = b"weights" * 100
        config = b"x" * 4852
        weight_url = "https://example.test/preset-weight"
        config_url = "https://example.test/preset-config"
        model = replace(MODELS["six_sw"], size=len(weight), sha256=hashlib.sha256(weight).hexdigest(),
                        config_sha256=hashlib.sha256(config).hexdigest(),
                        download_url=weight_url, config_url=config_url)
        calls = []
        class Response:
            status_code = 200
            headers = {}
            def __init__(self, data): self.data = data
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def raise_for_status(self): pass
            def iter_content(self, _): yield self.data
        class Session:
            def get(self, url, **_):
                calls.append(url)
                return Response(config if url == config_url else weight)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(MODELS, {"six_sw": model}), \
                patch("model_manager.PublicHTTPS", Session):
            store = ModelStore(Path(tmp))
            with self.assertRaisesRegex(ValueError, "原始权利来源"):
                store.download("six_sw")
            store.download("six_sw", acknowledged=True)
            deadline = time.monotonic() + 5
            while "six_sw" in store.events and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(store.status("six_sw")["status"], "ready")
            self.assertEqual(set(calls), {weight_url, config_url})

    def test_sw_pause_resume_keeps_pair_unpublished(self):
        weight = b"weight-block-" * 100
        config = b"config-block-" * 50
        model = sw_model(weight, config)
        weight_started, release = threading.Event(), threading.Event()
        calls = []

        class Response:
            def __init__(self, data, offset, block):
                self.data, self.offset, self.block = data, offset, block
                self.status_code = 206 if offset else 200
                self.headers = ({"Content-Range": f"bytes {offset}-{len(data) - 1}/{len(data)}"}
                                if offset else {})
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def raise_for_status(self): pass
            def iter_content(self, _):
                if self.block and not self.offset:
                    yield self.data[:100]
                    weight_started.set()
                    release.wait(5)
                    yield self.data[100:]
                else:
                    yield self.data[self.offset:]

        class Session:
            def get(self, url, headers, proxies, **_):
                offset = int(headers["Range"][6:-1]) if "Range" in headers else 0
                data = config if url.endswith("config") else weight
                calls.append((url, offset, proxies))
                return Response(data, offset, url.endswith("weight"))

        with tempfile.TemporaryDirectory() as tmp, patch.dict(MODELS, {"six_sw": model}), \
                patch("model_manager.PublicHTTPS", Session):
            root = Path(tmp)
            store = ModelStore(root)
            store.download_custom("six_sw", "https://example.test/weight", "https://example.test/config")
            self.assertTrue(weight_started.wait(5))
            store.cancel("six_sw", pause=True)
            release.set()
            deadline = time.monotonic() + 5
            while "six_sw" in store.events and time.monotonic() < deadline:
                time.sleep(.01)
            folder = store.model_dir("six_sw")
            self.assertEqual(store.status("six_sw")["transfer"]["status"], "paused")
            self.assertFalse((folder / model.filename).exists())
            self.assertFalse((folder / model.config).exists())
            self.assertEqual((folder / (model.config + ".download.part")).read_bytes(), config)
            self.assertEqual((folder / (model.filename + ".download.part")).stat().st_size, 100)
            reopened = ModelStore(root)
            self.assertTrue(reopened.status("six_sw")["resumable"])
            reopened.resume("six_sw")
            deadline = time.monotonic() + 5
            while "six_sw" in reopened.events and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(reopened.status("six_sw")["status"], "ready")
            self.assertEqual(reopened.status("six_sw")["files"],
                             {model.filename: "ready", model.config: "ready"})
            self.assertEqual((folder / model.filename).read_bytes(), weight)
            self.assertEqual((folder / model.config).read_bytes(), config)
            self.assertEqual(sum(call[0].endswith("config") for call in calls), 1)
            self.assertEqual([call[1] for call in calls if call[0].endswith("weight")], [0, 100])

    def test_sw_bad_weight_does_not_publish_config(self):
        weight = b"weights" * 100
        config = b"config-data" * 50
        model = sw_model(weight, config)
        bad_weight = b"x" * len(weight)

        class Response:
            status_code = 200
            headers = {}
            def __init__(self, data): self.data = data
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def raise_for_status(self): pass
            def iter_content(self, _): yield self.data

        class Session:
            def get(self, url, **_):
                return Response(config if url.endswith("config") else bad_weight)

        with tempfile.TemporaryDirectory() as tmp, patch.dict(MODELS, {"six_sw": model}), \
                patch("model_manager.PublicHTTPS", Session):
            store = ModelStore(Path(tmp))
            store.download_custom("six_sw", "https://example.test/weight", "https://example.test/config")
            deadline = time.monotonic() + 5
            while "six_sw" in store.events and time.monotonic() < deadline:
                time.sleep(.01)
            folder = store.model_dir("six_sw")
            status = store.status("six_sw")
            self.assertEqual(status["status"], "missing")
            self.assertEqual(status["transfer"]["status"], "failed")
            self.assertFalse((folder / model.filename).exists())
            self.assertFalse((folder / model.config).exists())

    def test_sw_custom_network_proxy_applies_to_both_files(self):
        weight = b"weights" * 100
        config = b"config-data" * 50
        model = sw_model(weight, config)
        proxies_seen = []

        class Response:
            status_code = 200
            headers = {}
            def __init__(self, data): self.data = data
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def raise_for_status(self): pass
            def iter_content(self, _): yield self.data

        class Session:
            def get(self, url, headers, proxies, **_):
                proxies_seen.append(proxies)
                return Response(config if url.endswith("config") else weight)

        proxy = "http://127.0.0.1:8080"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(MODELS, {"six_sw": model}), \
                patch("model_manager.PublicHTTPS", Session):
            store = ModelStore(Path(tmp))
            store.download_custom("six_sw", "https://example.test/weight", "https://example.test/config",
                                  network="proxy", proxy_url=proxy)
            deadline = time.monotonic() + 5
            while "six_sw" in store.events and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(store.status("six_sw")["status"], "ready")
            self.assertEqual(proxies_seen, [{"http": proxy, "https": proxy}] * 2)

    def test_sw_local_import_accepts_either_order(self):
        weight = b"weights" * 100
        config = b"config-data" * 50
        model = sw_model(weight, config)
        for order in ("weight-config", "config-weight"):
            with self.subTest(order=order), patch.dict(MODELS, {"six_sw": model}), \
                    tempfile.TemporaryDirectory() as tmp:
                store = ModelStore(Path(tmp))
                if order == "weight-config":
                    store.import_weight("six_sw", io.BytesIO(weight), len(weight))
                    status = store.status("six_sw")
                    self.assertEqual(status["status"], "missing")
                    self.assertEqual(status["files"][model.config], "missing")
                    self.assertEqual(status["transfer"]["status"], "incomplete")
                    store.import_sw_config(io.BytesIO(config), len(config))
                else:
                    store.import_sw_config(io.BytesIO(config), len(config))
                    self.assertEqual(store.status("six_sw")["status"], "missing")
                    store.import_weight("six_sw", io.BytesIO(weight), len(weight))
                status = store.status("six_sw")
                self.assertEqual(status["status"], "ready")
                self.assertEqual(status["transfer"]["status"], "completed")

    def test_public_https_checks_each_redirect_and_pins_tls_hostname(self):
        class Raw:
            def __init__(self, status, headers): self.status, self.headers = status, headers
            def close(self): pass
            def stream(self, *_args, **_kwargs): yield b"ok"
        class Pool:
            def __init__(self, address, **kwargs):
                self.address, self.kwargs = address, kwargs
                pools.append(self)
            def urlopen(self, method, path, **kwargs):
                self.request = (method, path, kwargs)
                return Raw(302, {"Location": "https://private.test/data"})
            def close(self): pass
        pools = []
        def lookup(host, *_args, **_kwargs):
            address = "93.184.216.34" if host == "public.test" else "127.0.0.1"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
        with patch("socket.getaddrinfo", side_effect=lookup), patch("urllib3.HTTPSConnectionPool", Pool):
            with self.assertRaisesRegex(ValueError, "内网"):
                PublicHTTPS().get("https://public.test/model", headers={}, proxies=None, stream=True, timeout=(1, 1))
        self.assertEqual(len(pools), 1)
        self.assertEqual(pools[0].address, "93.184.216.34")
        self.assertEqual(pools[0].kwargs["assert_hostname"], "public.test")
        self.assertEqual(pools[0].kwargs["server_hostname"], "public.test")

    def test_sw_bad_config_does_not_publish_weight(self):
        weight = b"weights" * 100
        model = replace(MODELS["six_sw"], size=len(weight), sha256=hashlib.sha256(weight).hexdigest(),
                        config_sha256=hashlib.sha256(b"x" * 4852).hexdigest())
        class Response:
            status_code = 200
            headers = {}
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def raise_for_status(self): pass
            def iter_content(self, _): yield b"z" * 4852
        class Session:
            def get(self, _url, **_kwargs): return Response()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(MODELS, {"six_sw": model}), patch("model_manager.PublicHTTPS", Session):
            store = ModelStore(Path(tmp))
            store.download_custom("six_sw", "https://example.test/weight", "https://example.test/config")
            deadline = time.monotonic() + 5
            while "six_sw" in store.events and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(store.status("six_sw")["status"], "missing")
            self.assertEqual(store.status("six_sw")["transfer"]["status"], "failed")
            self.assertFalse((store.model_dir("six_sw") / model.filename).exists())

    def test_proxy_connects_to_pinned_ip_and_verifies_hostname(self):
        calls = []
        class Sock:
            def settimeout(self, value): calls.append(("timeout", value))
        class Raw:
            status = 200
            headers = {}
            def read(self, _size): return b""
            def close(self): pass
        class Connection:
            def __init__(self, host, port, timeout):
                calls.append(("proxy", host, port))
                self.sock = Sock()
            def set_tunnel(self, host, port): calls.append(("connect", host, port))
            def connect(self): pass
            def request(self, method, path, headers): calls.append(("request", method, path, headers["Host"]))
            def getresponse(self): return Raw()
            def close(self): pass
        class Context:
            def wrap_socket(self, sock, server_hostname):
                calls.append(("tls", server_hostname))
                return sock
        dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with patch("socket.getaddrinfo", return_value=dns), patch("http.client.HTTPConnection", Connection), patch("ssl.create_default_context", return_value=Context()):
            with PublicHTTPS().get("https://public.test/model", headers={}, proxies={"https": "http://127.0.0.1:8080"}, stream=True, timeout=(1, 1)) as response:
                self.assertEqual(response.status_code, 200)
        self.assertIn(("connect", "93.184.216.34", 443), calls)
        self.assertIn(("tls", "public.test"), calls)


if __name__ == "__main__":
    unittest.main()
