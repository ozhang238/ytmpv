from __future__ import annotations

import json
import os
import signal
import socket
import sqlite3
import subprocess
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .auth import user_auth
from .db import Database
from .ytdlp import (
    QUALITY_LABELS,
    Ytdlp,
    YtdlpError,
    clean_error,
    validate_playlist_id,
    validate_video_id,
)

TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
JOB_COLUMNS = (
    "id",
    "user_id",
    "kind",
    "video_id",
    "title",
    "channel",
    "thumbnail",
    "quality",
    "playlist_url",
    "status",
    "percent",
    "downloaded_bytes",
    "total_bytes",
    "speed",
    "eta",
    "filename",
    "error",
    "warning",
    "cancel_requested",
    "created_at",
    "updated_at",
)


@dataclass
class Job:
    id: str
    user_id: int
    video_id: str
    title: str
    channel: str
    thumbnail: str
    quality: str
    kind: str = "video"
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
    cancel_requested: bool = False
    created_at: float = 0.0
    updated_at: float = 0.0

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Job":
        return cls(
            id=str(row["id"]),
            user_id=int(row["user_id"]),
            kind=str(row["kind"]),
            video_id=str(row["video_id"]),
            title=str(row["title"]),
            channel=str(row["channel"]),
            thumbnail=str(row["thumbnail"]),
            quality=str(row["quality"]),
            playlist_url=str(row["playlist_url"]),
            status=str(row["status"]),
            percent=float(row["percent"]),
            downloaded_bytes=row["downloaded_bytes"],
            total_bytes=row["total_bytes"],
            speed=row["speed"],
            eta=row["eta"],
            filename=str(row["filename"]),
            error=str(row["error"]),
            warning=str(row["warning"]),
            cancel_requested=bool(row["cancel_requested"]),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    @property
    def stream_path(self) -> str:
        return stream_path_for_relative(self.filename)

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


def stream_path_for_relative(relative: str | Path) -> str:
    if not relative:
        return ""
    path = Path(relative)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        return ""
    return "/files/" + urllib.parse.quote(path.as_posix(), safe="/")


def stream_path_for(filename: str | Path, download_dir: Path) -> str:
    if not filename:
        return ""
    try:
        root = download_dir.expanduser().resolve()
        path = Path(filename).expanduser().resolve()
        relative = path.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return ""
    return stream_path_for_relative(relative)


def user_download_root(media_root: Path, user_id: int) -> Path:
    return Path(media_root).expanduser().resolve() / "users" / str(int(user_id))


class DownloadManager:
    """Database-backed job API used by the web process."""

    def __init__(self, db: Database, ytdlp_bin: str, media_root: Path) -> None:
        self.db = db
        self.ytdlp_bin = ytdlp_bin
        self.media_root = Path(media_root).expanduser().resolve()

    def user_root(self, user_id: int) -> Path:
        return user_download_root(self.media_root, user_id)

    def _row_to_job(self, row: sqlite3.Row) -> Job:
        return Job.from_row(row)

    def create(
        self,
        user_id: int,
        video_id: str,
        title: str,
        channel: str,
        thumbnail: str,
        quality: str,
    ) -> Job:
        validate_video_id(video_id)
        if quality not in QUALITY_LABELS:
            raise ValueError(f"Unknown quality: {quality}")
        now = time.time()
        job = Job(
            id=uuid.uuid4().hex[:12],
            user_id=int(user_id),
            video_id=video_id,
            title=title.strip()[:500] or video_id,
            channel=channel.strip()[:300],
            thumbnail=thumbnail.strip()[:2000],
            quality=quality,
            kind="video",
            status="queued",
            created_at=now,
            updated_at=now,
        )
        self._insert(job)
        return job

    def create_playlist(
        self,
        user_id: int,
        playlist_id: str,
        title: str,
        channel: str,
        quality: str,
    ) -> Job:
        validate_playlist_id(playlist_id)
        if quality not in QUALITY_LABELS:
            raise ValueError(f"Unknown quality: {quality}")
        now = time.time()
        job = Job(
            id=uuid.uuid4().hex[:12],
            user_id=int(user_id),
            video_id="",
            title=(title.strip()[:500] or "Playlist"),
            channel=channel.strip()[:300],
            thumbnail="",
            quality=quality,
            kind="playlist",
            playlist_url=f"https://www.youtube.com/playlist?list={playlist_id}",
            status="queued",
            created_at=now,
            updated_at=now,
        )
        self._insert(job)
        return job

    def _insert(self, job: Job) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO download_jobs (
                    id, user_id, kind, video_id, title, channel, thumbnail,
                    quality, playlist_url, status, percent, downloaded_bytes,
                    total_bytes, speed, eta, filename, error, warning,
                    cancel_requested, worker_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.id,
                    job.user_id,
                    job.kind,
                    job.video_id,
                    job.title,
                    job.channel,
                    job.thumbnail,
                    job.quality,
                    job.playlist_url,
                    job.status,
                    job.percent,
                    job.downloaded_bytes,
                    job.total_bytes,
                    job.speed,
                    job.eta,
                    job.filename,
                    job.error,
                    job.warning,
                    int(job.cancel_requested),
                    "",
                    job.created_at,
                    job.updated_at,
                ),
            )

    def list(self, user_id: int) -> list[Job]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM download_jobs WHERE user_id = ? ORDER BY created_at DESC",
                (int(user_id),),
            ).fetchall()
        return [self._row_to_job(row) for row in rows]

    def get(self, user_id: int, job_id: str) -> Job:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM download_jobs WHERE id = ? AND user_id = ?",
                (job_id, int(user_id)),
            ).fetchone()
        if not row:
            raise KeyError("Download not found")
        return self._row_to_job(row)

    def cancel(self, user_id: int, job_id: str) -> Job:
        now = time.time()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT status FROM download_jobs WHERE id = ? AND user_id = ?",
                (job_id, int(user_id)),
            ).fetchone()
            if not row:
                raise KeyError("Download not found")
            status = str(row["status"])
            if status == "queued":
                conn.execute(
                    """
                    UPDATE download_jobs
                    SET status = 'cancelled', cancel_requested = 1, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, job_id),
                )
            elif status in {"downloading", "processing"}:
                conn.execute(
                    "UPDATE download_jobs SET cancel_requested = 1, updated_at = ? WHERE id = ?",
                    (now, job_id),
                )
            row = conn.execute(
                "SELECT * FROM download_jobs WHERE id = ? AND user_id = ?",
                (job_id, int(user_id)),
            ).fetchone()
        return self._row_to_job(row)

    def clear_finished(self, user_id: int) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                DELETE FROM download_jobs
                WHERE user_id = ? AND status IN ('completed', 'failed', 'cancelled')
                """,
                (int(user_id),),
            )

    def active_count(self, user_id: int | None = None) -> int:
        sql = "SELECT COUNT(*) AS count FROM download_jobs WHERE status IN ('queued', 'downloading', 'processing')"
        params: tuple[object, ...] = ()
        if user_id is not None:
            sql += " AND user_id = ?"
            params = (int(user_id),)
        with self.db.connection() as conn:
            row = conn.execute(sql, params).fetchone()
        return int(row["count"]) if row else 0


