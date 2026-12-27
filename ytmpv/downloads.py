from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .ytdlp import QUALITY_LABELS, Ytdlp, YtdlpError, clean_error, validate_playlist_id, validate_video_id


@dataclass
class Job:
    id: str
    video_id: str
    title: str
    channel: str
    thumbnail: str
    quality: str
    kind: str = "video"  # video | playlist
    playlist_url: str = ""
    status: str = "queued"
    percent: float = 0.0
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    speed: float | None = None
    eta: int | None = None
    filename: str = ""
    error: str = ""
    warning: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    process: subprocess.Popen | None = field(default=None, repr=False)
    download_dir: Path | None = field(default=None, repr=False)

    @property
    def stream_path(self) -> str:
        if not self.filename or not self.download_dir:
            return ""
        return stream_path_for(self.filename, self.download_dir)

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "video_id": self.video_id,
            "title": self.title,
            "channel": self.channel,
            "thumbnail": self.thumbnail,
            "quality": self.quality,
            "quality_label": QUALITY_LABELS.get(self.quality, self.quality),
            "kind": self.kind,
            "playlist_url": self.playlist_url,
            "status": self.status,
            "percent": round(self.percent, 2),
            "downloaded_bytes": self.downloaded_bytes,
            "total_bytes": self.total_bytes,
            "speed": self.speed,
            "eta": self.eta,
            "filename": Path(self.filename).name if self.filename else "",
            "stream_path": self.stream_path,
            "error": self.error,
            "warning": self.warning,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def _signal_process_group(process: subprocess.Popen, sig: int) -> None:
    """Signal the whole process group created with start_new_session=True."""
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        return
    except OSError:
        try:
            if sig == signal.SIGKILL:
                process.kill()
            else:
                process.terminate()
        except OSError:
            pass


def parse_progress_line(line: str) -> dict[str, object] | None:
    line = line.strip()
    if line.startswith("download:"):
        line = line.removeprefix("download:")
    if not line.startswith("{"):
        return None
    try:
        payload = json.loads(line)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def stream_path_for(filename: str | Path, download_dir: Path) -> str:
    if not filename:
        return ""
    try:
        root = download_dir.expanduser().resolve()
        path = Path(filename).expanduser().resolve()
        relative = path.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return ""
    if not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        return ""
    return "/files/" + urllib.parse.quote(relative.as_posix(), safe="/")


