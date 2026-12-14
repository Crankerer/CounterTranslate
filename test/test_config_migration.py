"""Config migration of the proxy's former URL.

Run from the project root:  python test/test_config_migration.py
(`python -m unittest test....` does not work: `test` is a stdlib package.)
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config  # noqa: E402


class OldProxyUrlTest(unittest.TestCase):

    def test_recognises_old_host_in_any_spelling(self):
        for url in (
            "https://crimson-dog-44043.zap.cloud/v1/chat/completions",
            "https://crimson-dog-44043.zap.cloud/v1/chat/completions/",
            "  HTTPS://Crimson-Dog-44043.ZAP.cloud/v1/chat/completions  ",
            "http://crimson-dog-44043.zap.cloud/v1/chat/completions",
            "https://crimson-dog-44043.zap.cloud:443/v1/chat/completions",
            "https://crimson-dog-44043.zap.cloud./v1/chat/completions",
            "https://crimson-dog-44043.zap.cloud",
        ):
            with self.subTest(url=url):
                self.assertTrue(config.is_old_proxy_url(url))

    def test_leaves_other_urls_alone(self):
        for url in (
            "",
            config.DEFAULT_API_URL,
            "http://localhost:1234/v1/chat/completions",
            "https://api.openai.com/v1/chat/completions",
            "https://crimson-dog-44043.zap.cloud.evil.example/v1",
            "https://brown-raccoon-02287.zap.cloud/v1/chat/completions",
            "not a url",
            "http://[broken",
        ):
            with self.subTest(url=url):
                self.assertFalse(config.is_old_proxy_url(url))


class LoadConfigMigrationTest(unittest.TestCase):

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._dir.name, "config.json")

    def tearDown(self):
        self._dir.cleanup()

    def _write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def _read(self):
        with open(self.path, "r", encoding="utf-8") as f:
            return json.load(f)

    def test_old_proxy_url_is_cleared_and_written_back(self):
        self._write({
            "gpt_api": "https://crimson-dog-44043.zap.cloud/v1/chat/completions/",
            "gpt_model": "gpt-4.1",
        })
        cfg = config.load_config(self.path)
        self.assertEqual(cfg["gpt_api"], "")
        # Cleared URL means proxy, so the model follows DEFAULT_MODEL too.
        self.assertEqual(cfg["gpt_model"], config.DEFAULT_MODEL)
        self.assertEqual(self._read()["gpt_api"], "")

    def test_read_only_reload_migrates_in_memory_only(self):
        old = "https://crimson-dog-44043.zap.cloud/v1/chat/completions"
        self._write({"gpt_api": old})
        cfg = config.load_config(self.path, write_back=False)
        self.assertEqual(cfg["gpt_api"], "")
        self.assertEqual(self._read()["gpt_api"], old)

    def test_custom_url_is_kept(self):
        custom = "http://localhost:1234/v1/chat/completions"
        self._write({"gpt_api": custom, "gpt_model": "local-model"})
        cfg = config.load_config(self.path)
        self.assertEqual(cfg["gpt_api"], custom)
        self.assertEqual(cfg["gpt_model"], "local-model")


if __name__ == "__main__":
    unittest.main()
