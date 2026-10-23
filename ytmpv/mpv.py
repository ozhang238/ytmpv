from __future__ import annotations

import logging
import shutil
import subprocess
import threading
from collections import deque
from pathlib import Path


logger = logging.getLogger(__name__)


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
        self._track(process)
        self._reap_async(process)

    def _track(self, *processes: subprocess.Popen) -> None:
        with self._lock:
            self._processes = [
                previous for previous in self._processes if previous.poll() is None
            ]
            self._processes.extend(processes)

    def _reap_async(self, process: subprocess.Popen) -> None:
        threading.Thread(
            target=self._reap,
            args=(process,),
            daemon=True,
            name="ytmpv-mpv-reaper",
        ).start()

    @staticmethod
    def _reap(process: subprocess.Popen) -> None:
        try:
            returncode = process.wait()
        except OSError:
            return
        if returncode not in (0, None):
            logger.debug("mpv exited with %s", returncode)

    def play_stream(self, source_command: list[str], title: str = "") -> None:
        self.check()
        if not source_command:
            raise MpvError("No stream command was provided")
        try:
            source = subprocess.Popen(
                source_command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            raise MpvError(f"Could not start yt-dlp: {exc}") from exc
        if source.stdout is None or source.stderr is None:
            source.terminate()
            raise MpvError("Could not capture the yt-dlp stream")

        command = [
            self.binary,
            "--no-terminal",
            "--really-quiet",
            "--force-media-title=" + (title or "ytmpv"),
            "-",
        ]
        try:
            player = subprocess.Popen(
                command,
                stdin=source.stdout,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            source.terminate()
            try:
                source.wait(timeout=5)
            except subprocess.TimeoutExpired:
                source.kill()
            raise MpvError(f"Could not launch mpv: {exc}") from exc
        source.stdout.close()

        self._track(source, player)
        self._reap_async(player)

        threading.Thread(
            target=self._drain_source,
            args=(source,),
            daemon=True,
            name="ytmpv-stream-log",
        ).start()

    @staticmethod
    def _drain_source(process: subprocess.Popen) -> None:
        if process.stderr is None:
            return
        tail: deque[str] = deque(maxlen=8)
        try:
            for raw_line in process.stderr:
                line = raw_line.decode("utf-8", "replace").strip()
                if line:
                    tail.append(line)
        except OSError:
            pass
        try:
            returncode = process.wait()
        except OSError:
            return
        if returncode not in (0, None):
            logger.debug("yt-dlp stream ended with %s: %s", returncode, " | ".join(tail))
