import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from google.genai import errors, types

from yt_tier1_engine.db import initialize_database
from yt_tier1_engine.gemini_models import generate_content_with_fallback
from yt_tier1_engine.usage import set_daily_limit, usage_summary


class UsageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "db.sqlite"
        initialize_database(self.path)
        self.client = Mock()
        self.generate = self.client.models.generate_content
        self.success = SimpleNamespace(
            usage_metadata=SimpleNamespace(prompt_token_count=75, total_token_count=100),
        )
        self.generate.return_value = self.success
        self.error = errors.APIError(503, {"error": {"status": "UNAVAILABLE"}})

    def call(self):
        return generate_content_with_fallback(
            self.client, model_chain=("one", "two"), task="script body", contents="secret prompt",
            config=types.GenerateContentConfig(), database_path=self.path, video_id=7,
        )

    @patch.dict("os.environ", {"GEMINI_RATES_INR": '{"two":[100,200]}'})
    @patch("yt_tier1_engine.gemini_models.time.sleep")
    def test_retry_switch_and_token_estimates(self, sleep):
        self.generate.side_effect = [self.error, self.error, self.success]
        self.call()
        summary = usage_summary(self.path)
        stats = summary["today"]
        self.assertEqual(stats["requests"], 3)
        self.assertEqual(stats["failed"], 2)
        self.assertEqual(stats["fallbacks"], 1)
        self.assertEqual(stats["retries"], 1)
        self.assertEqual(stats["tokens"], 100)
        self.assertEqual(stats["measured"], 1)
        self.assertAlmostEqual(stats["estimated_inr"], 0.0125)
        self.assertEqual(summary["breakdown"][0]["video_id"], 7)
        self.assertNotIn("secret prompt", str(summary))

    @patch("yt_tier1_engine.gemini_models.time.sleep")
    def test_retry_is_blocked_at_limit(self, sleep):
        set_daily_limit(self.path, 1)
        self.generate.side_effect = self.error
        with self.assertRaisesRegex(RuntimeError, "Daily Gemini limit"):
            self.call()
        self.assertEqual(self.generate.call_count, 1)
        self.assertEqual(usage_summary(self.path)["today"]["requests"], 1)

    def test_parallel_limit_and_reset(self):
        set_daily_limit(self.path, 1)
        def attempt(_):
            try:
                self.call()
                return True
            except RuntimeError as error:
                self.assertIn("Daily Gemini limit", str(error))
                return False

        with patch("yt_tier1_engine.usage.date") as clock:
            clock.today.return_value = date(2026, 12, 1)
            with ThreadPoolExecutor(max_workers=6) as pool:
                self.assertEqual(sum(pool.map(attempt, range(6))), 1)
            self.assertEqual(self.generate.call_count, 1)
            clock.today.return_value = date(2026, 12, 2)
            self.call()
            self.assertEqual(usage_summary(self.path)["month"]["requests"], 2)
            clock.today.return_value = date(2027, 1, 1)
            self.assertEqual(usage_summary(self.path)["month"]["requests"], 0)

    def test_zero_pauses_and_missing_metadata_is_unknown(self):
        set_daily_limit(self.path, 0)
        with self.assertRaisesRegex(RuntimeError, "Daily Gemini limit"):
            self.call()
        self.generate.assert_not_called()
        set_daily_limit(self.path, None)
        self.generate.return_value = SimpleNamespace()
        self.call()
        stats = usage_summary(self.path)["today"]
        self.assertEqual(stats["measured"], 0)
        self.assertIsNone(stats["estimated_inr"])
