"""YouTube Data API uploader, isolated behind the optional ``youtube`` extra."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from yt_tier1_engine.db import (
    get_asset_licenses,
    get_dashboard_video,
    get_research_dossier,
    get_script_package,
    get_upload_record,
    record_uploaded_video,
)


@dataclass(frozen=True)
class UploadMetadata:
    title: str
    description: str
    tags: list[str]
    category_id: str = "28"
    default_language: str = "en-US"
    default_audio_language: str = "en-US"


@dataclass(frozen=True)
class UploadPlan:
    video_path: Path
    thumbnail_path: Path | None
    captions_path: Path | None
    metadata: UploadMetadata
    contains_synthetic_media: bool
    privacy: str


def _nonempty(path: Path | None) -> bool:
    return path is not None and path.is_file() and path.stat().st_size > 0


def build_upload_plan(
    database_path: str | Path,
    video_id: int,
    *,
    output_dir: str | Path = "data/runs",
    privacy: str = "private",
) -> UploadPlan:
    if privacy not in {"private", "unlisted"}:
        raise ValueError("Privacy must be private or unlisted.")
    video = get_dashboard_video(database_path, video_id)
    if video is None:
        raise LookupError(f"Video #{video_id} was not found.")
    record = get_upload_record(database_path, video_id)
    if video.status != "QA_APPROVED":
        raise ValueError(f"Upload requires QA_APPROVED status; video #{video_id} is {video.status}.")
    run_dir = Path(output_dir) / str(video_id)
    final_video = run_dir / "final.mp4"
    if not _nonempty(final_video):
        raise ValueError(f"Rendered video is missing or empty: {final_video}")
    script_json = get_script_package(database_path, video_id)
    if not script_json:
        raise ValueError(f"Video #{video_id} has no saved script metadata.")
    script = json.loads(script_json)
    dossier_json = get_research_dossier(database_path, video_id)
    dossier = json.loads(dossier_json) if dossier_json else {}
    title = str(script.get("selected_title") or video.topic_title).strip()
    description = str(script.get("description") or "").strip()
    source_urls = list(dict.fromkeys(
        [*(script.get("source_urls") or []), *(dossier.get("source_urls") or [])]
    ))
    licenses = get_asset_licenses(database_path, video_id)
    credits = []
    for item in licenses:
        credit = item.attribution.strip() or item.provider
        parts = [credit]
        if item.source_url:
            parts.append(item.source_url)
        if item.license_name:
            parts.append(f"License: {item.license_name}")
        if item.license_url:
            parts.append(item.license_url)
        credits.append(" | ".join(parts))
    sections = [description] if description else []
    if source_urls:
        sections.append("Sources:\n" + "\n".join(source_urls))
    if credits:
        sections.append("Media attributions:\n" + "\n".join(credits))
    thumbnail = next((path for path in sorted(run_dir.glob("thumbnail*")) if _nonempty(path)), None)
    captions = run_dir / "captions.srt"
    return UploadPlan(
        video_path=final_video,
        thumbnail_path=thumbnail,
        captions_path=captions if _nonempty(captions) else None,
        metadata=UploadMetadata(
            title=title[:100],
            description="\n\n".join(sections)[:5000],
            tags=["science", "technology", "documentary"],
        ),
        contains_synthetic_media=bool(record and record["synthetic_disclosure"]),
        privacy=privacy,
    )


def _credentials(
    client_path: Path, token_path: Path, *, analytics: bool = False, captions: bool = False
) -> Any:
    if client_path.resolve() == token_path.resolve():
        raise RuntimeError("Use separate files for the YouTube OAuth client and saved token.")
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as error:
        raise RuntimeError("Install YouTube support with: pip install .[youtube]") from error
    prefix = "https://www.googleapis.com/auth/"
    if analytics:
        scopes = [prefix + "yt-analytics.readonly", prefix + "youtube.readonly"]
    else:
        scopes = [prefix + ("youtube.force-ssl" if captions else "youtube.upload")]
    credentials = None
    if token_path.is_file():
        # Read the actual cached grant before asking for any additional access.
        try:
            credentials = Credentials.from_authorized_user_file(str(token_path))
        except (ValueError, TypeError, AttributeError) as error:
            raise RuntimeError("Invalid YouTube token file. Check YOUTUBE_TOKEN_PATH.") from error
        if not analytics and credentials.has_scopes([prefix + "youtube.force-ssl"]):
            scopes = [prefix + "youtube.force-ssl"]
        if not credentials.has_scopes(scopes):
            scopes = sorted(set(scopes).union(credentials.scopes or []))
            credentials = None
    if credentials and credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
    if not credentials or not credentials.valid:
        if not client_path.is_file():
            raise FileNotFoundError(f"YouTube OAuth client secrets not found: {client_path}")
        try:
            config = json.loads(client_path.read_text(encoding="utf-8"))
            installed = config["installed"]
            if not installed["client_id"] or not installed["client_secret"]:
                raise ValueError
            if installed["auth_uri"] != "https://accounts.google.com/o/oauth2/auth" or (
                installed["token_uri"] != "https://oauth2.googleapis.com/token"
            ):
                raise ValueError
            flow = InstalledAppFlow.from_client_config(config, scopes)
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError("Download a Desktop app OAuth client JSON from Google Cloud.") from error
        try:
            credentials = flow.run_local_server(
                port=0, timeout_seconds=300,
                authorization_prompt_message="Complete YouTube sign-in in your browser.",
            )
        except Exception as error:
            raise RuntimeError("YouTube sign-in failed or timed out. Check Google consent and try again.") from error
        if credentials.granted_scopes is not None and not set(scopes).issubset(credentials.granted_scopes):
            raise RuntimeError("YouTube authorization did not grant all requested permissions.")
    token_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=token_path.parent, delete=False) as temp:
        temporary = Path(temp.name)
    try:
        temporary.write_text(credentials.to_json(), encoding="utf-8")
        temporary.replace(token_path)
    finally:
        temporary.unlink(missing_ok=True)
    return credentials


def youtube_credential_paths() -> tuple[Path, Path]:
    client_path = Path(os.getenv("YOUTUBE_CLIENT_SECRETS_PATH") or "data/youtube_client_secrets.json")
    token_path = Path(os.getenv("YOUTUBE_TOKEN_PATH") or "data/youtube_token.json")
    return client_path, token_path


def youtube_credentials(*, analytics: bool = False, captions: bool = False) -> Any:
    client_path, token_path = youtube_credential_paths()
    return _credentials(client_path, token_path, analytics=analytics, captions=captions)


def connect_youtube() -> str:
    """Confirm channel identity without uploading or changing video state."""
    credentials = youtube_credentials(analytics=True)
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError

    try:
        service = build("youtube", "v3", credentials=credentials)
        response = service.channels().list(part="snippet", mine=True).execute()
    except HttpError as error:
        raise RuntimeError(
            f"YouTube channel check failed (HTTP {error.resp.status}). Check Data API v3 and account access."
        ) from error
    channels = response.get("items", [])
    if not channels:
        raise RuntimeError("No YouTube channel found for the authorized account.")
    return "\n".join(f"{item['snippet']['title']} ({item['id']})" for item in channels)


def upload_video(
    database_path: str | Path,
    video_id: int,
    *,
    output_dir: str | Path = "data/runs",
    privacy: str = "private",
    dry_run: bool = False,
) -> str | UploadPlan:
    plan = build_upload_plan(database_path, video_id, output_dir=output_dir, privacy=privacy)
    if dry_run:
        return plan
    credentials = youtube_credentials(captions=plan.captions_path is not None)
    try:
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
    except ImportError as error:
        raise RuntimeError("Install YouTube support with: pip install .[youtube]") from error
    service = build("youtube", "v3", credentials=credentials)
    body = {
        "snippet": {
            "title": plan.metadata.title,
            "description": plan.metadata.description,
            "tags": list(plan.metadata.tags),
            "categoryId": plan.metadata.category_id,
            "defaultLanguage": plan.metadata.default_language,
            "defaultAudioLanguage": plan.metadata.default_audio_language,
        },
        "status": {
            "privacyStatus": plan.privacy,
            "containsSyntheticMedia": plan.contains_synthetic_media,
        },
    }
    response = service.videos().insert(
        part="snippet,status", body=body,
        media_body=MediaFileUpload(str(plan.video_path), chunksize=8 * 1024 * 1024, resumable=True),
    ).execute()
    youtube_id = response.get("id")
    if not youtube_id:
        raise RuntimeError("YouTube upload response did not include a video ID.")
    if plan.thumbnail_path:
        service.thumbnails().set(
            videoId=youtube_id,
            media_body=MediaFileUpload(str(plan.thumbnail_path)),
        ).execute()
    if plan.captions_path:
        service.captions().insert(
            part="snippet",
            body={"snippet": {"videoId": youtube_id, "language": "en", "name": "English", "isDraft": False}},
            media_body=MediaFileUpload(str(plan.captions_path), mimetype="application/octet-stream"),
        ).execute()
    return record_uploaded_video(database_path, video_id, str(youtube_id))
