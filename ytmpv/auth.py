from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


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
