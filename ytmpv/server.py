from __future__ import annotations

import dataclasses
import json
import mimetypes
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__
from .auth import AuthSource
from .downloads import DownloadManager
from .ytdlp import (
    QUALITY_LABELS,
    CommentResult,
    FeedResult,
    PlaylistListResult,
    SubscriptionResult,
    Ytdlp,
    YtdlpError,
    validate_channel_id,
    validate_playlist_id,
    validate_playlist_list_id,
    validate_video_id,
)

STATIC_DIR = Path(__file__).parent / "static"
JOB_PATH_RE = re.compile(r"^/api/jobs/([a-f0-9]+)/cancel$")
MIME_TYPES = {
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".mp4": "video/mp4",
    ".m4v": "video/x-m4v",
    ".mov": "video/quicktime",
    ".ts": "video/mp2t",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".opus": "audio/ogg",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".vtt": "text/vtt",
    ".srt": "application/x-subrip",
}


@dataclass
class AppConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    download_dir: Path = Path.home() / "Downloads" / "ytmpv"
    ytdlp_bin: str = "yt-dlp"
    feed_limit: int = 50
    feed_ttl: int = 300


def _prune_cache(
    cache: dict[str, object],
    ttl: float,
    now: float,
    max_entries: int,
) -> None:
    for key, entry in list(cache.items()):
        fetched_at = getattr(entry, "fetched_at", 0)
        if now - fetched_at >= ttl:
            cache.pop(key, None)
    overflow = len(cache) - max_entries
    if overflow > 0:
        oldest = sorted(
            cache.items(),
            key=lambda item: getattr(item[1], "fetched_at", 0),
        )[:overflow]
        for key, _ in oldest:
            cache.pop(key, None)


class FeedService:
    def __init__(self, ytdlp: Ytdlp, ttl: int = 300) -> None:
        self.ytdlp = ytdlp
        self.ttl = ttl
        self.cache: dict[str, FeedResult] = {}
        self.lock = threading.Lock()
        self.fetch_locks: dict[str, threading.Lock] = {}

    def _cache_key(
        self,
        feed: str,
        query: str,
        channel_id: str,
        limit: int,
        offset: int,
    ) -> str:
        if channel_id:
            key = f"channel:{channel_id}"
        elif feed == "search":
            key = f"search:{query.casefold()}"
        else:
            key = feed
        return f"{key}:{limit}:{offset}"

    def get(
        self,
        feed: str,
        limit: int,
        force: bool = False,
        query: str = "",
        channel_id: str = "",
        offset: int = 0,
    ) -> FeedResult:
        key = self._cache_key(feed, query, channel_id, limit, offset)
        now = time.time()
        with self.lock:
            _prune_cache(self.cache, self.ttl, now, 128)
            cached = self.cache.get(key)
            fetch_lock = self.fetch_locks.setdefault(key, threading.Lock())
        if cached and not force and now - cached.fetched_at < self.ttl:
            return dataclasses.replace(cached, from_cache=True)

        with fetch_lock:
            with self.lock:
                cached = self.cache.get(key)
            now = time.time()
            if cached and not force and now - cached.fetched_at < self.ttl:
                return dataclasses.replace(cached, from_cache=True)

            try:
                if channel_id:
                    result = self.ytdlp.fetch_channel(channel_id, limit, offset)
                elif feed == "search":
                    result = self.ytdlp.search(query, limit, offset)
                else:
                    result = self.ytdlp.fetch_feed(feed, limit, offset)
            except YtdlpError as exc:
                if cached:
                    stale = dataclasses.replace(
                        cached,
                        warning=f"Could not refresh the feed: {exc}",
                        from_cache=True,
                    )
                    return stale
                raise
            with self.lock:
                self.cache[key] = result
            return result


class CommentService:
    def __init__(self, ytdlp: Ytdlp, ttl: int = 300) -> None:
        self.ytdlp = ytdlp
        self.ttl = ttl
        self.cache: dict[str, CommentResult] = {}
        self.lock = threading.Lock()
        self.fetch_locks: dict[str, threading.Lock] = {}

    def get(
        self,
        video_id: str,
        limit: int,
        force: bool = False,
    ) -> CommentResult:
        key = f"{video_id}:{limit}"
        now = time.time()
        with self.lock:
            _prune_cache(self.cache, self.ttl, now, 64)
            cached = self.cache.get(key)
            fetch_lock = self.fetch_locks.setdefault(key, threading.Lock())
        if cached and not force and now - cached.fetched_at < self.ttl:
            return dataclasses.replace(cached, from_cache=True)

        with fetch_lock:
            with self.lock:
                cached = self.cache.get(key)
            now = time.time()
            if cached and not force and now - cached.fetched_at < self.ttl:
                return dataclasses.replace(cached, from_cache=True)

            try:
                result = self.ytdlp.fetch_comments(video_id, limit)
            except YtdlpError as exc:
                if cached:
                    stale = dataclasses.replace(
                        cached,
                        warning=f"Could not refresh comments: {exc}",
                        from_cache=True,
                    )
                    return stale
                raise
            with self.lock:
                self.cache[key] = result
            return result


