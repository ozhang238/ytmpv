#!/usr/bin/env python3
from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_BASE_URL_FILE = "/run/secrets/rendered/ytmpv-base-url"
BASE_URL_FILE_ENV = "YTMPV_BASE_URL_FILE"
SUBSCRIPTIONS_URL = "https://www.youtube.com/feed/subscriptions"


def fail(message: str) -> int:
    print(f"ytmpv_sync: {message}", file=sys.stderr)
    return 1


def base_url_file() -> Path:
    return Path(os.environ.get(BASE_URL_FILE_ENV, DEFAULT_BASE_URL_FILE))


def load_base_url(override: str | None) -> str:
    if override:
        raw = override
    else:
        try:
            raw = base_url_file().read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ValueError(f"could not read ytmpv base URL: {exc}") from exc
    parsed = urllib.parse.urlparse(raw)
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.path not in ("", "/")
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("invalid ytmpv base URL (expected an https origin)")
    return raw.rstrip("/")


def discover_zen_profile() -> Path:
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    zen_dir = config_home / "zen"
    profiles_ini = zen_dir / "profiles.ini"
    if not profiles_ini.is_file():
        raise ValueError(f"Zen profile config not found at {profiles_ini}")
    profile = ""
    for line in profiles_ini.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("Path="):
            profile = line.split("=", 1)[1].strip()
            break
    if not profile:
        raise ValueError(f"could not find a profile in {profiles_ini}")
    path = Path(profile)
    if not path.is_absolute():
        path = zen_dir / path
    if not (path / "cookies.sqlite").is_file():
        raise ValueError(f"Zen cookies database not found in {path}")
    return path


def export_browser_cookies(profile: Path) -> str:
    with tempfile.TemporaryDirectory(prefix="ytmpv-sync.") as tmp:
        cookie_file = Path(tmp) / "cookies.txt"
        command = [
            "yt-dlp",
            "--no-colors",
            "--cookies-from-browser",
            f"firefox:{profile}",
            "--cookies",
            str(cookie_file),
            "--simulate",
            "--flat-playlist",
            "--playlist-end",
            "1",
            SUBSCRIPTIONS_URL,
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError(f"could not run yt-dlp: {exc}") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            message = detail[-1] if detail else f"yt-dlp exited with {result.returncode}"
            raise ValueError(message[:500])
        try:
            text = cookie_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"yt-dlp did not produce a cookie file: {exc}") from exc
        if "youtube.com" not in text:
            raise ValueError("yt-dlp did not produce YouTube cookies; is the browser signed in?")
        return text


def open_authenticated(
    base_url: str,
    username: str,
    password: str,
) -> tuple[urllib.request.OpenerDirector, http.cookiejar.CookieJar]:
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    request = urllib.request.Request(
        f"{base_url}/api/auth/login",
        data=json.dumps({"username": username, "password": password}).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with opener.open(request, timeout=20) as response:
            if response.status != 200:
                raise ValueError(f"ytmpv login failed ({response.status})")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            message = payload.get("error", f"ytmpv login failed ({exc.code})")
        except Exception:
            message = f"ytmpv login failed ({exc.code})"
        finally:
            exc.close()
        raise ValueError(message) from exc
    except OSError as exc:
        raise ValueError(f"could not reach ytmpv: {exc}") from exc
    return opener, jar


def upload_cookies(
    opener: urllib.request.OpenerDirector,
    jar: http.cookiejar.CookieJar,
    base_url: str,
    cookie_text: str,
) -> None:
    csrf = next((cookie.value for cookie in jar if cookie.name == "ytmpv_csrf"), "")
    if not csrf:
        raise ValueError("ytmpv did not return a CSRF cookie")
    request = urllib.request.Request(
        f"{base_url}/api/me/cookies",
        data=json.dumps({"cookies": cookie_text}).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-CSRF-Token": csrf,
        },
    )
    try:
        with opener.open(request, timeout=20) as response:
            if response.status != 200:
                raise ValueError(f"cookie upload failed ({response.status})")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            message = payload.get("error", f"cookie upload failed ({exc.code})")
        except Exception:
            message = f"cookie upload failed ({exc.code})"
        finally:
            exc.close()
        raise ValueError(message) from exc
    except OSError as exc:
        raise ValueError(f"could not upload cookies: {exc}") from exc


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ytmpv_sync",
        description="Read YouTube cookies from the local Zen profile and upload them to ytmpv.",
    )
    parser.add_argument("--profile", help="Zen/Firefox profile directory (default: auto-detect)")
    parser.add_argument("--url", help="ytmpv base URL (default: runtime Tailscale base URL)")
    parser.add_argument("--username", help="ytmpv username (default: prompt)")
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the ytmpv password from stdin instead of prompting",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    os.umask(0o077)
    args = parse_args(argv)
    try:
        base_url = load_base_url(args.url)
        profile = Path(args.profile).expanduser() if args.profile else discover_zen_profile()
        cookie_text = export_browser_cookies(profile)
        username = (args.username or input("ytmpv username: ")).strip()
        if not username:
            raise ValueError("username is required")
        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\n")
        else:
            password = getpass.getpass("ytmpv password: ")
        opener, jar = open_authenticated(base_url, username, password)
        upload_cookies(opener, jar, base_url, cookie_text)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        return 130
    except ValueError as exc:
        return fail(str(exc))
    print(f"Updated YouTube cookies for {username}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
