import unittest

from ytmpv.downloads import parse_progress_line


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


if __name__ == "__main__":
    unittest.main()