class SubscriptionService:
    def __init__(self, ytdlp: Ytdlp, ttl: int = 300) -> None:
        self.ytdlp = ytdlp
        self.ttl = ttl
        self.lock = threading.Lock()
        self.cache: SubscriptionResult | None = None

    def get(self, force: bool = False) -> SubscriptionResult:
        now = time.time()
        with self.lock:
            cached = self.cache
            if cached and not force and now - cached.fetched_at < self.ttl:
                return dataclasses.replace(cached, from_cache=True)
            try:
                result = self.ytdlp.fetch_subscriptions()
            except YtdlpError as exc:
                if cached:
                    return dataclasses.replace(
                        cached,
                        warning=f"Could not refresh subscriptions: {exc}",
                        from_cache=True,
                    )
                raise
            self.cache = result
            return result


class AppState:
    def __init__(self, config: AppConfig, auth: AuthSource) -> None:
        self.config = config
        self.auth = auth
        self.started_at = time.time()
        self.ytdlp = Ytdlp(config.ytdlp_bin, auth)
        self.feeds = FeedService(self.ytdlp, config.feed_ttl)
        self.comments = CommentService(self.ytdlp, config.feed_ttl)
        self.subscriptions = SubscriptionService(self.ytdlp, config.feed_ttl)
        self.downloads = DownloadManager(
            self.ytdlp,
            config.download_dir.expanduser(),
        )
        self.created_files: set[str] = set()
        self.ytdlp_version = self._safe_version(self.ytdlp.version)

    @staticmethod
    def _safe_version(function) -> str:
        try:
            return function()
        except (YtdlpError, OSError):
            return ""

    def status(self) -> dict[str, object]:
        return {
            "name": "ytmpv",
            "version": __version__,
            "yt_dlp": {
                "available": self.ytdlp.available(),
                "version": self.ytdlp_version,
                "binary": self.config.ytdlp_bin,
            },
            "auth": self.auth.to_dict(),
            "download_dir": str(self.config.download_dir.expanduser()),
            "active_downloads": self.downloads.active_count(),
            "qualities": [{"value": key, "label": label} for key, label in QUALITY_LABELS.items()],
            "feed_ttl": self.config.feed_ttl,
            "feed_limit": self.config.feed_limit,
        }

    def _download_root(self) -> Path:
        return self.config.download_dir.expanduser().resolve()

    def list_downloads(self) -> list[dict[str, object]]:
        root = self._download_root()
        if not root.is_dir():
            return []
        files: list[dict[str, object]] = []
        stack = [root]
        while stack:
            directory = stack.pop()
            try:
                children = list(directory.iterdir())
            except OSError:
                continue
            for child in children:
                if child.name.startswith(".") or child.name.endswith((".part", ".ytdl")):
                    continue
                try:
                    if child.is_symlink():
                        continue
                    if child.is_dir():
                        stack.append(child)
                        continue
                    if not child.is_file():
                        continue
                    relative = child.relative_to(root)
                    stat = child.stat()
                except (OSError, ValueError):
                    continue
                parent = relative.parent.as_posix()
                files.append(
                    {
                        "path": "/files/"
                        + urllib.parse.quote(relative.as_posix(), safe="/"),
                        "name": child.name,
                        "relative_path": relative.as_posix(),
                        "directory": "" if parent == "." else parent,
                        "size": stat.st_size,
                        "modified": stat.st_mtime,
                    }
                )
        files.sort(
            key=lambda item: (
                -float(item["modified"]),
                str(item["relative_path"]).casefold(),
            )
        )
        return files

    def delete_download(self, stream_path: str) -> dict[str, object]:
        if not isinstance(stream_path, str) or not stream_path.startswith("/files/"):
            raise ValueError("Invalid file path")
        root = self._download_root()
        candidate = _resolve_download_path(root, stream_path.removeprefix("/files/"))
        if candidate is None or not candidate.is_file():
            raise FileNotFoundError("File not found")
        try:
            freed = candidate.stat().st_size
        except OSError:
            freed = 0
        candidate.unlink()
        parent = candidate.parent
        while parent != root:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
        return {"ok": True, "path": stream_path, "freed": freed}


