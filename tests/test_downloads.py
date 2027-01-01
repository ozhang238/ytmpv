import tempfile
import unittest
from pathlib import Path

from ytmpv.downloads import parse_progress_line, stream_path_for


class ProgressParsingTests(unittest.TestCase):
    def test_plain_json(self):
        payload = parse_progress_line(
            '{"status": "downloading", "downloaded_bytes": 10, "_percent_str": " 5.0%"}'
        )
        self.assertIsNotNone(payload)
        assert payload is not None
        self.assertEqual(payload["status"], "downloading")
        self.assertEqual(payload["downloaded_bytes"], 10)

    def test_prefixed_json(self):
        payload = parse_progress_line('download:{"status": "finished"}')
        self.assertIsNotNone(payload)
        assert payload is not None
        self.assertEqual(payload["status"], "finished")

    def test_non_json(self):
        self.assertIsNone(parse_progress_line("[download] Destination: file.mkv"))
        self.assertIsNone(parse_progress_line("{not json}"))
        self.assertIsNone(parse_progress_line(""))


class StreamPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.download_dir = self.root / "downloads"
        self.download_dir.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_relative_path_is_url_encoded(self):
        clip = self.download_dir / "My Video [abc].mkv"
        self.assertEqual(
            stream_path_for(clip, self.download_dir),
            "/files/My%20Video%20%5Babc%5D.mkv",
        )

    def test_nested_playlist_path(self):
        clip = self.download_dir / "A Playlist" / "001 - Title [id].mkv"
        self.assertEqual(
            stream_path_for(clip, self.download_dir),
            "/files/A%20Playlist/001%20-%20Title%20%5Bid%5D.mkv",
        )

    def test_outside_download_dir_rejected(self):
        outside = self.root / "secret.txt"
        self.assertEqual(stream_path_for(outside, self.download_dir), "")

    def test_empty_filename(self):
        self.assertEqual(stream_path_for("", self.download_dir), "")


if __name__ == "__main__":
    unittest.main()


class DownloadWorkerTests(unittest.TestCase):
    def test_worker_completes_job_and_stores_relative_filename(self):
        import os
        import stat
        import sys
        import time

        from ytmpv.db import Database
        from ytmpv.downloads import DownloadManager, DownloadWorker

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        data_dir = root / "data"
        media_dir = root / "media"
        db = Database(root / "db.sqlite")
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, is_admin, created_at) VALUES (1, 'u', 'h', 0, ?)",
                (time.time(),),
            )
        fake = root / "fake-yt-dlp"
        fake.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "target = Path(args[args.index('-P') + 1])\n"
            "target.mkdir(parents=True, exist_ok=True)\n"
            "out = target / 'Fake Video [dQw4w9WgXcQ].mkv'\n"
            "out.write_bytes(b'fake video')\n"
            "print('download:{\"status\":\"downloading\",\"_percent_str\":\"50.0%\",\"downloaded_bytes\":5,\"total_bytes\":10}')\n"
            "print('download:{\"status\":\"finished\"}')\n"
            "print('__YTMPV_FILE__' + str(out))\n"
        )
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        manager = DownloadManager(db, str(fake), media_dir)
        job = manager.create(1, "dQw4w9WgXcQ", "Fake", "Channel", "", "best")
        worker = DownloadWorker(db, data_dir, media_dir, ytdlp_bin=str(fake), max_workers=1)
        worker._run_job(job.id)
        finished = manager.get(1, job.id)
        self.assertEqual(finished.status, "completed")
        self.assertEqual(finished.filename, "Fake Video [dQw4w9WgXcQ].mkv")
        self.assertEqual(finished.to_dict()["stream_path"], "/files/Fake%20Video%20%5BdQw4w9WgXcQ%5D.mkv")
        self.assertEqual((media_dir / "users" / "1" / finished.filename).read_bytes(), b"fake video")