class DownloadWorker:
    """Claims queued jobs from SQLite and runs yt-dlp subprocesses."""

    def __init__(
        self,
        db: Database,
        data_dir: Path,
        media_root: Path,
        ytdlp_bin: str = "yt-dlp",
        max_workers: int = 2,
        poll_interval: float = 0.5,
    ) -> None:
        self.db = db
        self.data_dir = Path(data_dir).expanduser()
        self.media_root = Path(media_root).expanduser().resolve()
        self.ytdlp_bin = ytdlp_bin
        self.max_workers = max(1, int(max_workers))
        self.poll_interval = max(0.1, float(poll_interval))
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}"
        self._active_lock = threading.Lock()
        self._active_processes: set[subprocess.Popen] = set()

    def _user_root(self, user_id: int) -> Path:
        return user_download_root(self.media_root, user_id)

    def _update(self, job_id: str, **fields: object) -> None:
        allowed = {
            "status",
            "percent",
            "downloaded_bytes",
            "total_bytes",
            "speed",
            "eta",
            "filename",
            "error",
            "warning",
            "cancel_requested",
        }
        values = {key: value for key, value in fields.items() if key in allowed}
        if not values:
            return
        values["updated_at"] = time.time()
        assignments = ", ".join(f"{key} = ?" for key in values)
        params = list(values.values()) + [job_id]
        with self.db.transaction() as conn:
            conn.execute(
                f"UPDATE download_jobs SET {assignments} WHERE id = ?",
                params,
            )

    def _cancel_requested(self, job_id: str) -> bool:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT cancel_requested FROM download_jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return bool(row["cancel_requested"]) if row else True

    def _recover_stale_jobs(self) -> None:
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE download_jobs
                SET status = 'cancelled', updated_at = ?
                WHERE status IN ('queued', 'downloading', 'processing')
                  AND cancel_requested = 1
                """,
                (now,),
            )
            conn.execute(
                """
                UPDATE download_jobs
                SET status = 'queued', worker_id = '', speed = NULL, eta = NULL, updated_at = ?
                WHERE status IN ('downloading', 'processing')
                """,
                (now,),
            )

    def _claim_job(self) -> str | None:
        now = time.time()
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT id FROM download_jobs
                WHERE status = 'queued' AND cancel_requested = 0
                ORDER BY created_at
                LIMIT 1
                """
            ).fetchone()
            if not row:
                return None
            job_id = str(row["id"])
            updated = conn.execute(
                """
                UPDATE download_jobs
                SET status = 'downloading', worker_id = ?, updated_at = ?
                WHERE id = ? AND status = 'queued' AND cancel_requested = 0
                """,
                (self.worker_id, now, job_id),
            )
            if updated.rowcount != 1:
                return None
        return job_id

    def _watch_cancel(self, job_id: str, process: subprocess.Popen) -> None:
        while process.poll() is None:
            try:
                with self.db.connection() as conn:
                    row = conn.execute(
                        "SELECT cancel_requested FROM download_jobs WHERE id = ?",
                        (job_id,),
                    ).fetchone()
                if row is None or row["cancel_requested"]:
                    _signal_process_group(process, signal.SIGTERM)
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        _signal_process_group(process, signal.SIGKILL)
                    return
            except sqlite3.Error:
                pass
            time.sleep(0.5)

    def _fail(self, job_id: str, message: str) -> None:
        self._update(
            job_id,
            status="failed",
            error=message[:500],
            speed=None,
            eta=None,
        )

    def _mark_cancelled(self, job_id: str) -> None:
        self._update(
            job_id,
            status="cancelled",
            percent=0.0,
            speed=None,
            eta=None,
        )

    def _find_output(self, root: Path, video_id: str) -> str | None:
        root = root.resolve()
        try:
            entries = list(root.iterdir())
        except OSError:
            return None
        candidates: list[tuple[float, Path]] = []
        for path in entries:
            if f"[{video_id}]" not in path.name or path.name.endswith((".part", ".ytdl")):
                continue
            try:
                resolved = path.resolve()
                if resolved.parent != root or not resolved.is_file():
                    continue
                candidates.append((resolved.stat().st_mtime, resolved))
            except (OSError, RuntimeError):
                continue
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1].relative_to(root).as_posix()

    def _resolve_output(self, root: Path, filepath: str, video_id: str) -> str | None:
        root = root.resolve()
        if filepath:
            try:
                candidate = Path(filepath)
                if not candidate.is_absolute():
                    candidate = root / candidate
                resolved = candidate.resolve()
                if resolved.is_file() and resolved.parent == root:
                    return resolved.relative_to(root).as_posix()
            except (OSError, RuntimeError):
                pass
        return self._find_output(root, video_id)

    def _run_job(self, job_id: str) -> None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM download_jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            return
        job = Job.from_row(row)
        if job.cancel_requested:
            self._mark_cancelled(job_id)
            return

        root = self._user_root(job.user_id)
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._fail(job_id, f"Could not create download directory: {exc}")
            return

        ytdlp = Ytdlp(self.ytdlp_bin, user_auth(self.data_dir, job.user_id))
        try:
            if job.kind == "playlist":
                command = ytdlp.download_playlist_command(
                    job.playlist_url, job.quality, root
                )
            else:
                command = ytdlp.download_command(job.video_id, job.quality, root)
        except Exception as exc:
            self._fail(job_id, str(exc))
            return

        if self._cancel_requested(job_id):
            self._mark_cancelled(job_id)
            return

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
            self._fail(job_id, f"Could not start yt-dlp: {exc}")
            return

        with self._active_lock:
            self._active_processes.add(process)
        monitor = threading.Thread(
            target=self._watch_cancel,
            args=(job_id, process),
            daemon=True,
        )
        monitor.start()

        output_lines: list[str] = []
        filepath = ""
        last_update = 0.0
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
                    now = time.time()
                    if now - last_update >= 1.0:
                        self._update(
                            job_id,
                            percent=max(0.0, min(100.0, percent)),
                            downloaded_bytes=payload.get("downloaded_bytes"),
                            total_bytes=payload.get("total_bytes") or payload.get("total_bytes_estimate"),
                            speed=payload.get("speed"),
                            eta=payload.get("eta"),
                        )
                        last_update = now
                elif status == "finished":
                    self._update(job_id, percent=100.0, eta=0)

            returncode = process.wait()
        except Exception as exc:
            _signal_process_group(process, signal.SIGKILL)
            if not self._cancel_requested(job_id):
                self._fail(job_id, f"Download process failed: {exc}")
            return
        finally:
            with self._active_lock:
                self._active_processes.discard(process)

        if self._cancel_requested(job_id):
            self._mark_cancelled(job_id)
            return

        if returncode != 0:
            self._fail(job_id, clean_error("\n".join(output_lines), "Download failed"))
            return

        if job.kind == "playlist":
            self._update(
                job_id,
                status="completed",
                filename="",
                percent=100.0,
                speed=None,
                eta=0,
            )
            return

        final = self._resolve_output(root, filepath, job.video_id)
        if not final:
            self._fail(job_id, "Download finished but the output file could not be located")
            return
        self._update(
            job_id,
            status="completed",
            filename=final,
            percent=100.0,
            speed=None,
            eta=0,
        )

    def stop(self) -> None:
        with self._active_lock:
            processes = list(self._active_processes)
        for process in processes:
            _signal_process_group(process, signal.SIGTERM)

    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        stop = stop_event or threading.Event()
        self._recover_stale_jobs()
        executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="ytmpv-worker")
        futures: set = set()
        try:
            while not stop.is_set():
                futures = {future for future in futures if not future.done()}
                while len(futures) < self.max_workers:
                    job_id = self._claim_job()
                    if not job_id:
                        break
                    futures.add(executor.submit(self._run_job, job_id))
                stop.wait(self.poll_interval)
        finally:
            self.stop()
            executor.shutdown(wait=True, cancel_futures=True)


__all__ = [
    "DownloadManager",
    "DownloadWorker",
    "Job",
    "YtdlpError",
    "parse_progress_line",
    "stream_path_for",
    "stream_path_for_relative",
    "user_download_root",
]
