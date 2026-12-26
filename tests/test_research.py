import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from google.genai import errors

from yt_tier1_engine.db import (
    create_topic_video,
    get_discovered_video,
    initialize_database,
    list_videos,
    research_excerpts,
)
from yt_tier1_engine.gemini_schema import gemini_json_schema
from yt_tier1_engine.ingest import USER_AGENT
from yt_tier1_engine.research import (
    EvidenceClaim,
    ResearchDossier,
    _read_grounded_source,
    research_video,
)


def grounded_response(
    url: str = "https://example.org/primary",
    text: str = "Grounded summary of the research.",
) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        candidates=[
            SimpleNamespace(
                grounding_metadata=SimpleNamespace(
                    grounding_chunks=[
                        SimpleNamespace(
                            web=SimpleNamespace(uri=url, title="Primary source")
                        )
                    ]
                )
            )
        ],
    )


def dossier_response(source_url: str = "https://example.org/primary") -> str:
    return json.dumps(
        {
            "topic_title": "Technology case study",
            "core_thesis": "The decisions had a documented business impact.",
            "claims": [
                {
                    "claim": "The company reported the change in its annual filing.",
                    "source_url": source_url,
                    "supporting_source_urls": [],
                    "corroborated": False,
                    "uncertainty_flag": "Only one source is included.",
                }
            ],
            "timeline": [],
            "chart_datasets": [],
            "counter_arguments": [],
            "source_urls": [source_url],
        }
    )


class ResearchModelTests(unittest.TestCase):
    def test_gemini_response_schema_omits_unsupported_additional_properties(self) -> None:
        schema = gemini_json_schema(ResearchDossier)
        serialized = json.dumps(schema)
        self.assertNotIn("additionalProperties", serialized)
        self.assertNotIn("additional_properties", serialized)
        self.assertNotIn('"minItems"', serialized)
        self.assertNotIn('"maxItems"', serialized)
        self.assertNotIn('"minimum"', serialized)

    def test_local_pydantic_validation_still_rejects_extra_fields(self) -> None:
        payload = json.loads(dossier_response())
        payload["unexpected"] = True
        with self.assertRaises(ValueError):
            ResearchDossier.model_validate_json(json.dumps(payload))

    def test_claim_requires_uncertainty_when_not_corroborated(self) -> None:
        with self.assertRaisesRegex(ValueError, "uncertainty_flag"):
            EvidenceClaim.model_validate(
                {
                    "claim": "A claim",
                    "source_url": "https://example.org/source",
                    "corroborated": False,
                    "uncertainty_flag": None,
                }
            )

    def test_corroborated_claim_requires_multiple_sources(self) -> None:
        with self.assertRaisesRegex(ValueError, "multiple source URLs"):
            EvidenceClaim.model_validate(
                {
                    "claim": "A claim",
                    "source_url": "https://example.org/source",
                    "corroborated": True,
                    "uncertainty_flag": None,
                }
            )

    def test_chart_requires_sourced_points_and_numeric_alignment(self) -> None:
        payload = json.loads(dossier_response())
        payload["chart_datasets"] = [
            {
                "title": "Growth",
                "chart_type": "bar",
                "unit": "USD",
                "points": [
                    {
                        "claim": "Expenses increased.",
                        "label": "2024",
                        "value": 1,
                        "source_url": "https://example.org/primary",
                        "corroborated": False,
                        "uncertainty_flag": "Single source.",
                    }
                ],
            }
        ]
        with self.assertRaisesRegex(ValueError, "at least two"):
            ResearchDossier.model_validate(payload)


class ResearchWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.database_path = self.root / "pipeline.db"
        initialize_database(self.database_path)
        topic_id, self.video_id = create_topic_video(
            self.database_path,
            "Technology case study",
            "https://example.org/topic",
            raw_summary="Example candidate background",
            content_horizon="evergreen",
            tier1_relevance_score=8,
        )
        self.assertEqual(topic_id, 1)
        self.config_path = Path(__file__).parents[1] / "config" / "niche_config.yaml"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    @patch("yt_tier1_engine.research.urlopen")
    def test_primary_source_request_sends_browser_headers(self, urlopen) -> None:
        urlopen.return_value.__enter__.return_value.read.return_value = b"Source page"

        self.assertEqual(
            _read_grounded_source("https://example.org/source"),
            b"Source page",
        )

        request = urlopen.call_args.args[0]
        self.assertTrue(request.get_header("User-agent"))
        self.assertTrue(request.get_header("Accept"))
        self.assertTrue(request.get_header("Accept-language"))

    @patch("yt_tier1_engine.research.trafilatura.extract", return_value="Extracted primary source content.")
    @patch("yt_tier1_engine.research._read_grounded_source", return_value=b"<html>Source</html>")
    @patch("yt_tier1_engine.research.genai.Client")
    def test_grounded_research_writes_dossier_and_advances_video(
        self, client_factory, _read_source, _extract
    ) -> None:
        client = client_factory.return_value
        client.models.generate_content.return_value = grounded_response(
            text=dossier_response()
        )

        progress_updates = []
        dossier_path = research_video(
            database_path=self.database_path,
            video_id=self.video_id,
            config_path=self.config_path,
            api_key="gemini-key",
            output_dir=self.root / "runs",
            progress_callback=lambda progress, message: progress_updates.append(
                (progress, message)
            ),
        )

        dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
        self.assertEqual(dossier["claims"][0]["source_url"], "https://example.org/primary")
        self.assertTrue(dossier_path.exists())
        self.assertEqual(research_excerpts(self.database_path, self.video_id)[0]["text"],
                         "Extracted primary source content.")
        self.assertEqual(list_videos(self.database_path)[0].status, "RESEARCHED")
        self.assertEqual(client.models.generate_content.call_count, 1)
        self.assertIn("Asking Gemini to research and cite sources", [item[1] for item in progress_updates])
        self.assertEqual(progress_updates[-1][1], "Saving the verified research dossier")
        config = client.models.generate_content.call_args.kwargs["config"]
        self.assertIsNotNone(config.tools[0].google_search)
        self.assertIsNone(config.response_schema)
        self.assertIsNone(config.response_json_schema)
        self.assertEqual(
            {call.args[0] for call in _read_source.call_args_list},
            {"https://example.org/topic", "https://example.org/primary"},
        )
        client.close.assert_called_once()

    @patch("yt_tier1_engine.research.trafilatura.extract", return_value="Extracted text.")
    @patch("yt_tier1_engine.research._read_grounded_source", return_value=b"<html>Source</html>")
    @patch("yt_tier1_engine.research.genai.Client")
    def test_rejects_model_citation_not_in_grounding_and_keeps_discovered_state(
        self, client_factory, _read_source, _extract
    ) -> None:
        client = client_factory.return_value
        client.models.generate_content.return_value = grounded_response(
            text=dossier_response("https://fake.example/claim")
        )

        with self.assertRaisesRegex(
            ValueError, "not present in the topic source or Gemini grounding"
        ):
            research_video(
                database_path=self.database_path,
                video_id=self.video_id,
                config_path=self.config_path,
                api_key="gemini-key",
                output_dir=self.root / "runs",
            )

        self.assertEqual(list_videos(self.database_path)[0].status, "DISCOVERED")
        self.assertFalse((self.root / "runs" / str(self.video_id) / "dossier.json").exists())

    @patch("yt_tier1_engine.gemini_models.time.sleep")
    @patch(
        "yt_tier1_engine.research.trafilatura.extract",
        return_value="Extracted source content.",
    )
    @patch(
        "yt_tier1_engine.research._read_grounded_source",
        return_value=b"<html>Source</html>",
    )
    @patch("yt_tier1_engine.research.genai.Client")
    def test_retries_grounded_call_on_resource_exhausted(
        self, client_factory, _read_source, _extract, sleep
    ) -> None:
        client = client_factory.return_value
        client.models.generate_content.side_effect = [
            errors.APIError(
                429,
                {"error": {"status": "RESOURCE_EXHAUSTED", "message": "Rate limit"}},
            ),
            grounded_response(text=dossier_response()),
        ]

        research_video(
            database_path=self.database_path,
            video_id=self.video_id,
            config_path=self.config_path,
            api_key="gemini-key",
            output_dir=self.root / "runs",
        )

        self.assertEqual(client.models.generate_content.call_count, 2)
        sleep.assert_called_once_with(1)

    @patch(
        "yt_tier1_engine.research.trafilatura.extract",
        return_value="The primary source reports the company decision.",
    )
    @patch(
        "yt_tier1_engine.research._read_grounded_source",
        return_value=b"<html>Primary source</html>",
    )
    @patch("yt_tier1_engine.research.genai.Client")
    @patch("yt_tier1_engine.research.generate_content_with_fallback")
    def test_grounding_quota_falls_back_to_single_source_research(
        self,
        generate_content,
        client_factory,
        read_source,
        extract,
    ) -> None:
        api_error = errors.APIError(
            429,
            {"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}},
        )
        direct_payload = json.loads(dossier_response("https://example.org/topic"))
        unsupported_sources = ["https://example.org/unsupported"]
        evidence = {
            "source_url": "https://example.org/topic",
            "supporting_source_urls": unsupported_sources,
            "corroborated": True,
            "uncertainty_flag": None,
        }
        direct_payload["claims"][0].update(
            {
                "corroborated": True,
                "uncertainty_flag": None,
                "supporting_source_urls": unsupported_sources,
            }
        )
        direct_payload["timeline"] = [
            {"claim": "A decision was made.", "date": "2024", **evidence}
        ]
        direct_payload["counter_arguments"] = [
            {"claim": "The result was uncertain.", **evidence}
        ]
        direct_payload["chart_datasets"] = [
            {
                "title": "Reported values",
                "chart_type": "bar",
                "unit": "items",
                "points": [
                    {
                        "claim": "The first value was reported.",
                        "label": "First",
                        "value": 1,
                        **evidence,
                    },
                    {
                        "claim": "The second value was reported.",
                        "label": "Second",
                        "value": 2,
                        **evidence,
                    },
                ],
            }
        ]
        generate_content.side_effect = [
            api_error,
            (SimpleNamespace(text=json.dumps(direct_payload)), "gemini-3.5-flash-lite"),
        ]

        with self.assertLogs("yt_tier1_engine.research", level="WARNING") as logs:
            dossier_path = research_video(
                database_path=self.database_path,
                video_id=self.video_id,
                config_path=self.config_path,
                api_key="gemini-key",
                output_dir=self.root / "runs",
            )

        self.assertIn("falling back to direct-source research", logs.output[0])
        read_source.assert_called_once_with("https://example.org/topic")
        extract.assert_called_once()
        self.assertEqual(generate_content.call_count, 2)

        grounded_call, direct_call = generate_content.call_args_list
        self.assertTrue(grounded_call.kwargs["config"].tools[0].google_search)
        self.assertEqual(direct_call.kwargs["model_chain"], ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"))
        self.assertFalse(direct_call.kwargs["config"].tools)
        self.assertIsNotNone(direct_call.kwargs["config"].response_json_schema)
        self.assertIn(
            "The primary source reports the company decision.",
            direct_call.kwargs["contents"],
        )

        dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
        evidence_items = (
            dossier["claims"]
            + dossier["timeline"]
            + dossier["counter_arguments"]
            + [
                point
                for dataset in dossier["chart_datasets"]
                for point in dataset["points"]
            ]
        )
        for item in evidence_items:
            self.assertFalse(item["corroborated"])
            self.assertIn("Only one source was available", item["uncertainty_flag"])
            self.assertEqual(item["supporting_source_urls"], [])
        self.assertEqual(dossier["source_urls"], ["https://example.org/topic"])
        self.assertEqual(list_videos(self.database_path)[0].status, "RESEARCHED")
        client_factory.return_value.close.assert_called_once()

    @patch("yt_tier1_engine.research.trafilatura.fetch_url", return_value=None)
    @patch("yt_tier1_engine.research._read_grounded_source")
    @patch("yt_tier1_engine.research.genai.Client")
    @patch("yt_tier1_engine.research.generate_content_with_fallback")
    def test_blocked_source_uses_summary_only_draft(
        self,
        generate_content,
        client_factory,
        read_source,
        fetch_url,
    ) -> None:
        read_source.side_effect = urllib.error.HTTPError(
            "https://example.org/topic",
            405,
            "Not Allowed",
            {},
            None,
        )
        quota_error = errors.APIError(
            429,
            {"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}},
        )
        generate_content.side_effect = [
            quota_error,
            (SimpleNamespace(text=dossier_response("https://example.org/topic")), "gemini-2.5-flash"),
        ]

        with self.assertLogs("yt_tier1_engine.research", level="WARNING") as logs:
            dossier_path = research_video(
                database_path=self.database_path,
                video_id=self.video_id,
                config_path=self.config_path,
                api_key="gemini-key",
                output_dir=self.root / "runs",
            )

        fetch_url.assert_called_once()
        self.assertEqual(
            fetch_url.call_args.kwargs["config"].get("DEFAULT", "USER_AGENTS"),
            USER_AGENT,
        )
        prompt = generate_content.call_args.kwargs["contents"]
        self.assertIn("RSS title and summary", prompt)
        self.assertEqual(research_excerpts(self.database_path, self.video_id), [])
        self.assertIn("Example candidate background", prompt)
        self.assertIn("source URL was blocked from automated fetching", prompt)
        self.assertTrue(
            any("using its RSS title and summary" in message for message in logs.output)
        )

        dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
        self.assertFalse(dossier["claims"][0]["corroborated"])
        self.assertEqual(
            dossier["claims"][0]["uncertainty_flag"],
            "Source URL blocked automated fetch; summary-only draft requiring manual fact-check",
        )
        self.assertEqual(list_videos(self.database_path)[0].status, "RESEARCHED")
        client_factory.return_value.close.assert_called_once()

    @patch("yt_tier1_engine.research.genai.Client")
    def test_refuses_ungrounded_response_without_citations(self, client_factory) -> None:
        client_factory.return_value.models.generate_content.return_value = SimpleNamespace(
            text="No citations", candidates=[]
        )
        with self.assertRaisesRegex(RuntimeError, "no grounding citations"):
            research_video(
                database_path=self.database_path,
                video_id=self.video_id,
                config_path=self.config_path,
                api_key="gemini-key",
                output_dir=self.root / "runs",
            )
        self.assertEqual(list_videos(self.database_path)[0].status, "DISCOVERED")

    def test_requires_api_key_and_discovered_video(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "GEMINI_API_KEY"):
            research_video(
                database_path=self.database_path,
                video_id=self.video_id,
                config_path=self.config_path,
                api_key=None,
                output_dir=self.root / "runs",
            )
        self.assertIsNotNone(get_discovered_video(self.database_path, self.video_id))


if __name__ == "__main__":
    unittest.main()
