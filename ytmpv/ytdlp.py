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
CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
PLAYLIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,}$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

FEED_URLS = {
    "home": "https://www.youtube.com/feed/recommended",
    "subscriptions": "https://www.youtube.com/feed/subscriptions",
    "watch_later": "https://www.youtube.com/playlist?list=WL",
    "favorites": "https://www.youtube.com/playlist?list=LL",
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
    offset: int = 0
    limit: int = 0
    has_more: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "feed": self.feed,
            "videos": self.videos,
            "count": len(self.videos),
            "fetched_at": self.fetched_at,
            "warning": self.warning,
            "from_cache": self.from_cache,
            "query": self.query,
            "offset": self.offset,
            "limit": self.limit,
            "has_more": self.has_more,
            "next_offset": self.offset + self.limit if self.has_more else None,
        }


@dataclass
class CommentResult:
    video_id: str
    title: str
    channel: str
    thumbnail: str
    url: str
    comments: list[dict[str, object]]
    fetched_at: float
    from_cache: bool = False
    warning: str = ""
    limit: int = 0
    has_more: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "video_id": self.video_id,
            "title": self.title,
            "channel": self.channel,
            "thumbnail": self.thumbnail,
            "url": self.url,
            "comments": self.comments,
            "count": len(self.comments),
            "fetched_at": self.fetched_at,
            "from_cache": self.from_cache,
            "warning": self.warning,
            "limit": self.limit,
            "has_more": self.has_more,
            "next_limit": (
                min(self.limit * 2, 1000)
                if self.has_more and self.limit < 1000
                else None
            ),
        }


@dataclass
class PlaylistListResult:
    channel_id: str
    channel_name: str
    playlists: list[dict[str, object]]
    fetched_at: float
    from_cache: bool = False
    warning: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "channel_id": self.channel_id,
            "channel_name": self.channel_name,
            "playlists": self.playlists,
            "count": len(self.playlists),
            "fetched_at": self.fetched_at,
            "from_cache": self.from_cache,
            "warning": self.warning,
        }


@dataclass
class SubscriptionResult:
    channels: list[dict[str, str]]
    fetched_at: float
    from_cache: bool = False
    warning: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "channels": self.channels,
            "count": len(self.channels),
            "fetched_at": self.fetched_at,
            "from_cache": self.from_cache,
            "warning": self.warning,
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


def validate_channel_id(channel_id: str) -> str:
    if not CHANNEL_ID_RE.fullmatch(channel_id or ""):
        raise ValueError("Invalid YouTube channel id")
    return channel_id


def validate_playlist_id(playlist_id: str) -> str:
    if not PLAYLIST_ID_RE.fullmatch(playlist_id or ""):
        raise ValueError("Invalid YouTube playlist id")
    return playlist_id


def validate_playlist_list_id(playlist_id: str) -> str:
    playlist_id = (playlist_id or "").strip()
    if not PLAYLIST_ID_RE.fullmatch(playlist_id):
        raise ValueError("Invalid YouTube playlist id")
    return playlist_id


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


def normalize_comment(comment: dict[str, object]) -> dict[str, object] | None:
    comment_id = comment.get("id")
    text = comment.get("text")
    if not isinstance(comment_id, str) or not comment_id:
        return None
    if not isinstance(text, str) or not text.strip():
        return None

    author = comment.get("author")
    if not isinstance(author, str) or not author.strip():
        author = "Unknown"

    like_count = comment.get("like_count")
    try:
        like_count = int(like_count) if like_count is not None else 0
    except (TypeError, ValueError):
        like_count = 0

    timestamp = comment.get("timestamp")
    try:
        timestamp = int(timestamp) if timestamp is not None else None
    except (TypeError, ValueError):
        timestamp = None

    parent = comment.get("parent")
    if not isinstance(parent, str) or not parent:
        parent = "root"

    time_text = comment.get("_time_text")
    if not isinstance(time_text, str):
        time_text = ""

    return {
        "id": comment_id,
        "author": author,
        "author_id": comment.get("author_id") if isinstance(comment.get("author_id"), str) else "",
        "author_is_uploader": bool(comment.get("author_is_uploader")),
        "author_is_verified": bool(comment.get("author_is_verified")),
        "text": text,
        "like_count": max(0, like_count),
        "timestamp": timestamp,
        "time_text": time_text,
        "is_pinned": bool(comment.get("is_pinned")),
        "parent": parent,
    }


