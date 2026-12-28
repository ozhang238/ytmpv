from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import json
import mimetypes
import re
import sqlite3
import threading
import time
import urllib.parse
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Callable

from flask import Flask, Response, g, redirect, request, send_from_directory
from werkzeug.exceptions import HTTPException

from . import __version__
from .auth import (
    CSRF_COOKIE,
    NO_AUTH,
    SESSION_COOKIE,
    SESSION_TTL,
    AuthSource,
    create_session,
    delete_cookie_file,
    delete_session,
    ensure_default_admin,
    hash_password,
    lookup_session,
    user_auth,
    validate_cookie_text,
    validate_password,
    validate_username,
    verify_password,
    write_cookie_file,
)
from .db import Database
from .downloads import (
    DownloadManager,
    Job,
    stream_path_for_relative,
    user_download_root,
)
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
JOB_ID_RE = re.compile(r"^[a-f0-9]{1,32}$")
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
    data_dir: Path = Path.home() / ".local" / "share" / "ytmpv"
    ytdlp_bin: str = "yt-dlp"
    feed_limit: int = 50
    feed_ttl: int = 300
    secret_key: str = ""
    cookie_secure: bool = True
    session_ttl: int = SESSION_TTL
    stream_token_ttl: int = 3600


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
    def __init__(self, state: "AppState", ttl: int = 300) -> None:
        self.state = state
        self.ttl = ttl
        self.cache: dict[str, FeedResult] = {}
        self.lock = threading.Lock()
        self.fetch_locks: dict[str, threading.Lock] = {}

    def _cache_key(
        self,
        user_id: int,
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
        return f"{int(user_id)}:{key}:{limit}:{offset}"

    def get(
        self,
        user_id: int,
        feed: str,
        limit: int,
        force: bool = False,
        query: str = "",
        channel_id: str = "",
        offset: int = 0,
    ) -> FeedResult:
        key = self._cache_key(user_id, feed, query, channel_id, limit, offset)
        now = time.time()
        with self.lock:
            _prune_cache(self.cache, self.ttl, now, 256)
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

            ytdlp = self.state.ytdlp_for_user(user_id)
            try:
                if channel_id:
                    result = ytdlp.fetch_channel(channel_id, limit, offset)
                elif feed == "search":
                    result = ytdlp.search(query, limit, offset)
                else:
                    result = ytdlp.fetch_feed(feed, limit, offset)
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
    def __init__(self, state: "AppState", ttl: int = 300) -> None:
        self.state = state
        self.ttl = ttl
        self.cache: dict[str, CommentResult] = {}
        self.lock = threading.Lock()
        self.fetch_locks: dict[str, threading.Lock] = {}

    def get(
        self,
        user_id: int,
        video_id: str,
        limit: int,
        force: bool = False,
    ) -> CommentResult:
        key = f"{int(user_id)}:{video_id}:{limit}"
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

            ytdlp = self.state.ytdlp_for_user(user_id)
            try:
                result = ytdlp.fetch_comments(video_id, limit)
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
    def __init__(self, state: "AppState", ttl: int = 300) -> None:
        self.state = state
        self.ttl = ttl
        self.lock = threading.Lock()
        self.cache: dict[int, SubscriptionResult] = {}

    def get(self, user_id: int, force: bool = False) -> SubscriptionResult:
        now = time.time()
        with self.lock:
            cached = self.cache.get(int(user_id))
            if cached and not force and now - cached.fetched_at < self.ttl:
                return dataclasses.replace(cached, from_cache=True)
            try:
                result = self.state.ytdlp_for_user(user_id).fetch_subscriptions()
            except YtdlpError as exc:
                if cached:
                    return dataclasses.replace(
                        cached,
                        warning=f"Could not refresh subscriptions: {exc}",
                        from_cache=True,
                    )
                raise
            self.cache[int(user_id)] = result
            return result


class LoginLimiter:
    def __init__(self, max_attempts: int = 5, window: int = 900) -> None:
        self.max_attempts = max_attempts
        self.window = window
        self.attempts: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def _prune(self, username: str, now: float) -> list[float]:
        entries = [stamp for stamp in self.attempts.get(username, []) if now - stamp < self.window]
        if entries:
            self.attempts[username] = entries
        else:
            self.attempts.pop(username, None)
        return entries

    def allowed(self, username: str) -> bool:
        now = time.time()
        with self.lock:
            return len(self._prune(username, now)) < self.max_attempts

    def failed(self, username: str) -> None:
        now = time.time()
        with self.lock:
            entries = self._prune(username, now)
            entries.append(now)
            self.attempts[username] = entries

    def succeeded(self, username: str) -> None:
        with self.lock:
            self.attempts.pop(username, None)


class AppState:
    def __init__(self, config: AppConfig, db: Database) -> None:
        self.config = config
        self.db = db
        self.started_at = time.time()
        self.feeds = FeedService(self, config.feed_ttl)
        self.comments = CommentService(self, config.feed_ttl)
        self.subscriptions = SubscriptionService(self, config.feed_ttl)
        self.downloads = DownloadManager(db, config.ytdlp_bin, config.download_dir)
        self.ytdlp_version = self._safe_version(Ytdlp(config.ytdlp_bin).version)
        self.login_limiter = LoginLimiter()

    @staticmethod
    def _safe_version(function: Callable[[], str]) -> str:
        try:
            return function()
        except (YtdlpError, OSError):
            return ""

    def auth_for_user(self, user_id: int) -> AuthSource:
        return user_auth(self.config.data_dir, user_id)

    def ytdlp_for_user(self, user_id: int) -> Ytdlp:
        return Ytdlp(self.config.ytdlp_bin, self.auth_for_user(user_id))

    def status(self, user: dict[str, object]) -> dict[str, object]:
        return {
            "name": "ytmpv",
            "version": __version__,
            "user": user,
            "yt_dlp": {
                "available": Ytdlp(self.config.ytdlp_bin).available(),
                "version": self.ytdlp_version,
                "binary": self.config.ytdlp_bin,
            },
            "auth": self.auth_for_user(int(user["id"])).to_dict(),
            "active_downloads": self.downloads.active_count(int(user["id"])),
            "qualities": [{"value": key, "label": label} for key, label in QUALITY_LABELS.items()],
            "feed_ttl": self.config.feed_ttl,
            "feed_limit": self.config.feed_limit,
        }

    def _download_root(self, user_id: int) -> Path:
        return user_download_root(self.config.download_dir, user_id)

    def list_downloads(self, user_id: int) -> list[dict[str, object]]:
        root = self._download_root(user_id)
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
                        "relative_path": relative.as_posix(),
                        "name": child.name,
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

    def delete_download(self, user_id: int, stream_path: str) -> dict[str, object]:
        if not isinstance(stream_path, str) or not stream_path.startswith("/files/"):
            raise ValueError("Invalid file path")
        try:
            decoded = urllib.parse.unquote(
                stream_path.removeprefix("/files/"),
                encoding="utf-8",
                errors="strict",
            )
        except UnicodeDecodeError as exc:
            raise ValueError("Invalid file path") from exc
        root = self._download_root(user_id)
        candidate = _resolve_download_path(root, decoded)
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


def _json_response(payload: object, status: int = 200) -> Response:
    return Response(
        _json_bytes(payload),
        status=status,
        content_type="application/json; charset=utf-8",
    )


def _json_error(message: str, status: int = 400) -> Response:
    return _json_response({"error": message}, status)


def _mime_type(path: Path) -> str:
    return MIME_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"


def _resolve_download_path(root: Path, decoded: str) -> Path | None:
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


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def sign_stream_token(
    secret_key: str,
    user_id: int,
    relative_path: str,
    ttl: int = 3600,
) -> str:
    payload = _b64encode(
        json.dumps(
            {
                "uid": int(user_id),
                "path": relative_path,
                "exp": int(time.time() + ttl),
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signature = _b64encode(
        hmac.new(secret_key.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest()
    )
    return f"{payload}.{signature}"


def verify_stream_token(secret_key: str, token: str) -> tuple[int, str] | None:
    if not token:
        return None
    try:
        payload, signature = token.split(".", 1)
        expected = _b64encode(
            hmac.new(secret_key.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(signature, expected):
            return None
        data = json.loads(_b64decode(payload))
        if not isinstance(data, dict):
            return None
        uid = int(data["uid"])
        path = str(data["path"])
        expires = int(data["exp"])
        if expires < time.time():
            return None
        if not path or Path(path).is_absolute() or any(part in {"", ".", ".."} for part in Path(path).parts):
            return None
        return uid, path
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def _signed_stream_fields(
    state: AppState,
    user_id: int,
    relative_path: str,
) -> dict[str, object]:
    if not relative_path:
        return {"stream_path": "", "stream_token": "", "stream_url": ""}
    stream_path = stream_path_for_relative(relative_path)
    if not stream_path:
        return {"stream_path": "", "stream_token": "", "stream_url": ""}
    token = sign_stream_token(
        state.config.secret_key,
        user_id,
        relative_path,
        state.config.stream_token_ttl,
    )
    return {
        "stream_path": stream_path,
        "stream_token": token,
        "stream_url": f"{stream_path}?token={urllib.parse.quote(token, safe='')}",
    }


def _serialize_job(state: AppState, job: Job) -> dict[str, object]:
    payload = job.to_dict()
    signed = _signed_stream_fields(state, job.user_id, job.filename)
    payload["stream_path"] = signed["stream_path"]
    payload["stream_token"] = signed["stream_token"]
    payload["stream_url"] = signed["stream_url"]
    return payload


def _serialize_file(state: AppState, user_id: int, file: dict[str, object]) -> dict[str, object]:
    payload = dict(file)
    signed = _signed_stream_fields(state, user_id, str(payload["relative_path"]))
    payload.update(signed)
    return payload


def _file_response(candidate: Path, head: bool) -> Response:
    try:
        file = candidate.open("rb")
    except OSError:
        return _json_error("Not found", HTTPStatus.NOT_FOUND)

    with file:
        size = file.seek(0, 2)
        file.seek(0)
        range_header = request.headers.get("Range")
        start, end, partial = 0, size - 1, False
        if range_header:
            try:
                start, end = _parse_range(range_header, size)
            except ValueError:
                return _range_not_satisfiable(size)
            partial = True
        length = max(0, end - start + 1) if size > 0 else 0
        status = HTTPStatus.PARTIAL_CONTENT if partial else HTTPStatus.OK
        headers = {
            "Content-Type": _mime_type(candidate),
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, max-age=0, must-revalidate",
            "Content-Length": str(length),
        }
        if partial:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        if head or length <= 0:
            response = Response(status=status, headers=headers)
            response.headers["Content-Length"] = str(length)
            return response

        def generate():
            with candidate.open("rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        return Response(generate(), status=status, headers=headers)


def _range_not_satisfiable(size: int) -> Response:
    response = _json_error("Requested range not satisfiable", HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
    response.headers["Content-Range"] = f"bytes */{size}"
    return response


def _json_body() -> dict[str, object]:
    if not request.is_json:
        raise ValueError("Expected application/json")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object")
    return payload


def create_app(config: AppConfig, db: Database | None = None) -> tuple[Flask, AppState]:
    if not config.secret_key:
        raise ValueError("A non-empty secret_key is required")
    database = db or Database(config.data_dir / "ytmpv.sqlite")
    ensure_default_admin(database)
    state = AppState(config, database)
    state.app = None  # set below; helps tests access the Flask app
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 3_000_000
    app.json.ensure_ascii = False
    state.app = app

    @app.after_request
    def security_headers(response: Response) -> Response:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "img-src 'self' https://i.ytimg.com https://img.youtube.com data:; "
            "script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
            "frame-src https://www.youtube.com https://www.youtube-nocookie.com; "
            "base-uri 'none'; frame-ancestors 'none'",
        )
        if not request.path.startswith("/files/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.before_request
    def authenticate():
        g.user = None
        g.session = None
        g.session_token = None
        g.stream_user_id = None
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            session = lookup_session(state.db, token)
            if session:
                g.user = {
                    "id": int(session["user_id"]),
                    "username": str(session["username"]),
                    "is_admin": bool(session["is_admin"]),
                }
                g.session = session
                g.session_token = token

        path = request.path
        if path.startswith("/files/"):
            return None
        if path in {"/login", "/favicon.svg", "/api/auth/login"} or path.startswith("/static/"):
            return None
        if g.user is None:
            if path.startswith("/api/"):
                return _json_error("Authentication required", HTTPStatus.UNAUTHORIZED)
            return redirect("/login")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("Origin")
            if origin:
                parsed = urllib.parse.urlparse(origin)
                if parsed.netloc != request.host:
                    return _json_error("Cross-origin request rejected", HTTPStatus.FORBIDDEN)
            sent = request.headers.get("X-CSRF-Token", "")
            expected = str(g.session["csrf_token"])
            if not sent or not hmac.compare_digest(sent, expected):
                return _json_error("Invalid CSRF token", HTTPStatus.FORBIDDEN)
        return None

    def current_user_id() -> int:
        return int(g.user["id"])

    @app.get("/login")
    def login_page():
        return send_from_directory(STATIC_DIR, "login.html")

    @app.get("/favicon.svg")
    def favicon():
        return send_from_directory(STATIC_DIR, "favicon.svg", mimetype="image/svg+xml")

    @app.get("/static/<path:filename>")
    def static_files(filename: str):
        return send_from_directory(STATIC_DIR, filename)

    @app.get("/")
    def index_page():
        return send_from_directory(STATIC_DIR, "index.html")

    @app.get("/comments")
    def comments_page():
        return send_from_directory(STATIC_DIR, "comments.html")

    @app.get("/playlist")
    def playlist_page():
        return send_from_directory(STATIC_DIR, "playlist.html")

    @app.get("/downloads")
    def downloads_page():
        return send_from_directory(STATIC_DIR, "downloads.html")

    @app.get("/settings")
    def settings_page():
        return send_from_directory(STATIC_DIR, "settings.html")

    @app.get("/admin/users")
    def admin_users_page():
        if not g.user or not g.user.get("is_admin"):
            return redirect("/settings")
        return send_from_directory(STATIC_DIR, "admin-users.html")

    @app.post("/api/auth/login")
    def login():
        origin = request.headers.get("Origin")
        if origin:
            parsed = urllib.parse.urlparse(origin)
            if parsed.netloc != request.host:
                return _json_error("Cross-origin request rejected", HTTPStatus.FORBIDDEN)
        try:
            payload = _json_body()
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        username = str(payload.get("username", "")).strip()
        password = str(payload.get("password", ""))
        if not username or not password:
            return _json_error("Username and password are required", HTTPStatus.BAD_REQUEST)
        if not state.login_limiter.allowed(username):
            return _json_error("Too many login attempts; try again later", HTTPStatus.TOO_MANY_REQUESTS)
        with state.db.connection() as conn:
            row = conn.execute(
                "SELECT id, username, password_hash, is_admin, disabled_at FROM users WHERE username = ?",
                (username,),
            ).fetchone()
        if not row or row["disabled_at"] is not None or not verify_password(str(row["password_hash"]), password):
            state.login_limiter.failed(username)
            return _json_error("Invalid username or password", HTTPStatus.UNAUTHORIZED)
        state.login_limiter.succeeded(username)
        token, csrf = create_session(state.db, int(row["id"]), config.session_ttl)
        response = _json_response(
            {
                "user": {
                    "id": int(row["id"]),
                    "username": str(row["username"]),
                    "is_admin": bool(row["is_admin"]),
                }
            }
        )
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=config.session_ttl,
            httponly=True,
            secure=config.cookie_secure,
            samesite="Lax",
            path="/",
        )
        response.set_cookie(
            CSRF_COOKIE,
            csrf,
            max_age=config.session_ttl,
            httponly=False,
            secure=config.cookie_secure,
            samesite="Lax",
            path="/",
        )
        return response

    @app.post("/api/auth/logout")
    def logout():
        token = g.session_token or ""
        delete_session(state.db, token)
        response = _json_response({"ok": True})
        response.delete_cookie(SESSION_COOKIE, path="/")
        response.delete_cookie(CSRF_COOKIE, path="/")
        return response

    @app.get("/api/me")
    def me():
        uid = current_user_id()
        return _json_response(
            {
                "user": g.user,
                "auth": state.auth_for_user(uid).to_dict(),
            }
        )

    @app.get("/api/status")
    def status():
        return _json_response(state.status(g.user))

    def require_admin() -> Response | None:
        if not g.user or not g.user.get("is_admin"):
            return _json_error("Admin access required", HTTPStatus.FORBIDDEN)
        return None

    def user_payload(row: sqlite3.Row) -> dict[str, object]:
        return {
            "id": int(row["id"]),
            "username": str(row["username"]),
            "is_admin": bool(row["is_admin"]),
            "disabled": row["disabled_at"] is not None,
            "created_at": row["created_at"],
        }

    def fetch_user(user_id: int) -> sqlite3.Row | None:
        with state.db.connection() as conn:
            return conn.execute(
                "SELECT id, username, is_admin, disabled_at, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()

    @app.get("/api/admin/users")
    def admin_list_users():
        denied = require_admin()
        if denied is not None:
            return denied
        with state.db.connection() as conn:
            rows = conn.execute(
                "SELECT id, username, is_admin, disabled_at, created_at FROM users ORDER BY username COLLATE NOCASE"
            ).fetchall()
        return _json_response({"users": [user_payload(row) for row in rows]})

    @app.post("/api/admin/users")
    def admin_create_user():
        denied = require_admin()
        if denied is not None:
            return denied
        try:
            payload = _json_body()
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        try:
            username = validate_username(str(payload.get("username", "")))
            password = validate_password(str(payload.get("password", "")))
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        is_admin = bool(payload.get("is_admin", False))
        now = time.time()
        try:
            with state.db.transaction() as conn:
                conn.execute(
                    "INSERT INTO users (username, password_hash, is_admin, created_at) VALUES (?, ?, ?, ?)",
                    (username, hash_password(password), int(is_admin), now),
                )
                row = conn.execute(
                    "SELECT id, username, is_admin, disabled_at, created_at FROM users WHERE username = ?",
                    (username,),
                ).fetchone()
        except sqlite3.IntegrityError:
            return _json_error("Username already exists", HTTPStatus.CONFLICT)
        return _json_response({"user": user_payload(row)}, HTTPStatus.CREATED)

    @app.post("/api/admin/users/<int:user_id>/disable")
    def admin_disable_user(user_id: int):
        denied = require_admin()
        if denied is not None:
            return denied
        if user_id == current_user_id():
            return _json_error("You cannot disable your own account", HTTPStatus.BAD_REQUEST)
        now = time.time()
        with state.db.transaction() as conn:
            row = conn.execute(
                "SELECT id, username, is_admin, disabled_at, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            if not row:
                return _json_error("User not found", HTTPStatus.NOT_FOUND)
            if row["is_admin"] and row["disabled_at"] is None:
                remaining = conn.execute(
                    "SELECT COUNT(*) AS count FROM users WHERE is_admin = 1 AND disabled_at IS NULL AND id != ?",
                    (user_id,),
                ).fetchone()["count"]
                if int(remaining) == 0:
                    return _json_error("At least one enabled admin is required", HTTPStatus.BAD_REQUEST)
            conn.execute("UPDATE users SET disabled_at = ? WHERE id = ?", (now, user_id))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            row = conn.execute(
                "SELECT id, username, is_admin, disabled_at, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        return _json_response({"user": user_payload(row)})

    @app.post("/api/admin/users/<int:user_id>/enable")
    def admin_enable_user(user_id: int):
        denied = require_admin()
        if denied is not None:
            return denied
        with state.db.transaction() as conn:
            row = conn.execute(
                "SELECT id, username, is_admin, disabled_at, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            if not row:
                return _json_error("User not found", HTTPStatus.NOT_FOUND)
            conn.execute("UPDATE users SET disabled_at = NULL WHERE id = ?", (user_id,))
            row = conn.execute(
                "SELECT id, username, is_admin, disabled_at, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        return _json_response({"user": user_payload(row)})

    @app.post("/api/admin/users/<int:user_id>/password")
    def admin_reset_password(user_id: int):
        denied = require_admin()
        if denied is not None:
            return denied
        try:
            payload = _json_body()
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        try:
            password = validate_password(str(payload.get("password", "")))
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        with state.db.transaction() as conn:
            row = conn.execute(
                "SELECT id, username, is_admin, disabled_at, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            if not row:
                return _json_error("User not found", HTTPStatus.NOT_FOUND)
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (hash_password(password), user_id),
            )
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return _json_response(
            {
                "ok": True,
                "user": user_payload(row),
                "logged_out": user_id == current_user_id(),
            }
        )

    @app.get("/api/me/cookies")
    def get_cookies():
        return _json_response({"auth": state.auth_for_user(current_user_id()).to_dict()})

    @app.post("/api/me/cookies")
    @app.put("/api/me/cookies")
    def upload_cookies():
        try:
            payload = _json_body()
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        text = payload.get("cookies")
        if not isinstance(text, str):
            return _json_error("Invalid cookies file", HTTPStatus.BAD_REQUEST)
        try:
            write_cookie_file(state.config.data_dir, current_user_id(), text)
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        return _json_response({"auth": state.auth_for_user(current_user_id()).to_dict()})

    @app.delete("/api/me/cookies")
    def remove_cookies():
        delete_cookie_file(state.config.data_dir, current_user_id())
        return _json_response({"auth": state.auth_for_user(current_user_id()).to_dict()})

    @app.get("/api/feed")
    def feed():
        uid = current_user_id()
        feed_name = (request.args.get("feed") or "home").strip()
        if feed_name not in {"home", "subscriptions", "watch_later", "favorites", "search"}:
            return _json_error("Unknown feed", HTTPStatus.BAD_REQUEST)
        search_query = " ".join((request.args.get("q") or "").split())
        channel_id = (request.args.get("channel_id") or "").strip()
        if feed_name == "search" and not search_query:
            return _json_error("Search query is required", HTTPStatus.BAD_REQUEST)
        if len(search_query) > 200:
            return _json_error("Search query is too long", HTTPStatus.BAD_REQUEST)
        if channel_id:
            try:
                validate_channel_id(channel_id)
            except ValueError as exc:
                return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        try:
            limit = int(request.args.get("limit") or state.config.feed_limit)
        except ValueError:
            limit = state.config.feed_limit
        limit = max(1, min(limit, 100))
        try:
            offset = int(request.args.get("offset") or "0")
        except ValueError:
            offset = 0
        offset = max(0, min(offset, 100_000))
        force = (request.args.get("refresh") or "0") in {"1", "true", "yes"}
        try:
            result = state.feeds.get(uid, feed_name, limit, force, search_query, channel_id, offset)
        except YtdlpError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_GATEWAY)
        payload = result.to_dict()
        payload["auth"] = state.auth_for_user(uid).to_dict()
        return _json_response(payload)

    @app.get("/api/subscriptions")
    def subscriptions():
        uid = current_user_id()
        force = (request.args.get("refresh") or "0") in {"1", "true", "yes"}
        try:
            result = state.subscriptions.get(uid, force)
        except YtdlpError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_GATEWAY)
        return _json_response(result.to_dict())

    @app.get("/api/channel/playlists")
    def channel_playlists():
        uid = current_user_id()
        channel_id = (request.args.get("channel_id") or "").strip()
        try:
            validate_channel_id(channel_id)
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        try:
            result = state.ytdlp_for_user(uid).fetch_channel_playlists(channel_id)
        except YtdlpError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_GATEWAY)
        return _json_response(result.to_dict())

    @app.get("/api/playlist")
    def playlist():
        uid = current_user_id()
        playlist_id = (request.args.get("list") or "").strip()
        try:
            validate_playlist_list_id(playlist_id)
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        try:
            limit = int(request.args.get("limit") or "50")
        except ValueError:
            limit = 50
        limit = max(1, min(limit, 100))
        try:
            offset = int(request.args.get("offset") or "0")
        except ValueError:
            offset = 0
        offset = max(0, min(offset, 100_000))
        try:
            result = state.ytdlp_for_user(uid).fetch_playlist_videos(playlist_id, limit, offset)
        except YtdlpError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_GATEWAY)
        payload = result.to_dict()
        payload["playlist_id"] = playlist_id
        return _json_response(payload)

    @app.get("/api/comments")
    def comments():
        uid = current_user_id()
        video_id = (request.args.get("video_id") or "").strip()
        try:
            validate_video_id(video_id)
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        try:
            limit = int(request.args.get("limit") or "300")
        except ValueError:
            limit = 300
        limit = max(1, min(limit, 1000))
        force = (request.args.get("refresh") or "0") in {"1", "true", "yes"}
        try:
            result = state.comments.get(uid, video_id, limit, force)
        except YtdlpError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_GATEWAY)
        return _json_response(result.to_dict())

    @app.get("/api/jobs")
    def jobs():
        uid = current_user_id()
        rows = [_serialize_job(state, job) for job in state.downloads.list(uid)]
        return _json_response(
            {
                "jobs": rows,
                "active": state.downloads.active_count(uid),
            }
        )

    @app.post("/api/download")
    def download():
        try:
            payload = _json_body()
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        try:
            job = state.downloads.create(
                current_user_id(),
                str(payload.get("video_id", "")),
                str(payload.get("title", "")),
                str(payload.get("channel", "")),
                str(payload.get("thumbnail", "")),
                str(payload.get("quality", "best")),
            )
        except (ValueError, YtdlpError) as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        return _json_response({"job": _serialize_job(state, job)}, HTTPStatus.CREATED)

    @app.post("/api/download_playlist")
    def download_playlist():
        try:
            payload = _json_body()
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        try:
            job = state.downloads.create_playlist(
                current_user_id(),
                str(payload.get("playlist_id", "")),
                str(payload.get("title", "")),
                str(payload.get("channel", "")),
                str(payload.get("quality", "best")),
            )
        except (ValueError, YtdlpError) as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        return _json_response({"job": _serialize_job(state, job)}, HTTPStatus.CREATED)

    @app.post("/api/downloads/clear")
    def clear_downloads():
        state.downloads.clear_finished(current_user_id())
        return _json_response({"ok": True})

    @app.post("/api/jobs/<job_id>/cancel")
    def cancel_job(job_id: str):
        if not JOB_ID_RE.fullmatch(job_id):
            return _json_error("Download not found", HTTPStatus.NOT_FOUND)
        try:
            job = state.downloads.cancel(current_user_id(), job_id)
        except KeyError:
            return _json_error("Download not found", HTTPStatus.NOT_FOUND)
        return _json_response({"job": _serialize_job(state, job)})

    @app.get("/api/files")
    def files():
        uid = current_user_id()
        raw_files = state.list_downloads(uid)
        files_payload = [_serialize_file(state, uid, item) for item in raw_files]
        return _json_response(
            {
                "files": files_payload,
                "count": len(files_payload),
                "total_size": sum(int(item["size"]) for item in files_payload),
            }
        )

    @app.post("/api/files/delete")
    def delete_file():
        try:
            payload = _json_body()
        except ValueError as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        target = payload.get("path")
        if not isinstance(target, str):
            return _json_error("Invalid file path", HTTPStatus.BAD_REQUEST)
        try:
            result = state.delete_download(current_user_id(), target)
        except FileNotFoundError:
            return _json_error("File not found", HTTPStatus.NOT_FOUND)
        except (ValueError, OSError) as exc:
            return _json_error(str(exc), HTTPStatus.BAD_REQUEST)
        return _json_response(result)

    @app.route("/files/<path:raw_path>", methods=["GET", "HEAD"])
    def serve_download(raw_path: str):
        expected_relative: str | None = None
        if g.user is not None:
            user_id = current_user_id()
        else:
            verified = verify_stream_token(config.secret_key, request.args.get("token", ""))
            if verified is None:
                return _json_error("Not found", HTTPStatus.NOT_FOUND)
            user_id, expected_relative = verified
        root = state._download_root(user_id)
        candidate = _resolve_download_path(root, raw_path)
        if candidate is None or not candidate.is_file():
            return _json_error("Not found", HTTPStatus.NOT_FOUND)
        relative = candidate.relative_to(root).as_posix()
        if expected_relative is not None and relative != expected_relative:
            return _json_error("Not found", HTTPStatus.NOT_FOUND)
        return _file_response(candidate, head=request.method == "HEAD")

    @app.errorhandler(413)
    def too_large(_error):
        return _json_error("Request body too large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)

    @app.errorhandler(HTTPException)
    def http_error(error: HTTPException):
        if request.path.startswith(("/api/", "/files/")):
            return _json_error(error.description or error.name, error.code or 500)
        return error

    return app, state


def build_server(config: AppConfig, db: Database | None = None):
    from werkzeug.serving import make_server

    app, state = create_app(config, db)
    server = make_server(config.host, config.port, app, threaded=True)
    if not hasattr(server, "server_address"):
        server.server_address = (server.host, server.port)
    return server, state
