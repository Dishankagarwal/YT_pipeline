"""SQLite persistence for topics and video workflow state."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, NamedTuple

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


class VideoQueueItem(NamedTuple):
    video_id: int
    topic_title: str
    source_url: str
    status: str
    created_at: str


class DashboardVideo(NamedTuple):
    video_id: int
    topic_title: str
    source_url: str
    source_type: str
    content_horizon: str
    relevance_score: float | None
    status: str
    created_at: str
    updated_at: str


class DiscoveredVideo(NamedTuple):
    video_id: int
    topic_title: str
    source_url: str
    source_type: str
    raw_summary: str
    content_horizon: str


class TopicCandidate(NamedTuple):
    source_title: str
    source_url: str
    source_type: str
    raw_summary: str
    content_horizon: str
    tier1_relevance_score: int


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
                source_type TEXT NOT NULL DEFAULT 'manual',
                content_horizon TEXT NOT NULL DEFAULT 'evergreen',
                raw_summary TEXT NOT NULL DEFAULT '',
                tier1_relevance_score REAL,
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
        topic_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(topics)")
        }
        migrations = {
            "source_type": "TEXT NOT NULL DEFAULT 'manual'",
            "content_horizon": "TEXT NOT NULL DEFAULT 'evergreen'",
            "raw_summary": "TEXT NOT NULL DEFAULT ''",
            "tier1_relevance_score": "REAL",
        }
        for column, definition in migrations.items():
            if column not in topic_columns:
                connection.execute(f"ALTER TABLE topics ADD COLUMN {column} {definition}")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS dossiers (
                id INTEGER PRIMARY KEY,
                video_id INTEGER NOT NULL UNIQUE REFERENCES videos(id),
                dossier_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS script_packages (
                video_id INTEGER PRIMARY KEY REFERENCES videos(id),
                script_json TEXT NOT NULL,
                created_at TEXT NOT NULL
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


def create_topic_video(
    database_path: str | Path,
    source_title: str,
    source_url: str,
    *,
    source_type: str = "manual",
    raw_summary: str = "",
    content_horizon: str = "evergreen",
    tier1_relevance_score: int | None = None,
) -> tuple[int, int]:
    """Create a topic and its initial video record in one transaction."""
    if content_horizon not in {"evergreen", "trending"}:
        raise ValueError(f"Unknown content horizon: {content_horizon}")
    now = _utc_now()
    with _connect(database_path) as connection:
        topic_video = _insert_topic_video(
            connection,
            source_title=source_title,
            source_url=source_url,
            source_type=source_type,
            raw_summary=raw_summary,
            content_horizon=content_horizon,
            tier1_relevance_score=tier1_relevance_score,
            created_at=now,
        )
        if topic_video is None:
            raise RuntimeError("Unable to create topic/video record.")
        return topic_video


def _insert_topic_video(
    connection: sqlite3.Connection,
    *,
    source_title: str,
    source_url: str,
    source_type: str,
    raw_summary: str,
    content_horizon: str,
    tier1_relevance_score: int | None,
    created_at: str,
    ignore_duplicate: bool = False,
) -> tuple[int, int] | None:
    conflict_clause = "ON CONFLICT(source_url) DO NOTHING" if ignore_duplicate else ""
    topic_cursor = connection.execute(
        f"""
        INSERT INTO topics (
            source_title, source_url, source_type, raw_summary,
            content_horizon, tier1_relevance_score, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        {conflict_clause}
        """,
        (
            source_title,
            source_url,
            source_type,
            raw_summary,
            content_horizon,
            tier1_relevance_score,
            created_at,
        ),
    )
    if topic_cursor.rowcount == 0:
        return None
    topic_id = int(topic_cursor.lastrowid)
    video_cursor = connection.execute(
        """
        INSERT INTO videos (topic_id, status, created_at, updated_at)
        VALUES (?, 'DISCOVERED', ?, ?)
        """,
        (topic_id, created_at, created_at),
    )
    return topic_id, int(video_cursor.lastrowid)


def existing_topic_urls(database_path: str | Path) -> set[str]:
    with _connect(database_path) as connection:
        rows = connection.execute("SELECT source_url FROM topics").fetchall()
    return {str(row["source_url"]) for row in rows}


def active_horizon_counts(database_path: str | Path) -> tuple[int, int]:
    """Return evergreen and trending counts for non-failed, non-rejected videos."""
    with _connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT topics.content_horizon, COUNT(*) AS count
            FROM videos
            JOIN topics ON topics.id = videos.topic_id
            WHERE videos.status NOT IN ('FAILED', 'REJECTED')
            GROUP BY topics.content_horizon
            """
        ).fetchall()
    counts = {row["content_horizon"]: row["count"] for row in rows}
    return int(counts.get("evergreen", 0)), int(counts.get("trending", 0))


