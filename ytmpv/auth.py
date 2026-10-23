from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AuthSource:
    kind: str
    value: str
    label: str

    @property
    def configured(self) -> bool:
        return self.kind in {"browser", "cookies"}

    def ytdlp_args(self) -> list[str]:
        if self.kind == "browser":
            return ["--cookies-from-browser", self.value]
        if self.kind == "cookies":
            return ["--cookies", self.value]
        return []

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "label": self.label,
            "configured": self.configured,
            "value": self.value if self.kind != "cookies" else "",
        }


NO_AUTH = AuthSource("none", "", "No browser cookies found")


def _sqlite_has_youtube(cookie_db: Path, table: str, host_column: str) -> bool:
    try:
        uri = f"file:{cookie_db.resolve()}?mode=ro&immutable=1"
        connection = sqlite3.connect(uri, uri=True, timeout=1)
        try:
            with connection:
                row = connection.execute(
                    f"SELECT 1 FROM {table} "
                    f"WHERE {host_column} LIKE '%youtube.com' "
                    f"OR {host_column} LIKE '%google.com' LIMIT 1"
                ).fetchone()
        finally:
            connection.close()
        return row is not None
    except (sqlite3.Error, OSError):
        return False


def _firefox_candidates(home: Path) -> list[tuple[float, AuthSource]]:
    bases = [
        (home / ".mozilla" / "firefox", "Firefox"),
        (home / ".config" / "zen", "Zen"),
        (home / ".config" / "librewolf", "LibreWolf"),
        (home / ".config" / "waterfox", "Waterfox"),
        (home / ".var" / "app" / "org.mozilla.firefox" / ".mozilla" / "firefox", "Firefox"),
        (home / ".var" / "app" / "io.github.zen_browser.zen" / ".zen", "Zen"),
    ]
    found: list[tuple[float, AuthSource]] = []
    for base, browser_label in bases:
        if not base.is_dir():
            continue
        try:
            profiles = list(base.iterdir())
        except OSError:
            continue
        for profile in profiles:
            cookie_db = profile / "cookies.sqlite"
            if not cookie_db.is_file():
                continue
            try:
                mtime = cookie_db.stat().st_mtime
            except OSError:
                continue
            source = AuthSource(
                "browser",
                f"firefox:{profile}",
                f"{browser_label} · {profile.name}",
            )
            has_youtube = _sqlite_has_youtube(cookie_db, "moz_cookies", "host")
            found.append((mtime + (10**9 if has_youtube else 0), source))
    return found


def _chromium_candidates(home: Path) -> list[tuple[float, AuthSource]]:
    bases = [
        (home / ".config" / "chromium", "Chromium"),
        (home / ".config" / "google-chrome", "Chrome"),
        (home / ".config" / "google-chrome-beta", "Chrome Beta"),
        (home / ".config" / "brave-browser", "Brave"),
        (home / ".config" / "microsoft-edge", "Edge"),
        (home / ".config" / "vivaldi", "Vivaldi"),
        (home / ".var" / "app" / "com.google.Chrome" / "config" / "google-chrome", "Chrome"),
        (home / ".var" / "app" / "org.chromium.Chromium" / "config" / "chromium", "Chromium"),
        (home / ".var" / "app" / "com.brave.Browser" / "config" / "BraveSoftware" / "Brave-Browser", "Brave"),
    ]
    found: list[tuple[float, AuthSource]] = []
    for base, browser_label in bases:
        if not base.is_dir():
            continue
        try:
            profiles = list(base.iterdir())
        except OSError:
            continue
        for profile in profiles:
            if profile.name in {"Crashpad", "ShaderCache", "GrShaderCache", "System Profile"}:
                continue
            cookie_db = profile / "Cookies"
            if not cookie_db.is_file():
                cookie_db = profile / "Network" / "Cookies"
            if not cookie_db.is_file():
                continue
            try:
                mtime = cookie_db.stat().st_mtime
            except OSError:
                continue
            source = AuthSource(
                "browser",
                f"chromium:{profile}",
                f"{browser_label} · {profile.name}",
            )
            has_youtube = _sqlite_has_youtube(cookie_db, "cookies", "host_key")
            found.append((mtime + (10**9 if has_youtube else 0), source))
    return found


def discover_auth(
    browser: str | None = None,
    cookies_file: str | None = None,
    home: Path | None = None,
) -> AuthSource:
    if cookies_file:
        path = Path(cookies_file).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Cookie file not found: {path}")
        return AuthSource("cookies", str(path), f"Cookie file · {path.name}")

    if browser:
        return AuthSource("browser", browser, f"Browser · {browser}")

    env_browser = os.environ.get("YTMPV_COOKIES_FROM_BROWSER", "").strip()
    if env_browser:
        return AuthSource("browser", env_browser, f"Browser · {env_browser}")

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
            return AuthSource("cookies", str(config_cookie), f"Cookie file · {config_cookie.name}")

    candidates = _firefox_candidates(home) + _chromium_candidates(home)
    if not candidates:
        return NO_AUTH
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]
