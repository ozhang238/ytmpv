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
