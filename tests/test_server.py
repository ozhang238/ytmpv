import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from ytmpv.auth import AuthSource
from ytmpv.downloads import Job
from ytmpv.server import AppConfig, _prune_cache, build_server
from ytmpv.ytdlp import CommentResult, FeedResult, SubscriptionResult


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.download_dir = cls.root / "downloads"
        cls.download_dir.mkdir()
        cls.outside = cls.root / "secret.txt"
        cls.outside.write_bytes(b"secret")
        config = AppConfig(
            host="0.0.0.0",
            port=0,
            download_dir=cls.download_dir,
            ytdlp_bin="/bin/true",
        )
        cls.server, cls.state = build_server(
            config, AuthSource("cookies", "/tmp/cookies.txt", "Cookie file · cookies.txt")
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        host, port = cls.server.server_address[:2]
        cls.base = f"http://{host}:{port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.state.downloads.shutdown()
        cls.thread.join(timeout=3)
        cls.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=5) as response:
            return response.status, response.read()

    def request(self, path, method="GET", headers=None):
        request = urllib.request.Request(
            self.base + path, method=method, headers=headers or {}
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            try:
                return error.code, dict(error.headers), error.read()
            finally:
                error.close()

    def post(self, path, payload):
        request = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.load(error)
            finally:
                error.close()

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

    def test_status(self):
        status, body = self.get("/api/status")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["name"], "ytmpv")
        self.assertTrue(payload["auth"]["configured"])
        self.assertNotIn("mpv", payload)
        self.assertEqual(payload["download_dir"], str(self.download_dir))
        self.assertEqual(len(payload["qualities"]), 8)

    def test_static_asset(self):
        status, body = self.get("/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn(b"loadFeed", body)
        self.assertIn(b"openBrowserPlayer", body)
        self.assertIn(b"Play in mpv", body)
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
        with urllib.request.urlopen(
            f"{self.base}/comments?video_id=uPOLtwCXjpc", timeout=5
        ) as response:
            csp = response.headers["Content-Security-Policy"]
        self.assertIn("frame-src https://www.youtube.com", csp)

    def test_comments_api(self):
        original = self.state.ytdlp.fetch_comments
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

        self.state.ytdlp.fetch_comments = fake_fetch_comments
        self.addCleanup(setattr, self.state.ytdlp, "fetch_comments", original)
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
        original = self.state.ytdlp.fetch_comments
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

        self.state.ytdlp.fetch_comments = fake_fetch_comments
        self.addCleanup(setattr, self.state.ytdlp, "fetch_comments", original)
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
        clip = self.download_dir / "Some Video [abc].mkv"
        clip.write_bytes(b"test")
        job = Job(
            id="abc123",
            video_id="uPOLtwCXjpc",
            title="Test",
            channel="Channel",
            thumbnail="",
            quality="360",
            status="completed",
            filename=str(clip),
            download_dir=self.download_dir,
        )
        self.state.downloads.jobs[job.id] = job
        self.addCleanup(self.state.downloads.jobs.pop, job.id, None)
        self.assertEqual(
            job.to_dict()["stream_path"],
            "/files/Some%20Video%20%5Babc%5D.mkv",
        )
        status, body = self.get("/api/jobs")
        self.assertEqual(status, 200)
        jobs = json.loads(body)["jobs"]
        saved = next(item for item in jobs if item["id"] == job.id)
        self.assertEqual(saved["stream_path"], "/files/Some%20Video%20%5Babc%5D.mkv")

    def test_file_full_head_and_ranges(self):
        clip = self.download_dir / "stream test.mkv"
        clip.write_bytes(b"0123456789")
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
        video = self.download_dir / "managed video.mkv"
        video.write_bytes(b"video")
        folder = self.download_dir / "Managed Playlist"
        folder.mkdir()
        track = folder / "track.mp3"
        track.write_bytes(b"audio")
        part = self.download_dir / "ignore.part"
        part.write_bytes(b"part")
        hidden = self.download_dir / ".hidden"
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
        self.assertEqual(by_path["/files/Managed%20Playlist/track.mp3"]["directory"], "Managed Playlist")
        self.assertEqual(by_path["/files/managed%20video.mkv"]["size"], 5)
        self.assertNotIn("/files/ignore.part", by_path)
        self.assertNotIn("/files/.hidden", by_path)

    def test_delete_file_and_prune_empty_directory(self):
        folder = self.download_dir / "Delete Playlist"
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
        folder = self.download_dir / "keep"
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
        folder = self.download_dir / "A Playlist"
        folder.mkdir()
        (folder / "track.mp3").write_bytes(b"audio")
        status, headers, body = self.request("/files/A%20Playlist/track.mp3")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "audio/mpeg")
        self.assertEqual(body, b"audio")

    def test_file_rejects_traversal_and_outside_symlinks(self):
        (self.download_dir / "link.txt").symlink_to(self.outside)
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

    def test_watch_later_feed(self):
        original = self.state.ytdlp.fetch_feed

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

        self.state.ytdlp.fetch_feed = fake_fetch_feed
        self.addCleanup(setattr, self.state.ytdlp, "fetch_feed", original)
        status, body = self.get("/api/feed?feed=watch_later&refresh=1")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["feed"], "watch_later")
        self.assertEqual(payload["count"], 1)

    def test_favorites_feed(self):
        original = self.state.ytdlp.fetch_feed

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

        self.state.ytdlp.fetch_feed = fake_fetch_feed
        self.addCleanup(setattr, self.state.ytdlp, "fetch_feed", original)
        status, body = self.get("/api/feed?feed=favorites&refresh=1")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["feed"], "favorites")
        self.assertEqual(payload["count"], 1)

    def test_feed_pagination(self):
        original = self.state.ytdlp.fetch_feed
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

        self.state.ytdlp.fetch_feed = fake_fetch_feed
        self.addCleanup(setattr, self.state.ytdlp, "fetch_feed", original)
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
        original = self.state.ytdlp.fetch_subscriptions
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

        self.state.ytdlp.fetch_subscriptions = fake_fetch_subscriptions
        self.addCleanup(setattr, self.state.ytdlp, "fetch_subscriptions", original)
        status, body = self.get("/api/subscriptions?refresh=1")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(calls, [True])
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["channels"][0]["name"], "Alpha")

    def test_channel_feed(self):
        original = self.state.ytdlp.fetch_channel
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

        self.state.ytdlp.fetch_channel = fake_fetch_channel
        self.addCleanup(setattr, self.state.ytdlp, "fetch_channel", original)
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
        original = self.state.ytdlp.search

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

        self.state.ytdlp.search = fake_search
        self.addCleanup(setattr, self.state.ytdlp, "search", original)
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
            },
        )
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(request, timeout=5)
        error = context.exception
        self.addCleanup(error.close)
        self.assertEqual(error.code, 403)


if __name__ == "__main__":
    unittest.main()
