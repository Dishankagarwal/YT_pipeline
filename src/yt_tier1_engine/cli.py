"""Command-line entry point for the local MVP workflow."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv

from yt_tier1_engine.db import create_topic_video, initialize_database, list_videos
from yt_tier1_engine.ingest import ingest_topics
from yt_tier1_engine.research import research_video
from yt_tier1_engine.script_gen import generate_script
from yt_tier1_engine.validation import validate_topic


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yt-tier1",
        description="Discover topics, research them, and draft scripts.",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=Path("data/pipeline.db"),
        help="SQLite database path (default: data/pipeline.db)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    add_topic = commands.add_parser("add-topic", help="Add a topic to the queue")
    add_topic.add_argument("--title", required=True, help="Topic working title")
    add_topic.add_argument("--url", required=True, help="Source URL")

    commands.add_parser("queue", help="List queued videos")

    ingest = commands.add_parser(
        "ingest", help="Fetch and score candidate topics from configured sources"
    )
    ingest.add_argument("--limit", type=int, default=10)
    ingest.add_argument("--config", type=Path, default=Path("config/niche_config.yaml"))

    research = commands.add_parser(
        "research", help="Research the top discovered topic using Gemini Search grounding"
    )
    research.add_argument(
        "--video-id",
        type=int,
        help="Specific discovered video ID (default: highest-scored discovered topic)",
    )
    research.add_argument("--config", type=Path, default=Path("config/niche_config.yaml"))
    research.add_argument("--output-dir", type=Path, default=Path("data/runs"))

    draft = commands.add_parser(
        "draft", help="Generate a packaging-first script from a saved dossier"
    )
    draft.add_argument(
        "--video-id",
        type=int,
        help="Specific RESEARCHED video ID (default: highest-scored researched topic)",
    )
    draft.add_argument("--config", type=Path, default=Path("config/niche_config.yaml"))
    draft.add_argument("--output-dir", type=Path, default=Path("data/runs"))
    draft.add_argument(
        "--feedback",
        type=Path,
        default=Path("data/weekly_feedback.md"),
        help="Optional analytics feedback file",
    )
    draft.add_argument(
        "--allow-uncorroborated",
        action="store_true",
        help="Allow uncorroborated dossier facts in the draft; the package will require fact-checking",
    )

    dashboard = commands.add_parser(
        "dashboard", help="Run the local topic and video review dashboard"
    )
    dashboard.add_argument("--config", type=Path, default=Path("config/niche_config.yaml"))
    dashboard.add_argument("--output-dir", type=Path, default=Path("data/runs"))
    dashboard.add_argument("--port", type=int, default=8765)

    build = commands.add_parser(
        "build", help="Render an approved script package into a 1080p video"
    )
    build.add_argument("--video-id", type=int, required=True)
    build.add_argument("--output-dir", type=Path, default=Path("data/runs"))
    build.add_argument(
        "--whisper-captions",
        action="store_true",
        help="Use optional faster-whisper transcription instead of script-synced captions",
    )
    return parser


def _load_environment(dotenv_path: Path | None = None) -> None:
    load_dotenv(dotenv_path=dotenv_path, override=False)


def main(argv: list[str] | None = None) -> int:
    _load_environment()
    args = _build_parser().parse_args(argv)
    try:
        initialize_database(args.database)

        if args.command == "add-topic":
            title, url = validate_topic(args.title, args.url)
            _, video_id = create_topic_video(args.database, title, url)
            print(f"Added video #{video_id}: {title} [DISCOVERED]")
            return 0

        if args.command == "ingest":
            result = ingest_topics(
                database_path=args.database,
                config_path=args.config,
                gemini_api_key=os.environ.get("GEMINI_API_KEY"),
                youtube_api_key=os.environ.get("YOUTUBE_API_KEY"),
                sec_user_agent=os.environ.get("SEC_USER_AGENT"),
                limit=args.limit,
            )
            print(f"Queued {result.queued_count} new topic(s).")
            for warning in result.warnings:
                print(f"warning: {warning}", file=sys.stderr)
            return 0

        if args.command == "research":
            dossier_path = research_video(
                database_path=args.database,
                video_id=args.video_id,
                config_path=args.config,
                api_key=os.environ.get("GEMINI_API_KEY"),
                output_dir=args.output_dir,
            )
            print(f"Research complete: {dossier_path}")
            return 0

        if args.command == "draft":
            script_path = generate_script(
                database_path=args.database,
                video_id=args.video_id,
                config_path=args.config,
                api_key=os.environ.get("GEMINI_API_KEY"),
                output_dir=args.output_dir,
                weekly_feedback_path=args.feedback,
                allow_uncorroborated=args.allow_uncorroborated,
            )
            print(f"Script package complete: {script_path}")
            return 0

        if args.command == "dashboard":
            from yt_tier1_engine.dashboard import serve_dashboard

            serve_dashboard(
                database_path=args.database,
                config_path=args.config,
                output_dir=args.output_dir,
                port=args.port,
            )
            return 0

        if args.command == "build":
            from yt_tier1_engine.render import build_approved_video

            result = build_approved_video(
                database_path=args.database,
                video_id=args.video_id,
                output_dir=args.output_dir,
                use_whisper=args.whisper_captions,
            )
            print(f"Rendered video: {result.final_video}")
            print(f"Captions: {result.captions}")
            print(f"Thumbnails: {', '.join(str(path) for path in result.thumbnails)}")
            print(f"TTS characters: {result.tts_char_count}")
            return 0

        videos = list_videos(args.database)
        if not videos:
            print("The video queue is empty.")
            return 0

        print("ID  STATUS       TOPIC                               SOURCE")
        for video in videos:
            print(
                f"{video.video_id:<3} "
                f"{video.status:<12} "
                f"{video.topic_title:<35} "
                f"{video.source_url}"
            )
        return 0
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except LookupError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except RuntimeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except sqlite3.IntegrityError as error:
        if "topics.source_url" in str(error):
            print("error: a topic with this source URL already exists.", file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    raise SystemExit(main())
