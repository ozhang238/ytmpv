import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ytmpv.auth import AuthSource, discover_auth, validate_cookie_text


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


class AccountSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        from ytmpv.db import Database

        self.db = Database(self.root / "test.sqlite")
        self.db.init()

    def tearDown(self):
        self.tmp.cleanup()

    def test_password_hash_and_verify(self):
        from ytmpv.auth import hash_password, verify_password

        hashed = hash_password("correct horse")
        self.assertTrue(verify_password(hashed, "correct horse"))
        self.assertFalse(verify_password(hashed, "wrong"))

    def test_session_lifecycle(self):
        from ytmpv.auth import create_session, delete_session, lookup_session

        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, is_admin, created_at) VALUES (1, 'u', ?, 0, 0)",
                ("hash",),
            )
        token, csrf = create_session(self.db, 1, ttl=60)
        session = lookup_session(self.db, token)
        self.assertIsNotNone(session)
        assert session is not None
        self.assertEqual(session["csrf_token"], csrf)
        self.assertEqual(session["username"], "u")
        delete_session(self.db, token)
        self.assertIsNone(lookup_session(self.db, token))

    def test_expired_session_not_returned(self):
        from ytmpv.auth import create_session, lookup_session

        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, is_admin, created_at) VALUES (1, 'u', ?, 0, 0)",
                ("hash",),
            )
        token, _ = create_session(self.db, 1, ttl=-1)
        self.assertIsNone(lookup_session(self.db, token))

    def test_cookie_file_validation_and_permissions(self):
        from ytmpv.auth import delete_cookie_file, user_cookie_path, write_cookie_file

        valid = (
            "# Netscape HTTP Cookie File\n"
            ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n"
        )
        self.assertTrue(validate_cookie_text(valid))
        self.assertFalse(validate_cookie_text("not cookies"))
        write_cookie_file(self.root, 1, valid)
        path = user_cookie_path(self.root, 1)
        self.assertTrue(path.is_file())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        delete_cookie_file(self.root, 1)
        self.assertFalse(path.exists())
