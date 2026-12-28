from __future__ import annotations

import argparse
import getpass
import os
import re
import secrets
import signal
import sys
import threading
import time
from pathlib import Path

from . import __version__
from .auth import (
    delete_cookie_file,
    hash_password,
    user_cookie_path,
    write_cookie_file,
)
from .db import Database
from .downloads import DownloadWorker
from .server import AppConfig, create_app
from .ytdlp import Ytdlp

USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _default_data_dir() -> Path:
    return Path(os.environ.get("YTMPV_DATA_DIR", str(Path.home() / ".local" / "share" / "ytmpv"))).expanduser()


def _default_download_dir() -> Path:
    return Path(os.environ.get("YTMPV_DOWNLOAD_DIR", str(Path.home() / "Downloads" / "ytmpv"))).expanduser()


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data-dir", default=str(_default_data_dir()), help="Persistent app data directory")
    parser.add_argument("--download-dir", default=str(_default_download_dir()), help="Base downloads directory")
    parser.add_argument(
        "--yt-dlp",
        default=os.environ.get("YTMPV_YTDLP", "yt-dlp"),
        help="yt-dlp executable (default: yt-dlp)",
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments:
        arguments = ["serve"]
    elif arguments[0] not in {"serve", "worker", "user", "--version", "--help", "-h"} and arguments[0].startswith("-"):
        arguments = ["serve", *arguments]

    parser = argparse.ArgumentParser(
        prog="ytmpv",
        description="Self-hosted YouTube feed, download, and streaming app.",
    )
    parser.add_argument("--version", action="version", version=f"ytmpv {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser("serve", help="Run the web server")
    _add_common_args(serve_parser)
    serve_parser.add_argument(
        "--host",
        default=os.environ.get("YTMPV_HOST", "127.0.0.1"),
        help="Bind address (default: 127.0.0.1)",
    )
    serve_parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("YTMPV_PORT", "8765")),
        help="HTTP port (default: 8765)",
    )
    serve_parser.add_argument(
        "--feed-limit",
        type=int,
        default=int(os.environ.get("YTMPV_FEED_LIMIT", "50")),
        help="Maximum videos per feed (default: 50)",
    )
    serve_parser.add_argument(
        "--no-secure-cookies",
        action="store_true",
        help="Allow session cookies over plain HTTP (local development only)",
    )

    worker_parser = subparsers.add_parser("worker", help="Run the download worker")
    _add_common_args(worker_parser)
    worker_parser.add_argument(
        "--max-workers",
        type=int,
        default=int(os.environ.get("YTMPV_WORKERS", "2")),
        help="Maximum concurrent downloads (default: 2)",
    )
    worker_parser.add_argument(
        "--poll-interval",
        type=float,
        default=0.5,
        help="Queue poll interval in seconds (default: 0.5)",
    )

    user_parser = subparsers.add_parser("user", help="Manage local accounts")
    _add_common_args(user_parser)
    user_parser.add_argument(
        "action",
        choices=["add", "set-password", "list", "disable", "enable", "import-cookies"],
    )
    user_parser.add_argument("username", nargs="?")
    user_parser.add_argument("file", nargs="?")
    user_parser.add_argument("--admin", action="store_true", help="Grant admin access (for add)")
    user_parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the password from stdin instead of prompting",
    )

    return parser.parse_args(arguments)


def _db(args: argparse.Namespace) -> Database:
    return Database(Path(args.data_dir).expanduser() / "ytmpv.sqlite")


