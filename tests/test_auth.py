import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ytmpv.auth import AuthSource, discover_auth


class AuthDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _make_firefox_profile(self, browser_dir, name, hosts, mtime):
        profile = self.home / ".config" / browser_dir / name
        profile.mkdir(parents=True)
        db = profile / "cookies.sqlite"
        with sqlite3.connect(db) as connection:
            connection.execute(
                "CREATE TABLE moz_cookies (host TEXT, name TEXT, value TEXT)"
            )
            for host in hosts:
                connection.execute(
                    "INSERT INTO moz_cookies VALUES (?, ?, ?)",
                    (host, "SID", "secret"),
                )
        os.utime(db, (mtime, mtime))
        return profile

    def test_prefers_profile_with_youtube_cookies(self):
        old = self._make_firefox_profile("zen", "old", [".youtube.com"], 1000)
        self._make_firefox_profile("zen", "new", [".example.com"], 2000)
        source = discover_auth(home=self.home)
        self.assertEqual(source.kind, "browser")
        self.assertEqual(source.value, f"firefox:{old}")
        self.assertIn("Zen", source.label)

    def test_newest_firefox_profile_wins_when_both_have_youtube(self):
        self._make_firefox_profile("zen", "old", [".youtube.com"], 1000)
        new = self._make_firefox_profile("librewolf", "new", [".youtube.com"], 2000)
        source = discover_auth(home=self.home)
        self.assertEqual(source.value, f"firefox:{new}")
        self.assertIn("LibreWolf", source.label)

    def test_explicit_browser_overrides_discovery(self):
        source = discover_auth(browser="chrome", home=self.home)
        self.assertEqual(source.value, "chrome")
        self.assertEqual(source.ytdlp_args(), ["--cookies-from-browser", "chrome"])

    def test_cookie_file(self):
        cookie_file = self.home / "cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        source = discover_auth(cookies_file=str(cookie_file), home=self.home)
        self.assertEqual(source.kind, "cookies")
        self.assertEqual(source.ytdlp_args(), ["--cookies", str(cookie_file)])

    def test_missing_cookie_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            discover_auth(cookies_file=str(self.home / "missing.txt"), home=self.home)

    def test_no_browser(self):
        source = discover_auth(home=self.home)
        self.assertFalse(source.configured)
        self.assertEqual(source.ytdlp_args(), [])
        self.assertIsInstance(source, AuthSource)


if __name__ == "__main__":
    unittest.main()
