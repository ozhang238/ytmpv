import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ytmpv.auth import AuthSource, discover_auth


class AuthDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_explicit_cookie_file(self):
        cookie_file = self.home / "cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        source = discover_auth(cookies_file=str(cookie_file), home=self.home)
        self.assertEqual(source.kind, "cookies")
        self.assertTrue(source.configured)
        self.assertEqual(source.value, str(cookie_file))
        self.assertEqual(source.ytdlp_args(), ["--cookies", str(cookie_file)])
        self.assertIn("cookies.txt", source.label)
        self.assertEqual(source.to_dict()["value"], "")

    def test_missing_explicit_cookie_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            discover_auth(cookies_file=str(self.home / "missing.txt"), home=self.home)

    def test_env_cookie_file(self):
        cookie_file = self.home / "env-cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"YTMPV_COOKIES": str(cookie_file)}):
            source = discover_auth(home=self.home)
        self.assertEqual(source.kind, "cookies")
        self.assertEqual(source.value, str(cookie_file))
        self.assertEqual(source.ytdlp_args(), ["--cookies", str(cookie_file)])

    def test_missing_env_cookie_file_falls_back(self):
        with mock.patch.dict(os.environ, {"YTMPV_COOKIES": str(self.home / "missing.txt")}):
            source = discover_auth(home=self.home)
        self.assertFalse(source.configured)

    def test_default_config_cookie_file(self):
        cookie_file = self.home / ".config" / "ytmpv" / "cookies.txt"
        cookie_file.parent.mkdir(parents=True)
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"YTMPV_COOKIES": ""}):
            source = discover_auth(home=self.home)
        self.assertEqual(source.kind, "cookies")
        self.assertEqual(source.value, str(cookie_file))

    def test_default_local_share_cookie_file(self):
        cookie_file = self.home / ".local" / "share" / "ytmpv" / "cookies.txt"
        cookie_file.parent.mkdir(parents=True)
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"YTMPV_COOKIES": ""}):
            source = discover_auth(home=self.home)
        self.assertEqual(source.kind, "cookies")
        self.assertEqual(source.value, str(cookie_file))

    def test_no_cookie_file(self):
        with mock.patch.dict(os.environ, {"YTMPV_COOKIES": ""}):
            source = discover_auth(home=self.home)
        self.assertFalse(source.configured)
        self.assertEqual(source.ytdlp_args(), [])
        self.assertIsInstance(source, AuthSource)

    def test_auth_source_kinds(self):
        self.assertFalse(AuthSource("none", "", "No cookie file found").configured)
        self.assertTrue(AuthSource("cookies", "/tmp/cookies.txt", "Cookie file").configured)


if __name__ == "__main__":
    unittest.main()
