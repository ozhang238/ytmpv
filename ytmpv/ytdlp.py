from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from .auth import AuthSource

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

FEED_URLS = {
    "home": "https://www.youtube.com/feed/recommended",
    "subscriptions": "https://www.youtube.com/feed/subscriptions",
}

QUALITY_LABELS = {
    "best": "Best available",
    "2160": "2160p",
    "1440": "1440p",
    "1080": "1080p",
    "720": "720p",
    "480": "480p",
    "360": "360p",
    "audio": "Audio · MP3",
}

QUALITY_FORMATS = {
    "best": "bv*+ba/b",
    "2160": "bv*[height<=2160]+ba/b[height<=2160]",
    "1440": "bv*[height<=1440]+ba/b[height<=1440]",
    "1080": "bv*[height<=1080]+ba/b[height<=1080]",
    "720": "bv*[height<=720]+ba/b[height<=720]",
    "480": "bv*[height<=480]+ba/b[height<=480]",
    "360": "bv*[height<=360]+ba/b[height<=360]",
    "audio": "bestaudio/best",
}


class YtdlpError(RuntimeError):
    pass


@dataclass
class FeedResult:
    feed: str
    videos: list[dict[str, object]]
    fetched_at: float
    warning: str = ""
    from_cache: bool = False
    query: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "feed": self.feed,
            "videos": self.videos,
            "count": len(self.videos),
            "fetched_at": self.fetched_at,
            "warning": self.warning,
            "from_cache": self.from_cache,
            "query": self.query,
        }


@dataclass
class _EntryStats:
    total: int = 0
    skipped: int = 0
    thumbnails: int = 0
    errors: list[str] = field(default_factory=list)


def clean_error(text: str, fallback: str = "yt-dlp failed") -> str:
    text = ANSI_RE.sub("", text or "").strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("ERROR:"):
            return line.removeprefix("ERROR:").strip()[:500]
    if lines:
        return lines[-1][:500]
    return fallback


def validate_video_id(video_id: str) -> str:
    if not VIDEO_ID_RE.fullmatch(video_id or ""):
        raise ValueError("Invalid YouTube video id")
    return video_id


def format_selector(quality: str) -> str:
    try:
        return QUALITY_FORMATS[quality]
    except KeyError as exc:
        raise ValueError(f"Unknown quality: {quality}") from exc


