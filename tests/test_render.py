import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from yt_tier1_engine.db import (
    create_topic,
    create_video,
    get_dashboard_video,
    initialize_database,
    save_research_dossier,
    save_script_package,
    transition_video,
)
from yt_tier1_engine.render import (
    _concat_segments,
    _require_tts_credentials,
    _zoompan_filter,
    _verify_final_video,
    build_approved_video,
    render_scene_segment,
)
from yt_tier1_engine.tts import SceneAudio
from yt_tier1_engine.visuals import SceneVisual


def _script_json() -> str:
    return json.dumps(
        {
            "topic_title": "A test story",
            "selected_title": "A test story",
            "title_variants": ["A test story", "Another test story", "Third test story"],
            "thumbnail_concepts": [
                {
                    "visual_concept": f"Concept {index}",
                    "text_overlay": f"Overlay {index}",
                    "fact_ref": f"fact_{index}",
                }
                for index in range(1, 4)
            ],
            "hook_30s_text": "Opening hook",
            "format_style": "case_study",
            "narration_word_count": 3,
            "custom_visual_ratio": 0.5,
            "description": "Description",
            "source_urls": ["https://example.org/source"],
            "review_flags": [],
            "human_review_required": True,
            "scenes": [
                {
                    "scene_id": 1,
                    "narration": "A short narration.",
                    "visual_type": "callout_card",
                    "visual_brief": "A clear title card.",
                    "claim_refs": ["fact_1"],
                    "source_urls": ["https://example.org/source"],
                    "chart_spec": None,
                }
            ],
        }
    )


class RenderWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        provider_environment = patch.dict("os.environ", {"TTS_PROVIDER": "mock"})
        provider_environment.start()
        self.addCleanup(provider_environment.stop)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.database_path = self.root / "pipeline.db"
        initialize_database(self.database_path)
        topic_id = create_topic(
            self.database_path,
            "A test story",
            "https://example.org/source",
        )
        self.video_id = create_video(self.database_path, topic_id)
        save_research_dossier(
            self.database_path,
            self.video_id,
            '{"topic_title":"A test story","source_urls":["https://example.org/source"]}',
        )
        save_script_package(self.database_path, self.video_id, _script_json())
        transition_video(self.database_path, self.video_id, "SCRIPT_APPROVED")
        self.run_dir = self.root / "runs" / str(self.video_id)
        self.run_dir.mkdir(parents=True)
        (self.run_dir / "dossier.json").write_text(
            '{"source_urls":["https://example.org/source"]}',
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_kokoro_preflight_requires_local_modules_not_api_credentials(self) -> None:
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("yt_tier1_engine.render.find_spec", return_value=object()) as find_module,
        ):
            _require_tts_credentials("kokoro")
        self.assertEqual(
            [call.args[0] for call in find_module.call_args_list],
            ["kokoro", "numpy", "soundfile"],
        )

    def test_long_scenes_alternate_zoom_motion_every_ten_seconds(self) -> None:
        zoompan = _zoompan_filter()
        self.assertIn("floor(on/300)", zoompan)
        self.assertIn("min(1+mod(on,300)*0.00027,1.08)", zoompan)
        self.assertIn("max(1.08-mod(on,300)*0.00027,1.0)", zoompan)
        self.assertIn("0.3,0.7", zoompan)

    def test_render_uses_alternating_zoompan_for_stills(self) -> None:
        audio = SceneAudio(
            scene_id=1,
            audio_path=self.run_dir / "scene_1.mp3",
            narration="A longer narration.",
            tts_char_count=19,
            provider="mock",
        )
        visual = SceneVisual(1, self.run_dir / "scene_1.png", False)

        def fake_run(command):
            Path(command[-1]).write_bytes(b"encoded segment")

        output = self.run_dir / "scene_1.mp4"
        with patch("yt_tier1_engine.render._run", side_effect=fake_run) as run_mock:
            render_scene_segment(
                audio=audio,
                visual=visual,
                duration=10.0,
                output_path=output,
            )

        filter_graph = run_mock.call_args.args[0][
            run_mock.call_args.args[0].index("-filter_complex") + 1
        ]
        self.assertIn("floor(on/300)", filter_graph)
        self.assertIn("max(1.08-mod(on,300)*0.00027,1.0)", filter_graph)
        self.assertTrue(output.is_file())

    def _mock_build_parts(self):
        def fake_thumbnails(*, script, output_dir):
            output_dir = Path(output_dir)
            output_dir.mkdir(parents=True, exist_ok=True)
            paths = []
            for index in range(1, 4):
                path = output_dir / f"thumbnail_{index}.png"
                Image.new("RGB", (1280, 720), (index * 30, 30, 30)).save(path)
                paths.append(path)
            return paths

        def fake_segment(*, audio, visual, duration, output_path):
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(b"synthetic scene segment")
            return output_path

        def fake_concat(segments, run_dir, output_path):
            output_path.write_bytes(bytes(2048))
            return output_path

        def fake_verify(video_path, captions_path, thumbnails):
            if not video_path.is_file() or not captions_path.is_file():
                raise RuntimeError("expected outputs missing")
            if len(thumbnails) != 3 or not all(path.is_file() for path in thumbnails):
                raise RuntimeError("expected thumbnails missing")

        return fake_thumbnails, fake_segment, fake_concat, fake_verify

    def test_build_transitions_only_after_outputs_are_verified(self) -> None:
        fake_thumbnails, fake_segment, fake_concat, fake_verify = self._mock_build_parts()
        audio = SceneAudio(
            scene_id=1,
            audio_path=self.run_dir / "scene_1.mp3",
            narration="A short narration.",
            tts_char_count=18,
            provider="mock",
        )
        audio.audio_path.write_bytes(b"fake")
        with (
            patch("yt_tier1_engine.render._require_media_tools"),
            patch(
                "yt_tier1_engine.render.render_scene_visuals",
                return_value={1: SceneVisual(1, self.run_dir / "scene_1.png", False)},
            ),
            patch(
                "yt_tier1_engine.render.generate_thumbnails",
                side_effect=fake_thumbnails,
            ),
            patch("yt_tier1_engine.render.generate_scene_audio", return_value=[audio]),
            patch("yt_tier1_engine.render._probe_duration", return_value=4.0),
            patch(
                "yt_tier1_engine.render.render_scene_segment",
                side_effect=fake_segment,
            ),
            patch(
                "yt_tier1_engine.render._concat_segments",
                side_effect=fake_concat,
            ),
            patch(
                "yt_tier1_engine.render._verify_outputs",
                side_effect=fake_verify,
            ),
        ):
            result = build_approved_video(
                database_path=self.database_path,
                video_id=self.video_id,
                output_dir=self.root / "runs",
            )

        self.assertTrue(result.final_video.is_file())
        self.assertTrue(result.captions.is_file())
        self.assertEqual(len(result.thumbnails), 3)
        self.assertEqual(result.tts_char_count, 18)
        self.assertEqual(
            get_dashboard_video(self.database_path, self.video_id).status,
            "RENDERED",
        )

    def test_failed_output_verification_leaves_video_approved(self) -> None:
        fake_thumbnails, fake_segment, fake_concat, _fake_verify = self._mock_build_parts()
        audio = SceneAudio(
            scene_id=1,
            audio_path=self.run_dir / "scene_1.mp3",
            narration="A short narration.",
            tts_char_count=18,
            provider="mock",
        )
        audio.audio_path.write_bytes(b"fake")
        with (
            patch("yt_tier1_engine.render._require_media_tools"),
            patch(
                "yt_tier1_engine.render.render_scene_visuals",
                return_value={1: SceneVisual(1, self.run_dir / "scene_1.png", False)},
            ),
            patch(
                "yt_tier1_engine.render.generate_thumbnails",
                side_effect=fake_thumbnails,
            ),
            patch("yt_tier1_engine.render.generate_scene_audio", return_value=[audio]),
            patch("yt_tier1_engine.render._probe_duration", return_value=4.0),
            patch(
                "yt_tier1_engine.render.render_scene_segment",
                side_effect=fake_segment,
            ),
            patch(
                "yt_tier1_engine.render._concat_segments",
                side_effect=fake_concat,
            ),
            patch(
                "yt_tier1_engine.render._verify_outputs",
                side_effect=RuntimeError("invalid output"),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "invalid output"):
                build_approved_video(
                    database_path=self.database_path,
                    video_id=self.video_id,
                    output_dir=self.root / "runs",
                )
        self.assertEqual(
            get_dashboard_video(self.database_path, self.video_id).status,
            "SCRIPT_APPROVED",
        )

    def test_non_approved_video_is_rejected_before_tool_checks(self) -> None:
        transition_video(self.database_path, self.video_id, "RENDERED")
        with patch("yt_tier1_engine.render._require_media_tools") as tools_mock:
            with self.assertRaisesRegex(ValueError, "must be SCRIPT_APPROVED"):
                build_approved_video(
                    database_path=self.database_path,
                    video_id=self.video_id,
                    output_dir=self.root / "runs",
                )
        tools_mock.assert_not_called()


@unittest.skipUnless(
    shutil.which("ffmpeg") and shutil.which("ffprobe"),
    "FFmpeg/ffprobe are not installed.",
)
class FfmpegSmokeTests(unittest.TestCase):
    def test_synthetic_scene_concatenates_to_verified_1080p_mp4(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            image_path = root / "visual.png"
            audio_path = root / "audio.mp3"
            Image.new("RGB", (1920, 1080), "#203040").save(image_path)
            subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:sample_rate=44100",
                    "-t",
                    "0.5",
                    "-codec:a",
                    "libmp3lame",
                    "-y",
                    str(audio_path),
                ],
                check=True,
                capture_output=True,
            )
            audio = SceneAudio(1, audio_path, "A short test.", 13, "mock")
            visual = SceneVisual(1, image_path, False)
            segment = root / "segments" / "scene_1.mp4"
            render_scene_segment(
                audio=audio,
                visual=visual,
                duration=0.5,
                output_path=segment,
            )
            final_video = root / "final.mp4"
            _concat_segments([segment], root, final_video)
            _verify_final_video(final_video)


if __name__ == "__main__":
    unittest.main()
