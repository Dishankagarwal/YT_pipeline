import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from yt_tier1_engine.db import (
    create_topic,
    create_video,
    initialize_database,
    get_tts_scene_assets,
)
from yt_tier1_engine.tts import generate_scene_audio


def _fake_mp3() -> bytes:
    payload = bytearray(512)
    payload[:3] = b"ID3"
    payload[10:14] = b"\xff\xfb\x90\x64"
    return bytes(payload)


class AudioResponse:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            content, self.content = self.content, b""
            return content
        content, self.content = self.content[:size], self.content[size:]
        return content


class TtsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.database_path = self.root / "pipeline.db"
        initialize_database(self.database_path)
        topic_id = create_topic(
            self.database_path,
            "TTS test topic",
            "https://example.org/tts",
        )
        self.video_id = create_video(self.database_path, topic_id)
        self.scenes = [{"scene_id": 1, "narration": "AI's café — proof."}]

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_elevenlabs_request_and_audio_are_cached_with_exact_char_count(self) -> None:
        response = AudioResponse(_fake_mp3())
        with patch("yt_tier1_engine.tts.urlopen", return_value=response) as urlopen_mock:
            result = generate_scene_audio(
                database_path=self.database_path,
                video_id=self.video_id,
                scenes=self.scenes,
                output_dir=self.root / "audio",
                provider="elevenlabs",
                api_key="test-key",
                voice_id="voice-123",
            )

        request = urlopen_mock.call_args.args[0]
        self.assertIn("/voice-123?", request.full_url)
        self.assertEqual(request.get_header("Xi-api-key"), "test-key")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["text"], self.scenes[0]["narration"])
        self.assertEqual(result[0].tts_char_count, len(self.scenes[0]["narration"]))
        self.assertTrue(result[0].audio_path.is_file())

        with patch("yt_tier1_engine.tts.urlopen") as second_request:
            cached = generate_scene_audio(
                database_path=self.database_path,
                video_id=self.video_id,
                scenes=self.scenes,
                output_dir=self.root / "audio",
                provider="elevenlabs",
                api_key="test-key",
                voice_id="voice-123",
            )
        second_request.assert_not_called()
        self.assertEqual(cached[0].audio_path, result[0].audio_path)

        with (
            patch.dict("os.environ", {"ELEVENLABS_MODEL_ID": "alternate-model"}, clear=True),
            patch(
                "yt_tier1_engine.tts.urlopen",
                return_value=AudioResponse(_fake_mp3()),
            ) as changed_settings_request,
        ):
            generate_scene_audio(
                database_path=self.database_path,
                video_id=self.video_id,
                scenes=self.scenes,
                output_dir=self.root / "audio",
                provider="elevenlabs",
                api_key="test-key",
                voice_id="voice-123",
            )
        self.assertIn(
            "alternate-model",
            json.loads(
                changed_settings_request.call_args.args[0].data.decode("utf-8")
            )["model_id"],
        )
        assets = get_tts_scene_assets(self.database_path, self.video_id)
        self.assertEqual(assets[0].tts_char_count, len(self.scenes[0]["narration"]))

    def test_cartesia_request_uses_configured_api_and_mp3_output(self) -> None:
        response = AudioResponse(_fake_mp3())
        with patch("yt_tier1_engine.tts.urlopen", return_value=response) as urlopen_mock:
            generate_scene_audio(
                database_path=self.database_path,
                video_id=self.video_id,
                scenes=self.scenes,
                output_dir=self.root / "audio",
                provider="cartesia",
                api_key="test-key",
                voice_id="cartesia-voice",
            )
        request = urlopen_mock.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.cartesia.ai/tts/bytes")
        self.assertEqual(request.get_header("Cartesia-api-key"), "test-key")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["model_id"], "sonic-3.6")
        self.assertEqual(payload["voice"], "cartesia-voice")
        self.assertEqual(payload["output_format"]["container"], "mp3")

    def test_mock_provider_never_contacts_external_api(self) -> None:
        def write_mock(_text: str, path: Path) -> None:
            path.write_bytes(_fake_mp3())

        with (
            patch("yt_tier1_engine.tts._mock_audio", side_effect=write_mock),
            patch("yt_tier1_engine.tts.urlopen") as urlopen_mock,
        ):
            result = generate_scene_audio(
                database_path=self.database_path,
                video_id=self.video_id,
                scenes=self.scenes,
                output_dir=self.root / "audio",
                provider="mock",
            )
        urlopen_mock.assert_not_called()
        self.assertEqual(result[0].provider, "mock")
        self.assertEqual(
            result[0].tts_char_count,
            len(self.scenes[0]["narration"]),
        )

    def test_kokoro_provider_is_local_cached_and_voice_aware(self) -> None:
        def write_kokoro(_text: str, path: Path) -> None:
            path.write_bytes(_fake_mp3())

        with (
            patch.dict(
                "os.environ",
                {"KOKORO_LANG": "a", "KOKORO_VOICE": "af_heart"},
                clear=True,
            ),
            patch(
                "yt_tier1_engine.tts._kokoro_audio",
                side_effect=write_kokoro,
            ) as synthesize,
            patch("yt_tier1_engine.tts.urlopen") as urlopen_mock,
        ):
            result = generate_scene_audio(
                database_path=self.database_path,
                video_id=self.video_id,
                scenes=self.scenes,
                output_dir=self.root / "audio",
                provider="kokoro",
            )
            generate_scene_audio(
                database_path=self.database_path,
                video_id=self.video_id,
                scenes=self.scenes,
                output_dir=self.root / "audio",
                provider="kokoro",
            )
        self.assertEqual(synthesize.call_count, 1)
        urlopen_mock.assert_not_called()
        self.assertEqual(result[0].provider, "kokoro")
        self.assertEqual(result[0].tts_char_count, len(self.scenes[0]["narration"]))

        with (
            patch.dict(
                "os.environ",
                {"KOKORO_LANG": "b", "KOKORO_VOICE": "bf_emma"},
                clear=True,
            ),
            patch(
                "yt_tier1_engine.tts._kokoro_audio",
                side_effect=write_kokoro,
            ) as synthesize,
        ):
            generate_scene_audio(
                database_path=self.database_path,
                video_id=self.video_id,
                scenes=self.scenes,
                output_dir=self.root / "audio",
                provider="kokoro",
            )
        synthesize.assert_called_once()

    def test_kokoro_chunks_are_written_at_24khz_and_encoded_to_mp3(self) -> None:
        output_path = self.root / "scene_1.tmp.mp3"

        def generate_chunks(_text, voice):
            self.assertEqual(voice, "bf_emma")
            return iter(
                [
                    types.SimpleNamespace(
                        audio=np.array([0.1, 0.2], dtype=np.float32)
                    ),
                    types.SimpleNamespace(
                        audio=np.array([0.3, 0.4], dtype=np.float32)
                    ),
                ]
            )

        def make_pipeline(lang_code):
            self.assertEqual(lang_code, "b")
            return generate_chunks

        kokoro_module = types.ModuleType("kokoro")
        kokoro_module.KPipeline = make_pipeline
        soundfile_module = types.ModuleType("soundfile")

        def write_wav(path, waveform, sample_rate, subtype):
            Path(path).write_bytes(b"wav")
            self.assertEqual(sample_rate, 24000)
            self.assertEqual(subtype, "PCM_16")
            self.assertTrue(
                np.allclose(waveform, np.array([0.1, 0.2, 0.3, 0.4]))
            )

        soundfile_module.write = write_wav
        from yt_tier1_engine.tts import _kokoro_audio, _kokoro_pipeline

        _kokoro_pipeline.cache_clear()
        try:
            with (
                patch.dict(
                    "os.environ",
                    {"KOKORO_LANG": "b", "KOKORO_VOICE": "bf_emma"},
                    clear=True,
                ),
                patch.dict(
                    sys.modules,
                    {"kokoro": kokoro_module, "soundfile": soundfile_module},
                ),
                patch("yt_tier1_engine.tts.subprocess.run") as ffmpeg,
            ):
                _kokoro_audio("Hello world", output_path)
            ffmpeg.assert_called_once()
            self.assertIn("libmp3lame", ffmpeg.call_args.args[0])
            self.assertFalse(output_path.with_suffix(".wav").exists())
        finally:
            _kokoro_pipeline.cache_clear()

    def test_missing_paid_provider_key_fails_before_network_request(self) -> None:
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("yt_tier1_engine.tts.urlopen") as urlopen_mock,
        ):
            with self.assertRaisesRegex(RuntimeError, "ELEVENLABS_API_KEY"):
                generate_scene_audio(
                    database_path=self.database_path,
                    video_id=self.video_id,
                    scenes=self.scenes,
                    output_dir=self.root / "audio",
                    provider="elevenlabs",
                    voice_id="voice-123",
                )
        urlopen_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