def _best_thumbnail(entry: dict[str, object], video_id: str) -> str:
    thumbnails = entry.get("thumbnails")
    best_url = ""
    best_score = -1
    if isinstance(thumbnails, list):
        for thumbnail in thumbnails:
            if not isinstance(thumbnail, dict):
                continue
            url = thumbnail.get("url")
            if not isinstance(url, str) or not url.startswith(("https://", "http://")):
                continue
            width = thumbnail.get("width") or 0
            height = thumbnail.get("height") or 0
            try:
                score = int(width) * int(height)
            except (TypeError, ValueError):
                score = 0
            if score >= best_score:
                best_url = url
                best_score = score
    if best_url:
        return best_url
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def normalize_entry(entry: dict[str, object], index: int) -> dict[str, object] | None:
    video_id = entry.get("id")
    if not isinstance(video_id, str) or not VIDEO_ID_RE.fullmatch(video_id):
        return None

    url = entry.get("url")
    if not isinstance(url, str) or "watch?v=" not in url:
        return None

    title = entry.get("title")
    if not isinstance(title, str) or not title.strip():
        title = "(untitled)"

    channel = entry.get("channel") or entry.get("uploader") or "YouTube"
    channel_id = entry.get("channel_id") or ""
    uploader_id = entry.get("uploader_id") or ""

    duration = entry.get("duration")
    try:
        duration = int(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration = None

    view_count = entry.get("view_count")
    try:
        view_count = int(view_count) if view_count is not None else None
    except (TypeError, ValueError):
        view_count = None

    timestamp = entry.get("timestamp") or entry.get("release_timestamp")
    try:
        timestamp = int(timestamp) if timestamp is not None else None
    except (TypeError, ValueError):
        timestamp = None

    return {
        "id": video_id,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "title": title.strip(),
        "channel": str(channel),
        "channel_id": str(channel_id),
        "uploader_id": str(uploader_id),
        "duration": duration,
        "view_count": view_count,
        "timestamp": timestamp,
        "thumbnail": _best_thumbnail(entry, video_id),
        "live_status": entry.get("live_status"),
        "feed_index": index,
    }


class Ytdlp:
    def __init__(
        self,
        binary: str = "yt-dlp",
        auth: AuthSource | None = None,
        timeout: int = 90,
    ) -> None:
        self.binary = binary
        self.auth = auth
        self.timeout = timeout

    def available(self) -> bool:
        return bool(shutil.which(self.binary) or Path(self.binary).is_file())

    def check(self) -> None:
        if not self.available():
            raise YtdlpError(f"yt-dlp not found: {self.binary}")

    def version(self) -> str:
        self.check()
        try:
            result = subprocess.run(
                [self.binary, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise YtdlpError(f"Could not run yt-dlp: {exc}") from exc
        output = (result.stdout or result.stderr).strip()
        return output.splitlines()[0] if output else "unknown"

    def _auth_args(self) -> list[str]:
        return self.auth.ytdlp_args() if self.auth else []

    def base_args(self) -> list[str]:
        return [
            self.binary,
            "--ignore-config",
            "--no-warnings",
            *self._auth_args(),
        ]

    def fetch_feed(self, feed: str, limit: int = 50) -> FeedResult:
        if feed not in FEED_URLS:
            raise ValueError(f"Unknown feed: {feed}")
        self.check()
        command = [
            *self.base_args(),
            "--flat-playlist",
            "--playlist-end",
            str(limit),
            "--dump-single-json",
            FEED_URLS[feed],
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=max(self.timeout, 60),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise YtdlpError("Timed out while loading the feed") from exc
        except OSError as exc:
            raise YtdlpError(f"Could not run yt-dlp: {exc}") from exc

        if result.returncode != 0:
            raise YtdlpError(clean_error(result.stderr, "Could not load the feed"))

        stdout = (result.stdout or "").strip()
        if not stdout:
            raise YtdlpError(clean_error(result.stderr, "yt-dlp returned no data"))

        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise YtdlpError("yt-dlp returned invalid feed data") from exc

        entries = payload.get("entries") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            entries = []

        videos: list[dict[str, object]] = []
        seen: set[str] = set()
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            normalized = normalize_entry(entry, index)
            if not normalized or normalized["id"] in seen:
                continue
            seen.add(str(normalized["id"]))
            videos.append(normalized)

        warning = ""
        if not videos:
            if self.auth and self.auth.configured:
                warning = (
                    "No videos were returned. Your browser session may be signed out, "
                    "or YouTube may have rejected the cookie lookup."
                )
            else:
                warning = (
                    "No personalized feed was returned. Run ytmpv with a logged-in "
                    "browser profile or a Netscape cookies.txt file."
                )

        return FeedResult(
            feed=feed,
            videos=videos,
            fetched_at=time.time(),
            warning=warning,
        )

    def search(self, query: str, limit: int) -> FeedResult:
        query = " ".join(query.split())
        if not query:
            raise ValueError("Search query is required")
        self.check()
        command = [
            *self.base_args(),
            "--flat-playlist",
            "--playlist-end",
            str(limit),
            "--dump-single-json",
            f"ytsearch{limit}:{query}",
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=max(self.timeout, 90),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise YtdlpError("Timed out while searching YouTube") from exc
        except OSError as exc:
            raise YtdlpError(f"Could not run yt-dlp: {exc}") from exc

        if result.returncode != 0:
            raise YtdlpError(clean_error(result.stderr, "Could not search YouTube"))
        stdout = (result.stdout or "").strip()
        if not stdout:
            raise YtdlpError(clean_error(result.stderr, "yt-dlp returned no search results"))
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise YtdlpError("yt-dlp returned invalid search data") from exc
        entries = payload.get("entries") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            entries = []

        videos: list[dict[str, object]] = []
        seen: set[str] = set()
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            normalized = normalize_entry(entry, index)
            if not normalized or normalized["id"] in seen:
                continue
            seen.add(str(normalized["id"]))
            videos.append(normalized)
        return FeedResult(
            feed="search",
            videos=videos,
            fetched_at=time.time(),
            query=query,
        )

    def stream_command(self, video_id: str, quality: str) -> list[str]:
        self.check()
        validate_video_id(video_id)
        selector = format_selector(quality)
        if quality == "audio":
            selector = "bestaudio/best"
        command = [
            *self.base_args(),
            "--no-playlist",
            "--no-mtime",
            "--no-progress",
            "-f",
            selector,
            "-o",
            "-",
        ]
        if quality != "audio":
            command.extend(["--merge-output-format", "mkv"])
        command.append(f"https://www.youtube.com/watch?v={video_id}")
        return command

    def download_command(
        self,
        video_id: str,
        quality: str,
        download_dir: Path,
    ) -> list[str]:
        self.check()
        validate_video_id(video_id)
        selector = format_selector(quality)
        command = [
            *self.base_args(),
            "--newline",
            "--no-playlist",
            "--no-mtime",
            "--continue",
            "--retries",
            "5",
            "--fragment-retries",
            "5",
            "--concurrent-fragments",
            "4",
            "-f",
            selector,
            "-P",
            str(download_dir),
            "-o",
            "%(title).180B [%(id)s].%(ext)s",
            "--progress-template",
            "download:%(progress)j",
        ]
        if quality == "audio":
            command.extend(
                [
                    "--extract-audio",
                    "--audio-format",
                    "mp3",
                    "--audio-quality",
                    "0",
                ]
            )
        else:
            command.extend(["--merge-output-format", "mkv"])
        command.append(f"https://www.youtube.com/watch?v={video_id}")
        return command
