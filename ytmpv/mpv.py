from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path


class MpvError(RuntimeError):
    pass


class Mpv:
    def __init__(self, binary: str = "mpv") -> None:
        self.binary = binary
        self._processes: list[subprocess.Popen] = []
        self._lock = threading.Lock()

    def available(self) -> bool:
        return bool(shutil.which(self.binary) or Path(self.binary).is_file())

    def check(self) -> None:
        if not self.available():
            raise MpvError(f"mpv not found: {self.binary}")

    def version(self) -> str:
        self.check()
        try:
            result = subprocess.run(
                [self.binary, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MpvError(f"Could not run mpv: {exc}") from exc
        output = (result.stdout or result.stderr).strip()
        return output.splitlines()[0] if output else "unknown"

    def launch(self, target: str, title: str = "", audio_url: str = "") -> None:
        self.check()
        command = [
            self.binary,
            "--no-terminal",
            "--really-quiet",
            "--force-media-title=" + (title or "ytmpv"),
        ]
        if audio_url:
            command.append("--audio-file=" + audio_url)
        command.append(target)
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise MpvError(f"Could not launch mpv: {exc}") from exc
        with self._lock:
            self._processes = [
                previous for previous in self._processes if previous.poll() is None
            ]
            self._processes.append(process)
