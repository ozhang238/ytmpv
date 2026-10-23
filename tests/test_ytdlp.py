import unittest

from ytmpv.ytdlp import (
    Ytdlp,
    clean_error,
    format_selector,
    normalize_entry,
    validate_video_id,
)


class YtdlpTests(unittest.TestCase):
    def test_normalize_entry(self):
        entry = {
            "id": "dQw4w9WgXcQ",
            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "title": "  A title  ",
            "channel": "Channel",
            "channel_id": "UC123",
            "uploader_id": "@channel",
            "duration": 213,
            "view_count": 12345,
            "timestamp": 1700000000,
            "live_status": None,
            "thumbnails": [
                {"url": "https://example.com/small.jpg", "width": 320, "height": 180},
                {"url": "https://example.com/large.jpg", "width": 1280, "height": 720},
            ],
        }
        video = normalize_entry(entry, 2)
        self.assertIsNotNone(video)
        assert video is not None
        self.assertEqual(video["title"], "A title")
        self.assertEqual(video["url"], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(video["thumbnail"], "https://example.com/large.jpg")
        self.assertEqual(video["duration"], 213)
        self.assertEqual(video["feed_index"], 2)

    def test_normalize_rejects_playlist_entries(self):
        entry = {
            "id": "RDRMjCxV7u8OA",
            "url": "https://www.youtube.com/playlist?list=RDRMjCxV7u8OA",
            "title": "Mix",
        }
        self.assertIsNone(normalize_entry(entry, 0))

    def test_normalize_rejects_invalid_ids(self):
        entry = {"id": "short", "url": "https://www.youtube.com/watch?v=short"}
        self.assertIsNone(normalize_entry(entry, 0))

    def test_thumbnail_fallback(self):
        entry = {
            "id": "dQw4w9WgXcQ",
            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "title": "Title",
        }
        video = normalize_entry(entry, 0)
        assert video is not None
        self.assertEqual(
            video["thumbnail"],
            "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
        )

    def test_format_selector(self):
        self.assertIn("height<=1080", format_selector("1080"))
        self.assertEqual(format_selector("audio"), "bestaudio/best")
        with self.assertRaises(ValueError):
            format_selector("nope")

    def test_validate_video_id(self):
        self.assertEqual(validate_video_id("dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        with self.assertRaises(ValueError):
            validate_video_id("../../etc/passwd")

    def test_clean_error(self):
        text = "\x1b[31mERROR: Video unavailable\x1b[0m\nsome other line"
        self.assertEqual(clean_error(text), "Video unavailable")
        self.assertEqual(clean_error("", "fallback"), "fallback")

    def test_stream_command_pipes_to_stdout(self):
        command = Ytdlp(binary="sh").stream_command("dQw4w9WgXcQ", "360")
        self.assertIn("height<=360", command[command.index("-f") + 1])
        self.assertEqual(command[command.index("-o") + 1], "-")
        self.assertIn("--merge-output-format", command)
        self.assertEqual(command[-1], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_audio_stream_command_skips_merge(self):
        command = Ytdlp(binary="sh").stream_command("dQw4w9WgXcQ", "audio")
        self.assertEqual(command[command.index("-f") + 1], "bestaudio/best")
        self.assertNotIn("--merge-output-format", command)


if __name__ == "__main__":
    unittest.main()
