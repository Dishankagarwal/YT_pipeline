"""SQLite persistence for topics and video workflow state."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

VIDEO_STATES = (
    "DISCOVERED",
    "RESEARCHED",
    "PACKAGED",
    "SCRIPT_APPROVED",
    "RENDERED",
    "QA_APPROVED",
    "UPLOADED",
    "ANALYZED",
    "NEEDS_REVIEW",
    "FAILED",
    "REJECTED",
)

_FORWARD_TRANSITIONS = {
    "DISCOVERED": {"RESEARCHED", "NEEDS_REVIEW", "FAILED", "REJECTED"},
    "RESEARCHED": {"PACKAGED", "NEEDS_REVIEW", "FAILED", "REJECTED"},
    "PACKAGED": {"SCRIPT_APPROVED", "NEEDS_REVIEW", "FAILED", "REJECTED"},
    "SCRIPT_APPROVED": {"RENDERED", "NEEDS_REVIEW", "FAILED", "REJECTED"},
    "RENDERED": {"QA_APPROVED", "NEEDS_REVIEW", "FAILED", "REJECTED"},
    "QA_APPROVED": {"UPLOADED", "NEEDS_REVIEW", "FAILED", "REJECTED"},
    "UPLOADED": {"ANALYZED", "NEEDS_REVIEW", "FAILED"},
    "ANALYZED": set(),
    "NEEDS_REVIEW": set(),
    "FAILED": set(),
    "REJECTED": set(),
}


@contextmanager
def _connect(database_path: str | Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize_database(database_path: str | Path) -> None:
    """Create the database directory and MVP schema if they do not exist."""
    path = Path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    states_sql = ", ".join(f"'{state}'" for state in VIDEO_STATES)
    with _connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS topics (
                id INTEGER PRIMARY KEY,
                source_title TEXT NOT NULL,
                source_url TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS videos (
                id INTEGER PRIMARY KEY,
                topic_id INTEGER NOT NULL REFERENCES topics(id),
                status TEXT NOT NULL CHECK (status IN ({states_sql})),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )


def create_topic(
    database_path: str | Path,
    source_title: str,
    source_url: str,
) -> int:
    """Insert a topic and return its database ID."""
    with _connect(database_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO topics (source_title, source_url, created_at)
            VALUES (?, ?, ?)
            """,
            (source_title, source_url, _utc_now()),
        )
        return int(cursor.lastrowid)


def create_video(database_path: str | Path, topic_id: int) -> int:
    """Create a video workflow record in the DISCOVERED state."""
    now = _utc_now()
    with _connect(database_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO videos (topic_id, status, created_at, updated_at)
            VALUES (?, 'DISCOVERED', ?, ?)
            """,
            (topic_id, now, now),
        )
        return int(cursor.lastrowid)


def transition_video(
    database_path: str | Path,
    video_id: int,
    new_status: str,
) -> None:
    """Advance a video to a permitted state or raise an explicit error."""
    if new_status not in VIDEO_STATES:
        raise ValueError(f"Unknown video state: {new_status}")

    with _connect(database_path) as connection:
        current = connection.execute(
            "SELECT status FROM videos WHERE id = ?", (video_id,)
        ).fetchone()
        if current is None:
            raise LookupError(f"Video not found: {video_id}")

        old_status = current["status"]
        if new_status not in _FORWARD_TRANSITIONS[old_status]:
            raise ValueError(
                f"Invalid video state transition: {old_status} -> {new_status}"
            )

        connection.execute(
            "UPDATE videos SET status = ?, updated_at = ? WHERE id = ?",
            (new_status, _utc_now(), video_id),
        )
