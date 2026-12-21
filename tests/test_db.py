import sqlite3
import tempfile
import unittest
from pathlib import Path

from yt_tier1_engine.db import (
    create_topic,
    create_video,
    get_researched_video_id,
    get_script_package,
    initialize_database,
    save_research_dossier,
    save_discovered_topics,
    save_script_package,
    transition_video,
    TopicCandidate,
)


class VideoStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "data" / "pipeline.db"
        initialize_database(self.database_path)
        topic_id = create_topic(
            self.database_path,
            "Example technology case study",
            "https://example.org/topic",
        )
        self.video_id = create_video(self.database_path, topic_id)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_video_can_advance_through_approval_gates(self) -> None:
        for state in ("RESEARCHED", "PACKAGED", "SCRIPT_APPROVED", "RENDERED"):
            transition_video(self.database_path, self.video_id, state)

        connection = sqlite3.connect(self.database_path)
        try:
            row = connection.execute(
                "SELECT status FROM videos WHERE id = ?", (self.video_id,)
            ).fetchone()
        finally:
            connection.close()

        self.assertEqual(row[0], "RENDERED")

    def test_video_cannot_skip_script_approval(self) -> None:
        with self.assertRaisesRegex(ValueError, "Invalid video state transition"):
            transition_video(self.database_path, self.video_id, "RENDERED")

    def test_terminal_failure_cannot_resume_implicitly(self) -> None:
        transition_video(self.database_path, self.video_id, "FAILED")

        with self.assertRaisesRegex(ValueError, "Invalid video state transition"):
            transition_video(self.database_path, self.video_id, "RESEARCHED")

    def test_unknown_video_raises_lookup_error(self) -> None:
        with self.assertRaisesRegex(LookupError, "Video not found"):
            transition_video(self.database_path, 999, "RESEARCHED")

    def test_existing_database_is_migrated_with_ingestion_fields(self) -> None:
        legacy_path = Path(self.temp_dir.name) / "legacy.db"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.execute(
                """
                CREATE TABLE topics (
                    id INTEGER PRIMARY KEY,
                    source_title TEXT NOT NULL,
                    source_url TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                )
                """
            )
        finally:
            connection.close()
        initialize_database(legacy_path)

        connection = sqlite3.connect(legacy_path)
        try:
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(topics)")
            }
        finally:
            connection.close()

        self.assertTrue(
            {
                "source_type",
                "content_horizon",
                "raw_summary",
                "tier1_relevance_score",
            }.issubset(columns)
        )

    def test_discovered_topic_batch_is_atomic_and_skips_duplicate_urls(self) -> None:
        candidate = TopicCandidate(
            source_title="Topic",
            source_url="https://example.org/duplicate",
            source_type="rss",
            raw_summary="Summary",
            content_horizon="evergreen",
            tier1_relevance_score=8,
        )

        video_ids = save_discovered_topics(
            self.database_path, [candidate, candidate]
        )

        self.assertEqual(len(video_ids), 1)
        connection = sqlite3.connect(self.database_path)
        try:
            topic_count = connection.execute("SELECT COUNT(*) FROM topics").fetchone()[0]
            video_count = connection.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual((topic_count, video_count), (2, 2))

    def test_script_package_persists_and_advances_researched_video(self) -> None:
        save_research_dossier(
            self.database_path,
            self.video_id,
            '{"topic_title":"Example","source_urls":["https://example.org/source"]}',
        )
        self.assertEqual(
            get_researched_video_id(self.database_path),
            self.video_id,
        )

        script_json = '{"selected_title":"Example script"}'
        save_script_package(self.database_path, self.video_id, script_json)

        self.assertEqual(get_script_package(self.database_path, self.video_id), script_json)
        self.assertIsNone(get_researched_video_id(self.database_path))
        transition_video(self.database_path, self.video_id, "SCRIPT_APPROVED")

    def test_script_package_requires_researched_video(self) -> None:
        with self.assertRaisesRegex(ValueError, "only be saved for a RESEARCHED video"):
            save_script_package(self.database_path, self.video_id, "{}")


if __name__ == "__main__":
    unittest.main()