class DownloadManager:
    def __init__(self, ytdlp: Ytdlp, download_dir: Path) -> None:
        self.ytdlp = ytdlp
        self.download_dir = download_dir
        self.jobs: dict[str, Job] = {}
        self.lock = threading.RLock()
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ytmpv-download")

    def create(
        self,
        video_id: str,
        title: str,
        channel: str,
        thumbnail: str,
        quality: str,
    ) -> dict[str, object]:
        validate_video_id(video_id)
        if quality not in QUALITY_LABELS:
            raise ValueError(f"Unknown quality: {quality}")
        job = Job(
            id=uuid.uuid4().hex[:12],
            video_id=video_id,
            title=title.strip()[:500] or video_id,
            channel=channel.strip()[:300],
            thumbnail=thumbnail.strip()[:2000],
            quality=quality,
            kind="video",
            download_dir=self.download_dir,
        )
        with self.lock:
            self.jobs[job.id] = job
        self.executor.submit(self._run, job)
        return job.to_dict()

    def create_playlist(
        self,
        playlist_id: str,
        title: str,
        channel: str,
        quality: str,
    ) -> dict[str, object]:
        validate_playlist_id(playlist_id)
        if quality not in QUALITY_LABELS:
            raise ValueError(f"Unknown quality: {quality}")
        url = f"https://www.youtube.com/playlist?list={playlist_id}"
        job = Job(
            id=uuid.uuid4().hex[:12],
            video_id="",
            title=(title.strip()[:500] or "Playlist"),
            channel=channel.strip()[:300],
            thumbnail="",
            quality=quality,
            kind="playlist",
            playlist_url=url,
            download_dir=self.download_dir,
        )
        with self.lock:
            self.jobs[job.id] = job
        self.executor.submit(self._run, job)
        return job.to_dict()

    def list(self) -> list[dict[str, object]]:
        with self.lock:
            jobs = list(self.jobs.values())
        jobs.sort(key=lambda job: job.created_at, reverse=True)
        return [job.to_dict() for job in jobs]

    def get(self, job_id: str) -> Job:
        with self.lock:
            job = self.jobs.get(job_id)
        if not job:
            raise KeyError("Download not found")
        return job

    def cancel(self, job_id: str) -> dict[str, object]:
        job = self.get(job_id)
        job.cancel_event.set()
        process = job.process
        if process:
            _signal_process_group(process, signal.SIGTERM)
        job.updated_at = time.time()
        return job.to_dict()

    def clear_finished(self) -> None:
        with self.lock:
            finished = {
                job_id
                for job_id, job in self.jobs.items()
                if job.status in {"completed", "failed", "cancelled"}
            }
            for job_id in finished:
                self.jobs.pop(job_id, None)

    def active_count(self) -> int:
        with self.lock:
            return sum(
                1
                for job in self.jobs.values()
                if job.status in {"queued", "downloading", "processing"}
            )

    def _update(self, job: Job, **values: object) -> None:
        with self.lock:
            for key, value in values.items():
                setattr(job, key, value)
            job.updated_at = time.time()

    def _run(self, job: Job) -> None:
        if job.cancel_event.is_set():
            self._update(job, status="cancelled")
            return

        try:
            self.download_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._update(job, status="failed", error=f"Could not create download directory: {exc}")
            return
        try:
            if job.kind == "playlist":
                command = self.ytdlp.download_playlist_command(
                    job.playlist_url, job.quality, self.download_dir
                )
            else:
                command = self.ytdlp.download_command(job.video_id, job.quality, self.download_dir)
        except Exception as exc:
            self._update(job, status="failed", error=str(exc))
            return
        self._update(job, status="downloading")
        output_lines: list[str] = []
        filepath = ""

        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=True,
            )
        except OSError as exc:
            self._update(job, status="failed", error=f"Could not start yt-dlp: {exc}")
            return

        self._update(job, process=process)

        try:
            assert process.stdout is not None
            for raw_line in process.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("__YTMPV_FILE__"):
                    filepath = line.removeprefix("__YTMPV_FILE__").strip()
                    continue
                payload = parse_progress_line(line)
                if payload is None:
                    output_lines.append(line)
                    output_lines = output_lines[-12:]
                    continue
                status = payload.get("status")
                if status == "downloading":
                    percent_text = str(payload.get("_percent_str", "")).strip().removesuffix("%")
                    try:
                        percent = float(percent_text)
                    except ValueError:
                        downloaded = payload.get("downloaded_bytes") or 0
                        total = payload.get("total_bytes") or payload.get("total_bytes_estimate") or 0
                        percent = (float(downloaded) / float(total) * 100) if total else job.percent
                    self._update(
                        job,
                        percent=max(0.0, min(100.0, percent)),
                        downloaded_bytes=payload.get("downloaded_bytes"),
                        total_bytes=payload.get("total_bytes") or payload.get("total_bytes_estimate"),
                        speed=payload.get("speed"),
                        eta=payload.get("eta"),
                    )
                elif status == "finished":
                    self._update(job, percent=100.0, eta=0)

            returncode = process.wait()
        except Exception as exc:
            _signal_process_group(process, signal.SIGKILL)
            if not job.cancel_event.is_set():
                self._update(job, status="failed", error=f"Download process failed: {exc}")
            return
        finally:
            if job.cancel_event.is_set() and process.poll() is None:
                _signal_process_group(process, signal.SIGKILL)

        if job.cancel_event.is_set():
            self._update(job, status="cancelled", percent=0.0, speed=None, eta=None)
            return

        if returncode != 0:
            message = clean_error("\n".join(output_lines), "Download failed")
            self._update(job, status="failed", error=message, speed=None, eta=None)
            return

        final_path = None
        if job.kind != "playlist":
            if filepath and Path(filepath).is_file():
                final_path = Path(filepath)
            else:
                final_path = self._find_output(job.video_id)

        if job.kind != "playlist" and final_path is None:
            self._update(
                job,
                status="failed",
                error="Download finished but the output file could not be located",
                speed=None,
                eta=None,
            )
            return

        self._update(
            job,
            status="completed",
            filename=str(final_path) if final_path else "",
            percent=100.0,
            speed=None,
            eta=0,
        )

    def _find_output(self, video_id: str) -> Path | None:
        try:
            root = self.download_dir.expanduser().resolve()
            entries = list(root.iterdir())
        except OSError:
            return None
        files: list[tuple[float, Path]] = []
        for path in entries:
            if f"[{video_id}]" not in path.name or path.name.endswith(".part"):
                continue
            try:
                resolved = path.resolve()
                if resolved.parent != root or not resolved.is_file():
                    continue
                files.append((resolved.stat().st_mtime, resolved))
            except (OSError, RuntimeError):
                continue
        if not files:
            return None
        files.sort(key=lambda item: item[0], reverse=True)
        return files[0][1]

    def shutdown(self) -> None:
        with self.lock:
            jobs = list(self.jobs.values())
        for job in jobs:
            if job.process and job.process.poll() is None:
                job.cancel_event.set()
                _signal_process_group(job.process, signal.SIGTERM)
        self.executor.shutdown(wait=False, cancel_futures=True)


__all__ = [
    "DownloadManager",
    "Job",
    "YtdlpError",
    "parse_progress_line",
    "stream_path_for",
]
