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
from ytmpv.server import AppConfig, build_server
from ytmpv.ytdlp import CommentResult, FeedResult


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        fake_mpv = Path(cls.tmp.name) / "fake-mpv"
        fake_mpv.write_text("#!/bin/sh\nexit 0\n")
        fake_mpv.chmod(0o755)
        config = AppConfig(
            host="127.0.0.1",
            port=0,
            download_dir=Path(cls.tmp.name),
            ytdlp_bin="/bin/true",
            mpv_bin=str(fake_mpv),
            open_browser=False,
        )
        cls.server, cls.state = build_server(
            config, AuthSource("browser", "firefox:test", "Test browser")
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

    def test_index(self):
        status, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"ytmpv", body)
        self.assertIn(b"browserPlayer", body)

    def test_status(self):
        status, body = self.get("/api/status")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["name"], "ytmpv")
        self.assertTrue(payload["auth"]["configured"])
        self.assertTrue(payload["mpv"]["available"])
        self.assertEqual(len(payload["qualities"]), 8)

    def test_static_asset(self):
        status, body = self.get("/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn(b"loadFeed", body)
        self.assertIn(b"openBrowserPlayer", body)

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
        self.assertIn(b"watchBtn", body)
        self.assertIn(b"browserBtn", body)
        self.assertIn(b"downloadBtn", body)
        self.assertIn(b"browserPlayer", body)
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

    def test_stream_launches_mpv(self):
        original = self.state.ytdlp.stream_command
        self.state.ytdlp.stream_command = lambda video_id, quality: ["sh", "-c", "exit 0"]
        self.addCleanup(setattr, self.state.ytdlp, "stream_command", original)
        status, payload = self.post(
            "/api/stream",
            {"video_id": "uPOLtwCXjpc", "quality": "360", "title": "Test"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["mode"], "stream")

    def test_play_completed_job(self):
        clip = Path(self.tmp.name) / "clip.mkv"
        clip.write_bytes(b"test")
        job = Job(
            id="abc123",
            video_id="uPOLtwCXjpc",
            title="Test",
            channel="Channel",
            thumbnail="",
            quality="360",
            play_when_done=False,
            status="completed",
            filename=str(clip),
        )
        self.state.downloads.jobs[job.id] = job
        self.addCleanup(self.state.downloads.jobs.pop, job.id, None)
        status, payload = self.post(f"/api/jobs/{job.id}/play", {})
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])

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
