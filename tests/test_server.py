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
from ytmpv.ytdlp import FeedResult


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

    def test_bad_feed(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get("/api/feed?feed=unknown")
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

    def test_search_feed(self):
        original = self.state.ytdlp.search

        def fake_search(query, limit):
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
        status, body = self.get("/api/feed?feed=search&q=table%20tennis")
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
