from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__
from .auth import discover_auth
from .server import AppConfig, build_server
from .ytdlp import Ytdlp


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ytmpv",
        description="A server-side YouTube home and subscriptions grid with yt-dlp downloads.",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("YTMPV_HOST", "127.0.0.1"),
        help="Bind address (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("YTMPV_PORT", "8765")),
        help="HTTP port (default: 8765)",
    )
    parser.add_argument(
        "--download-dir",
        default=os.environ.get("YTMPV_DOWNLOAD_DIR", str(Path.home() / "Downloads" / "ytmpv")),
        help="Directory for downloads (default: ~/Downloads/ytmpv)",
    )
    parser.add_argument(
        "--cookies",
        default=None,
        help="Netscape cookies.txt file",
    )
    parser.add_argument(
        "--yt-dlp",
        default=os.environ.get("YTMPV_YTDLP", "yt-dlp"),
        help="yt-dlp executable (default: yt-dlp)",
    )
    parser.add_argument(
        "--feed-limit",
        type=int,
        default=int(os.environ.get("YTMPV_FEED_LIMIT", "50")),
        help="Maximum videos per feed (default: 50)",
    )
    parser.add_argument("--version", action="version", version=f"ytmpv {__version__}")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    ytdlp = Ytdlp(args.yt_dlp)
    if not ytdlp.available():
        print(f"ytmpv: yt-dlp not found: {args.yt_dlp}", file=sys.stderr)
        print("Install yt-dlp or pass --yt-dlp /path/to/yt-dlp", file=sys.stderr)
        return 1

    try:
        auth = discover_auth(cookies_file=args.cookies)
    except FileNotFoundError as exc:
        print(f"ytmpv: {exc}", file=sys.stderr)
        return 1

    if not auth.configured:
        print("ytmpv: warning: no cookie file found; feeds may be empty.", file=sys.stderr)
        print(
            "Pass --cookies /path/to/cookies.txt or set YTMPV_COOKIES.",
            file=sys.stderr,
        )

    config = AppConfig(
        host=args.host,
        port=args.port,
        download_dir=Path(args.download_dir).expanduser(),
        ytdlp_bin=args.yt_dlp,
        feed_limit=max(1, min(args.feed_limit, 100)),
    )

    try:
        server, state = build_server(config, auth)
    except OSError as exc:
        print(f"ytmpv: could not listen on {config.host}:{config.port}: {exc}", file=sys.stderr)
        return 1

    host, port = server.server_address[:2]
    display_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    url = f"http://{display_host}:{port}/"
    print(f"ytmpv {__version__}")
    print(f"  {url}")
    print(f"  cookies: {auth.label}")
    print(f"  downloads: {config.download_dir}")
    if host not in {"127.0.0.1", "::1", "localhost"}:
        print("  warning: the server is reachable beyond localhost", file=sys.stderr)

    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nStopping ytmpv.")
    finally:
        server.shutdown()
        server.server_close()
        state.downloads.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
