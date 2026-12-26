import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from yt_tier1_engine.db import (
    create_topic_video,
    get_script_package,
    initialize_database,
    list_videos,
    save_research_dossier,
)
from yt_tier1_engine.script_gen import generate_script, prepare_video
from yt_tier1_engine.usage import usage_summary


def dossier_payload() -> dict:
    return {
        "topic_title": "A technology company case study",
        "core_thesis": "The company made a consequential strategic choice.",
        "claims": [
            {
                "claim": "The company disclosed this decision in its filing.",
                "source_url": "https://example.org/filing",
                "supporting_source_urls": ["https://example.org/report"],
                "corroborated": True,
                "uncertainty_flag": None,
            }
        ],
        "timeline": [],
        "chart_datasets": [
            {
                "title": "Reported annual revenue",
                "chart_type": "line",
                "unit": "USD billions",
                "points": [
                    {
                        "claim": "Revenue in the first year.",
                        "source_url": "https://example.org/filing",
                        "corroborated": False,
                        "uncertainty_flag": "The dossier cites one source.",
                        "label": "2023",
                        "value": 15.0,
                    },
                    {
                        "claim": "Revenue in the second year.",
                        "source_url": "https://example.org/report",
                        "corroborated": False,
                        "uncertainty_flag": "The dossier cites one source.",
                        "label": "2024",
                        "value": 18.0,
                    },
                ],
                "as_of_date": "2024-12-31",
            }
        ],
        "counter_arguments": [],
        "source_urls": [
            "https://example.org/filing",
            "https://example.org/report",
        ],
    }


def package_payload(hook: str) -> dict:
    return {
        "title_variants": [
            "Why the Company Made This Bet",
            "The Decision That Changed Its Future",
            "How One Strategy Reshaped the Business",
        ],
        "selected_title": "The Decision That Changed Its Future",
        "thumbnail_concepts": [
            {
                "visual_concept": "A factory split between two eras",
                "text_overlay": "THE BIG BET",
                "fact_ref": "fact_1",
            },
            {
                "visual_concept": "A boardroom facing a turning point",
                "text_overlay": "TOO LATE?",
                "fact_ref": "fact_1",
            },
            {
                "visual_concept": "A product roadmap at a crossroads",
                "text_overlay": "ONE CHOICE",
                "fact_ref": "fact_1",
            },
        ],
        "hook_30s_text": hook,
        "hook_fact_ref": "fact_1",
    }


def body_payload(hook: str, invalid_chart_ref: bool = False) -> dict:
    scenes = []
    for scene_id in range(1, 11):
        visual_type = "custom_chart" if scene_id <= 5 else "stock_video"
        narration = (
            hook + " " + " ".join(f"scene{scene_id}word{word}" for word in range(60))
            if scene_id == 1
            else " ".join(f"scene{scene_id}word{word}" for word in range(140))
        )
        scenes.append(
            {
                "scene_id": scene_id,
                "narration": narration,
                "visual_type": visual_type,
                "visual_brief": f"Show supporting evidence for scene {scene_id}.",
                "visual_search_terms": (
                    "server room infrastructure"
                    if visual_type == "stock_video"
                    else None
                ),
                "on_screen_text": "The strategic turning point",
                "key_takeaway": "The company redirected investment toward its strongest product line.",
                "claim_refs": ["fact_1"],
                "chart_dataset_ref": (
                    "chart_missing"
                    if invalid_chart_ref and scene_id == 1
                    else "chart_1" if visual_type == "custom_chart" else None
                ),
            }
        )
    return {
        "format_style": "case_study",
        "scenes": scenes,
    }


class ScriptGenerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.database_path = self.root / "pipeline.db"
        initialize_database(self.database_path)
        _, self.video_id = create_topic_video(
            self.database_path,
            "A technology company case study",
            "https://example.org/topic",
            raw_summary="A researched technology-company topic.",
            tier1_relevance_score=8,
        )
        self.dossier = dossier_payload()
        save_research_dossier(
            self.database_path,
            self.video_id,
            json.dumps(self.dossier),
        )
        self.config_path = Path(__file__).parents[1] / "config" / "niche_config.yaml"
        self.hook = " ".join(f"hookword{index}" for index in range(80))

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _prepare(self):
        return prepare_video(database_path=self.database_path, video_id=self.video_id,
                             config_path=self.config_path, api_key="test", output_dir=self.root / "runs")

    @patch("yt_tier1_engine.script_gen.genai.Client")
    def test_resume_reuses_only_validated_matching_checkpoints(self, factory):
        generate = factory.return_value.models.generate_content
        package = SimpleNamespace(text=json.dumps(package_payload(self.hook)))
        body = SimpleNamespace(text=json.dumps(body_payload(self.hook)))
        generate.side_effect = [package, RuntimeError("interrupted"), body, package, body]
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self._prepare()
        with patch("yt_tier1_engine.script_gen.save_script_package", side_effect=ValueError("disk")):
            with self.assertRaisesRegex(ValueError, "disk"):
                self._prepare()
            self.assertEqual(generate.call_count, 3)
            with self.assertRaisesRegex(ValueError, "disk"):
                self._prepare()
            self.assertEqual(generate.call_count, 3)
        with patch("yt_tier1_engine.script_gen._read_feedback", return_value="Updated input"):
            script = json.loads(self._prepare().read_text(encoding="utf8"))
        self.assertEqual(generate.call_count, 5)
        self.assertEqual(script["editorial_review"]["status"], "unavailable")
        self.assertTrue(script["fact_check_required"])

    @patch("yt_tier1_engine.script_gen.genai.Client")
    def test_local_fixes_keep_narration_and_restore_near_match(self, factory):
        hook = "Here is a much shorter hook with a clear question about what happens next."
        body = body_payload(hook)
        first = body["scenes"][0]
        first["narration"] = first["narration"].replace("a clear", "a clean")
        for scene in body["scenes"][5:8]:
            scene.update(visual_type="callout_card", visual_search_terms=None)
        generate = factory.return_value.models.generate_content
        generate.side_effect = [SimpleNamespace(text=json.dumps(item)) for item in (package_payload(hook), body)]
        script = json.loads(self._prepare().read_text(encoding="utf8"))
        self.assertTrue(script["scenes"][0]["narration"].startswith(hook))
        self.assertGreaterEqual(len(script["adjustments"]), 2)
        self.assertLessEqual(script["custom_visual_ratio"], 0.6)
        self.assertEqual(generate.call_count, 2)

    @patch("yt_tier1_engine.script_gen.research_excerpts")
    @patch("yt_tier1_engine.script_gen.genai.Client")
    def test_review_runs_once_and_never_approves(self, factory, excerpts):
        excerpts.return_value = [{"url": "https://example.org/filing", "text": "Filing text with 15 in revenue."}]
        findings = [{"scene_id": i, "verdict": "supported", "reason": "Supported",
                     "citations": [{"fact_ref": "fact_1", "source_id": 0, "quote": "Filing text with 15"}]}
                    for i in range(11)]
        generate = factory.return_value.models.generate_content
        generate.side_effect = [SimpleNamespace(text=json.dumps(item)) for item in (
            package_payload(self.hook), body_payload(self.hook), {"findings": findings},
        )]
        script = json.loads(self._prepare().read_text(encoding="utf8"))
        self.assertEqual(generate.call_count, 3)
        self.assertIn("Filing text with 15 in revenue.", generate.call_args.kwargs["contents"])
        self.assertEqual(script["editorial_review"]["status"], "needs_review")
        self.assertEqual(script["editorial_review"]["findings"][1]["verdict"], "uncertain")
        self.assertEqual(list_videos(self.database_path)[0].status, "PACKAGED")
        self.assertTrue(script["human_review_required"])

    @patch("yt_tier1_engine.script_gen.research_excerpts")
    @patch("yt_tier1_engine.script_gen.genai.Client")
    def test_review_quota_error_stops_after_one_attempt_and_flags(self, factory, excerpts):
        from google.genai import errors
        excerpts.return_value = [{"url": "https://example.org/filing", "text": "Some evidence."}]
        generate = factory.return_value.models.generate_content
        generate.side_effect = [SimpleNamespace(text=json.dumps(package_payload(self.hook))),
                                SimpleNamespace(text=json.dumps(body_payload(self.hook))),
                                errors.APIError(429, {"error": {"status": "RESOURCE_EXHAUSTED"}})]
        script = json.loads(self._prepare().read_text(encoding="utf8"))
        self.assertEqual(generate.call_count, 3)
        self.assertTrue(script["fact_check_required"])
        self.assertEqual(script["editorial_review"]["status"], "unavailable")

    def _replace_dossier(self, dossier: dict) -> None:
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute(
                "UPDATE dossiers SET dossier_json = ? WHERE video_id = ?",
                (json.dumps(dossier), self.video_id),
            )
            connection.commit()
        finally:
            connection.close()

    def _package_with_fact_ref(self, fact_ref: str) -> dict:
        package = package_payload(self.hook)
        package["hook_fact_ref"] = fact_ref
        for concept in package["thumbnail_concepts"]:
            concept["fact_ref"] = fact_ref
        return package

    def _body_with_fact_ref(self, fact_ref: str) -> dict:
        body = body_payload(self.hook)
        for scene in body["scenes"]:
            scene["claim_refs"] = [fact_ref]
        return body

    @patch("yt_tier1_engine.script_gen.genai.Client")
    def test_generates_cited_script_package_and_leaves_it_for_human_review(
        self, client_factory
    ) -> None:
        client = client_factory.return_value
        client.models.generate_content.side_effect = [
            SimpleNamespace(text=json.dumps(package_payload(self.hook))),
            SimpleNamespace(text=json.dumps(body_payload(self.hook))),
        ]

        progress_updates = []
        script_path = generate_script(
            database_path=self.database_path,
            video_id=self.video_id,
            config_path=self.config_path,
            api_key="gemini-key",
            output_dir=self.root / "runs",
            weekly_feedback_path=self.root / "weekly_feedback.md",
            progress_callback=lambda progress, message: progress_updates.append(
                (progress, message)
            ),
        )

        artifact = json.loads(script_path.read_text(encoding="utf-8"))
        self.assertEqual(artifact["narration_word_count"], 1400)
        self.assertEqual(artifact["custom_visual_ratio"], 0.5)
        self.assertEqual(artifact["format_style"], "case_study")
        self.assertEqual(
            artifact["scenes"][0]["chart_spec"]["title"],
            self.dossier["chart_datasets"][0]["title"],
        )
        self.assertEqual(
            artifact["source_urls"],
            self.dossier["source_urls"],
        )
        self.assertTrue(artifact["human_review_required"])
        self.assertTrue(artifact["fact_check_required"])
        self.assertTrue(
            any("Fact-check required before Gate 1 approval" in flag
                for flag in artifact["review_flags"])
        )
        self.assertEqual(len(artifact["review_flags"]), 1)
        self.assertEqual(
            artifact["scenes"][5]["visual_search_terms"],
            "server room infrastructure",
        )
        self.assertEqual(
            artifact["scenes"][5]["on_screen_text"],
            "The strategic turning point",
        )
        for scene in artifact["scenes"]:
            self.assertGreaterEqual(len(scene["on_screen_text"].split()), 3)
            self.assertLessEqual(len(scene["on_screen_text"].split()), 8)
            self.assertLessEqual(len(scene["key_takeaway"].split()), 20)
            if scene["visual_type"] == "stock_video":
                self.assertIn(
                    len(scene["visual_search_terms"].split()),
                    range(2, 5),
                )
        self.assertEqual(list_videos(self.database_path)[0].status, "PACKAGED")
        self.assertEqual(
            get_script_package(self.database_path, self.video_id),
            script_path.read_text(encoding="utf-8").strip(),
        )
        self.assertEqual(client.models.generate_content.call_count, 2)
        usage = usage_summary(self.database_path)
        self.assertEqual(usage["today"]["requests"], 2)
        self.assertEqual({item["task"] for item in usage["breakdown"]}, {"script packaging", "script body"})
        self.assertEqual({item["video_id"] for item in usage["breakdown"]}, {self.video_id})
        self.assertIn("Asking Gemini for titles, thumbnails, and opening hook", [item[1] for item in progress_updates])
        self.assertIn("narration scenes", progress_updates[2][1])
        for request in client.models.generate_content.call_args_list:
            config = request.kwargs["config"]
            self.assertIsNone(config.tools)
            self.assertIsNotNone(config.response_json_schema)
            schema = json.dumps(config.response_json_schema)
            self.assertNotIn("additionalProperties", schema)
            self.assertNotIn("additional_properties", schema)
        client.close.assert_called_once()

    @patch("yt_tier1_engine.script_gen.genai.Client")
    def test_all_uncorroborated_dossier_auto_allows_draft_and_persists_warning(
        self, client_factory
    ) -> None:
        all_uncorroborated = json.loads(json.dumps(self.dossier))
        evidence = all_uncorroborated["claims"] + all_uncorroborated["timeline"]
        evidence += all_uncorroborated["counter_arguments"]
        evidence += [
            point
            for dataset in all_uncorroborated["chart_datasets"]
            for point in dataset["points"]
        ]
        for item in evidence:
            item["corroborated"] = False
            item["uncertainty_flag"] = "Source URL blocked automated fetch."
        self._replace_dossier(all_uncorroborated)

        client = client_factory.return_value
        client.models.generate_content.side_effect = [
            SimpleNamespace(text=json.dumps(package_payload(self.hook))),
            SimpleNamespace(text=json.dumps(body_payload(self.hook))),
        ]
        script_path = generate_script(
            database_path=self.database_path,
            video_id=self.video_id,
            config_path=self.config_path,
            api_key="gemini-key",
            output_dir=self.root / "runs",
            weekly_feedback_path=self.root / "weekly_feedback.md",
        )

        artifact = json.loads(script_path.read_text(encoding="utf-8"))
        self.assertTrue(artifact["fact_check_required"])
        self.assertTrue(
            any("Fact-check required before Gate 1 approval" in flag
                for flag in artifact["review_flags"])
        )
        self.assertIn(
            "Uncorroborated facts may be used only when necessary",
            client.models.generate_content.call_args_list[0].kwargs["contents"],
        )
        self.assertIn(
            "at most one brief, natural spoken caveat",
            client.models.generate_content.call_args_list[0].kwargs["contents"],
        )
        packaging_prompt = client.models.generate_content.call_args_list[0].kwargs["contents"]
        self.assertIn("first 35-40 words must cold-open", packaging_prompt)
        self.assertIn("never begin with a neutral topic summary", packaging_prompt)
        self.assertIn("structural departure", packaging_prompt)
        self.assertIn("do not use the phrase 'single-source preprint'", packaging_prompt)
        body_prompt = client.models.generate_content.call_args_list[1].kwargs["contents"]
        self.assertIn("or repeat it near individual claims", body_prompt.casefold())
        self.assertIn("first 15 seconds must open on concrete tension", body_prompt)
        self.assertIn("open-loop documentary", body_prompt)
        self.assertIn("Pay it off early in the next act", body_prompt)
        self.assertIn("do not repeat caveat wording across consecutive scenes", body_prompt)
        self.assertIn("2-4 plain search keywords", body_prompt)
        self.assertEqual(list_videos(self.database_path)[0].status, "PACKAGED")

    @patch("yt_tier1_engine.script_gen.genai.Client")
    def test_short_script_is_saved_for_gate_one_without_word_count_rejection(
        self, client_factory
    ) -> None:
        client = client_factory.return_value
        body = body_payload(self.hook)
        body["scenes"][0]["narration"] = self.hook
        for scene, word_count in zip(body["scenes"][1:5], (96, 96, 95, 95)):
            scene["narration"] = " ".join(scene["narration"].split()[:word_count])
        body["scenes"][-1]["narration"] = " ".join(
            body["scenes"][-1]["narration"].split()[:132]
        )
        client.models.generate_content.side_effect = [
            SimpleNamespace(text=json.dumps(package_payload(self.hook))),
            SimpleNamespace(text=json.dumps(body)),
        ]

        script_path = generate_script(
            database_path=self.database_path,
            video_id=self.video_id,
            config_path=self.config_path,
            api_key="gemini-key",
            output_dir=self.root / "runs",
        )

        artifact = json.loads(script_path.read_text(encoding="utf-8"))
        self.assertEqual(artifact["narration_word_count"], 1154)
        self.assertFalse(any("word(s) below" in flag for flag in artifact["review_flags"]))
        self.assertEqual(list_videos(self.database_path)[0].status, "PACKAGED")

    @patch("yt_tier1_engine.script_gen.genai.Client")
    def test_flag_allows_mixed_dossier_uncorroborated_packaging_facts(
        self, client_factory
    ) -> None:
        client = client_factory.return_value
        client.models.generate_content.side_effect = [
            SimpleNamespace(text=json.dumps(self._package_with_fact_ref("fact_2"))),
            SimpleNamespace(text=json.dumps(self._body_with_fact_ref("fact_2"))),
        ]

        script_path = generate_script(
            database_path=self.database_path,
            video_id=self.video_id,
            config_path=self.config_path,
            api_key="gemini-key",
            output_dir=self.root / "runs",
            weekly_feedback_path=self.root / "weekly_feedback.md",
            allow_uncorroborated=True,
        )

        artifact = json.loads(script_path.read_text(encoding="utf-8"))
        self.assertTrue(artifact["fact_check_required"])
        self.assertEqual(list_videos(self.database_path)[0].status, "PACKAGED")

    @patch("yt_tier1_engine.script_gen.genai.Client")
    def test_mixed_dossier_still_requires_explicit_flag(
        self, client_factory
    ) -> None:
        client_factory.return_value.models.generate_content.return_value = SimpleNamespace(
            text=json.dumps(self._package_with_fact_ref("fact_2"))
        )

        with self.assertRaisesRegex(ValueError, "must be corroborated"):
            generate_script(
                database_path=self.database_path,
                video_id=self.video_id,
                config_path=self.config_path,
                api_key="gemini-key",
                output_dir=self.root / "runs",
                weekly_feedback_path=self.root / "weekly_feedback.md",
            )

        self.assertEqual(list_videos(self.database_path)[0].status, "RESEARCHED")

    @patch("yt_tier1_engine.script_gen.genai.Client")
    def test_rejects_unknown_chart_dataset_without_advancing_state(
        self, client_factory
    ) -> None:
        client = client_factory.return_value
        client.models.generate_content.side_effect = [
            SimpleNamespace(text=json.dumps(package_payload(self.hook))),
            SimpleNamespace(
                text=json.dumps(body_payload(self.hook, invalid_chart_ref=True))
            ),
        ]

        with self.assertRaisesRegex(ValueError, "unknown chart dataset"):
            generate_script(
                database_path=self.database_path,
                video_id=self.video_id,
                config_path=self.config_path,
                api_key="gemini-key",
                output_dir=self.root / "runs",
                weekly_feedback_path=self.root / "weekly_feedback.md",
            )

        self.assertEqual(list_videos(self.database_path)[0].status, "RESEARCHED")
        self.assertFalse(
            (self.root / "runs" / str(self.video_id) / "script.json").exists()
        )

    def test_requires_a_researched_video_and_an_api_key(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "GEMINI_API_KEY"):
            generate_script(
                database_path=self.database_path,
                video_id=self.video_id,
                config_path=self.config_path,
                api_key=None,
                output_dir=self.root / "runs",
            )