def normalize_entry(
    entry: dict[str, object],
    index: int,
    *,
    default_channel: str = "",
    default_channel_id: str = "",
) -> dict[str, object] | None:
    video_id = entry.get("id")
    if not isinstance(video_id, str) or not VIDEO_ID_RE.fullmatch(video_id):
        return None

    url = entry.get("url")
    if not isinstance(url, str) or "watch?v=" not in url:
        return None

    title = entry.get("title")
    if not isinstance(title, str) or not title.strip():
        title = "(untitled)"

    channel = entry.get("channel") or entry.get("uploader") or default_channel or "YouTube"
    channel_id = entry.get("channel_id") or default_channel_id or ""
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
    if timestamp is None and isinstance(entry.get("upload_date"), str):
        try:
            from datetime import datetime, timezone
            ts = int(datetime.strptime(entry["upload_date"], "%Y%m%d").replace(tzinfo=timezone.utc).timestamp())
            timestamp = ts
        except Exception:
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


def normalize_entries(
    entries: list[object],
    *,
    default_channel: str = "",
    default_channel_id: str = "",
    index_offset: int = 0,
) -> list[dict[str, object]]:
    videos: list[dict[str, object]] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        normalized = normalize_entry(
            entry,
            index_offset + index,
            default_channel=default_channel,
            default_channel_id=default_channel_id,
        )
        if not normalized or normalized["id"] in seen:
            continue
        seen.add(str(normalized["id"]))
        videos.append(normalized)
    return videos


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

    def _playlist_args(self, limit: int, offset: int) -> list[str]:
        limit = max(1, limit)
        offset = max(0, offset)
        args = ["--flat-playlist", "--playlist-end", str(offset + limit)]
        if offset:
            args.extend(["--playlist-start", str(offset + 1)])
        return args

    def _run_json(
        self,
        command: list[str],
        timeout: int,
        *,
        timeout_message: str,
        error_message: str,
        empty_message: str,
        invalid_message: str,
    ) -> dict[str, object]:
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise YtdlpError(timeout_message) from exc
        except OSError as exc:
            raise YtdlpError(f"Could not run yt-dlp: {exc}") from exc

        if result.returncode != 0:
            raise YtdlpError(clean_error(result.stderr, error_message))

        stdout = (result.stdout or "").strip()
        if not stdout:
            raise YtdlpError(clean_error(result.stderr, empty_message))

        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise YtdlpError(invalid_message) from exc
        if not isinstance(payload, dict):
            raise YtdlpError(invalid_message)
        return payload

    @staticmethod
    def _entries(payload: dict[str, object]) -> list[object]:
        entries = payload.get("entries")
        return entries if isinstance(entries, list) else []

    def fetch_feed(self, feed: str, limit: int = 50, offset: int = 0) -> FeedResult:
        if feed not in FEED_URLS:
            raise ValueError(f"Unknown feed: {feed}")
        self.check()
        command = [
            *self.base_args(),
            *self._playlist_args(limit, offset),
            "--dump-single-json",
            FEED_URLS[feed],
        ]
        payload = self._run_json(
            command,
            max(self.timeout, 60),
            timeout_message="Timed out while loading the feed",
            error_message="Could not load the feed",
            empty_message="yt-dlp returned no data",
            invalid_message="yt-dlp returned invalid feed data",
        )
        entries = self._entries(payload)
        videos = normalize_entries(entries, index_offset=offset)

        warning = ""
        if not videos and not offset:
            if self.auth and self.auth.configured:
                warning = (
                    "No videos were returned. Your cookie file may be expired, "
                    "or YouTube may have rejected it."
                )
            else:
                warning = (
                    "No personalized feed was returned. Run ytmpv with a Netscape "
                    "cookies.txt file exported from a signed-in YouTube session."
                )

        return FeedResult(
            feed=feed,
            videos=videos,
            fetched_at=time.time(),
            warning=warning,
            offset=offset,
            limit=limit,
            has_more=len(entries) >= limit,
        )

    def fetch_subscriptions(self) -> SubscriptionResult:
        if not self.auth or not self.auth.configured:
            return SubscriptionResult(
                channels=[],
                fetched_at=time.time(),
                warning=(
                    "Provide a cookies.txt file exported from a signed-in YouTube "
                    "session to list all subscriptions."
                ),
            )
        self.check()
        command = [
            *self.base_args(),
            "--flat-playlist",
            "--dump-single-json",
            "https://www.youtube.com/feed/channels",
        ]
        payload = self._run_json(
            command,
            max(self.timeout, 120),
            timeout_message="Timed out while loading subscriptions",
            error_message="Could not load subscriptions",
            empty_message="yt-dlp returned no subscription data",
            invalid_message="yt-dlp returned invalid subscription data",
        )

        channels: dict[str, str] = {}
        for entry in self._entries(payload):
            if not isinstance(entry, dict):
                continue
            channel_id = entry.get("channel_id") or entry.get("id")
            name = entry.get("channel") or entry.get("title") or entry.get("uploader")
            if not isinstance(channel_id, str) or not CHANNEL_ID_RE.fullmatch(channel_id):
                continue
            if not isinstance(name, str) or not name.strip():
                name = channel_id
            channels[channel_id] = name.strip()

        result = [
            {"id": channel_id, "name": name}
            for channel_id, name in channels.items()
        ]
        result.sort(key=lambda channel: channel["name"].casefold())
        warning = ""
        if not result:
            warning = (
                "No subscriptions were returned. Your cookie file may be "
                "expired, or YouTube may have rejected it."
            )
        return SubscriptionResult(
            channels=result,
            fetched_at=time.time(),
            warning=warning,
        )

    def fetch_channel_playlists(self, channel_id: str) -> PlaylistListResult:
        validate_channel_id(channel_id)
        self.check()
        command = [
            *self.base_args(),
            "--flat-playlist",
            "--dump-single-json",
            f"https://www.youtube.com/channel/{channel_id}/playlists",
        ]
        payload = self._run_json(
            command,
            max(self.timeout, 120),
            timeout_message="Timed out while loading playlists",
            error_message="Could not load playlists",
            empty_message="yt-dlp returned no playlist data",
            invalid_message="yt-dlp returned invalid playlist data",
        )
        entries = self._entries(payload)
        channel_name = payload.get("channel") or payload.get("uploader") or channel_id
        if not isinstance(channel_name, str) or not channel_name.strip():
            channel_name = channel_id
        channel_name = str(channel_name).strip()
        playlists: list[dict[str, object]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            pl_id = entry.get("id") or entry.get("playlist_id")
            if not isinstance(pl_id, str) or not PLAYLIST_ID_RE.fullmatch(pl_id):
                url = str(entry.get("url") or entry.get("webpage_url") or "")
                m = re.search(r"[?&]list=([A-Za-z0-9_-]+)", url)
                pl_id = m.group(1) if m else ""
            if not isinstance(pl_id, str) or not PLAYLIST_ID_RE.fullmatch(pl_id):
                continue
            title = entry.get("title")
            if not isinstance(title, str) or not title.strip():
                title = pl_id
            count = entry.get("playlist_count") or entry.get("n_entries") or entry.get("video_count")
            try:
                count_i = int(count) if count is not None else None
            except (TypeError, ValueError):
                count_i = None
            playlists.append({
                "id": pl_id,
                "title": str(title).strip(),
                "url": f"https://www.youtube.com/playlist?list={pl_id}",
                "count": count_i,
            })
        warning = "" if playlists else "No playlists were returned for this channel."
        return PlaylistListResult(
            channel_id=channel_id,
            channel_name=channel_name,
            playlists=playlists,
            fetched_at=time.time(),
            warning=warning,
        )

    def fetch_playlist_videos(self, playlist_id: str, limit: int = 50, offset: int = 0) -> FeedResult:
        validate_playlist_list_id(playlist_id)
        self.check()
        command = [
            *self.base_args(),
            *self._playlist_args(limit, offset),
            "--dump-single-json",
            f"https://www.youtube.com/playlist?list={playlist_id}",
        ]
        payload = self._run_json(
            command,
            max(self.timeout, 120),
            timeout_message="Timed out while loading playlist",
            error_message="Could not load playlist",
            empty_message="yt-dlp returned no playlist data",
            invalid_message="yt-dlp returned invalid playlist data",
        )
        entries = self._entries(payload)
        title = payload.get("title")
        playlist_title = str(title).strip() if isinstance(title, str) and title.strip() else "Playlist"
        channel = payload.get("channel") or payload.get("uploader")
        channel_name = str(channel).strip() if isinstance(channel, str) and channel.strip() else "YouTube"
        channel_id = payload.get("channel_id")
        channel_id = str(channel_id).strip() if isinstance(channel_id, str) else ""
        videos = normalize_entries(
            entries,
            default_channel=channel_name,
            default_channel_id=channel_id,
            index_offset=offset,
        )
        return FeedResult(
            feed="playlist",
            videos=videos,
            fetched_at=time.time(),
            query=playlist_title,
            offset=offset,
            limit=limit,
            has_more=len(entries) >= limit,
            warning="" if videos or offset else "No videos in this playlist.",
        )

    def fetch_channel(self, channel_id: str, limit: int = 50, offset: int = 0) -> FeedResult:
        validate_channel_id(channel_id)
        self.check()
        command = [
            *self.base_args(),
            *self._playlist_args(limit, offset),
            "--dump-single-json",
            f"https://www.youtube.com/channel/{channel_id}/videos",
        ]
        payload = self._run_json(
            command,
            max(self.timeout, 90),
            timeout_message="Timed out while loading the channel",
            error_message="Could not load the channel",
            empty_message="yt-dlp returned no channel data",
            invalid_message="yt-dlp returned invalid channel data",
        )
        entries = self._entries(payload)

        channel_name = payload.get("channel") or payload.get("uploader")
        if not isinstance(channel_name, str) or not channel_name.strip():
            title = payload.get("title")
            channel_name = title if isinstance(title, str) else channel_id
        channel_name = re.sub(r"\s+-\s+Videos$", "", channel_name.strip()).strip()
        if not channel_name:
            channel_name = channel_id

        videos = normalize_entries(
            entries,
            default_channel=channel_name,
            default_channel_id=channel_id,
            index_offset=offset,
        )
        return FeedResult(
            feed="channel",
            videos=videos,
            fetched_at=time.time(),
            warning="" if videos or offset else "No videos were returned for this channel.",
            offset=offset,
            limit=limit,
            has_more=len(entries) >= limit,
        )

    def search(self, query: str, limit: int, offset: int = 0) -> FeedResult:
        query = " ".join(query.split())
        if not query:
            raise ValueError("Search query is required")
        self.check()
        total = max(1, limit) + max(0, offset)
        command = [
            *self.base_args(),
            *self._playlist_args(limit, offset),
            "--dump-single-json",
            f"ytsearch{total}:{query}",
        ]
        payload = self._run_json(
            command,
            max(self.timeout, 90),
            timeout_message="Timed out while searching YouTube",
            error_message="Could not search YouTube",
            empty_message="yt-dlp returned no search results",
            invalid_message="yt-dlp returned invalid search data",
        )
        entries = self._entries(payload)
        videos = normalize_entries(entries, index_offset=offset)
        return FeedResult(
            feed="search",
            videos=videos,
            fetched_at=time.time(),
            query=query,
            offset=offset,
            limit=limit,
            has_more=len(entries) >= limit,
        )

    def fetch_comments(self, video_id: str, limit: int = 300) -> CommentResult:
        validate_video_id(video_id)
        limit = max(1, min(limit, 1000))
        self.check()
        extractor_args = (
            f"youtube:comment_sort=top;max_comments={limit},{limit},{limit * 2},20,10"
        )
        command = [
            *self.base_args(),
            "--skip-download",
            "--write-comments",
            "--dump-single-json",
            "--extractor-args",
            extractor_args,
            f"https://www.youtube.com/watch?v={video_id}",
        ]
        payload = self._run_json(
            command,
            max(self.timeout, 120),
            timeout_message="Timed out while loading comments",
            error_message="Could not load comments",
            empty_message="yt-dlp returned no comment data",
            invalid_message="yt-dlp returned invalid comment data",
        )

        raw_comments = payload.get("comments")
        entries = raw_comments if isinstance(raw_comments, list) else []
        comments: list[dict[str, object]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            normalized = normalize_comment(entry)
            if normalized is not None:
                comments.append(normalized)

        title = payload.get("title")
        if not isinstance(title, str) or not title.strip():
            title = "(untitled)"
        channel = payload.get("channel") or payload.get("uploader")
        if not isinstance(channel, str) or not channel.strip():
            channel = "YouTube"

        warning = ""
        if not comments:
            warning = (
                "No comments were returned. Comments may be disabled, hidden, "
                "or unavailable for this video."
            )

        return CommentResult(
            video_id=video_id,
            title=title.strip(),
            channel=channel.strip(),
            thumbnail=_best_thumbnail(payload, video_id),
            url=f"https://www.youtube.com/watch?v={video_id}",
            comments=comments,
            fetched_at=time.time(),
            warning=warning,
            limit=limit,
            has_more=len(comments) >= limit,
        )

    def download_command(
        self,
        video_id: str,
        quality: str,
        download_dir: Path,
        *,
        playlist: bool = False,
    ) -> list[str]:
        self.check()
        validate_video_id(video_id)
        selector = format_selector(quality)
        command = [
            *self.base_args(),
            "--newline",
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
            "%(playlist_title|channel).120B/%(playlist_index|000)s - %(title).150B [%(id)s].%(ext)s" if playlist else "%(title).180B [%(id)s].%(ext)s",
            "--progress-template",
            "download:%(progress)j",
        ]
        if not playlist:
            # Emit the final path after merge/postprocessing so the manager can
            # record the exact output file. --print implies --quiet, so request
            # progress explicitly to keep the JSON progress stream.
            command.extend([
                "--no-playlist",
                "--progress",
                "--print",
                "after_move:__YTMPV_FILE__%(filepath)s",
            ])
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

    def download_playlist_command(
        self,
        playlist_url: str,
        quality: str,
        download_dir: Path,
    ) -> list[str]:
        self.check()
        selector = format_selector(quality)
        command = [
            *self.base_args(),
            "--newline",
            "--yes-playlist",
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
            "%(playlist_title|channel|YouTube).120B/%(playlist_index|000)s - %(title).150B [%(id)s].%(ext)s",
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
        command.append(playlist_url)
        return command
