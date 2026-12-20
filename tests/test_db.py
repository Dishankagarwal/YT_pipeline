import sqlite3
import tempfile
import unittest
from pathlib import Path

from yt_tier1_engine.db import (
    create_topic,
    create_video,
    initialize_database,
    transition_video,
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


if __name__ == "__main__":
    unittest.main()
