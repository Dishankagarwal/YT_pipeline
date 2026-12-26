"""YouTube Data API uploader, isolated behind the optional ``youtube`` extra."""

from __future__ import annotations

import json
import logging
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
    made_for_kids: bool | None = None
    warnings: tuple[str, ...] = ()


def _nonempty(path: Path | None) -> bool:
    return path is not None and path.is_file() and path.stat().st_size > 0


def _chapters(scenes: list[dict], captions: Path) -> list[str]:
    """Use exact scene starts from script-aligned captions, never guessed timings."""
    if len(scenes) < 3 or not _nonempty(captions):
        return []
    from yt_tier1_engine.render import _read_srt_captions

    cues = _read_srt_captions(captions, fps=1000)
    if not cues:
        return []
    starts = []
    index = 0
    for scene in scenes:
        words = scene.get("narration", "").split()
        if not words or index >= len(cues):
            return []
        second = cues[index]["startFrame"] // 1000
        spoken = []
        while len(spoken) < len(words) and index < len(cues):
            spoken.extend(cues[index]["text"].split())
            index += 1
        if spoken != words:
            return []
        title = " ".join((scene.get("on_screen_text") or "").split())
        if title and (not starts or second - starts[-1][0] >= 10):
            starts.append((second, title))
    if index != len(cues) or not starts or starts[0][0] != 0:
        return []
    if cues[-1]["endFrame"] // 1000 - starts[-1][0] < 10:
        starts.pop()
    if len(starts) < 3:
        return []
    return [f"{s // 60:02}:{s % 60:02} {title}" for s, title in starts]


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
    if video.status != "QA_APPROVED":
        raise ValueError(f"Upload requires QA_APPROVED status; video #{video_id} is {video.status}.")
    return _prepare_metadata(database_path, video_id, output_dir, privacy, video.topic_title)


def _prepare_metadata(
    database_path: str | Path, video_id: int, output_dir: str | Path, privacy: str, topic_title: str
) -> UploadPlan:
    record = get_upload_record(database_path, video_id) or {}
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
    title = str(script.get("selected_title") or topic_title).strip()
    if not title or len(title) > 100 or any(c in title for c in "<>\r\n"):
        raise ValueError("YouTube title must be one line of 1–100 characters without angle brackets.")
    description = str(script.get("description") or "").strip()
    # ScriptArtifact already includes a bulleted source list. Merge it with
    # the dossier once, preserving custom descriptions and their formatting.
    script_urls = script.get("source_urls") or []
    if script_urls:
        generated_sources = "\n\nSources:\n" + "\n".join(f"- {url}" for url in script_urls)
        description = description.removesuffix(generated_sources).rstrip()
    source_urls = list(dict.fromkeys(
        [*script_urls, *(dossier.get("source_urls") or [])]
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
    warnings = []
    captions = run_dir / "captions.srt"
    chapters = _chapters(script.get("scenes") or [], captions)
    if chapters:
        sections.append("Chapters\n" + "\n".join(chapters))
    elif not _nonempty(captions):
        warnings.append("No English caption file. Chapters omitted.")
    else:
        warnings.append("No matching scene timings for automatic chapters.")
    if source_urls:
        sections.append("Sources:\n" + "\n".join(source_urls))
    if credits:
        sections.append("Media attributions:\n" + "\n".join(credits))
    text = "\n\n".join(sections)
    if len(text.encode("utf-8")) > 5000 or any(c in text for c in "<>"):
        raise ValueError("Description must fit 5,000 UTF-8 bytes without angle brackets. Review credits and chapters.")
    selected = record.get("thumbnail_index")
    if selected is not None:
        thumbnail = run_dir / f"thumbnail_{selected}.png"
        if not _nonempty(thumbnail):
            raise ValueError("The approved thumbnail is missing or empty.")
    else:
        thumbnail = next((path for path in sorted(run_dir.glob("thumbnail*")) if _nonempty(path)), None)
    if not thumbnail:
        warnings.append("No custom thumbnail available.")
    elif thumbnail.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("Selected thumbnail exceeds 2 MB.")
    audience = record.get("made_for_kids")
    if audience is None:
        warnings.append("Audience unset. Choose the audience at Gate 2 or in YouTube Studio.")
    return UploadPlan(
        video_path=final_video,
        thumbnail_path=thumbnail,
        captions_path=captions if _nonempty(captions) else None,
        metadata=UploadMetadata(
            title=title,
            description=text,
            tags=["science", "technology", "documentary"],
        ),
        contains_synthetic_media=bool(record and record["synthetic_disclosure"]),
        privacy=privacy,
        made_for_kids=None if audience is None else bool(audience),
        warnings=tuple(warnings),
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
    if plan.made_for_kids is not None:
        body["status"]["selfDeclaredMadeForKids"] = plan.made_for_kids
    response = service.videos().insert(
        part="snippet,status", body=body,
        media_body=MediaFileUpload(str(plan.video_path), chunksize=8 * 1024 * 1024, resumable=True),
    ).execute()
    youtube_id = response.get("id")
    if not youtube_id:
        raise RuntimeError("YouTube upload response did not include a video ID.")
    # The remote video exists even if YouTube rejects an optional attachment.
    # Persist its identity before any further requests so retries cannot duplicate it.
    url = record_uploaded_video(database_path, video_id, str(youtube_id))
    for name, path in (("thumbnail", plan.thumbnail_path), ("captions", plan.captions_path)):
        if not path:
            continue
        try:
            if name == "thumbnail":
                service.thumbnails().set(
                    videoId=youtube_id, media_body=MediaFileUpload(str(path)),
                ).execute()
            else:
                service.captions().insert(
                    part="snippet",
                    body={"snippet": {"videoId": youtube_id, "language": "en", "name": "English", "isDraft": False}},
                    media_body=MediaFileUpload(str(path), mimetype="application/octet-stream"),
                ).execute()
        except Exception as error:
            status = getattr(getattr(error, "resp", None), "status", None)
            reason = f"HTTP {status}" if status else type(error).__name__
            logging.getLogger(__name__).warning(
                "Video %s uploaded. Could not attach %s (%s). Check YouTube Studio "
                "for this video before retrying the attachment.", youtube_id, name, reason,
            )
    return url
