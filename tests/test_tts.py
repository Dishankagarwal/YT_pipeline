import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
