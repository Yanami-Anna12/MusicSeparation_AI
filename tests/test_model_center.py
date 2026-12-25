import hashlib
import io
import socket
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from model_manager import MODELS, ModelStore, PublicHTTPS


class ModelCenterTests(unittest.TestCase):
    def test_private_dns_and_invalid_urls(self):
        session = PublicHTTPS()
        args = dict(headers={}, proxies=None, stream=True, timeout=(1, 1))
        with patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]):
            with self.assertRaisesRegex(ValueError, "内网"):
                session.get("https://example.test/model", **args)
        for url in ("http://example.com/x", "https://user:pass@example.com/x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                session.get(url, **args)

    def test_sw_pair_download_and_existing_reuse(self):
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
