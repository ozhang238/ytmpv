#!/usr/bin/env python3
from __future__ import annotations

import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

DEFAULT_BASE_URL_FILE = "/run/secrets/rendered/ytmpv-base-url"
BASE_URL_FILE_ENV = "YTMPV_BASE_URL_FILE"
MAX_TITLE = 300
PLAYERS = {"mpv", "vlc"}


def fail(message: str) -> int:
    print(f"ytmpv-player: {message}", file=sys.stderr)
    return 2


def base_url_file() -> Path:
    return Path(os.environ.get(BASE_URL_FILE_ENV, DEFAULT_BASE_URL_FILE))


def load_base_url() -> str:
    try:
        base_url = base_url_file().read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ValueError("could not read ytmpv base URL") from exc
    parsed = urllib.parse.urlparse(base_url)
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.path not in ("", "/")
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("invalid ytmpv base URL")
    return base_url.rstrip("/")


def build_stream_url(raw_url: str) -> tuple[str, str, str]:
    parsed = urllib.parse.urlparse(raw_url)
    if parsed.scheme != "ytmpv":
        raise ValueError("unsupported scheme")
    if parsed.netloc != "play" or parsed.path not in ("", "/"):
        raise ValueError("unsupported action")
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    paths = query.get("path") or []
    if len(paths) != 1:
        raise ValueError("missing path")
    raw_path = paths[0]
    if not raw_path.startswith("/files/") or len(raw_path) > 4096:
        raise ValueError("path must be under /files/")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path):
        raise ValueError("invalid path")
    decoded = urllib.parse.unquote(raw_path, errors="strict")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
        raise ValueError("invalid path")
    if "\\" in decoded or "\x00" in decoded:
        raise ValueError("invalid path")
    if not decoded.startswith("/files/"):
        raise ValueError("path must be under /files/")
    parts = decoded.split("/")[2:]
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError("invalid path segments")
    encoded = "/".join(urllib.parse.quote(part, safe="") for part in parts)
    tokens = query.get("token") or []
    if len(tokens) > 1:
        raise ValueError("invalid token")
    token = tokens[0] if tokens else ""
    if token and not re.fullmatch(r"[A-Za-z0-9._~-]+", token):
        raise ValueError("invalid token")
    players = query.get("player") or []
    if len(players) > 1:
        raise ValueError("invalid player")
    player = players[0].lower() if players else "mpv"
    if player not in PLAYERS:
        raise ValueError("unsupported player")
    base_url = load_base_url()
    stream_url = f"{base_url}/files/{encoded}"
    if token:
        stream_url = f"{stream_url}?token={urllib.parse.quote(token, safe='')}"
    titles = query.get("title") or [""]
    title = titles[0] if len(titles) == 1 else ""
    title = "".join(ch for ch in title if ord(ch) >= 32 and ord(ch) != 127)[:MAX_TITLE]
    return stream_url, title, player


def main(argv: list[str]) -> int:
    urls = [arg for arg in argv if arg.strip()]
    if len(urls) != 1:
        return fail("expected one ytmpv:// URL")
    try:
        stream_url, title, player = build_stream_url(urls[0])
    except (ValueError, UnicodeDecodeError) as exc:
        return fail(str(exc))
    if player == "vlc":
        command = ["vlc", "--no-video-title-show"]
    else:
        command = ["mpv", "--no-terminal", "--force-window=yes"]
        if title:
            command.append(f"--force-media-title={title}")
    command.append(stream_url)
    try:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        return fail(f"could not launch {player}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
