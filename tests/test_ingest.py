import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from yt_tier1_engine.db import (
    active_horizon_counts,
    initialize_database,
    list_videos,
)
from yt_tier1_engine.ingest import (
    Candidate,
    ScoredCandidate,
    USER_AGENT,
    _fetch_feed_candidates,
    _parse_duration_seconds,
    fetch_youtube_outliers,
    ingest_topics,
    load_config,
    score_candidates,
    select_by_content_mix,
)


class IngestTests(unittest.TestCase):
    def test_duration_parser_handles_youtube_iso_durations(self) -> None:
        self.assertEqual(_parse_duration_seconds("PT1H2M3S"), 3723)
        self.assertEqual(_parse_duration_seconds("PT60S"), 60)
        self.assertEqual(_parse_duration_seconds("invalid"), 0)

    @patch("yt_tier1_engine.ingest._get_json")
    def test_youtube_outlier_uses_recent_long_form_median(self, get_json) -> None:
        now = "2026-12-20T12:00:00Z"
        uploads = [{"contentDetails": {"videoId": f"video-{index}"}} for index in range(21)]
        details = []
        for index in range(21):
            details.append(
                {
                    "id": f"video-{index}",
                    "snippet": {
                        "title": f"Video {index}",
                        "description": "Description",
                        "publishedAt": now if index == 0 else "2026-10-01T12:00:00Z",
                    },
                    "contentDetails": {
                        "duration": "PT1M" if index == 1 else "PT10M"
                    },
                    "statistics": {"viewCount": "5000" if index == 0 else "100"},
                }
            )
        get_json.side_effect = [
            {"items": [{"id": "channel-id", "contentDetails": {"relatedPlaylists": {"uploads": "uploads-id"}}}]},
            {"items": uploads},
            {"items": details},
        ]

        candidates = fetch_youtube_outliers(
            {"handle": "@example", "content_horizon": "evergreen"},
            "youtube-key",
            {
                "max_channel_pages": 2,
                "minimum_video_length_seconds": 420,
                "median_window_videos": 20,
                "outlier_lookback_days": 45,
                "outlier_multiplier": 3,
            },
        )

        self.assertEqual([candidate.url for candidate in candidates], [
            "https://www.youtube.com/watch?v=video-0"
        ])
        self.assertIn("50.0x", candidates[0].summary)
        self.assertEqual(get_json.call_args_list[0].args[1]["forHandle"], "example")

    @patch("yt_tier1_engine.ingest._read_url")
    def test_rss_feed_maps_entries_to_horizon_candidates(self, read_url) -> None:
        read_url.return_value = b"""<?xml version="1.0"?>
            <rss version="2.0"><channel><item>
            <title>New chip design</title><link>https://example.org/chip</link>
            <description>Details &amp; analysis</description>
            </item></channel></rss>"""
        candidates = _fetch_feed_candidates(
            {
                "name": "Example RSS",
                "type": "rss",
                "content_horizon": "evergreen",
                "url": "https://example.org/feed",
            },
            hn_story_limit=10,
            sec_user_agent=None,
        )

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].content_horizon, "evergreen")
        self.assertIn("Details & analysis", candidates[0].summary)
        self.assertEqual(
            read_url.call_args.args[1],
            {"User-Agent": USER_AGENT},
        )

    def test_config_uses_case_study_feeds_and_supported_gemini_models(self) -> None:
        config_path = Path(__file__).parents[1] / "config" / "niche_config.yaml"
        config = load_config(config_path)
        feed_names = {feed["name"] for feed in config["feeds"]}
        self.assertNotIn("arXiv AI", feed_names)
        self.assertEqual(
            feed_names,
            {
                "SEC EDGAR 10-K filings",
                "Hacker News top stories",
                "Ars Technica Technology",
                "TechCrunch",
            },
        )
        self.assertEqual(len(config["benchmark_channels"]), 6)
        supported_text_models = {
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
        }
        for task in ("scoring", "research", "script"):
            model_chain = config["models"][task]
            self.assertTrue(model_chain)
            self.assertEqual(len(model_chain), len(set(model_chain)))
            self.assertTrue(set(model_chain).issubset(supported_text_models))

    @patch("yt_tier1_engine.ingest._get_json")
    def test_hacker_news_feed_reads_top_story_candidates(self, get_json) -> None:
        get_json.side_effect = [
            [123],
            {
                "type": "story",
                "title": "AI infrastructure update",
                "url": "https://example.org/news",
                "text": "Story <b>details</b>",
            },
        ]
        candidates = _fetch_feed_candidates(
            {
                "name": "HN",
                "type": "hn",
                "content_horizon": "trending",
                "url": "https://example.org/topstories",
                "item_url_template": "https://example.org/item/{story_id}",
            },
            hn_story_limit=10,
            sec_user_agent=None,
        )

        self.assertEqual(candidates[0].url, "https://example.org/news")
        self.assertEqual(candidates[0].summary, "Story details")
        self.assertEqual(candidates[0].content_horizon, "trending")

    def test_content_mix_selects_configured_evergreen_trending_counts(self) -> None:
        candidates = [
            ScoredCandidate(
                Candidate(
                    title=f"Evergreen {index}",
                    url=f"https://example.org/e{index}",
                    source_type="rss",
                    summary="",
                    content_horizon="evergreen",
                ),
                score=max(5, 10 - index),
                rationale="relevance",
            )
            for index in range(7)
        ] + [
            ScoredCandidate(
                Candidate(
                    title=f"Trending {index}",
                    url=f"https://example.org/t{index}",
                    source_type="rss",
                    summary="",
                    content_horizon="trending",
                ),
                score=10 - index,
                rationale="relevance",
            )
            for index in range(3)
        ]

        selected = select_by_content_mix(
            candidates,
            existing_evergreen=0,
            existing_trending=0,
            limit=10,
            evergreen_ratio=0.7,
            minimum_score=5,
        )

        self.assertEqual(len(selected), 10)
        self.assertEqual(
            sum(item.candidate.content_horizon == "evergreen" for item in selected),
            7,
        )

    def test_content_mix_fills_remaining_slots_when_one_horizon_is_missing(self) -> None:
        only_evergreen = [
            ScoredCandidate(
                Candidate(
                    title=f"Evergreen {index}",
                    url=f"https://example.org/only-{index}",
                    source_type="rss",
                    summary="",
                    content_horizon="evergreen",
                ),
                score=8,
                rationale="relevant",
            )
            for index in range(10)
        ]

        selected = select_by_content_mix(
            only_evergreen,
            existing_evergreen=0,
            existing_trending=0,
            limit=10,
            evergreen_ratio=0.7,
            minimum_score=5,
        )

        self.assertEqual(len(selected), 10)
        self.assertTrue(
            all(item.candidate.content_horizon == "evergreen" for item in selected)
        )

    @patch("yt_tier1_engine.ingest.genai.Client")
    def test_gemini_scoring_validates_all_candidate_scores(self, client_factory) -> None:
        candidates = [
            Candidate("One", "https://example.org/1", "rss", "", "evergreen"),
            Candidate("Two", "https://example.org/2", "hn", "", "trending"),
        ]
        client = client_factory.return_value
        client.models.generate_content.return_value.text = json.dumps(
            {
                "scores": [
                    {"candidate_index": 0, "score": 8, "rationale": "Strong fit"},
                    {"candidate_index": 1, "score": 6, "rationale": "Relevant"},
                ]
            }
        )

        scored = score_candidates(candidates, api_key="gemini-key", model="test-model")

        self.assertEqual([item.score for item in scored], [8, 6])
        client.close.assert_called_once()
        self.assertEqual(
            client.models.generate_content.call_args.kwargs["model"], "test-model"
        )
        response_schema = client.models.generate_content.call_args.kwargs[
            "config"
        ].response_json_schema
        self.assertNotIn("additionalProperties", json.dumps(response_schema))
        self.assertNotIn("additional_properties", json.dumps(response_schema))

    @patch("yt_tier1_engine.ingest.score_candidates")
    @patch("yt_tier1_engine.ingest.collect_candidates")
    def test_ingest_persists_unique_scored_topics_and_mix(
        self, collect_candidates, score_candidates_mock
    ) -> None:
        candidates = [
            Candidate(
                f"Evergreen {index}",
                f"https://example.org/e{index}",
                "rss",
                "Summary",
                "evergreen",
            )
            for index in range(7)
        ] + [
            Candidate(
                f"Trending {index}",
                f"https://example.org/t{index}",
                "hn",
                "Summary",
                "trending",
            )
            for index in range(3)
        ]
        collect_candidates.return_value = (candidates, [])
        score_candidates_mock.return_value = [
            ScoredCandidate(candidate, 8, "good fit") for candidate in candidates
        ]
        config_path = Path(__file__).parents[1] / "config" / "niche_config.yaml"

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "pipeline.db"
            initialize_database(database_path)
            configured_models = load_config(config_path)["models"]["scoring"]

            result = ingest_topics(
                database_path=database_path,
                config_path=config_path,
                gemini_api_key="gemini-key",
                youtube_api_key="youtube-key",
                limit=10,
            )

            videos = list_videos(database_path)
            evergreen, trending = active_horizon_counts(database_path)

        self.assertEqual(result.queued_count, 10)
        self.assertEqual(len(videos), 10)
        self.assertEqual((evergreen, trending), (7, 3))
        self.assertEqual(
            score_candidates_mock.call_args.kwargs["model"],
            configured_models,
        )

    @patch("yt_tier1_engine.ingest.score_candidates")
    @patch("yt_tier1_engine.ingest.collect_candidates")
    def test_ingest_fills_limit_and_warns_when_horizon_mix_is_unavailable(
        self, collect_candidates_mock, score_candidates_mock
    ) -> None:
        candidates = [
            Candidate(
                title=f"Evergreen {index}",
                url=f"https://example.org/evergreen-{index}",
                source_type="rss",
                summary="Summary",
                content_horizon="evergreen",
            )
            for index in range(3)
        ]
        collect_candidates_mock.return_value = (candidates, [])
        score_candidates_mock.return_value = [
            ScoredCandidate(candidate, 8, "good fit") for candidate in candidates
        ]
        config_path = Path(__file__).parents[1] / "config" / "niche_config.yaml"
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "pipeline.db"
            initialize_database(database_path)
            result = ingest_topics(
                database_path=database_path,
                config_path=config_path,
                gemini_api_key="gemini-key",
                youtube_api_key=None,
                limit=3,
            )

            self.assertEqual(result.queued_count, 3)
            self.assertTrue(
                any(
                    "could not satisfy the configured evergreen/trending mix"
                    in warning
                    for warning in result.warnings
                )
            )
            self.assertEqual(len(list_videos(database_path)), 3)


if __name__ == "__main__":
    unittest.main()
