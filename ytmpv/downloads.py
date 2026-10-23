from __future__ import annotations

import json
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .mpv import Mpv, MpvError
from .ytdlp import QUALITY_LABELS, Ytdlp, YtdlpError, clean_error, validate_video_id


@dataclass
class Job:
    id: str
    video_id: str
    title: str
    channel: str
    thumbnail: str
    quality: str
    play_when_done: bool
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

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "video_id": self.video_id,
            "title": self.title,
            "channel": self.channel,
            "thumbnail": self.thumbnail,
            "quality": self.quality,
            "quality_label": QUALITY_LABELS.get(self.quality, self.quality),
            "play_when_done": self.play_when_done,
            "status": self.status,
            "percent": round(self.percent, 2),
            "downloaded_bytes": self.downloaded_bytes,
            "total_bytes": self.total_bytes,
            "speed": self.speed,
            "eta": self.eta,
            "filename": Path(self.filename).name if self.filename else "",
            "error": self.error,
            "warning": self.warning,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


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


class DownloadManager:
    def __init__(self, ytdlp: Ytdlp, mpv: Mpv, download_dir: Path) -> None:
        self.ytdlp = ytdlp
        self.mpv = mpv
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
        play_when_done: bool,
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
            play_when_done=play_when_done,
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
        if process and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
        job.updated_at = time.time()
        return job.to_dict()

    def play(self, job_id: str) -> None:
        job = self.get(job_id)
        if job.status != "completed" or not job.filename:
            raise ValueError("This download is not ready")
        path = Path(job.filename)
        if not path.is_file():
            raise FileNotFoundError("The downloaded file no longer exists")
        self.mpv.launch(str(path), job.title)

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

        self.download_dir.mkdir(parents=True, exist_ok=True)
        command = self.ytdlp.download_command(job.video_id, job.quality, self.download_dir)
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
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass
            if not job.cancel_event.is_set():
                self._update(job, status="failed", error=f"Download process failed: {exc}")
            return
        finally:
            if job.cancel_event.is_set() and process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass

        if job.cancel_event.is_set():
            self._update(job, status="cancelled", percent=0.0, speed=None, eta=None)
            return

        if returncode != 0:
            message = clean_error("\n".join(output_lines), "Download failed")
            self._update(job, status="failed", error=message, speed=None, eta=None)
            return

        if filepath and Path(filepath).is_file():
            final_path = Path(filepath)
        else:
            final_path = self._find_output(job.video_id)
        if final_path is None:
            self._update(
                job,
                status="failed",
                error="yt-dlp finished but the downloaded file could not be found",
            )
            return

        self._update(
            job,
            status="completed",
            filename=str(final_path),
            percent=100.0,
            speed=None,
            eta=0,
        )

        if job.play_when_done:
            try:
                self.mpv.launch(str(final_path), job.title)
            except MpvError as exc:
                self._update(job, warning=str(exc))

    def _find_output(self, video_id: str) -> Path | None:
        try:
            files = [
                path
                for path in self.download_dir.iterdir()
                if path.is_file() and f"[{video_id}]" in path.name and not path.name.endswith(".part")
            ]
        except OSError:
            return None
        if not files:
            return None
        files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        return files[0]

    def shutdown(self) -> None:
        with self.lock:
            jobs = list(self.jobs.values())
        for job in jobs:
            if job.process and job.process.poll() is None:
                job.cancel_event.set()
                try:
                    job.process.terminate()
                except OSError:
                    pass
        self.executor.shutdown(wait=False, cancel_futures=True)


__all__ = [
    "DownloadManager",
    "Job",
    "YtdlpError",
    "parse_progress_line",
]
