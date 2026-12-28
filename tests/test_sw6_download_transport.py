import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from model_manager import SWPresetHTTPS, _redact_diagnostic, _safe_url


class SW6TransportTests(unittest.TestCase):
    def test_diagnostics_remove_signed_query_and_credentials(self):
        url = "https://user:password@us.aws.cdn.hf.co/file?Signature=secret"
        self.assertEqual(_safe_url(url), "https://us.aws.cdn.hf.co/file")
        result = _redact_diagnostic(f"Proxy error for {url} and /file?token=secret")
        self.assertNotIn("password", result)
        self.assertNotIn("secret", result)

    def test_proxy_uses_hostname_and_rejects_untrusted_redirect(self):
        first = MagicMock(status_code=302, is_redirect=True,
                          headers={"Location": "https://127.0.0.1/private"})
        with patch("model_manager.requests.Session") as factory:
            client = factory.return_value.__enter__.return_value
            client.get.return_value = first
            with self.assertRaisesRegex(ValueError, "未允许"):
                with SWPresetHTTPS(lambda *_: None).get(
                    "https://huggingface.co/example", {}, {"https": "http://127.0.0.1:8080"},
                    True, (15, 45),
                ):
                    pass
            self.assertEqual(client.get.call_count, 1)
            args, kwargs = client.get.call_args
            self.assertEqual(args[0], "https://huggingface.co/example")
            self.assertTrue(kwargs["verify"])
            self.assertFalse(kwargs["allow_redirects"])
            self.assertFalse(client.trust_env)
            first.close.assert_called_once()

    def test_untrusted_initial_host_is_rejected(self):
        with patch("model_manager.requests.Session") as factory:
            with self.assertRaisesRegex(ValueError, "未允许"):
                with SWPresetHTTPS(lambda *_: None).get(
                    "https://example.org/file", {}, {"https": "http://127.0.0.1:8080"},
                    True, (15, 45),
                ):
                    pass
            factory.return_value.__enter__.return_value.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