def _load_secret_key(data_dir: Path) -> str:
    configured = os.environ.get("YTMPV_SECRET_KEY", "").strip()
    if configured:
        return configured
    path = data_dir / "secret_key"
    if path.is_file():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    value = secrets.token_urlsafe(48)
    path.write_text(value + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return value


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        password = sys.stdin.readline().rstrip("\n")
    elif sys.stdin.isatty():
        password = getpass.getpass("Password: ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            raise ValueError("Passwords do not match")
    else:
        password = sys.stdin.readline().rstrip("\n")
    if not password:
        raise ValueError("Password must not be empty")
    return password


def _find_user(db: Database, username: str):
    with db.connection() as conn:
        return conn.execute(
            "SELECT id, username, is_admin, disabled_at FROM users WHERE username = ?",
            (username,),
        ).fetchone()


def run_serve(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = _db(args)
    secret_key = _load_secret_key(data_dir)
    config = AppConfig(
        host=args.host,
        port=args.port,
        download_dir=Path(args.download_dir).expanduser(),
        data_dir=data_dir,
        ytdlp_bin=args.yt_dlp,
        feed_limit=max(1, min(args.feed_limit, 100)),
        secret_key=secret_key,
        cookie_secure=not args.no_secure_cookies,
    )
    try:
        app, _state = create_app(config, db)
    except Exception as exc:
        print(f"ytmpv: could not initialize app: {exc}", file=sys.stderr)
        return 1
    host = config.host
    if host not in {"127.0.0.1", "::1", "localhost"}:
        print("ytmpv: warning: the server is reachable beyond localhost", file=sys.stderr)
    print(f"ytmpv {__version__}")
    print(f"  http://{host}:{config.port}/")
    print(f"  data: {data_dir}")
    print(f"  downloads: {config.download_dir}")
    try:
        from waitress import serve

        serve(
            app,
            host=config.host,
            port=config.port,
            threads=8,
            ident="ytmpv",
        )
    except KeyboardInterrupt:
        print("\nStopping ytmpv.")
    return 0


def run_worker(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = _db(args)
    worker = DownloadWorker(
        db,
        data_dir,
        Path(args.download_dir).expanduser(),
        ytdlp_bin=args.yt_dlp,
        max_workers=args.max_workers,
        poll_interval=args.poll_interval,
    )
    stop = threading.Event()

    def handle_signal(_signum, _frame):
        stop.set()
        worker.stop()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    print(f"ytmpv worker started (data={data_dir}, workers={worker.max_workers})", flush=True)
    worker.run_forever(stop)
    return 0


def run_user(args: argparse.Namespace) -> int:
    db = _db(args)
    action = args.action
    if action == "list":
        with db.connection() as conn:
            rows = conn.execute(
                "SELECT id, username, is_admin, disabled_at, created_at FROM users ORDER BY username"
            ).fetchall()
        for row in rows:
            flags = []
            if row["is_admin"]:
                flags.append("admin")
            if row["disabled_at"] is not None:
                flags.append("disabled")
            suffix = f" [{', '.join(flags)}]" if flags else ""
            print(f"{row['id']}\t{row['username']}{suffix}")
        return 0

    username = (args.username or "").strip()
    if not username or not USERNAME_RE.fullmatch(username):
        print("ytmpv: invalid username", file=sys.stderr)
        return 1

    if action == "add":
        if _find_user(db, username):
            print(f"ytmpv: user already exists: {username}", file=sys.stderr)
            return 1
        try:
            password = _read_password(args.password_stdin)
        except ValueError as exc:
            print(f"ytmpv: {exc}", file=sys.stderr)
            return 1
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO users (username, password_hash, is_admin, created_at) VALUES (?, ?, ?, ?)",
                (username, hash_password(password), int(args.admin), time.time()),
            )
        print(f"Created user {username}{' (admin)' if args.admin else ''}")
        return 0

    user = _find_user(db, username)
    if not user:
        print(f"ytmpv: user not found: {username}", file=sys.stderr)
        return 1
    user_id = int(user["id"])

    if action == "set-password":
        try:
            password = _read_password(args.password_stdin)
        except ValueError as exc:
            print(f"ytmpv: {exc}", file=sys.stderr)
            return 1
        with db.transaction() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (hash_password(password), user_id),
            )
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        print(f"Updated password for {username}")
        return 0

    if action in {"disable", "enable"}:
        disabled = time.time() if action == "disable" else None
        with db.transaction() as conn:
            conn.execute("UPDATE users SET disabled_at = ? WHERE id = ?", (disabled, user_id))
            if action == "disable":
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        print(f"{'Disabled' if action == 'disable' else 'Enabled'} user {username}")
        return 0

    if action == "import-cookies":
        if not args.file:
            print("ytmpv: import-cookies requires USERNAME FILE", file=sys.stderr)
            return 1
        source = Path(args.file).expanduser()
        try:
            text = source.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"ytmpv: could not read cookie file: {exc}", file=sys.stderr)
            return 1
        try:
            write_cookie_file(Path(args.data_dir).expanduser(), user_id, text)
        except ValueError as exc:
            print(f"ytmpv: {exc}", file=sys.stderr)
            return 1
        print(f"Imported cookies for {username} to {user_cookie_path(Path(args.data_dir).expanduser(), user_id).name}")
        return 0
    return 1


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "serve":
        return run_serve(args)
    if args.command == "worker":
        return run_worker(args)
    if args.command == "user":
        return run_user(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