def save_discovered_topics(
    database_path: str | Path,
    candidates: list[TopicCandidate],
) -> list[int]:
    """Atomically save unique scored candidates and their DISCOVERED video rows."""
    now = _utc_now()
    video_ids: list[int] = []
    with _connect(database_path) as connection:
        for candidate in candidates:
            if candidate.content_horizon not in {"evergreen", "trending"}:
                raise ValueError(
                    f"Unknown content horizon: {candidate.content_horizon}"
                )
            if not 1 <= candidate.tier1_relevance_score <= 10:
                raise ValueError(
                    "Tier-1 relevance scores must be between 1 and 10."
                )
            topic_video = _insert_topic_video(
                connection,
                source_title=candidate.source_title,
                source_url=candidate.source_url,
                source_type=candidate.source_type,
                raw_summary=candidate.raw_summary,
                content_horizon=candidate.content_horizon,
                tier1_relevance_score=candidate.tier1_relevance_score,
                created_at=now,
                ignore_duplicate=True,
            )
            if topic_video is None:
                continue
            _, video_id = topic_video
            video_ids.append(video_id)
    return video_ids


def get_discovered_video(
    database_path: str | Path,
    video_id: int | None = None,
) -> DiscoveredVideo | None:
    """Get one DISCOVERED video, preferring higher-scored topics by default."""
    query = """
        SELECT videos.id AS video_id, topics.source_title, topics.source_url,
               topics.source_type, topics.raw_summary, topics.content_horizon
        FROM videos
        JOIN topics ON topics.id = videos.topic_id
        WHERE videos.status = 'DISCOVERED'
    """
    params: tuple[int, ...] = ()
    if video_id is not None:
        query += " AND videos.id = ?"
        params = (video_id,)
    else:
        query += " ORDER BY topics.tier1_relevance_score DESC, videos.id ASC LIMIT 1"
    with _connect(database_path) as connection:
        row = connection.execute(query, params).fetchone()
    if row is None:
        return None
    return DiscoveredVideo(
        video_id=row["video_id"],
        topic_title=row["source_title"],
        source_url=row["source_url"],
        source_type=row["source_type"],
        raw_summary=row["raw_summary"],
        content_horizon=row["content_horizon"],
    )


def list_videos(database_path: str | Path) -> list[VideoQueueItem]:
    """Return queued videos in creation order."""
    with _connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT videos.id, topics.source_title, topics.source_url,
                   videos.status, videos.created_at
            FROM videos
            JOIN topics ON topics.id = videos.topic_id
            ORDER BY videos.id
            """
        ).fetchall()
    return [
        VideoQueueItem(
            video_id=row["id"],
            topic_title=row["source_title"],
            source_url=row["source_url"],
            status=row["status"],
            created_at=row["created_at"],
        )
        for row in rows
    ]


def list_dashboard_videos(database_path: str | Path) -> list[DashboardVideo]:
    with _connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT videos.id AS video_id, topics.source_title, topics.source_url,
                   topics.source_type, topics.content_horizon,
                   topics.tier1_relevance_score, videos.status,
                   videos.created_at, videos.updated_at
            FROM videos
            JOIN topics ON topics.id = videos.topic_id
            ORDER BY videos.updated_at DESC, videos.id DESC
            """
        ).fetchall()
    return [_dashboard_video_from_row(row) for row in rows]


