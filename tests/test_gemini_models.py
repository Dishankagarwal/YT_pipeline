import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from google.genai import errors, types

from yt_tier1_engine.gemini_models import (
    configured_model_chain,
    generate_content_with_fallback,
)


class GeminiModelFallbackTests(unittest.TestCase):
    @patch("yt_tier1_engine.gemini_models.time.sleep")
    def test_search_quota_visits_each_model_once(self, sleep):
        client = Mock()
        client.models.generate_content.side_effect = errors.APIError(
            429, {"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exhausted"}},
        )
        with self.assertRaises(errors.APIError):
            generate_content_with_fallback(
                client, model_chain=("one", "two", "three", "four"), contents="topic",
                task="grounded research",
                config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())]),
            )
        self.assertEqual(client.models.generate_content.call_count, 4)
        self.assertEqual(sleep.call_args_list, [call(1)] * 3)

    def test_configured_model_chain_preserves_order_and_removes_duplicates(self) -> None:
        self.assertEqual(
            configured_model_chain(
                [
                    "gemini-3.5-flash-lite",
                    "gemini-3.1-flash-lite",
                    "gemini-3.5-flash-lite",
                ],
                task="research",
            ),
            ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"),
        )
        self.assertEqual(
            configured_model_chain("gemini-3.5-flash-lite", task="scoring"),
            ("gemini-3.5-flash-lite",),
        )

    @patch("yt_tier1_engine.gemini_models.time.sleep")
    def test_falls_back_to_next_model_after_rate_limit_retries(self, sleep) -> None:
        client = SimpleNamespace(models=SimpleNamespace(generate_content=Mock()))
        success = SimpleNamespace(text="ok")
        exhausted = errors.APIError(
            429,
            {"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}},
        )
        client.models.generate_content.side_effect = [exhausted] * 4 + [success]

        response, selected_model = generate_content_with_fallback(
            client,
            model_chain=("primary", "backup"),
            contents="test",
            config=types.GenerateContentConfig(),
            task="test task",
        )

        self.assertIs(response, success)
        self.assertEqual(selected_model, "backup")
        self.assertEqual(
            [
                item.kwargs["model"]
                for item in client.models.generate_content.call_args_list
            ],
            ["primary"] * 4 + ["backup"],
        )
        self.assertEqual(sleep.call_args_list, [call(1), call(2), call(4)])

    def test_does_not_fall_back_for_non_quota_api_errors(self) -> None:
        client = SimpleNamespace(models=SimpleNamespace(generate_content=Mock()))
        client.models.generate_content.side_effect = errors.APIError(
            400,
            {"error": {"status": "INVALID_ARGUMENT", "message": "Bad request"}},
        )

        with self.assertRaises(errors.APIError):
            generate_content_with_fallback(
                client,
                model_chain=("primary", "backup"),
                contents="test",
                config=types.GenerateContentConfig(),
                task="test task",
            )

        self.assertEqual(client.models.generate_content.call_count, 1)

    @patch("yt_tier1_engine.gemini_models.time.sleep")
    def test_retries_then_falls_back_when_model_is_unavailable(self, sleep) -> None:
        client = SimpleNamespace(models=SimpleNamespace(generate_content=Mock()))
        unavailable = errors.APIError(
            503,
            {"error": {"status": "UNAVAILABLE", "message": "High demand"}},
        )
        success = SimpleNamespace(text="ok")
        client.models.generate_content.side_effect = [unavailable, unavailable, success]

        response, selected_model = generate_content_with_fallback(
            client,
            model_chain=("busy-model", "available-model"),
            contents="test",
            config=types.GenerateContentConfig(),
            task="test task",
        )

        self.assertIs(response, success)
        self.assertEqual(selected_model, "available-model")
        self.assertEqual(
            [item.kwargs["model"] for item in client.models.generate_content.call_args_list],
            ["busy-model", "busy-model", "available-model"],
        )
        self.assertEqual(sleep.call_args_list, [call(1)])


if __name__ == "__main__":
    unittest.main()