def _json_bytes(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _mime_type(path: Path) -> str:
    return MIME_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"


def _resolve_download_path(root: Path, raw_path: str) -> Path | None:
    try:
        decoded = urllib.parse.unquote(raw_path, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        return None
    if not decoded or "\x00" in decoded or "\\" in decoded:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
        return None
    relative = Path(decoded)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        return None
    try:
        candidate = (root / relative).resolve()
    except (OSError, RuntimeError):
        return None
    if candidate == root or root not in candidate.parents:
        return None
    return candidate


def _parse_range(header: str, size: int) -> tuple[int, int]:
    if size <= 0:
        raise ValueError("Range not satisfiable")
    value = header.strip()
    if not value.lower().startswith("bytes="):
        raise ValueError("Invalid range")
    spec = value[6:].strip()
    if not spec or "," in spec:
        raise ValueError("Invalid range")
    start_text, sep, end_text = spec.partition("-")
    if not sep:
        raise ValueError("Invalid range")
    if not start_text:
        if not end_text.isdigit():
            raise ValueError("Invalid range")
        suffix = int(end_text)
        if suffix <= 0:
            raise ValueError("Invalid range")
        return max(0, size - suffix), size - 1
    if not start_text.isdigit() or (end_text and not end_text.isdigit()):
        raise ValueError("Invalid range")
    start = int(start_text)
    if start >= size:
        raise ValueError("Range not satisfiable")
    end = int(end_text) if end_text else size - 1
    if end < start:
        raise ValueError("Invalid range")
    return start, min(end, size - 1)


def create_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ytmpv"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            print(f"{self.address_string()} - {fmt % args}")

        def _security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; "
                "img-src 'self' https://i.ytimg.com https://img.youtube.com data:; "
                "script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
                "frame-src https://www.youtube.com https://www.youtube-nocookie.com; "
                "base-uri 'none'; frame-ancestors 'none'",
            )

        def _send_json(self, payload: object, status: int = 200) -> None:
            body = _json_bytes(payload)
            self.send_response(status)
            self._security_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_error_json(self, message: str, status: int = 400) -> None:
            self._send_json({"error": message}, status)

        def _send_file(self, path: Path, cache: bool = False) -> None:
            try:
                body = path.read_bytes()
            except OSError:
                self._send_error_json("Not found", HTTPStatus.NOT_FOUND)
                return
            content_type = _mime_type(path)
            if path.suffix == ".js":
                content_type = "text/javascript; charset=utf-8"
            elif path.suffix == ".css":
                content_type = "text/css; charset=utf-8"
            elif path.suffix == ".html":
                content_type = "text/html; charset=utf-8"
            elif path.suffix == ".svg":
                content_type = "image/svg+xml"
            self.send_response(HTTPStatus.OK)
            self._security_headers()
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "public, max-age=3600" if cache else "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_range_not_satisfiable(self, size: int) -> None:
            body = _json_bytes({"error": "Requested range not satisfiable"})
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self._security_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _serve_download(self, raw_path: str, head: bool = False) -> None:
            root = state.config.download_dir.expanduser().resolve()
            candidate = _resolve_download_path(root, raw_path)
            if candidate is None or not candidate.is_file():
                self._send_error_json("Not found", HTTPStatus.NOT_FOUND)
                return
            try:
                file = candidate.open("rb")
            except OSError:
                self._send_error_json("Not found", HTTPStatus.NOT_FOUND)
                return

            with file:
                size = file.seek(0, 2)
                file.seek(0)
                range_header = self.headers.get("Range")
                start, end, partial = 0, size - 1, False
                if range_header:
                    try:
                        start, end = _parse_range(range_header, size)
                    except ValueError:
                        self._send_range_not_satisfiable(size)
                        return
                    partial = True
                length = max(0, end - start + 1) if size > 0 else 0
                self.send_response(
                    HTTPStatus.PARTIAL_CONTENT if partial else HTTPStatus.OK
                )
                self._security_headers()
                self.send_header("Content-Type", _mime_type(candidate))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", "private, max-age=0, must-revalidate")
                if partial:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(length))
                self.end_headers()
                if head or length <= 0:
                    return
                file.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = file.read(min(65536, remaining))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    remaining -= len(chunk)

        def do_HEAD(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path.startswith("/files/"):
                self._serve_download(parsed.path.removeprefix("/files/"), head=True)
                return
            self.send_response(HTTPStatus.NOT_FOUND)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if path == "/api/status":
                self._send_json(state.status())
                return
            if path == "/api/feed":
                self._handle_feed(query)
                return
            if path == "/api/subscriptions":
                force = (query.get("refresh") or ["0"])[0] in {"1", "true", "yes"}
                try:
                    result = state.subscriptions.get(force)
                except YtdlpError as exc:
                    self._send_error_json(str(exc), HTTPStatus.BAD_GATEWAY)
                    return
                self._send_json(result.to_dict())
                return
            if path == "/api/channel/playlists":
                channel_id = (query.get("channel_id") or [""])[0].strip()
                try:
                    validate_channel_id(channel_id)
                except ValueError as exc:
                    self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
                    return
                force = (query.get("refresh") or ["0"])[0] in {"1", "true", "yes"}
                try:
                    # simple cache via ytdlp call each time; could add service later
                    result = state.ytdlp.fetch_channel_playlists(channel_id)
                except YtdlpError as exc:
                    self._send_error_json(str(exc), HTTPStatus.BAD_GATEWAY)
                    return
                self._send_json(result.to_dict())
                return
            if path == "/api/playlist":
                pl_id = (query.get("list") or [""])[0].strip()
                try:
                    validate_playlist_list_id(pl_id)
                except ValueError as exc:
                    self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
                    return
                try:
                    limit = int((query.get("limit") or ["50"])[0])
                except ValueError:
                    limit = 50
                limit = max(1, min(limit, 100))
                try:
                    offset = int((query.get("offset") or ["0"])[0])
                except ValueError:
                    offset = 0
                offset = max(0, min(offset, 100_000))
                try:
                    result = state.ytdlp.fetch_playlist_videos(pl_id, limit, offset)
                except YtdlpError as exc:
                    self._send_error_json(str(exc), HTTPStatus.BAD_GATEWAY)
                    return
                payload = result.to_dict()
                payload["playlist_id"] = pl_id
                self._send_json(payload)
                return
            if path == "/api/comments":
                self._handle_comments(query)
                return
            if path == "/api/jobs":
                self._send_json(
                    {
                        "jobs": state.downloads.list(),
                        "active": state.downloads.active_count(),
                        "download_dir": str(state.config.download_dir.expanduser()),
                    }
                )
                return
            if path == "/api/files":
                files = state.list_downloads()
                self._send_json(
                    {
                        "files": files,
                        "count": len(files),
                        "total_size": sum(int(item["size"]) for item in files),
                        "download_dir": str(state.config.download_dir.expanduser()),
                    }
                )
                return
            if path.startswith("/files/"):
                self._serve_download(path.removeprefix("/files/"))
                return
            if path == "/":
                self._send_file(STATIC_DIR / "index.html")
                return
            if path == "/comments":
                self._send_file(STATIC_DIR / "comments.html")
                return
            if path == "/playlist":
                self._send_file(STATIC_DIR / "playlist.html")
                return
            if path == "/downloads":
                self._send_file(STATIC_DIR / "downloads.html")
                return
            if path == "/favicon.svg":
                self._send_file(STATIC_DIR / "favicon.svg", cache=True)
                return
            if path.startswith("/static/"):
                name = path.removeprefix("/static/")
                candidate = (STATIC_DIR / name).resolve()
                if STATIC_DIR.resolve() not in candidate.parents or not candidate.is_file():
                    self._send_error_json("Not found", HTTPStatus.NOT_FOUND)
                    return
                self._send_file(candidate)
                return
            self._send_error_json("Not found", HTTPStatus.NOT_FOUND)

        def _handle_feed(self, query: dict[str, list[str]]) -> None:
            feed = (query.get("feed") or ["home"])[0]
            if feed not in {"home", "subscriptions", "watch_later", "favorites", "search"}:
                self._send_error_json("Unknown feed", HTTPStatus.BAD_REQUEST)
                return
            search_query = " ".join((query.get("q") or [""])[0].split())
            channel_id = (query.get("channel_id") or [""])[0].strip()
            if feed == "search" and not search_query:
                self._send_error_json("Search query is required", HTTPStatus.BAD_REQUEST)
                return
            if len(search_query) > 200:
                self._send_error_json("Search query is too long", HTTPStatus.BAD_REQUEST)
                return
            if channel_id:
                try:
                    validate_channel_id(channel_id)
                except ValueError as exc:
                    self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
                    return
            try:
                limit = int((query.get("limit") or [str(state.config.feed_limit)])[0])
            except ValueError:
                limit = state.config.feed_limit
            limit = max(1, min(limit, 100))
            try:
                offset = int((query.get("offset") or ["0"])[0])
            except ValueError:
                offset = 0
            offset = max(0, min(offset, 100_000))
            force = (query.get("refresh") or ["0"])[0] in {"1", "true", "yes"}
            try:
                result = state.feeds.get(
                    feed,
                    limit,
                    force,
                    search_query,
                    channel_id,
                    offset,
                )
            except YtdlpError as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_GATEWAY)
                return
            payload = result.to_dict()
            payload["auth"] = state.auth.to_dict()
            self._send_json(payload)

        def _handle_comments(self, query: dict[str, list[str]]) -> None:
            video_id = (query.get("video_id") or [""])[0].strip()
            try:
                validate_video_id(video_id)
            except ValueError as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
                return
            try:
                limit = int((query.get("limit") or ["300"])[0])
            except ValueError:
                limit = 300
            limit = max(1, min(limit, 1000))
            force = (query.get("refresh") or ["0"])[0] in {"1", "true", "yes"}
            try:
                result = state.comments.get(video_id, limit, force)
            except YtdlpError as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_GATEWAY)
                return
            self._send_json(result.to_dict())

        def _read_json(self) -> dict[str, object]:
            content_type = self.headers.get("Content-Type", "")
            if "application/json" not in content_type:
                raise ValueError("Expected application/json")
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise ValueError("Invalid request length") from exc
            if length <= 0 or length > 1_000_000:
                raise ValueError("Invalid request body")
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError("Invalid JSON") from exc
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object")
            return payload

        def _same_origin(self) -> bool:
            origin = self.headers.get("Origin")
            if not origin:
                return True
            host = self.headers.get("Host", "")
            return urllib.parse.urlparse(origin).netloc == host

        def do_POST(self) -> None:
            if not self._same_origin():
                self._send_error_json("Cross-origin request rejected", HTTPStatus.FORBIDDEN)
                return
            path = urllib.parse.urlparse(self.path).path
            try:
                payload = self._read_json()
            except ValueError as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/download":
                self._handle_download(payload)
                return
            if path == "/api/download_playlist":
                playlist_id = str(payload.get("playlist_id", ""))
                title = str(payload.get("title", ""))
                channel = str(payload.get("channel", ""))
                quality = str(payload.get("quality", "best"))
                try:
                    job = state.downloads.create_playlist(playlist_id, title, channel, quality)
                except (ValueError, YtdlpError) as exc:
                    self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"job": job}, HTTPStatus.CREATED)
                return
            if path == "/api/downloads/clear":
                state.downloads.clear_finished()
                self._send_json({"ok": True})
                return
            if path == "/api/files/delete":
                target = payload.get("path")
                if not isinstance(target, str):
                    self._send_error_json("Invalid file path", HTTPStatus.BAD_REQUEST)
                    return
                try:
                    result = state.delete_download(target)
                except FileNotFoundError:
                    self._send_error_json("File not found", HTTPStatus.NOT_FOUND)
                except (ValueError, OSError) as exc:
                    self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
                else:
                    self._send_json(result)
                return

            match = JOB_PATH_RE.match(path)
            if match:
                job_id = match.group(1)
                try:
                    job = state.downloads.cancel(job_id)
                    self._send_json({"job": job})
                except KeyError:
                    self._send_error_json("Download not found", HTTPStatus.NOT_FOUND)
                return

            self._send_error_json("Not found", HTTPStatus.NOT_FOUND)

        def _handle_download(self, payload: dict[str, object]) -> None:
            video_id = str(payload.get("video_id", ""))
            quality = str(payload.get("quality", "best"))
            title = str(payload.get("title", ""))
            channel = str(payload.get("channel", ""))
            thumbnail = str(payload.get("thumbnail", ""))
            try:
                job = state.downloads.create(
                    video_id,
                    title,
                    channel,
                    thumbnail,
                    quality,
                )
            except (ValueError, YtdlpError) as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"job": job}, HTTPStatus.CREATED)


    return Handler


def build_server(config: AppConfig, auth: AuthSource) -> tuple[ThreadingHTTPServer, AppState]:
    state = AppState(config, auth)
    handler = create_handler(state)
    server = ThreadingHTTPServer((config.host, config.port), handler)
    server.daemon_threads = True
    return server, state
