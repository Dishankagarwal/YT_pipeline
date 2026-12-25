import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from yt_tier1_engine.cli import _build_parser, _load_environment, main


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "pipeline.db"
        self.common_args = ["--database", str(self.database_path)]

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_environment_loader_reads_dotenv_without_overriding_shell_values(self) -> None:
        dotenv_path = Path(self.temp_dir.name) / ".env"
        dotenv_path.write_text(
            "GEMINI_API_KEY=dotenv-value\nSEC_USER_AGENT=dotenv-contact\n"
            "RENDER_ENGINE=remotion\n",
            encoding="utf-8",
        )
        with patch.dict("os.environ", {"GEMINI_API_KEY": "shell-value"}, clear=True):
            _load_environment(dotenv_path)
            self.assertEqual(os.environ["GEMINI_API_KEY"], "shell-value")
            self.assertEqual(os.environ["SEC_USER_AGENT"], "dotenv-contact")
            self.assertEqual(os.environ["RENDER_ENGINE"], "remotion")

    def test_add_topic_creates_discovered_video_and_queue_lists_it(self) -> None:
        output = StringIO()
        with redirect_stdout(output):
            result = main(
                self.common_args
                + [
                    "add-topic",
                    "--title",
                    "  Semiconductor supply chains  ",
                    "--url",
                    "https://example.org/report",
                ]
            )

        self.assertEqual(result, 0)
        self.assertIn("Semiconductor supply chains [DISCOVERED]", output.getvalue())

        output = StringIO()
        with redirect_stdout(output):
            result = main(self.common_args + ["queue"])

        self.assertEqual(result, 0)
        self.assertIn("Semiconductor supply chains", output.getvalue())
        self.assertIn("https://example.org/report", output.getvalue())

    def test_add_topic_rejects_non_http_source_url(self) -> None:
        error_output = StringIO()
        with redirect_stderr(error_output):
            result = main(
                self.common_args
                + ["add-topic", "--title", "Topic", "--url", "not-a-url"]
            )

        self.assertEqual(result, 2)
        self.assertIn("absolute http:// or https:// URL", error_output.getvalue())

    def test_add_topic_rejects_duplicate_source_url(self) -> None:
        args = self.common_args + [
            "add-topic",
            "--title",
            "Topic",
            "--url",
            "https://example.org/report",
        ]
        self.assertEqual(main(args), 0)

        error_output = StringIO()
        with redirect_stderr(error_output):
            result = main(args)

        self.assertEqual(result, 2)
        self.assertIn("source URL already exists", error_output.getvalue())

    def test_queue_reports_when_empty(self) -> None:
        output = StringIO()
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "empty.db"
            with redirect_stdout(output):
                result = main(["--database", str(database_path), "queue"])

        self.assertEqual(result, 0)
        self.assertIn("queue is empty", output.getvalue())

    @patch("yt_tier1_engine.cli.ingest_topics")
    def test_ingest_command_uses_configured_api_keys(self, ingest_mock) -> None:
        ingest_mock.return_value.queued_count = 2
        ingest_mock.return_value.warnings = ()
        with patch.dict(
            "os.environ",
            {
                "GEMINI_API_KEY": "gemini-test-key",
                "YOUTUBE_API_KEY": "youtube-test-key",
                "SEC_USER_AGENT": "Test contact test@example.org",
            },
        ), redirect_stdout(StringIO()):
            result = main(
                self.common_args
                + ["ingest", "--limit", "3", "--config", "config/niche_config.yaml"]
            )

        self.assertEqual(result, 0)
        self.assertEqual(
            ingest_mock.call_args.kwargs["gemini_api_key"], "gemini-test-key"
        )
        self.assertEqual(
            ingest_mock.call_args.kwargs["youtube_api_key"], "youtube-test-key"
        )

    @patch("yt_tier1_engine.cli.research_video")
    def test_research_command_invokes_one_live_research_run(self, research_mock) -> None:
        dossier_path = Path(self.temp_dir.name) / "dossier.json"
        research_mock.return_value = dossier_path
        with patch.dict("os.environ", {"GEMINI_API_KEY": "gemini-test-key"}):
            output = StringIO()
            with redirect_stdout(output):
                result = main(
                    self.common_args
                    + [
                        "research",
                        "--video-id",
                        "42",
                        "--config",
                        "config/niche_config.yaml",
                        "--output-dir",
                        str(self.temp_dir.name),
                    ]
                )

        self.assertEqual(result, 0)
        self.assertIn(str(dossier_path), output.getvalue())
        self.assertEqual(research_mock.call_args.kwargs["video_id"], 42)
        self.assertEqual(
            research_mock.call_args.kwargs["api_key"], "gemini-test-key"
        )

    @patch("yt_tier1_engine.cli.generate_script")
    def test_draft_command_invokes_script_generation(self, generate_script_mock) -> None:
        script_path = Path(self.temp_dir.name) / "script.json"
        generate_script_mock.return_value = script_path
        with patch.dict("os.environ", {"GEMINI_API_KEY": "gemini-test-key"}):
            output = StringIO()
            with redirect_stdout(output):
                result = main(
                    self.common_args
                    + [
                        "draft",
                        "--video-id",
                        "42",
                        "--config",
                        "config/niche_config.yaml",
                        "--output-dir",
                        str(self.temp_dir.name),
                        "--allow-uncorroborated",
                    ]
                )

        self.assertEqual(result, 0)
        self.assertIn(str(script_path), output.getvalue())
        self.assertEqual(generate_script_mock.call_args.kwargs["video_id"], 42)
        self.assertEqual(
            generate_script_mock.call_args.kwargs["api_key"], "gemini-test-key"
        )
        self.assertTrue(
            generate_script_mock.call_args.kwargs["allow_uncorroborated"]
        )

    def test_draft_flag_defaults_to_false(self) -> None:
        args = _build_parser().parse_args(["draft"])
        self.assertFalse(args.allow_uncorroborated)

    @patch("yt_tier1_engine.render.build_approved_video")
    def test_build_command_requires_video_id_and_reports_artifacts(self, build_mock) -> None:
        final_video = Path(self.temp_dir.name) / "final.mp4"
        captions = Path(self.temp_dir.name) / "captions.srt"
        thumbnails = tuple(
            Path(self.temp_dir.name) / f"thumbnail_{index}.png"
            for index in range(1, 4)
        )
        build_mock.return_value = SimpleNamespace(
            final_video=final_video,
            captions=captions,
            thumbnails=thumbnails,
            tts_char_count=321,
        )
        output = StringIO()
        with redirect_stdout(output):
            result = main(
                self.common_args
                + [
                    "build",
                    "--video-id",
                    "7",
                    "--whisper-captions",
                    "--output-dir",
                    str(self.temp_dir.name),
                ]
            )

        self.assertEqual(result, 0)
        self.assertIn("Rendered video:", output.getvalue())
        self.assertIn("TTS characters: 321", output.getvalue())
        self.assertEqual(build_mock.call_args.kwargs["video_id"], 7)
        self.assertTrue(build_mock.call_args.kwargs["use_whisper"])


if __name__ == "__main__":
    unittest.main()
