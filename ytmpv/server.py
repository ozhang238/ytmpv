from __future__ import annotations

import dataclasses
import json
import mimetypes
import re
import subprocess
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
from .mpv import Mpv, MpvError
from .ytdlp import (
    QUALITY_LABELS,
    CommentResult,
    FeedResult,
    Ytdlp,
    YtdlpError,
    validate_channel_id,
    validate_video_id,
)

STATIC_DIR = Path(__file__).parent / "static"
JOB_PATH_RE = re.compile(r"^/api/jobs/([a-f0-9]+)/(cancel|play)$")


@dataclass
class AppConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    download_dir: Path = Path.home() / "Downloads" / "ytmpv"
    ytdlp_bin: str = "yt-dlp"
    mpv_bin: str = "mpv"
    feed_limit: int = 50
    feed_ttl: int = 300
    open_browser: bool = True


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


class AppState:
    def __init__(self, config: AppConfig, auth: AuthSource) -> None:
        self.config = config
        self.auth = auth
        self.started_at = time.time()
        self.ytdlp = Ytdlp(config.ytdlp_bin, auth)
        self.mpv = Mpv(config.mpv_bin)
        self.feeds = FeedService(self.ytdlp, config.feed_ttl)
        self.comments = CommentService(self.ytdlp, config.feed_ttl)
        self.downloads = DownloadManager(
            self.ytdlp,
            self.mpv,
            config.download_dir.expanduser(),
        )
        self.created_files: set[str] = set()
        self.ytdlp_version = self._safe_version(self.ytdlp.version)
        self.mpv_version = self._safe_version(self.mpv.version)

    @staticmethod
    def _safe_version(function) -> str:
        try:
            return function()
        except (YtdlpError, MpvError, OSError):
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
            "mpv": {
                "available": self.mpv.available(),
                "version": self.mpv_version,
                "binary": self.config.mpv_bin,
            },
            "auth": self.auth.to_dict(),
            "download_dir": str(self.config.download_dir.expanduser()),
            "active_downloads": self.downloads.active_count(),
            "qualities": [{"value": key, "label": label} for key, label in QUALITY_LABELS.items()],
            "feed_ttl": self.config.feed_ttl,
            "feed_limit": self.config.feed_limit,
        }


def _json_bytes(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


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
            self.wfile.write(body)

        def _send_error_json(self, message: str, status: int = 400) -> None:
            self._send_json({"error": message}, status)

        def _send_file(self, path: Path, cache: bool = False) -> None:
            try:
                body = path.read_bytes()
            except OSError:
                self._send_error_json("Not found", HTTPStatus.NOT_FOUND)
                return
            content_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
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
            self.wfile.write(body)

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
            if path == "/":
                self._send_file(STATIC_DIR / "index.html")
                return
            if path == "/comments":
                self._send_file(STATIC_DIR / "comments.html")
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
            if path == "/api/stream":
                self._handle_stream(payload)
                return
            if path == "/api/downloads/open":
                self._open_download_dir()
                return
            if path == "/api/downloads/clear":
                state.downloads.clear_finished()
                self._send_json({"ok": True})
                return

            match = JOB_PATH_RE.match(path)
            if match:
                job_id, action = match.groups()
                try:
                    if action == "cancel":
                        job = state.downloads.cancel(job_id)
                        self._send_json({"job": job})
                    else:
                        state.downloads.play(job_id)
                        self._send_json({"ok": True})
                except KeyError:
                    self._send_error_json("Download not found", HTTPStatus.NOT_FOUND)
                except (ValueError, FileNotFoundError, MpvError) as exc:
                    self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
                return

            self._send_error_json("Not found", HTTPStatus.NOT_FOUND)

        def _handle_download(self, payload: dict[str, object]) -> None:
            video_id = str(payload.get("video_id", ""))
            quality = str(payload.get("quality", "best"))
            title = str(payload.get("title", ""))
            channel = str(payload.get("channel", ""))
            thumbnail = str(payload.get("thumbnail", ""))
            play = bool(payload.get("play", False))
            if not state.mpv.available() and play:
                play = False
            try:
                job = state.downloads.create(
                    video_id,
                    title,
                    channel,
                    thumbnail,
                    quality,
                    play,
                )
            except (ValueError, YtdlpError) as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"job": job}, HTTPStatus.CREATED)

        def _handle_stream(self, payload: dict[str, object]) -> None:
            video_id = str(payload.get("video_id", ""))
            quality = str(payload.get("quality", "best"))
            title = str(payload.get("title", "ytmpv"))
            if not state.mpv.available():
                self._send_error_json("mpv is not installed or not on PATH", HTTPStatus.BAD_REQUEST)
                return
            if quality == "audio":
                quality = "best"
            try:
                command = state.ytdlp.stream_command(video_id, quality)
                state.mpv.play_stream(command, title)
            except (ValueError, YtdlpError, MpvError) as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_GATEWAY)
                return
            self._send_json({"ok": True, "mode": "stream"})

        def _open_download_dir(self) -> None:
            directory = state.config.download_dir.expanduser()
            directory.mkdir(parents=True, exist_ok=True)
            command = ["xdg-open", str(directory)]
            try:
                subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError as exc:
                self._send_error_json(f"Could not open folder: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            self._send_json({"ok": True})

    return Handler


def build_server(config: AppConfig, auth: AuthSource) -> tuple[ThreadingHTTPServer, AppState]:
    state = AppState(config, auth)
    handler = create_handler(state)
    server = ThreadingHTTPServer((config.host, config.port), handler)
    server.daemon_threads = True
    return server, state
