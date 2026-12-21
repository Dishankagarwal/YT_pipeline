import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from yt_tier1_engine.db import (
    create_topic_video,
    get_discovered_video,
    initialize_database,
    list_videos,
)
from yt_tier1_engine.gemini_schema import gemini_json_schema
from yt_tier1_engine.research import (
    EvidenceClaim,
    ResearchDossier,
    research_video,
)


def grounded_response(url: str = "https://example.org/primary") -> SimpleNamespace:
    return SimpleNamespace(
        text="Grounded summary of the research.",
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

    @patch("yt_tier1_engine.research.trafilatura.extract", return_value="Extracted primary source content.")
    @patch("yt_tier1_engine.research._read_grounded_source", return_value=b"<html>Source</html>")
    @patch("yt_tier1_engine.research.genai.Client")
    def test_grounded_research_writes_dossier_and_advances_video(
        self, client_factory, _read_source, _extract
    ) -> None:
        client = client_factory.return_value
        client.models.generate_content.side_effect = [
            grounded_response(),
            SimpleNamespace(text=dossier_response()),
        ]

        dossier_path = research_video(
            database_path=self.database_path,
            video_id=self.video_id,
            config_path=self.config_path,
            api_key="gemini-key",
            output_dir=self.root / "runs",
        )

        dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
        self.assertEqual(dossier["claims"][0]["source_url"], "https://example.org/primary")
        self.assertTrue(dossier_path.exists())
        self.assertEqual(list_videos(self.database_path)[0].status, "RESEARCHED")
        self.assertEqual(len(client.models.generate_content.call_args_list), 2)
        first_config = client.models.generate_content.call_args_list[0].kwargs["config"]
        second_config = client.models.generate_content.call_args_list[1].kwargs["config"]
        self.assertIsNotNone(first_config.tools[0].google_search)
        self.assertIsNone(first_config.response_schema)
        self.assertIsNone(first_config.response_json_schema)
        self.assertIsNone(second_config.tools)
        self.assertIsNone(second_config.response_schema)
        self.assertIsNotNone(second_config.response_json_schema)
        client.close.assert_called_once()

    @patch("yt_tier1_engine.research.trafilatura.extract", return_value="Extracted text.")
    @patch("yt_tier1_engine.research._read_grounded_source", return_value=b"<html>Source</html>")
    @patch("yt_tier1_engine.research.genai.Client")
    def test_rejects_model_citation_not_in_grounding_and_keeps_discovered_state(
        self, client_factory, _read_source, _extract
    ) -> None:
        client = client_factory.return_value
        client.models.generate_content.side_effect = [
            grounded_response(),
            SimpleNamespace(text=dossier_response("https://fake.example/claim")),
        ]

        with self.assertRaisesRegex(ValueError, "not present in Gemini grounding"):
            research_video(
                database_path=self.database_path,
                video_id=self.video_id,
                config_path=self.config_path,
                api_key="gemini-key",
                output_dir=self.root / "runs",
            )

        self.assertEqual(list_videos(self.database_path)[0].status, "DISCOVERED")
        self.assertFalse((self.root / "runs" / str(self.video_id) / "dossier.json").exists())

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
