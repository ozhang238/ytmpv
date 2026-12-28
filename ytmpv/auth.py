from __future__ import annotations

import hashlib
import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from .db import Database


@dataclass(frozen=True)
class AuthSource:
    kind: str
    value: str
    label: str

    @property
    def configured(self) -> bool:
        return self.kind == "cookies"

    def ytdlp_args(self) -> list[str]:
        if self.kind == "cookies":
            return ["--cookies", self.value]
        return []

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "label": self.label,
            "configured": self.configured,
            # Never expose the server-side cookie file path to clients.
            "value": "",
        }


NO_AUTH = AuthSource("none", "", "No cookie file found")


def discover_auth(
    cookies_file: str | None = None,
    home: Path | None = None,
) -> AuthSource:
    if cookies_file:
        path = Path(cookies_file).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Cookie file not found: {path}")
        return AuthSource("cookies", str(path), f"Cookie file · {path.name}")

    env_cookies = os.environ.get("YTMPV_COOKIES", "").strip()
    if env_cookies:
        path = Path(env_cookies).expanduser()
        if path.is_file():
            return AuthSource("cookies", str(path), f"Cookie file · {path.name}")

    home = home or Path.home()
    for config_cookie in (
        home / ".config" / "ytmpv" / "cookies.txt",
        home / ".local" / "share" / "ytmpv" / "cookies.txt",
    ):
        if config_cookie.is_file():
            return AuthSource(
                "cookies", str(config_cookie), f"Cookie file · {config_cookie.name}"
            )

    return NO_AUTH


SESSION_COOKIE = "ytmpv_session"
CSRF_COOKIE = "ytmpv_csrf"
SESSION_TTL = 30 * 24 * 3600
MAX_COOKIE_FILE_BYTES = 2_000_000
USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
MIN_PASSWORD_LENGTH = 8
DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "admin"

_hasher = PasswordHasher()


def validate_username(username: str) -> str:
    username = (username or "").strip()
    if not USERNAME_RE.fullmatch(username):
        raise ValueError("Username must be 1-64 characters: letters, digits, dot, underscore, hyphen")
    return username


def validate_password(password: str) -> str:
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
    return password


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("Password must not be empty")
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (InvalidHashError, VerificationError, VerifyMismatchError):
        return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(
    db: Database,
    user_id: int,
    ttl: int = SESSION_TTL,
) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    now = time.time()
    with db.transaction() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        conn.execute(
            """
            INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (hash_token(token), user_id, csrf, now, now + ttl),
        )
    return token, csrf


def lookup_session(db: Database, token: str) -> dict[str, object] | None:
    if not token:
        return None
    now = time.time()
    with db.connection() as conn:
        row = conn.execute(
            """
            SELECT s.token_hash, s.user_id, s.csrf_token, s.created_at, s.expires_at,
                   u.username, u.is_admin, u.disabled_at
            FROM sessions AS s
            JOIN users AS u ON u.id = s.user_id
            WHERE s.token_hash = ? AND s.expires_at > ? AND u.disabled_at IS NULL
            """,
            (hash_token(token), now),
        ).fetchone()
    return dict(row) if row else None


def delete_session(db: Database, token: str) -> None:
    if not token:
        return
    with db.transaction() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))


def ensure_default_admin(db: Database) -> bool:
    """Seed admin/admin on a brand-new database; never touch existing user tables."""
    with db.transaction() as conn:
        count = conn.execute("SELECT COUNT(*) AS count FROM users").fetchone()["count"]
        if int(count) != 0:
            return False
        conn.execute(
            "INSERT INTO users (username, password_hash, is_admin, created_at) VALUES (?, ?, 1, ?)",
            (DEFAULT_ADMIN_USERNAME, hash_password(DEFAULT_ADMIN_PASSWORD), time.time()),
        )
    return True


def user_cookie_path(data_dir: Path, user_id: int) -> Path:
    return Path(data_dir).expanduser() / "users" / str(int(user_id)) / "cookies.txt"


def user_auth(data_dir: Path, user_id: int) -> AuthSource:
    path = user_cookie_path(data_dir, user_id)
    if path.is_file():
        return AuthSource("cookies", str(path), f"Cookie file · {path.name}")
    return NO_AUTH


def validate_cookie_text(text: str) -> bool:
    if not text or len(text.encode("utf-8")) > MAX_COOKIE_FILE_BYTES:
        return False
    lines = text.splitlines()
    saw_header = any(
        line.startswith("# Netscape HTTP Cookie File")
        or line.startswith("# HTTP Cookie File")
        for line in lines[:10]
    )
    if not saw_header:
        return False
    saw_cookie = False
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        fields = line.split("	")
        if len(fields) < 7:
            continue
        domain = fields[0].lower().lstrip(".")
        if domain == "youtube.com" or domain.endswith(".youtube.com"):
            saw_cookie = True
            break
    return saw_cookie


def write_cookie_file(data_dir: Path, user_id: int, text: str) -> None:
    if not validate_cookie_text(text):
        raise ValueError("Invalid or empty Netscape cookies.txt file")
    path = user_cookie_path(data_dir, user_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.parent / f".cookies.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def delete_cookie_file(data_dir: Path, user_id: int) -> None:
    path = user_cookie_path(data_dir, user_id)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