def _dashboard_video_from_row(row: sqlite3.Row) -> DashboardVideo:
    return DashboardVideo(
        video_id=row["video_id"],
        topic_title=row["source_title"],
        source_url=row["source_url"],
        source_type=row["source_type"],
        content_horizon=row["content_horizon"],
        relevance_score=row["tier1_relevance_score"],
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def get_dashboard_video(
    database_path: str | Path,
    video_id: int,
) -> DashboardVideo | None:
    with _connect(database_path) as connection:
        row = connection.execute(
            """
            SELECT videos.id AS video_id, topics.source_title, topics.source_url,
                   topics.source_type, topics.content_horizon,
                   topics.tier1_relevance_score, videos.status,
                   videos.created_at, videos.updated_at
            FROM videos
            JOIN topics ON topics.id = videos.topic_id
            WHERE videos.id = ?
            """,
            (video_id,),
        ).fetchone()
    return None if row is None else _dashboard_video_from_row(row)


def save_research_dossier(
    database_path: str | Path,
    video_id: int,
    dossier_json: str,
) -> int:
    """Save a dossier and advance its video from DISCOVERED to RESEARCHED."""
    now = _utc_now()
    with _connect(database_path) as connection:
        video = connection.execute(
            "SELECT status FROM videos WHERE id = ?", (video_id,)
        ).fetchone()
        if video is None:
            raise LookupError(f"Video not found: {video_id}")
        if video["status"] != "DISCOVERED":
            raise ValueError(
                "A dossier can only be added to a DISCOVERED video; "
                f"video #{video_id} is {video['status']}."
            )

        cursor = connection.execute(
            """
            INSERT INTO dossiers (video_id, dossier_json, created_at)
            VALUES (?, ?, ?)
            """,
            (video_id, dossier_json, now),
        )
        connection.execute(
            "UPDATE videos SET status = 'RESEARCHED', updated_at = ? WHERE id = ?",
            (now, video_id),
        )
        return int(cursor.lastrowid)


def get_research_dossier(database_path: str | Path, video_id: int) -> str | None:
    """Return a video's saved dossier JSON, if one exists."""
    with _connect(database_path) as connection:
        row = connection.execute(
            "SELECT dossier_json FROM dossiers WHERE video_id = ?", (video_id,)
        ).fetchone()
    return None if row is None else str(row["dossier_json"])


def get_researched_video_id(
    database_path: str | Path,
    video_id: int | None = None,
) -> int | None:
    query = """
        SELECT videos.id
        FROM videos
        JOIN topics ON topics.id = videos.topic_id
        WHERE videos.status = 'RESEARCHED'
    """
    params: tuple[int, ...] = ()
    if video_id is not None:
        query += " AND videos.id = ?"
        params = (video_id,)
    else:
        query += " ORDER BY topics.tier1_relevance_score DESC, videos.id ASC LIMIT 1"
    with _connect(database_path) as connection:
        row = connection.execute(query, params).fetchone()
    return None if row is None else int(row["id"])


def save_script_package(
    database_path: str | Path,
    video_id: int,
    script_json: str,
) -> None:
    """Persist a generated package and advance RESEARCHED to PACKAGED atomically."""
    now = _utc_now()
    with _connect(database_path) as connection:
        video = connection.execute(
            "SELECT status FROM videos WHERE id = ?", (video_id,)
        ).fetchone()
        if video is None:
            raise LookupError(f"Video not found: {video_id}")
        if video["status"] != "RESEARCHED":
            raise ValueError(
                "A script package can only be saved for a RESEARCHED video; "
                f"video #{video_id} is {video['status']}."
            )

        connection.execute(
            """
            INSERT INTO script_packages (video_id, script_json, created_at)
            VALUES (?, ?, ?)
            """,
            (video_id, script_json, now),
        )
        connection.execute(
            "UPDATE videos SET status = 'PACKAGED', updated_at = ? WHERE id = ?",
            (now, video_id),
        )


def get_script_package(database_path: str | Path, video_id: int) -> str | None:
    with _connect(database_path) as connection:
        row = connection.execute(
            "SELECT script_json FROM script_packages WHERE video_id = ?",
            (video_id,),
        ).fetchone()
    return None if row is None else str(row["script_json"])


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
