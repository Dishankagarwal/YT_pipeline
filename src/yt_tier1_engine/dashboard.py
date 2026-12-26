"""Local-only HTTP dashboard for the topic and video workflow."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from yt_tier1_engine.db import (
    VIDEO_STATES,
    approve_rendered_video,
    create_topic_video,
    get_asset_licenses,
    get_dashboard_video,
    get_research_dossier,
    get_script_package,
    initialize_database,
    list_dashboard_videos,
    transition_video,
)
from yt_tier1_engine.ingest import IngestResult, ingest_topics
from yt_tier1_engine.research import research_video
from yt_tier1_engine.script_gen import generate_script, prepare_video
from yt_tier1_engine.upload_yt import _prepare_metadata, youtube_credential_paths
from yt_tier1_engine.usage import set_daily_limit, usage_summary
from yt_tier1_engine.validation import validate_topic

LOGGER = logging.getLogger(__name__)
STATIC_DIRECTORY = Path(__file__).with_name("dashboard_static")
MAX_REQUEST_BYTES = 32_768
MAX_INGEST_LIMIT = 25
WRITE_HEADER = "YT-Tier1-Dashboard"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_result(result: Any) -> Any:
    if isinstance(result, Path):
        return {"path": str(result)}
    if hasattr(result, "__dataclass_fields__"):
        return _serialize_result(asdict(result))
    if isinstance(result, dict):
        return {key: _serialize_result(value) for key, value in result.items()}
    if isinstance(result, (list, tuple)):
        return [_serialize_result(value) for value in result]
    if isinstance(result, (str, int, float, bool, list, dict)) or result is None:
        return result
    return str(result)


class JobManager:
    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._actions: dict[
            str,
            tuple[
                Callable[[], Any],
                Callable[[Callable[[int, str], None]], Any] | None,
            ],
        ] = {}
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="yt-tier1-job",
        )

    def submit(
        self,
        operation: str,
        video_id: int | None,
        action: Callable[[], Any],
        *,
        retry_of: str | None = None,
        progress_action: Callable[[Callable[[int, str], None]], Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if any(
                (job["operation"] == operation or (
                    "prepare" in (job["operation"], operation)
                    and {job["operation"], operation} <= {"prepare", "draft", "research"}
                ))
                and job["video_id"] == video_id
                and job["status"] in {"queued", "running"}
                for job in self._jobs.values()
            ):
                raise RuntimeError(f"A {operation} job is already active.")
            job_id = uuid.uuid4().hex
            self._jobs[job_id] = {
                "job_id": job_id,
                "operation": operation,
                "video_id": video_id,
                "retry_of": retry_of,
                "retryable": True,
                "status": "queued",
                "progress": None,
                "progress_message": "Queued",
                "created_at": _utc_now(),
                "started_at": None,
                "completed_at": None,
                "result": None,
                "error": None,
            }
            self._actions[job_id] = (action, progress_action)
        self._executor.submit(self._run, job_id, action, progress_action)
        return self.get(job_id)

    def _run(
        self,
        job_id: str,
        action: Callable[[], Any],
        progress_action: Callable[[Callable[[int, str], None]], Any] | None,
    ) -> None:
        self._update(
            job_id,
            status="running",
            started_at=_utc_now(),
            progress=0 if progress_action else None,
            progress_message="Starting" if progress_action else "Working",
        )
        try:
            if progress_action:
                def report(progress: int, message: str) -> None:
                    self._update(
                        job_id,
                        progress=max(0, min(99, int(progress))),
                        progress_message=message,
                    )

                result = _serialize_result(progress_action(report))
            else:
                result = _serialize_result(action())
        except Exception as error:
            error_text = f"{type(error).__name__}: {error}"
            LOGGER.error("Dashboard job %s failed: %s", job_id, error_text)
            current = self.get(job_id) or {}
            self._update(
                job_id,
                status="failed",
                progress_message=f"Stopped during: {current.get('progress_message', 'work')}",
                completed_at=_utc_now(),
                error=error_text,
            )
        else:
            self._update(
                job_id,
                status="succeeded",
                progress=100,
                progress_message="Complete",
                completed_at=_utc_now(),
                result=result,
                retryable=False,
            )
            with self._lock:
                self._actions.pop(job_id, None)

    def _update(self, job_id: str, **changes: Any) -> None:
        with self._lock:
            self._jobs[job_id].update(changes)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return None if job is None else dict(job)

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = [dict(job) for job in self._jobs.values()]
        return sorted(jobs, key=lambda job: job["created_at"], reverse=True)[:50]

    def retry(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise LookupError(f"Job {job_id} was not found.")
            if job["status"] != "failed":
                raise RuntimeError("Only failed jobs can be retried.")
            if not job["retryable"]:
                raise RuntimeError("This failed job has already been retried.")
            retry_actions = self._actions.get(job_id)
            if retry_actions is None:
                raise RuntimeError("This job is no longer available for retry.")
            action, progress_action = retry_actions
            operation = job["operation"]
            video_id = job["video_id"]
            job["retryable"] = False
        try:
            return self.submit(
                operation,
                video_id,
                action,
                retry_of=job_id,
                progress_action=progress_action,
            )
        except RuntimeError:
            with self._lock:
                job["retryable"] = True
            raise

    def close(self) -> None:
        self._executor.shutdown(wait=True)


@dataclass
class DashboardState:
    database_path: Path
    config_path: Path
    output_dir: Path
    jobs: JobManager


def _nonempty(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except (OSError, ValueError):
        return False


def _system_health(state: DashboardState) -> dict[str, Any]:
    """On-demand local checks only. Never return credential values or paths."""
    client, token = youtube_credential_paths()
    remotion = Path(__file__).resolve().parents[2] / "remotion" / "node_modules"
    tools = {
        "YouTube libraries": all(find_spec(m) for m in ("googleapiclient", "google_auth_oauthlib")),
        "Kokoro": all(find_spec(m) for m in ("kokoro", "soundfile", "torch")),
        "Remotion CLI": _nonempty(remotion / "@remotion" / "cli" / "package.json"),
        "FFmpeg": bool(shutil.which("ffmpeg")),
        "FFprobe": bool(shutil.which("ffprobe")),
        "Node.js": bool(shutil.which("node")),
    }
    storage = {}
    root = state.output_dir.resolve()
    try:
        volume = next(p for p in (root, *root.parents) if p.exists())
        storage["Free on render drive"] = shutil.disk_usage(volume).free
        storage["Database"] = state.database_path.stat().st_size
        storage["Run files"] = sum(
            p.stat().st_size for p in root.rglob("*") if not p.is_symlink() and p.is_file()
        )
    except OSError:
        storage["Run files"] = None
    backups = state.database_path.parent / "backups"
    latest = max(backups.glob("pipeline-*.sqlite3"), default=None)
    return {
        "gemini": usage_summary(state.database_path),
        "daily_backup": _nonempty(_daily_backup_path(state.database_path)),
        "tools": tools,
        "oauth": {"Desktop client": _nonempty(client), "Saved token": _nonempty(token)},
        "keys": {key: bool(os.getenv(key, "").strip()) for key in (
            "GEMINI_API_KEY", "YOUTUBE_API_KEY", "PEXELS_API_KEY", "PIXABAY_API_KEY"
        )},
        "storage": storage,
        "latest_backup": latest.name if latest else None,
    }


def _daily_backup_path(database: Path) -> Path:
    return database.parent / "backups" / f"daily-{database.name}-{date.today().isoformat()}.sqlite3"


def _backup_database(database: Path, *, daily: bool = False) -> None:
    directory = database.parent / "backups"
    directory.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    target = _daily_backup_path(database) if daily else directory / f"pipeline-{stamp}.sqlite3"
    if daily and _nonempty(target):
        return
    with tempfile.NamedTemporaryFile(dir=directory, suffix=".partial", delete=False) as file:
        temporary = Path(file.name)
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as source, \
             closing(sqlite3.connect(temporary)) as copy:
            source.backup(copy)
            if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError("Backup verification failed.")
        temporary.rename(target)
    finally:
        temporary.unlink(missing_ok=True)


def _backup_loop(database: Path, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            _backup_database(database, daily=True)
        except (OSError, sqlite3.Error):
            LOGGER.exception("Daily SQLite backup failed. Retrying in one hour.")
        stop.wait(3600)


def _overview(state: DashboardState) -> dict[str, Any]:
    videos = list_dashboard_videos(state.database_path)
    counts = {status: 0 for status in VIDEO_STATES}
    for video in videos:
        counts[video.status] = counts.get(video.status, 0) + 1
    return {
        "videos": [video._asdict() for video in videos],
        "counts": counts,
        "total": len(videos),
        "credentials": {
            "gemini": bool(os.environ.get("GEMINI_API_KEY")),
            "youtube": bool(os.environ.get("YOUTUBE_API_KEY")),
            "sec_user_agent": bool(os.environ.get("SEC_USER_AGENT")),
            "elevenlabs": bool(os.environ.get("ELEVENLABS_API_KEY")),
            "cartesia": bool(os.environ.get("CARTESIA_API_KEY")),
            "pexels": bool(os.environ.get("PEXELS_API_KEY")),
            "pixabay": bool(os.environ.get("PIXABAY_API_KEY")),
            "tts_provider": os.environ.get("TTS_PROVIDER", "mock").strip().lower(),
        },
        "jobs": state.jobs.list(),
    }


def _video_detail(state: DashboardState, video_id: int) -> dict[str, Any] | None:
    video = get_dashboard_video(state.database_path, video_id)
    if video is None:
        return None
    dossier_json = get_research_dossier(state.database_path, video_id)
    script_json = get_script_package(state.database_path, video_id)
    video_path = _rendered_media_path(state, video_id, "final.mp4")
    captions_path = _rendered_media_path(state, video_id, "captions.srt")
    preview = None
    thumbnails = []
    if video.status in {"RENDERED", "QA_APPROVED"}:
        for index in (1, 2, 3):
            name = f"thumbnail_{index}.png"
            path = _rendered_media_path(state, video_id, name)
            if path and _nonempty(path):
                thumbnails.append({"index": index, "url": f"/media/{video_id}/{name}"})
        try:
            plan = _prepare_metadata(state.database_path, video_id, state.output_dir, "private", video.topic_title)
            preview = {
                "title": plan.metadata.title, "description": plan.metadata.description,
                "warnings": list(plan.warnings), "made_for_kids": plan.made_for_kids,
                "thumbnail": plan.thumbnail_path.name if plan.thumbnail_path else None,
            }
        except (ValueError, OSError, RuntimeError) as error:
            preview = {"error": str(error)}
    return {
        **video._asdict(),
        "upload_preview": preview,
        "thumbnails": thumbnails,
        "dossier": None if dossier_json is None else json.loads(dossier_json),
        "script": None if script_json is None else json.loads(script_json),
        "video_url": (
            f"/media/{video_id}/final.mp4"
            if video_path is not None
            else None
        ),
        "captions_url": (
            f"/media/{video_id}/captions.srt"
            if captions_path is not None
            else None
        ),
        "asset_licenses": [
            license_record._asdict()
            for license_record in get_asset_licenses(state.database_path, video_id)
        ],
    }


def _rendered_media_path(state: DashboardState, video_id: int, filename: str) -> Path | None:
    allowed_files = {"final.mp4", "captions.srt", "thumbnail_1.png", "thumbnail_2.png", "thumbnail_3.png"}
    if filename not in allowed_files:
        return None
    video = get_dashboard_video(state.database_path, video_id)
    if video is None or video.status not in {
        "RENDERED",
        "QA_APPROVED",
        "UPLOADED",
        "ANALYZED",
    }:
        return None
    run_directory = (state.output_dir / str(video_id)).resolve()
    media_path = (run_directory / filename).resolve()
    if media_path.parent != run_directory or not media_path.is_file():
        return None
    return media_path


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "YT-Tier1-Dashboard"

    def __init__(self, *args: Any, state: DashboardState, **kwargs: Any) -> None:
        self.state = state
        super().__init__(*args, **kwargs)

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; connect-src 'self'; script-src 'self'; "
            "style-src 'self'; img-src 'self' data:; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, value: Any) -> None:
        self._send(
            status,
            "application/json; charset=utf-8",
            json.dumps(value, ensure_ascii=False).encode("utf-8"),
        )

    def _static_file(self, name: str) -> None:
        allowed = {
            "index.html": "text/html; charset=utf-8",
            "app.js": "text/javascript; charset=utf-8",
            "styles.css": "text/css; charset=utf-8",
        }
        content_type = allowed.get(name)
        if content_type is None:
            self._send_json(404, {"error": "Not found."})
            return
        try:
            content = (STATIC_DIRECTORY / name).read_bytes()
        except OSError as error:
            self._send_json(500, {"error": f"Unable to read dashboard assets: {error}"})
            return
        self._send(200, content_type, content)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/":
            self._static_file("index.html")
            return
        if path in {"/app.js", "/styles.css"}:
            self._static_file(path.lstrip("/"))
            return
        try:
            if path == "/api/overview":
                self._send_json(200, _overview(self.state))
                return
            if path == "/api/health":
                self._send_json(200, _system_health(self.state))
                return
            if path == "/api/jobs":
                self._send_json(200, {"jobs": self.state.jobs.list()})
                return
            media_match = re.fullmatch(r"/media/(\d+)/(final\.mp4|captions\.srt|thumbnail_[123]\.png)", path)
            if media_match:
                media_path = _rendered_media_path(
                    self.state,
                    int(media_match.group(1)),
                    media_match.group(2),
                )
                if media_path is None:
                    self._send_json(404, {"error": "Rendered media not found."})
                    return
                self._send_media_file(media_path)
                return
            match = re.fullmatch(r"/api/videos/(\d+)", path)
            if match:
                detail = _video_detail(self.state, int(match.group(1)))
                if detail is None:
                    self._send_json(404, {"error": "Video not found."})
                    return
                self._send_json(200, detail)
                return
        except (json.JSONDecodeError, sqlite3.Error, OSError) as error:
            self._send_json(500, {"error": str(error)})
            return
        self._send_json(404, {"error": "Not found."})

    def _send_media_file(self, media_path: Path) -> None:
        try:
            size = media_path.stat().st_size
        except OSError as error:
            self._send_json(500, {"error": f"Unable to read rendered media: {error}"})
            return
        start, end = 0, size - 1
        status = 200
        range_header = self.headers.get("Range")
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if match is None or size == 0:
                self._send_range_error(size)
                return
            first, last = match.groups()
            if not first:
                suffix_length = int(last) if last else 0
                if suffix_length <= 0:
                    self._send_range_error(size)
                    return
                start = max(size - suffix_length, 0)
            else:
                start = int(first)
                end = int(last) if last else size - 1
            if start >= size or end < start:
                self._send_range_error(size)
                return
            end = min(end, size - 1)
            status = 206

        content_type = {".mp4": "video/mp4", ".png": "image/png", ".srt": "application/x-subrip; charset=utf-8"}[media_path.suffix]
        length = max(end - start + 1, 0)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with media_path.open("rb") as media_file:
                media_file.seek(start)
                remaining = length
                while remaining:
                    chunk = media_file.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except OSError as error:
            LOGGER.error("Unable to stream rendered media %s: %s", media_path, error)

    def _send_range_error(self, size: int) -> None:
        self.send_response(416)
        self.send_header("Content-Range", f"bytes */{size}")
        self.send_header("Content-Length", "0")
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def _read_json(self) -> dict[str, Any]:
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip() != "application/json":
            raise ValueError("Content-Type must be application/json.")
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Invalid Content-Length.") from error
        if content_length < 1 or content_length > MAX_REQUEST_BYTES:
            raise ValueError("Request body must be between 1 and 32768 bytes.")
        payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Request body must be a JSON object.")
        return payload

    def _require_local_origin(self) -> bool:
        expected_origin = f"http://127.0.0.1:{self.server.server_port}"
        if (
            self.headers.get("Origin") != expected_origin
            or self.headers.get("X-Requested-With") != WRITE_HEADER
        ):
            self._send_json(403, {"error": "Local dashboard origin required."})
            return False
        return True

    def _submit_ingest(self, limit: int) -> dict[str, Any]:
        def action() -> IngestResult:
            return ingest_topics(
                database_path=self.state.database_path,
                config_path=self.state.config_path,
                gemini_api_key=os.environ.get("GEMINI_API_KEY"),
                youtube_api_key=os.environ.get("YOUTUBE_API_KEY"),
                sec_user_agent=os.environ.get("SEC_USER_AGENT"),
                limit=limit,
            )

        return self.state.jobs.submit(
            "ingest",
            None,
            action,
            progress_action=lambda report: ingest_topics(
                database_path=self.state.database_path,
                config_path=self.state.config_path,
                gemini_api_key=os.environ.get("GEMINI_API_KEY"),
                youtube_api_key=os.environ.get("YOUTUBE_API_KEY"),
                sec_user_agent=os.environ.get("SEC_USER_AGENT"),
                limit=limit,
                progress_callback=report,
            ),
        )

    def _submit_video_job(self, operation: str, video_id: int) -> dict[str, Any]:
        progress_action = None
        if operation == "prepare":
            action = partial(
                prepare_video, database_path=self.state.database_path, video_id=video_id,
                config_path=self.state.config_path, output_dir=self.state.output_dir,
                api_key=os.environ.get("GEMINI_API_KEY"),
            )
            progress_action = lambda report: action(progress_callback=report)
        elif operation == "research":
            action = lambda: research_video(
                database_path=self.state.database_path,
                video_id=video_id,
                config_path=self.state.config_path,
                api_key=os.environ.get("GEMINI_API_KEY"),
                output_dir=self.state.output_dir,
            )
            progress_action = lambda report: research_video(
                database_path=self.state.database_path,
                video_id=video_id,
                config_path=self.state.config_path,
                api_key=os.environ.get("GEMINI_API_KEY"),
                output_dir=self.state.output_dir,
                progress_callback=report,
            )
        elif operation == "draft":
            action = lambda: generate_script(
                database_path=self.state.database_path,
                video_id=video_id,
                config_path=self.state.config_path,
                api_key=os.environ.get("GEMINI_API_KEY"),
                output_dir=self.state.output_dir,
                allow_uncorroborated=True,
            )
            progress_action = lambda report: generate_script(
                database_path=self.state.database_path,
                video_id=video_id,
                config_path=self.state.config_path,
                api_key=os.environ.get("GEMINI_API_KEY"),
                output_dir=self.state.output_dir,
                allow_uncorroborated=True,
                progress_callback=report,
            )
        else:
            from yt_tier1_engine.render import build_approved_video

            action = lambda: build_approved_video(
                database_path=self.state.database_path,
                video_id=video_id,
                output_dir=self.state.output_dir,
            )
        if operation == "build":
            progress_action = lambda report: build_approved_video(
                database_path=self.state.database_path,
                video_id=video_id,
                output_dir=self.state.output_dir,
                progress_callback=report,
            )
        return self.state.jobs.submit(
            operation, video_id, action, progress_action=progress_action
        )

    def do_POST(self) -> None:
        if not self._require_local_origin():
            return
        path = urlsplit(self.path).path
        try:
            payload = self._read_json()
            if path == "/api/settings/gemini":
                if "daily_limit" not in payload:
                    raise ValueError("Missing daily limit.")
                set_daily_limit(self.state.database_path, payload["daily_limit"])
                self._send_json(200, usage_summary(self.state.database_path))
                return
            if path == "/api/actions/backup":
                try:
                    _backup_database(self.state.database_path)
                except (OSError, sqlite3.Error):
                    self._send_json(500, {"error": "Backup failed. Check disk space and write permissions."})
                    return
                self._send_json(201, {"verified": True})
                return
            retry_match = re.fullmatch(r"/api/jobs/([a-f0-9]{32})/retry", path)
            if retry_match:
                self._send_json(
                    202,
                    {"job": self.state.jobs.retry(retry_match.group(1))},
                )
                return

            if path == "/api/topics":
                title = payload.get("title", "")
                url = payload.get("url", "")
                if not isinstance(title, str) or not isinstance(url, str):
                    raise ValueError("Topic title and source URL must be strings.")
                title, url = validate_topic(
                    title,
                    url,
                )
                if len(title) > 250:
                    raise ValueError("Topic title must be 250 characters or fewer.")
                summary = payload.get("summary", "")
                if not isinstance(summary, str) or len(summary) > 5000:
                    raise ValueError("Summary must be a string of 5000 characters or fewer.")
                horizon = payload.get("content_horizon", "evergreen")
                if not isinstance(horizon, str) or horizon not in {"evergreen", "trending"}:
                    raise ValueError("Content horizon must be evergreen or trending.")
                topic_id, video_id = create_topic_video(
                    self.state.database_path,
                    title,
                    url,
                    source_type="manual",
                    raw_summary=summary,
                    content_horizon=horizon,
                )
                self._send_json(
                    201,
                    {"topic_id": topic_id, "video_id": video_id, "status": "DISCOVERED"},
                )
                return

            if path == "/api/actions/ingest":
                limit = payload.get("limit", 10)
                if isinstance(limit, bool) or not isinstance(limit, int):
                    raise ValueError("Ingest limit must be an integer.")
                if not 1 <= limit <= MAX_INGEST_LIMIT:
                    raise ValueError(
                        f"Ingest limit must be between 1 and {MAX_INGEST_LIMIT}."
                    )
                self._send_json(202, {"job": self._submit_ingest(limit)})
                return

            match = re.fullmatch(
                r"/api/videos/(\d+)/(research|prepare|draft|approve-script|build|approve-video)",
                path,
            )
            if match:
                video_id = int(match.group(1))
                operation = match.group(2)
                video = get_dashboard_video(self.state.database_path, video_id)
                if video is None:
                    self._send_json(404, {"error": "Video not found."})
                    return
                if operation == "approve-video":
                    final_video = self.state.output_dir / str(video_id) / "final.mp4"
                    if not final_video.is_file() or final_video.stat().st_size <= 0:
                        self._send_json(409, {"error": "A non-empty final.mp4 is required for Gate 2."})
                        return
                    notes = payload.get("notes", "")
                    disclosure = payload.get("synthetic_disclosure", False)
                    index = payload.get("thumbnail_index")
                    if index is not None:
                        if type(index) is not int or index not in (1, 2, 3):
                            raise ValueError("Select thumbnail 1, 2 or 3.")
                        selected = _rendered_media_path(self.state, video_id, f"thumbnail_{index}.png")
                        if not selected or not _nonempty(selected):
                            raise ValueError("Selected thumbnail is missing or empty.")
                    if not isinstance(notes, str) or not isinstance(disclosure, bool):
                        raise ValueError("QA notes must be text and synthetic_disclosure must be boolean.")
                    approve_rendered_video(
                        self.state.database_path, video_id, notes=notes,
                        synthetic_disclosure=disclosure,
                        made_for_kids=payload.get("made_for_kids"), thumbnail_index=index,
                    )
                    self._send_json(200, {"video_id": video_id, "status": "QA_APPROVED"})
                    return
                if operation == "prepare":
                    if video.status not in {"DISCOVERED", "RESEARCHED"}:
                        self._send_json(409, {"error": "Prepare requires a discovered or researched video."})
                        return
                    self._send_json(202, {"job": self._submit_video_job(operation, video_id)})
                    return
                if operation in {"research", "draft"}:
                    expected_status = (
                        "DISCOVERED" if operation == "research" else "RESEARCHED"
                    )
                    if video.status != expected_status:
                        self._send_json(
                            409,
                            {
                                "error": (
                                    f"{operation.capitalize()} requires "
                                    f"{expected_status} status; this video is "
                                    f"{video.status}."
                                )
                            },
                        )
                        return
                    self._send_json(
                        202,
                        {"job": self._submit_video_job(operation, video_id)},
                    )
                    return
                if operation == "build":
                    if video.status != "SCRIPT_APPROVED":
                        self._send_json(
                            409,
                            {
                                "error": (
                                    "Video rendering requires SCRIPT_APPROVED status; "
                                    f"this video is {video.status}."
                                )
                            },
                        )
                        return
                    self._send_json(
                        202,
                        {"job": self._submit_video_job(operation, video_id)},
                    )
                    return
                if video.status != "PACKAGED":
                    self._send_json(
                        409,
                        {"error": "Only PACKAGED scripts can be approved."},
                    )
                    return
                transition_video(
                    self.state.database_path,
                    video_id,
                    "SCRIPT_APPROVED",
                )
                self._send_json(
                    200,
                    {"video_id": video_id, "status": "SCRIPT_APPROVED"},
                )
                return
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
            self._send_json(400, {"error": str(error)})
            return
        except LookupError as error:
            self._send_json(404, {"error": str(error)})
            return
        except RuntimeError as error:
            self._send_json(409, {"error": str(error)})
            return
        except sqlite3.IntegrityError as error:
            if "topics.source_url" in str(error):
                self._send_json(409, {"error": "A topic with this source URL already exists."})
                return
            self._send_json(500, {"error": f"Database operation failed: {error}"})
            return
        except sqlite3.Error as error:
            self._send_json(500, {"error": f"Database operation failed: {error}"})
            return
        self._send_json(404, {"error": "Not found."})

    def log_message(self, format: str, *args: Any) -> None:
        LOGGER.info("Dashboard %s - %s", self.address_string(), format % args)


def serve_dashboard(
    *,
    database_path: str | Path,
    config_path: str | Path,
    output_dir: str | Path,
    port: int = 8765,
) -> None:
    if not 1 <= port <= 65535:
        raise ValueError("Dashboard port must be between 1 and 65535.")
    initialize_database(database_path)
    state = DashboardState(
        database_path=Path(database_path),
        config_path=Path(config_path),
        output_dir=Path(output_dir),
        jobs=JobManager(),
    )
    handler = partial(DashboardHandler, state=state)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    stop = threading.Event()
    backups = threading.Thread(target=_backup_loop, args=(state.database_path, stop), daemon=True)
    backups.start()
    print(f"Dashboard running locally at http://127.0.0.1:{port} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
    finally:
        stop.set()
        backups.join(timeout=5)
        server.server_close()
        state.jobs.close()
