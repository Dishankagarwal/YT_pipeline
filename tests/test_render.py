import hashlib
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
    _normalize_remotion_audio,
    _render_engine,
    _require_tts_credentials,
    _zoompan_filter,
    _verify_final_video,
    build_remotion_manifest,
    build_approved_video,
    preview_scene,
    render_scene_segment,
    render_with_remotion,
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
    def test_final_mix_normalization_for_both_engines(self):
        target = self.root / "final.mp4"
        target.write_bytes(b"input")
        with patch("yt_tier1_engine.render._run") as run:
            _concat_segments([self.root / "scene_1.mp4"], self.root, target)
            run.side_effect = lambda command: Path(command[-1]).write_bytes(b"normalized")
            _normalize_remotion_audio(target)
        for invocation in run.call_args_list:
            command = invocation.args[0]
            self.assertEqual(command[command.index("-af") + 1], "loudnorm=I=-14:TP=-1.5:LRA=11")
        self.assertEqual(command[command.index("-c:v") + 1], "copy")
        self.assertEqual(target.read_bytes(), b"normalized")

    def test_only_first_visual_uses_hook_card(self):
        project = Path(__file__).parents[1] / "remotion"
        if not shutil.which("node") or not (project / "node_modules/typescript").exists():
            self.skipTest("Requires the local Remotion dependencies")
        # Evaluate the actual component tree with a fixed frame and no browser.
        script = """
        const ts = require('typescript');
        const source = require('fs').readFileSync('src/DocumentaryVideo.tsx', 'utf8');
        const {outputText} = ts.transpileModule(source, {compilerOptions: {
          jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022
        }});
        const api = {};
        const remotion = {AbsoluteFill:'div', Sequence:'section', Audio:'audio',
          useCurrentFrame:()=>10, useVideoConfig:()=>({fps:30}), interpolate:()=>1};
        new Function('require','exports',outputText)(id=>id==='remotion'?remotion:require(id),api);
        const scene = {sceneType:'hook', sceneId:1, durationInFrames:120, onScreenText:'A new lead'};
        const beats = [scene, {...scene,beatIndex:1}, {...scene,sceneId:2}];
        const tree = api.DocumentaryVideo({visualBeats:beats,scenes:[],captions:[]});
        const cards = tree.props.children[0].map(sequence=>{
          const layer = sequence.props.children;
          return layer.type(layer.props).props.children.find(child=>child?.type?.name?.endsWith('Card')).type.name;
        });
        require('assert').deepStrictEqual(cards,['HookCard','ChapterCard','ChapterCard']);
        """
        subprocess.run(["node", "-e", script], cwd=project, check=True)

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

    def test_render_engine_defaults_to_ffmpeg_and_rejects_unknown_values(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(_render_engine(), "ffmpeg")
        with patch.dict("os.environ", {"RENDER_ENGINE": "remotion"}):
            self.assertEqual(_render_engine(), "remotion")
        with patch.dict("os.environ", {"RENDER_ENGINE": "unknown"}):
            with self.assertRaisesRegex(ValueError, "RENDER_ENGINE must be"):
                _render_engine()

    def test_remotion_manifest_maps_audio_visuals_captions_and_charts(self) -> None:
        first_audio = self.root / "scene_1.mp3"
        second_audio = self.root / "scene_2.mp3"
        image = self.root / "scene_1.png"
        captions = self.root / "captions.srt"
        first_audio.write_bytes(b"mp3-one")
        second_audio.write_bytes(b"mp3-two")
        Image.new("RGB", (1920, 1080), "#203040").save(image)
        captions.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nFirst caption.\n\n"
            "2\n00:00:01,000 --> 00:00:02,000\nSecond caption.\n",
            encoding="utf-8",
        )
        script = SimpleNamespace(
            selected_title="A technology story",
            scenes=[
                SimpleNamespace(
                    scene_id=1,
                    visual_type="callout_card",
                    visual_brief="A decision card.",
                    on_screen_text="The pivotal strategic choice",
                    key_takeaway="The company changed direction.",
                    chart_spec=None,
                    source_urls=["https://example.org/one"],
                ),
                SimpleNamespace(
                    scene_id=2,
                    visual_type="custom_chart",
                    visual_brief="Revenue over time.",
                    on_screen_text="Revenue kept climbing",
                    key_takeaway="Sales grew year over year.",
                    chart_spec={
                        "title": "Annual revenue",
                        "chart_type": "bar",
                        "unit": "USD billions",
                        "points": [
                            {"label": "2023", "value": 10},
                            {"label": "2024", "value": 12},
                        ],
                    },
                    source_urls=["https://example.org/two"],
                ),
            ],
        )
        audio_tracks = [
            SceneAudio(1, first_audio, "first", 5, "mock"),
            SceneAudio(2, second_audio, "second", 6, "mock"),
        ]

        manifest = build_remotion_manifest(
            script=script,
            audio_tracks=audio_tracks,
            durations={1: 2.0, 2: 3.0},
            visuals={
                1: SceneVisual(1, image, False),
                2: SceneVisual(2, None, False),
            },
            captions_path=captions,
            public_dir=self.root / "remotion_assets",
        )

        self.assertEqual(manifest["durationInFrames"], 150)
        self.assertEqual(manifest["selectedTitle"], "A technology story")
        self.assertEqual(manifest["captions"][1]["startFrame"], 30)
        self.assertEqual(manifest["scenes"][1]["startFrame"], 48)
        self.assertEqual(manifest["scenes"][1]["audioStartFrame"], 60)
        self.assertEqual(manifest["scenes"][1]["audioDurationInFrames"], 90)
        self.assertEqual(manifest["scenes"][0]["layout"], "left")
        self.assertEqual(manifest["scenes"][1]["layout"], "right")
        self.assertEqual(manifest["scenes"][0]["zoomDirection"], "in")
        self.assertEqual(manifest["scenes"][1]["zoomDirection"], "out")
        self.assertEqual(manifest["scenes"][1]["sceneType"], "chart")
        self.assertIsNone(manifest["scenes"][1]["assetPath"])
        self.assertEqual(
            manifest["scenes"][1]["chartSpec"]["points"][1]["value"],
            12,
        )
        self.assertEqual(len(manifest["visualBeats"]), len(manifest["scenes"]))
        self.assertEqual(manifest["visualBeats"][0]["beatIndex"], 0)
        self.assertTrue(
            (self.root / "remotion_assets" / "audio_001.mp3").is_file()
        )
        self.assertIsNone(manifest["scenes"][0]["assetPath"])
        self.assertFalse(
            (self.root / "remotion_assets" / "visual_001.png").exists()
        )

    def test_preview_requires_matching_cached_narration(self) -> None:
        with self.assertRaisesRegex(ValueError, "cached narration"):
            preview_scene(self.database_path, self.video_id, 1, self.root / "runs", "ffmpeg")
        self.assertFalse((self.run_dir / "previews").exists())

    def test_preview_leaves_approved_run_intact(self) -> None:
        final = self.run_dir / "final.mp4"
        final.write_bytes(b"original")
        source = self.run_dir / "audio" / "scene_1.mp3"
        source.parent.mkdir()
        source.write_bytes(b"cached")
        image = self.run_dir / "visuals" / "scene_1.png"
        image.parent.mkdir()
        image.write_bytes(b"visual")
        cached = SimpleNamespace(scene_id=1, audio_path=source, provider="mock",
                                 text_sha256=hashlib.sha256(b"A short narration.").hexdigest())
        with (
            patch("yt_tier1_engine.render.get_tts_scene_assets", return_value=[cached]),
            patch("yt_tier1_engine.render._probe_duration", return_value=22),
            patch("yt_tier1_engine.render.render_scene_segment") as render,
            patch("yt_tier1_engine.render._normalize_remotion_audio"),
            patch("yt_tier1_engine.render._verify_final_video") as verify,
        ):
            path = preview_scene(self.database_path, self.video_id, 1, self.root / "runs", "ffmpeg", 16)
        self.assertEqual(path, self.run_dir / "previews" / "ffmpeg_1" / "preview.mp4")
        verify.assert_called_once_with(path)
        self.assertEqual(render.call_args.kwargs["duration"], 16)
        self.assertEqual(render.call_args.kwargs["output_path"], path)
        self.assertEqual(final.read_bytes(), b"original")
        self.assertEqual(get_dashboard_video(self.database_path, self.video_id).status, "SCRIPT_APPROVED")

    def test_remotion_manifest_splits_long_scenes_into_visual_beats(self) -> None:
        art = self.root / "art.png"
        Image.new("RGB", (64, 36)).save(art)
        audio = self.root / "long_scene.mp3"
        captions = self.root / "captions.srt"
        audio.write_bytes(b"mp3-long")
        captions.write_text("", encoding="utf-8")
        script = SimpleNamespace(
            selected_title="Long scene",
            scenes=[
                SimpleNamespace(
                    scene_id=1,
                    visual_type="callout_card",
                    visual_brief="A long scene.",
                    on_screen_text="A changing visual beat",
                    key_takeaway="The same audio plays only once.",
                    chart_spec=None,
                    source_urls=[],
                )
            ],
        )
        manifest = build_remotion_manifest(
            script=script,
            audio_tracks=[SceneAudio(1, audio, "long narration", 14, "mock")],
            durations={1: 27.0},
            visuals={1: SceneVisual(1, None, False, art)},
            captions_path=captions,
            public_dir=self.root / "remotion_assets",
        )

        beats = manifest["visualBeats"]
        self.assertEqual([bool(b["cutawayPath"]) for b in beats], [False, True, False, True])
        for left, right in zip(beats, beats[1:]):
            self.assertEqual(left["startFrame"] + left["durationInFrames"] - right["startFrame"], 12)
        self.assertEqual([beat["startFrame"] for beat in beats], [0, 190, 393, 596])
        self.assertEqual(
            [beat["durationInFrames"] for beat in beats],
            [202, 215, 215, 214],
        )
        self.assertTrue(
            all(5 * 30 <= beat["durationInFrames"] <= 8 * 30 for beat in beats)
        )
        self.assertEqual(
            [beat["layout"] for beat in beats],
            ["left", "right", "center", "left"],
        )
        self.assertEqual(
            [beat["zoomDirection"] for beat in beats],
            ["in", "out", "in", "out"],
        )
        self.assertEqual(len(manifest["scenes"]), 1)
        self.assertEqual(manifest["scenes"][0]["audioDurationInFrames"], 810)

    def test_remotion_legacy_scene_omits_prompts_narration_and_fallback_card(self) -> None:
        audio = self.root / "scene_1.mp3"
        fallback_card = self.root / "scene_1_fallback.png"
        captions = self.root / "captions.srt"
        audio.write_bytes(b"mp3-one")
        Image.new("RGB", (1920, 1080), "#203040").save(fallback_card)
        captions.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nA caption.\n",
            encoding="utf-8",
        )
        script = SimpleNamespace(
            selected_title="A technology story",
            scenes=[
                SimpleNamespace(
                    scene_id=1,
                    visual_type="stock_video",
                    visual_brief="Cinematic B-roll of automated terminal commands.",
                    claim_refs=["fact_1"],
                    source_urls=["https://example.org/source"],
                    chart_spec=None,
                )
            ],
        )
        manifest = build_remotion_manifest(
            script=script,
            audio_tracks=[SceneAudio(1, audio, "Full narration text.", 20, "mock")],
            durations={1: 2.0},
            visuals={1: SceneVisual(1, fallback_card, False)},
            captions_path=captions,
            public_dir=self.root / "legacy_remotion_assets",
        )

        scene = manifest["scenes"][0]
        self.assertIsNone(scene["assetPath"])
        self.assertEqual(scene["onScreenText"], "")
        self.assertEqual(scene["keyTakeaway"], "")
        self.assertFalse(
            (self.root / "legacy_remotion_assets" / "visual_001.png").exists()
        )

    def test_remotion_manifest_never_uses_visual_brief_or_narration_as_display_copy(self) -> None:
        audio = self.root / "scene_1.mp3"
        image = self.root / "scene_2.png"
        captions = self.root / "captions.srt"
        audio.write_bytes(b"mp3-one")
        Image.new("RGB", (1920, 1080), "#203040").save(image)
        captions.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nA caption.\n",
            encoding="utf-8",
        )
        script = SimpleNamespace(
            selected_title="A technology story",
            scenes=[
                SimpleNamespace(
                    scene_id=1,
                    visual_type="stock_video",
                    visual_brief="Cinematic B-roll of a secure data center.",
                    claim_refs=[],
                    source_urls=[],
                    chart_spec=None,
                ),
                SimpleNamespace(
                    scene_id=2,
                    visual_type="stock_video",
                    visual_brief="A long visual prompt that should never appear onscreen.",
                    claim_refs=[],
                    source_urls=[],
                    chart_spec=None,
                ),
            ],
        )
        manifest = build_remotion_manifest(
            script=script,
            audio_tracks=[
                SceneAudio(1, audio, "Opening narration that should remain captions only.", 20, "mock"),
                SceneAudio(2, audio, "Second narration that must not become a takeaway.", 30, "mock"),
            ],
            durations={1: 2.0, 2: 2.0},
            visuals={
                1: SceneVisual(1, None, False),
                2: SceneVisual(2, image, False),
            },
            captions_path=captions,
            public_dir=self.root / "display_copy_assets",
        )

        self.assertEqual(manifest["scenes"][0]["onScreenText"], "")
        self.assertEqual(manifest["scenes"][0]["keyTakeaway"], "")
        self.assertEqual(
            manifest["scenes"][1]["onScreenText"],
            "Visual context for this story",
        )
        self.assertEqual(manifest["scenes"][1]["keyTakeaway"], "")

    def test_remotion_renderer_invokes_cli_and_requires_nonempty_output(self) -> None:
        project_dir = self.root / "remotion"
        project_dir.mkdir()
        manifest = self.root / "render_manifest.json"
        manifest.write_text("{}", encoding="utf-8")
        public_dir = self.root / "public"
        public_dir.mkdir()
        output = self.root / "final.mp4"

        def fake_subprocess_run(command, **kwargs):
            Path(command[5]).write_bytes(b"remotion mp4")

        with (
            patch(
                "yt_tier1_engine.render._require_remotion_tools",
                return_value=("npx", project_dir),
            ),
            patch(
                "yt_tier1_engine.render.subprocess.run",
                side_effect=fake_subprocess_run,
            ) as run_mock,
        ):
            result = render_with_remotion(
                manifest_path=manifest,
                public_dir=public_dir,
                output_path=output,
            )

        self.assertEqual(result, output)
        self.assertTrue(output.stat().st_size)
        command = run_mock.call_args.args[0]
        self.assertEqual(command[1:5], [
            "remotion",
            "render",
            "src/index.ts",
            "DocumentaryVideo",
        ])
        self.assertIn("--props", command)
        self.assertIn("--public-dir", command)

    def test_long_scenes_alternate_zoom_motion_every_twelve_seconds(self) -> None:
        zoompan = _zoompan_filter()
        self.assertIn("floor(on/360)", zoompan)
        self.assertIn("min(1+mod(on,360)*0.000277778,1.1)", zoompan)
        self.assertIn("max(1.1-mod(on,360)*0.000277778,1.0)", zoompan)
        self.assertIn("0.22,0.78", zoompan)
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
        self.assertIn("floor(on/360)", filter_graph)
        self.assertIn("max(1.1-mod(on,360)*0.000277778,1.0)", filter_graph)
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

    def test_build_dispatches_remotion_when_selected(self) -> None:
        audio = SceneAudio(
            scene_id=1,
            audio_path=self.run_dir / "scene_1.mp3",
            narration="A short narration.",
            tts_char_count=18,
            provider="mock",
        )
        audio.audio_path.write_bytes(b"mock audio")
        visual_path = self.run_dir / "scene_1.png"
        Image.new("RGB", (1920, 1080), "#203040").save(visual_path)

        def fake_subprocess_run(command, **kwargs):
            Path(command[5]).write_bytes(b"remotion output")

        with (
            patch.dict("os.environ", {"RENDER_ENGINE": "remotion", "TTS_PROVIDER": "mock"}),
            patch("yt_tier1_engine.render._require_media_tools"),
            patch(
                "yt_tier1_engine.render._require_remotion_tools",
                return_value=("npx", self.root),
            ),
            patch(
                "yt_tier1_engine.render.render_scene_visuals",
                return_value={1: SceneVisual(1, visual_path, False)},
            ) as visuals_mock,
            patch(
                "yt_tier1_engine.render.generate_thumbnails",
                side_effect=self._mock_build_parts()[0],
            ),
            patch("yt_tier1_engine.render.generate_scene_audio", return_value=[audio]),
            patch("yt_tier1_engine.render._probe_duration", return_value=2.0),
            patch("yt_tier1_engine.render.subprocess.run", side_effect=fake_subprocess_run) as subprocess_mock,
            patch("yt_tier1_engine.render._normalize_remotion_audio") as normalize,
            patch("yt_tier1_engine.render._verify_outputs") as verify_mock,
            patch("yt_tier1_engine.render.render_scene_segment") as ffmpeg_scene_mock,
            patch("yt_tier1_engine.render._concat_segments") as ffmpeg_concat_mock,
        ):
            build_approved_video(
                database_path=self.database_path,
                video_id=self.video_id,
                output_dir=self.root / "runs",
            )

        self.assertFalse(visuals_mock.call_args.kwargs["render_charts"])
        self.assertTrue(
            (self.root / "runs" / str(self.video_id) / "render_manifest.json").is_file()
        )
        self.assertEqual(subprocess_mock.call_count, 1)
        self.assertIn("remotion", subprocess_mock.call_args.args[0])
        normalize.assert_called_once_with(self.run_dir / "final.mp4")
        verify_mock.assert_called_once()
        ffmpeg_scene_mock.assert_not_called()
        ffmpeg_concat_mock.assert_not_called()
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
