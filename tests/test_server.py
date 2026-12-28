import http.cookiejar
import json
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from ytmpv.auth import hash_password, user_cookie_path
from ytmpv.db import Database
from ytmpv.downloads import Job, user_download_root
from ytmpv.server import AppConfig, _prune_cache, build_server, create_app, sign_stream_token
from ytmpv.ytdlp import CommentResult, FeedResult, SubscriptionResult


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.download_dir = cls.root / "downloads"
        cls.download_dir.mkdir()
        cls.data_dir = cls.root / "data"
        cls.data_dir.mkdir()
        cls.outside = cls.root / "secret.txt"
        cls.outside.write_bytes(b"secret")
        cls.db = Database(cls.data_dir / "ytmpv.sqlite")
        now = time.time()
        with cls.db.transaction() as conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, is_admin, created_at) VALUES (?, ?, ?, ?, ?)",
                (1, "admin", hash_password("secret"), 1, now),
            )
            conn.execute(
                "INSERT INTO users (id, username, password_hash, is_admin, created_at) VALUES (?, ?, ?, ?, ?)",
                (2, "bob", hash_password("secret"), 0, now),
            )
        cls.user_id = 1
        cls.other_user_id = 2
        cls.user_root = user_download_root(cls.download_dir, cls.user_id)
        cls.other_root = user_download_root(cls.download_dir, cls.other_user_id)
        cls.user_root.mkdir(parents=True)
        cls.other_root.mkdir(parents=True)

        config = AppConfig(
            host="127.0.0.1",
            port=0,
            download_dir=cls.download_dir,
            data_dir=cls.data_dir,
            ytdlp_bin="/bin/true",
            secret_key="test-secret-key",
            cookie_secure=False,
        )
        cls.server, cls.state = build_server(config, cls.db)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        host, port = cls.server.server_address[:2]
        cls.base = f"http://{host}:{port}"
        cls.jar = http.cookiejar.CookieJar()
        cls.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(cls.jar)
        )
        cls._login("admin", "secret", cls.opener)

    @classmethod
    def _login(cls, username, password, opener):
        request = urllib.request.Request(
            cls.base + "/api/auth/login",
            data=json.dumps({"username": username, "password": password}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with opener.open(request, timeout=5) as response:
            return response.status, json.load(response)

    @classmethod
    def login_as(cls, username, password="secret"):
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        cls._login(username, password, opener)
        return opener, jar

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        cls.tmp.cleanup()

    def csrf(self, jar=None):
        jar = jar or self.jar
        for cookie in jar:
            if cookie.name == "ytmpv_csrf":
                return cookie.value
        return ""

    def get(self, path, opener=None):
        opener = opener or self.opener
        with opener.open(self.base + path, timeout=5) as response:
            return response.status, response.read()

    def request(self, path, method="GET", headers=None, opener=None):
        opener = opener or self.opener
        request = urllib.request.Request(
            self.base + path, method=method, headers=headers or {}
        )
        try:
            with opener.open(request, timeout=5) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            try:
                return error.code, dict(error.headers), error.read()
            finally:
                error.close()

    def post(self, path, payload, headers=None, opener=None, jar=None):
        request_headers = {"Content-Type": "application/json"}
        token = self.csrf(jar)
        if token:
            request_headers["X-CSRF-Token"] = token
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=request_headers,
        )
        opener = opener or self.opener
        try:
            with opener.open(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.load(error)
            finally:
                error.close()

    def use_fake_ytdlp(self, **methods):
        fake = types.SimpleNamespace(**methods)
        original = self.state.ytdlp_for_user
        self.state.ytdlp_for_user = lambda user_id: fake
        self.addCleanup(setattr, self.state, "ytdlp_for_user", original)
        return fake

    def test_cache_prunes_expired_and_oldest_entries(self):
        now = time.time()
        cache = {
            "expired": FeedResult(feed="home", videos=[], fetched_at=now - 11),
            "oldest": FeedResult(feed="home", videos=[], fetched_at=now - 5),
            "newer": FeedResult(feed="home", videos=[], fetched_at=now - 1),
            "newest": FeedResult(feed="home", videos=[], fetched_at=now),
        }
        _prune_cache(cache, ttl=10, now=now, max_entries=2)
        self.assertEqual(set(cache), {"newer", "newest"})

    def test_index(self):
        status, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"ytmpv", body)
        self.assertIn(b"/downloads", body)
        self.assertIn(b"/settings", body)
        self.assertIn(b"browserPlayer", body)
        self.assertNotIn(b"playAfterDownload", body)
        self.assertNotIn(b"openFolderBtn", body)

    def test_downloads_page(self):
        status, body = self.get("/downloads")
        self.assertEqual(status, 200)
        self.assertIn(b"downloads.js", body)
        self.assertNotIn(b"Makio", body)
        status, script = self.get("/static/downloads.js")
        self.assertEqual(status, 200)
        self.assertIn(b"/api/files", script)
        self.assertIn(b"Delete", script)

    def test_login_and_settings_pages(self):
        status, body = self.get("/login", opener=urllib.request.build_opener())
        self.assertEqual(status, 200)
        self.assertIn(b"loginForm", body)
        status, body = self.get("/settings")
        self.assertEqual(status, 200)
        self.assertIn(b"settings.js", body)
        self.assertIn(b'id="playerSelect"', body)
        status, body = self.get("/admin/users")
        self.assertEqual(status, 200)
        self.assertIn(b"admin-users.js", body)

    def test_admin_user_management(self):
        status, body = self.get("/api/admin/users")
        self.assertEqual(status, 200)
        users = json.loads(body)["users"]
        self.assertTrue(any(user["username"] == "admin" and user["is_admin"] for user in users))
        self.assertTrue(all("password_hash" not in user for user in users))

        bob_opener, bob_jar = self.login_as("bob")
        status, payload = self.post(
            "/api/admin/users",
            {"username": "carol", "password": "carol-password", "is_admin": False},
            opener=bob_opener,
            jar=bob_jar,
        )
        self.assertEqual(status, 403)
        request = urllib.request.Request(self.base + "/api/admin/users")
        with self.assertRaises(urllib.error.HTTPError) as context:
            bob_opener.open(request, timeout=5)
        self.assertEqual(context.exception.code, 403)
        context.exception.close()

        status, payload = self.post(
            "/api/admin/users",
            {"username": "carol", "password": "short", "is_admin": False},
        )
        self.assertEqual(status, 400)
        status, payload = self.post(
            "/api/admin/users",
            {"username": "../bad", "password": "carol-password", "is_admin": False},
        )
        self.assertEqual(status, 400)
        status, payload = self.post(
            "/api/admin/users",
            {"username": "carol", "password": "carol-password", "is_admin": False},
        )
        self.assertEqual(status, 201)
        carol_id = payload["user"]["id"]
        self.addCleanup(self._delete_user, carol_id)
        status, payload = self.post(
            "/api/admin/users",
            {"username": "carol", "password": "carol-password", "is_admin": False},
        )
        self.assertEqual(status, 409)

        carol_opener, _ = self.login_as("carol", "carol-password")
        status, payload = self.post(f"/api/admin/users/{carol_id}/disable", {})
        self.assertEqual(status, 200)
        self.assertTrue(payload["user"]["disabled"])
        request = urllib.request.Request(self.base + "/api/me")
        with self.assertRaises(urllib.error.HTTPError) as context:
            carol_opener.open(request, timeout=5)
        self.assertEqual(context.exception.code, 401)
        context.exception.close()
        with self.assertRaises(urllib.error.HTTPError) as context:
            self._login("carol", "carol-password", urllib.request.build_opener())
        self.assertEqual(context.exception.code, 401)
        context.exception.close()

        status, payload = self.post(f"/api/admin/users/{carol_id}/enable", {})
        self.assertEqual(status, 200)
        self.assertFalse(payload["user"]["disabled"])

        status, payload = self.post(
            f"/api/admin/users/{carol_id}/password", {"password": "new-carol-password"}
        )
        self.assertEqual(status, 200)
        self.assertFalse(payload["logged_out"])
        with self.assertRaises(urllib.error.HTTPError) as context:
            self._login("carol", "carol-password", urllib.request.build_opener())
        self.assertEqual(context.exception.code, 401)
        context.exception.close()
        self.login_as("carol", "new-carol-password")

        status, payload = self.post("/api/admin/users/1/disable", {})
        self.assertEqual(status, 400)

    def _delete_user(self, user_id):
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))

    def test_status(self):
        status, body = self.get("/api/status")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["name"], "ytmpv")
        self.assertEqual(payload["user"]["username"], "admin")
        self.assertNotIn("mpv", payload)
        self.assertNotIn("download_dir", payload)
        self.assertEqual(len(payload["qualities"]), 8)

    def test_unauthenticated_requests(self):
        opener = urllib.request.build_opener()
        request = urllib.request.Request(self.base + "/api/status")
        with self.assertRaises(urllib.error.HTTPError) as context:
            opener.open(request, timeout=5)
        self.assertEqual(context.exception.code, 401)
        context.exception.close()
        request = urllib.request.Request(self.base + "/")
        with opener.open(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertIn(b"loginForm", response.read())

    def test_login_failure_and_logout(self):
        opener = urllib.request.build_opener()
        with self.assertRaises(urllib.error.HTTPError) as context:
            self._login("admin", "wrong", opener)
        self.assertEqual(context.exception.code, 401)
        context.exception.close()

        opener, jar = self.login_as("bob")
        status, body = self.get("/api/me", opener=opener)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["user"]["username"], "bob")
        request = urllib.request.Request(
            self.base + "/api/auth/logout",
            data=b"{}",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": self.csrf(jar),
            },
        )
        with opener.open(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get("/api/me", opener=opener)
        self.assertEqual(context.exception.code, 401)
        context.exception.close()

    def test_default_admin_seeded_only_on_empty_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            download_dir = root / "downloads"
            download_dir.mkdir()
            db = Database(data_dir / "ytmpv.sqlite")
            config = AppConfig(
                host="127.0.0.1",
                port=0,
                download_dir=download_dir,
                data_dir=data_dir,
                ytdlp_bin="/bin/true",
                secret_key="test-secret-key",
                cookie_secure=False,
            )
            app, _state = create_app(config, db)
            client = app.test_client()
            response = client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "admin"},
            )
            self.assertEqual(response.status_code, 200)
            with db.connection() as conn:
                users = conn.execute("SELECT username, is_admin FROM users").fetchall()
            self.assertEqual(len(users), 1)
            self.assertEqual(users[0]["username"], "admin")
            self.assertTrue(users[0]["is_admin"])
            # Starting another app against the same DB must not add a duplicate.
            create_app(config, db)
            with db.connection() as conn:
                count = conn.execute("SELECT COUNT(*) AS count FROM users").fetchone()["count"]
            self.assertEqual(count, 1)

    def test_missing_csrf_rejected(self):
        request = urllib.request.Request(
            self.base + "/api/downloads/clear",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.opener.open(request, timeout=5)
        self.assertEqual(context.exception.code, 403)
        context.exception.close()

    def test_cookie_upload_and_remove(self):
        cookie_text = (
            "# Netscape HTTP Cookie File\n"
            ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc123\n"
        )
        status, payload = self.post("/api/me/cookies", {"cookies": cookie_text})
        self.assertEqual(status, 200)
        self.assertTrue(payload["auth"]["configured"])
        self.assertTrue(user_cookie_path(self.data_dir, self.user_id).is_file())
        status, payload = self.post("/api/me/cookies", {"cookies": "not a cookie file"})
        self.assertEqual(status, 400)
        request = urllib.request.Request(
            self.base + "/api/me/cookies",
            method="DELETE",
            headers={"X-CSRF-Token": self.csrf()},
        )
        with self.opener.open(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
            payload = json.load(response)
        self.assertFalse(payload["auth"]["configured"])
        self.addCleanup(user_cookie_path(self.data_dir, self.user_id).unlink, missing_ok=True)

    def test_static_asset(self):
        status, body = self.get("/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn(b"loadFeed", body)
        self.assertIn(b"openBrowserPlayer", body)
        self.assertIn(b"Play in ", body)
        self.assertIn(b"ytmpv.player", body)
        self.assertIn(b"vlc-x-callback", body)
        self.assertIn(b"intent://", body)
        self.assertNotIn(b"window.open", body)
        self.assertNotIn(b"Makio", body)
        self.assertNotIn(b"/api/stream", body)
        self.assertNotIn(b"playAfterDownload", body)

    def test_bad_feed(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get("/api/feed?feed=unknown")
        error = context.exception
        self.addCleanup(error.close)
        self.assertEqual(error.code, 400)

    def test_comments_page(self):
        status, body = self.get("/comments?video_id=uPOLtwCXjpc")
        self.assertEqual(status, 200)
        self.assertIn(b"Comments", body)
        self.assertIn(b"browserBtn", body)
        self.assertIn(b"downloadBtn", body)
        self.assertIn(b"browserPlayer", body)
        self.assertNotIn(b"watchBtn", body)
        self.assertNotIn(b"Open on YouTube", body)

    def test_security_headers_allow_youtube_embed(self):
        with self.opener.open(
            f"{self.base}/comments?video_id=uPOLtwCXjpc", timeout=5
        ) as response:
            csp = response.headers["Content-Security-Policy"]
        self.assertIn("frame-src https://www.youtube.com", csp)

    def test_comments_api(self):
        calls = []

        def fake_fetch_comments(video_id, limit):
            calls.append((video_id, limit))
            return CommentResult(
                video_id=video_id,
                title="Video",
                channel="Channel",
                thumbnail="https://i.ytimg.com/vi/uPOLtwCXjpc/hqdefault.jpg",
                url=f"https://www.youtube.com/watch?v={video_id}",
                comments=[
                    {
                        "id": "comment-1",
                        "author": "Commenter",
                        "text": "Hello",
                        "parent": "root",
                    }
                ],
                fetched_at=time.time(),
                limit=limit,
                has_more=True,
            )

        self.use_fake_ytdlp(fetch_comments=fake_fetch_comments)
        status, body = self.get("/api/comments?video_id=uPOLtwCXjpc&limit=10&refresh=1")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(calls, [("uPOLtwCXjpc", 10)])
        self.assertEqual(payload["title"], "Video")
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["comments"][0]["text"], "Hello")
        self.assertEqual(payload["limit"], 10)
        self.assertTrue(payload["has_more"])
        self.assertEqual(payload["next_limit"], 20)

    def test_comments_api_defaults_to_300(self):
        calls = []

        def fake_fetch_comments(video_id, limit):
            calls.append((video_id, limit))
            return CommentResult(
                video_id=video_id,
                title="Video",
                channel="Channel",
                thumbnail="https://i.ytimg.com/vi/uPOLtwCXjpc/hqdefault.jpg",
                url=f"https://www.youtube.com/watch?v={video_id}",
                comments=[],
                fetched_at=time.time(),
                limit=limit,
            )

        self.use_fake_ytdlp(fetch_comments=fake_fetch_comments)
        status, body = self.get("/api/comments?video_id=uPOLtwCXjpc&refresh=1")
        self.assertEqual(status, 200)
        self.assertEqual(calls, [("uPOLtwCXjpc", 300)])

    def test_comments_rejects_invalid_id(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get("/api/comments?video_id=../../etc/passwd")
        error = context.exception
        self.addCleanup(error.close)
        self.assertEqual(error.code, 400)

    def test_removed_desktop_endpoints(self):
        for path in ("/api/stream", "/api/downloads/open"):
            status, payload = self.post(path, {})
            self.assertEqual(status, 404)
            self.assertIn("error", payload)
        status, payload = self.post("/api/jobs/abc123/play", {})
        self.assertEqual(status, 404)

    def test_completed_job_has_stable_stream_path(self):
        clip = self.user_root / "Some Video [abc].mkv"
        clip.write_bytes(b"test")
        self.addCleanup(clip.unlink, missing_ok=True)
        job = Job(
            id="abc123",
            user_id=self.user_id,
            video_id="uPOLtwCXjpc",
            title="Test",
            channel="Channel",
            thumbnail="",
            quality="360",
            status="completed",
            filename="Some Video [abc].mkv",
            created_at=time.time(),
            updated_at=time.time(),
        )
        self.state.downloads._insert(job)
        self.addCleanup(self._delete_job, job.id)
        status, body = self.get("/api/jobs")
        self.assertEqual(status, 200)
        jobs = json.loads(body)["jobs"]
        saved = next(item for item in jobs if item["id"] == job.id)
        self.assertEqual(saved["stream_path"], "/files/Some%20Video%20%5Babc%5D.mkv")
        self.assertTrue(saved["stream_token"])
        with urllib.request.urlopen(self.base + saved["stream_url"], timeout=5) as response:
            self.assertEqual(response.read(), b"test")

    def _delete_job(self, job_id):
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM download_jobs WHERE id = ?", (job_id,))

    def test_file_full_head_and_ranges(self):
        clip = self.user_root / "stream test.mkv"
        clip.write_bytes(b"0123456789")
        self.addCleanup(clip.unlink, missing_ok=True)
        url = "/files/stream%20test.mkv"

        status, headers, body = self.request(url)
        self.assertEqual(status, 200)
        self.assertEqual(body, b"0123456789")
        self.assertEqual(headers["Accept-Ranges"], "bytes")
        self.assertEqual(headers["Content-Length"], "10")
        self.assertEqual(headers["Content-Type"], "video/x-matroska")

        status, headers, body = self.request(url, method="HEAD")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Length"], "10")
        self.assertEqual(body, b"")

        status, headers, body = self.request(url, headers={"Range": "bytes=2-5"})
        self.assertEqual(status, 206)
        self.assertEqual(headers["Content-Range"], "bytes 2-5/10")
        self.assertEqual(headers["Content-Length"], "4")
        self.assertEqual(body, b"2345")

        status, headers, body = self.request(url, headers={"Range": "bytes=7-"})
        self.assertEqual(status, 206)
        self.assertEqual(headers["Content-Range"], "bytes 7-9/10")
        self.assertEqual(body, b"789")

        status, headers, body = self.request(url, headers={"Range": "bytes=-3"})
        self.assertEqual(status, 206)
        self.assertEqual(headers["Content-Range"], "bytes 7-9/10")
        self.assertEqual(body, b"789")

        status, headers, body = self.request(url, headers={"Range": "bytes=20-30"})
        self.assertEqual(status, 416)
        self.assertEqual(headers["Content-Range"], "bytes */10")

        status, headers, body = self.request(url, headers={"Range": "bytes=5-2"})
        self.assertEqual(status, 416)

    def test_files_api_lists_downloads(self):
        video = self.user_root / "managed video.mkv"
        video.write_bytes(b"video")
        folder = self.user_root / "Managed Playlist"
        folder.mkdir()
        track = folder / "track.mp3"
        track.write_bytes(b"audio")
        part = self.user_root / "ignore.part"
        part.write_bytes(b"part")
        hidden = self.user_root / ".hidden"
        hidden.write_bytes(b"hidden")
        self.addCleanup(folder.rmdir)
        for path in (video, track, part, hidden):
            self.addCleanup(path.unlink, missing_ok=True)

        status, body = self.get("/api/files")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["count"], len(payload["files"]))
        by_path = {item["path"]: item for item in payload["files"]}
        self.assertIn("/files/managed%20video.mkv", by_path)
        self.assertIn("/files/Managed%20Playlist/track.mp3", by_path)
        self.assertEqual(
            by_path["/files/Managed%20Playlist/track.mp3"]["directory"],
            "Managed Playlist",
        )
        self.assertEqual(by_path["/files/managed%20video.mkv"]["size"], 5)
        self.assertNotIn("/files/ignore.part", by_path)
        self.assertNotIn("/files/.hidden", by_path)

    def test_delete_file_and_prune_empty_directory(self):
        folder = self.user_root / "Delete Playlist"
        folder.mkdir()
        clip = folder / "clip.mkv"
        clip.write_bytes(b"data")
        status, payload = self.post(
            "/api/files/delete",
            {"path": "/files/Delete%20Playlist/clip.mkv"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["freed"], 4)
        self.assertFalse(clip.exists())
        self.assertFalse(folder.exists())

    def test_delete_rejects_invalid_paths(self):
        folder = self.user_root / "keep"
        folder.mkdir()
        self.addCleanup(folder.rmdir)
        status, payload = self.post("/api/files/delete", {"path": "bad"})
        self.assertEqual(status, 400)
        status, payload = self.post("/api/files/delete", {"path": "/files/keep"})
        self.assertEqual(status, 404)
        self.assertTrue(folder.exists())
        status, payload = self.post(
            "/api/files/delete",
            {"path": "/files/%2e%2e/secret.txt"},
        )
        self.assertEqual(status, 404)
        self.assertTrue(self.outside.exists())

    def test_file_serves_nested_audio(self):
        folder = self.user_root / "A Playlist"
        folder.mkdir()
        (folder / "track.mp3").write_bytes(b"audio")
        self.addCleanup(folder.rmdir)
        self.addCleanup((folder / "track.mp3").unlink, missing_ok=True)
        status, headers, body = self.request("/files/A%20Playlist/track.mp3")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "audio/mpeg")
        self.assertEqual(body, b"audio")

    def test_file_rejects_traversal_and_outside_symlinks(self):
        (self.user_root / "link.txt").symlink_to(self.outside)
        self.addCleanup((self.user_root / "link.txt").unlink, missing_ok=True)
        for path in (
            "/files/%2e%2e/secret.txt",
            "/files/%2e%2e%2fsecret.txt",
            "/files/%2Fetc%2Fpasswd",
            "/files/link.txt",
            "/files/",
            "/files/missing.mkv",
        ):
            status, _, _ = self.request(path)
            self.assertEqual(status, 404, path)

    def test_user_file_and_job_isolation(self):
        other_file = self.other_root / "bobs.mkv"
        other_file.write_bytes(b"bob")
        self.addCleanup(other_file.unlink, missing_ok=True)
        other_job = Job(
            id="b0b123",
            user_id=self.other_user_id,
            video_id="uPOLtwCXjpc",
            title="Bob",
            channel="Channel",
            thumbnail="",
            quality="360",
            status="completed",
            filename="bobs.mkv",
            created_at=time.time(),
            updated_at=time.time(),
        )
        self.state.downloads._insert(other_job)
        self.addCleanup(self._delete_job, other_job.id)

        status, body = self.get("/api/files")
        self.assertEqual(status, 200)
        paths = {item["path"] for item in json.loads(body)["files"]}
        self.assertNotIn("/files/bobs.mkv", paths)
        status, body = self.get("/api/jobs")
        self.assertEqual(status, 200)
        self.assertNotIn("b0b123", {item["id"] for item in json.loads(body)["jobs"]})
        status, _, _ = self.request("/files/bobs.mkv", opener=self.login_as("bob")[0])
        self.assertEqual(status, 200)
        status, _, _ = self.request("/files/bobs.mkv")
        self.assertEqual(status, 404)
        status, payload = self.post(
            "/api/files/delete", {"path": "/files/bobs.mkv"}
        )
        self.assertEqual(status, 404)
        self.assertTrue(other_file.exists())

        status, _ = self.post("/api/jobs/b0b123/cancel", {})
        self.assertEqual(status, 404)
        bob_opener, bob_jar = self.login_as("bob")
        status, _ = self.post(
            "/api/jobs/b0b123/cancel", {}, opener=bob_opener, jar=bob_jar
        )
        self.assertEqual(status, 200)
        status, _ = self.post(
            "/api/files/delete",
            {"path": "/files/bobs.mkv"},
            opener=bob_opener,
            jar=bob_jar,
        )
        self.assertEqual(status, 200)
        self.assertFalse(other_file.exists())

    def test_signed_token_is_scoped(self):
        clip = self.user_root / "token.txt"
        clip.write_bytes(b"token")
        self.addCleanup(clip.unlink, missing_ok=True)
        token = sign_stream_token("test-secret-key", self.user_id, "token.txt", 60)
        public = urllib.request.build_opener()
        with public.open(f"{self.base}/files/token.txt?token={token}", timeout=5) as response:
            self.assertEqual(response.read(), b"token")
        status, _, _ = self.request(f"/files/token.txt?token={token}-bad", opener=public)
        self.assertEqual(status, 404)
        other = self.user_root / "other.txt"
        other.write_bytes(b"other")
        self.addCleanup(other.unlink, missing_ok=True)
        status, _, _ = self.request(f"/files/other.txt?token={token}", opener=public)
        self.assertEqual(status, 404)

    def test_watch_later_feed(self):
        def fake_fetch_feed(feed, limit, offset=0):
            return FeedResult(
                feed=feed,
                videos=[
                    {
                        "id": "uPOLtwCXjpc",
                        "title": "Watch Later video",
                        "channel": "Channel",
                    }
                ],
                fetched_at=time.time(),
            )

        self.use_fake_ytdlp(fetch_feed=fake_fetch_feed)
        status, body = self.get("/api/feed?feed=watch_later&refresh=1")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["feed"], "watch_later")
        self.assertEqual(payload["count"], 1)

    def test_favorites_feed(self):
        def fake_fetch_feed(feed, limit, offset=0):
            return FeedResult(
                feed=feed,
                videos=[
                    {
                        "id": "uPOLtwCXjpc",
                        "title": "Favorite video",
                        "channel": "Channel",
                    }
                ],
                fetched_at=time.time(),
            )

        self.use_fake_ytdlp(fetch_feed=fake_fetch_feed)
        status, body = self.get("/api/feed?feed=favorites&refresh=1")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["feed"], "favorites")
        self.assertEqual(payload["count"], 1)

    def test_feed_pagination(self):
        calls = []

        def fake_fetch_feed(feed, limit, offset=0):
            calls.append((feed, limit, offset))
            return FeedResult(
                feed=feed,
                videos=[],
                fetched_at=time.time(),
                offset=offset,
                limit=limit,
                has_more=True,
            )

        self.use_fake_ytdlp(fetch_feed=fake_fetch_feed)
        status, body = self.get(
            "/api/feed?feed=watch_later&limit=10&offset=50&refresh=1"
        )
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(calls, [("watch_later", 10, 50)])
        self.assertEqual(payload["offset"], 50)
        self.assertEqual(payload["limit"], 10)
        self.assertTrue(payload["has_more"])
        self.assertEqual(payload["next_offset"], 60)

    def test_subscriptions_api(self):
        calls = []

        def fake_fetch_subscriptions():
            calls.append(True)
            return SubscriptionResult(
                channels=[
                    {"id": "UCO2QPmnJFjdvJ6ch-pe27dQ", "name": "Alpha"},
                    {"id": "UCyDW--JiQ31af4zPaNqKotQ", "name": "Beta"},
                ],
                fetched_at=time.time(),
            )

        self.use_fake_ytdlp(fetch_subscriptions=fake_fetch_subscriptions)
        status, body = self.get("/api/subscriptions?refresh=1")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(calls, [True])
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["channels"][0]["name"], "Alpha")

    def test_channel_feed(self):
        channel_id = "UChIs72whgZI9w6d6FhwGGHA"
        calls = []

        def fake_fetch_channel(requested, limit, offset=0):
            calls.append((requested, limit, offset))
            return FeedResult(
                feed="channel",
                videos=[
                    {
                        "id": "uPOLtwCXjpc",
                        "title": "Channel video",
                        "channel": "Channel",
                        "channel_id": channel_id,
                    }
                ],
                fetched_at=time.time(),
                offset=offset,
                limit=limit,
            )

        self.use_fake_ytdlp(fetch_channel=fake_fetch_channel)
        status, body = self.get(f"/api/feed?feed=subscriptions&channel_id={channel_id}")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(calls, [(channel_id, 50, 0)])
        self.assertEqual(payload["feed"], "channel")
        self.assertEqual(payload["count"], 1)

    def test_channel_rejects_invalid_id(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get("/api/feed?feed=subscriptions&channel_id=../../etc/passwd")
        error = context.exception
        self.addCleanup(error.close)
        self.assertEqual(error.code, 400)

    def test_search_feed(self):
        def fake_search(query, limit, offset=0):
            return FeedResult(
                feed="search",
                videos=[
                    {
                        "id": "uPOLtwCXjpc",
                        "title": f"Result for {query}",
                        "channel": "Channel",
                    }
                ],
                fetched_at=time.time(),
                query=query,
            )

        self.use_fake_ytdlp(search=fake_search)
        status, body = self.get("/api/feed?feed=search&q=table%20tennis&refresh=1")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["feed"], "search")
        self.assertEqual(payload["query"], "table tennis")
        self.assertEqual(payload["count"], 1)

    def test_search_requires_query(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get("/api/feed?feed=search")
        error = context.exception
        self.addCleanup(error.close)
        self.assertEqual(error.code, 400)

    def test_download_rejects_unknown_quality(self):
        status, payload = self.post(
            "/api/download",
            {"video_id": "uPOLtwCXjpc", "quality": "999"},
        )
        self.assertEqual(status, 400)
        self.assertIn("Unknown quality", payload["error"])

    def test_cross_origin_post_rejected(self):
        request = urllib.request.Request(
            self.base + "/api/downloads/clear",
            data=b"{}",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Origin": "https://evil.example",
                "X-CSRF-Token": self.csrf(),
            },
        )
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.opener.open(request, timeout=5)
        error = context.exception
        self.addCleanup(error.close)
        self.assertEqual(error.code, 403)


if __name__ == "__main__":
    unittest.main()
