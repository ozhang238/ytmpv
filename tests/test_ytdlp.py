import unittest
from pathlib import Path

from ytmpv.auth import AuthSource
from ytmpv.ytdlp import (
    FEED_URLS,
    Ytdlp,
    clean_error,
    format_selector,
    normalize_comment,
    normalize_entries,
    normalize_entry,
    validate_channel_id,
    validate_video_id,
)


class YtdlpTests(unittest.TestCase):
    def test_watch_later_feed_url(self):
        self.assertEqual(FEED_URLS["watch_later"], "https://www.youtube.com/playlist?list=WL")

    def test_favorites_feed_url(self):
        self.assertEqual(FEED_URLS["favorites"], "https://www.youtube.com/playlist?list=LL")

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

    def test_normalize_comment(self):
        comment = normalize_comment(
            {
                "id": "comment-1",
                "author": "@Channel",
                "author_id": "UC123",
                "author_is_uploader": True,
                "author_is_verified": True,
                "text": "  Good video  ",
                "like_count": "12",
                "timestamp": 1700000000,
                "_time_text": "1 day ago",
                "is_pinned": True,
                "parent": "root",
            }
        )
        assert comment is not None
        self.assertEqual(comment["author"], "@Channel")
        self.assertEqual(comment["text"], "  Good video  ")
        self.assertEqual(comment["like_count"], 12)
        self.assertTrue(comment["author_is_uploader"])
        self.assertTrue(comment["is_pinned"])
        self.assertEqual(comment["time_text"], "1 day ago")

    def test_normalize_comment_skips_empty_text(self):
        self.assertIsNone(normalize_comment({"id": "comment-1", "text": "  "}))
        self.assertIsNone(normalize_comment({"text": "No id"}))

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

    def test_download_command_emits_file_marker(self):
        ytdlp = Ytdlp(binary="sh")
        command = ytdlp.download_command("dQw4w9WgXcQ", "best", Path("/tmp"))
        self.assertIn("--progress", command)
        self.assertEqual(
            command[command.index("--print") + 1],
            "after_move:__YTMPV_FILE__%(filepath)s",
        )
        self.assertIn("--no-playlist", command)

    def test_channel_playlists_validate_ids(self):
        ytdlp = Ytdlp(binary="sh")

        def fake_run(command, timeout, **kwargs):
            return {
                "channel": "Channel",
                "entries": [
                    {"id": "PLvalid_12345", "title": "Good", "playlist_count": 2},
                    {
                        "url": "https://www.youtube.com/playlist?list=PLfromurl_12345",
                        "title": "From URL",
                    },
                    {"id": "short", "title": "Bad"},
                ],
            }

        ytdlp._run_json = fake_run
        result = ytdlp.fetch_channel_playlists("UChIs72whgZI9w6d6FhwGGHA")
        self.assertEqual(
            [playlist["id"] for playlist in result.playlists],
            ["PLvalid_12345", "PLfromurl_12345"],
        )

    def test_validate_video_id(self):
        self.assertEqual(validate_video_id("dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        with self.assertRaises(ValueError):
            validate_video_id("../../etc/passwd")

    def test_validate_channel_id(self):
        channel_id = "UChIs72whgZI9w6d6FhwGGHA"
        self.assertEqual(validate_channel_id(channel_id), channel_id)
        with self.assertRaises(ValueError):
            validate_channel_id("../../etc/passwd")

    def test_normalize_entries_offset_and_channel_defaults(self):
        entries = [
            {
                "id": "dQw4w9WgXcQ",
                "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "title": "One",
            },
            {
                "id": "dQw4w9WgXcQ",
                "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "title": "Duplicate",
            },
            {
                "id": "uPOLtwCXjpc",
                "url": "https://www.youtube.com/watch?v=uPOLtwCXjpc",
                "title": "Two",
            },
        ]
        videos = normalize_entries(
            entries,
            default_channel="Channel",
            default_channel_id="UChIs72whgZI9w6d6FhwGGHA",
            index_offset=50,
        )
        self.assertEqual(len(videos), 2)
        self.assertEqual(videos[0]["channel"], "Channel")
        self.assertEqual(videos[0]["channel_id"], "UChIs72whgZI9w6d6FhwGGHA")
        self.assertEqual(videos[0]["feed_index"], 50)
        self.assertEqual(videos[1]["feed_index"], 52)

    def test_clean_error(self):
        text = "\x1b[31mERROR: Video unavailable\x1b[0m\nsome other line"
        self.assertEqual(clean_error(text), "Video unavailable")
        self.assertEqual(clean_error("", "fallback"), "fallback")

    def test_subscriptions_command_and_sort(self):
        ytdlp = Ytdlp(
            binary="sh",
            auth=AuthSource("cookies", "/tmp/cookies.txt", "Cookie file · cookies.txt"),
        )
        commands = []

        def fake_run(command, timeout, **kwargs):
            commands.append(command)
            return {
                "entries": [
                    {
                        "channel_id": "UCyDW--JiQ31af4zPaNqKotQ",
                        "channel": "Beta Channel",
                        "title": "Beta",
                    },
                    {
                        "id": "UCO2QPmnJFjdvJ6ch-pe27dQ",
                        "title": "Alpha Channel",
                    },
                    {"id": "not-a-channel", "title": "Ignored"},
                ]
            }

        ytdlp._run_json = fake_run
        result = ytdlp.fetch_subscriptions()
        self.assertEqual(commands[0][-1], "https://www.youtube.com/feed/channels")
        self.assertIn("--flat-playlist", commands[0])
        self.assertEqual(
            result.channels,
            [
                {"id": "UCO2QPmnJFjdvJ6ch-pe27dQ", "name": "Alpha Channel"},
                {"id": "UCyDW--JiQ31af4zPaNqKotQ", "name": "Beta Channel"},
            ],
        )
        self.assertEqual(result.to_dict()["count"], 2)

    def test_subscriptions_require_auth(self):
        result = Ytdlp(binary="sh").fetch_subscriptions()
        self.assertEqual(result.channels, [])
        self.assertTrue(result.warning)

    def test_comments_command_expands_limits(self):
        ytdlp = Ytdlp(binary="sh")
        commands = []

        def fake_run(command, timeout, **kwargs):
            commands.append(command)
            return {
                "title": "Title",
                "channel": "Channel",
                "comments": [{"id": "comment-1", "text": "Hello", "parent": "root"}],
            }

        ytdlp._run_json = fake_run
        result = ytdlp.fetch_comments("dQw4w9WgXcQ", 300)
        extractor_args = commands[0][commands[0].index("--extractor-args") + 1]
        self.assertIn("max_comments=300,300,600,20,10", extractor_args)
        self.assertEqual(result.limit, 300)
        self.assertFalse(result.has_more)

    def test_comments_has_more_and_next_limit(self):
        ytdlp = Ytdlp(binary="sh")

        def fake_run(command, timeout, **kwargs):
            return {
                "title": "Title",
                "channel": "Channel",
                "comments": [
                    {"id": "comment-1", "text": "One", "parent": "root"},
                    {"id": "comment-2", "text": "Two", "parent": "root"},
                ],
            }

        ytdlp._run_json = fake_run
        result = ytdlp.fetch_comments("dQw4w9WgXcQ", 2)
        payload = result.to_dict()
        self.assertTrue(payload["has_more"])
        self.assertEqual(payload["next_limit"], 4)


if __name__ == "__main__":
    unittest.main()
