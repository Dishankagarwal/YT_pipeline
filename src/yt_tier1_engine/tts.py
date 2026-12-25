"""Scene-level text-to-speech with provider-aware idempotent caching."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from yt_tier1_engine.db import (
    get_tts_scene_assets,
    reconcile_tts_scene_assets,
    record_tts_scene_asset,
)

ELEVENLABS_URL = "https://api.elevenlabs.io/v1/text-to-speech"
CARTESIA_URL = "https://api.cartesia.ai/tts/bytes"


@dataclass(frozen=True)
class SceneAudio:
    scene_id: int
    audio_path: Path
    narration: str
    tts_char_count: int
    provider: str


def _scene_value(scene: Any, name: str) -> Any:
    if isinstance(scene, dict):
        return scene[name]
    return getattr(scene, name)


def _valid_mp3_bytes(payload: bytes) -> bool:
    if len(payload) < 128:
        return False
    offset = 0
    if payload.startswith(b"ID3") and len(payload) >= 10:
        tag_size = sum((payload[6 + index] & 0x7F) << (7 * (3 - index)) for index in range(4))
        offset = 10 + tag_size + (10 if payload[5] & 0x10 else 0)
    return any(
        payload[index] == 0xFF and payload[index + 1] & 0xE0 == 0xE0
        for index in range(offset, min(len(payload) - 1, offset + 4096))
    )


def _valid_mp3_file(path: Path) -> bool:
    try:
        if path.stat().st_size < 128:
            return False
        with path.open("rb") as audio_file:
            header = audio_file.read(10)
            if header.startswith(b"ID3") and len(header) == 10:
                tag_size = sum(
                    (header[6 + index] & 0x7F) << (7 * (3 - index))
                    for index in range(4)
                )
                audio_file.seek(10 + tag_size + (10 if header[5] & 0x10 else 0))
            else:
                audio_file.seek(0)
            return _valid_mp3_bytes(b"mp3" + audio_file.read(4096))
    except OSError:
        return False


def _request_audio(url: str, headers: dict[str, str], body: dict[str, Any]) -> bytes:
    request = Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urlopen(request, timeout=120) as response:
            audio = response.read()
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(
            f"TTS provider returned HTTP {error.code}: {detail or error.reason}"
        ) from error
    except URLError as error:
        raise RuntimeError(f"Unable to reach TTS provider: {error.reason}") from error
    if not _valid_mp3_bytes(audio):
        raise RuntimeError("TTS provider response was not a valid MP3 payload.")
    return audio


def _elevenlabs_audio(narration: str, api_key: str, voice_id: str) -> bytes:
    if not voice_id:
        raise RuntimeError("ELEVENLABS_VOICE_ID is required for ElevenLabs TTS.")
    model_id = os.environ.get("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2")
    output_format = os.environ.get("ELEVENLABS_OUTPUT_FORMAT", "mp3_44100_128")
    url = f"{ELEVENLABS_URL}/{quote(voice_id, safe='')}?output_format={quote(output_format)}"
    return _request_audio(
        url,
        {"xi-api-key": api_key, "Accept": "audio/mpeg"},
        {
            "text": narration,
            "model_id": model_id,
            "voice_settings": {
                "stability": 0.5,
                "similarity_boost": 0.75,
                "style": 0.0,
                "use_speaker_boost": True,
            },
        },
    )


def _cartesia_audio(narration: str, api_key: str, voice_id: str) -> bytes:
    if not voice_id:
        raise RuntimeError("CARTESIA_VOICE_ID is required for Cartesia TTS.")
    model_id = os.environ.get("CARTESIA_MODEL_ID", "sonic-3.6")
    version = os.environ.get("CARTESIA_API_VERSION", "2026-08-14")
    return _request_audio(
        CARTESIA_URL,
        {
            "Cartesia-API-Key": api_key,
            "Cartesia-Version": version,
            "Accept": "audio/mpeg",
        },
        {
            "model_id": model_id,
            "transcript": narration,
            "voice": voice_id,
            "output_format": {
                "container": "mp3",
                "sample_rate": 44100,
                "bit_rate": 128000,
            },
        },
    )


def _mock_audio(narration: str, output_path: Path) -> None:
    duration = max(1.0, len(narration.split()) / 2.5)
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=44100:cl=mono",
        "-t",
        f"{duration:.3f}",
        "-codec:a",
        "libmp3lame",
        "-q:a",
        "5",
        "-y",
        str(output_path),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, text=True)
    except FileNotFoundError as error:
        raise RuntimeError(
            "The mock TTS provider creates silent MP3 fixtures with FFmpeg; "
            "install FFmpeg or select ElevenLabs/Cartesia."
        ) from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip()[-1000:]
        raise RuntimeError(f"FFmpeg could not create mock TTS audio: {detail}") from error


@lru_cache(maxsize=1)
def _kokoro_pipeline(language_code: str) -> Any:
    try:
        from kokoro import KPipeline
    except ImportError as error:
        raise RuntimeError(
            "Kokoro is not installed. Install it with "
            '`python -m pip install -e ".[kokoro]"`.'
        ) from error
    return KPipeline(lang_code=language_code)


def _kokoro_audio(narration: str, output_path: Path) -> None:
    try:
        import numpy as np
        import soundfile as sf
    except ImportError as error:
        raise RuntimeError(
            "Kokoro audio dependencies are missing. Install them with "
            '`python -m pip install -e ".[kokoro]"`.'
        ) from error

    language_code = os.environ.get("KOKORO_LANG", "a").strip().lower()
    voice = os.environ.get("KOKORO_VOICE", "af_heart").strip()
    pipeline = _kokoro_pipeline(language_code)
    chunks = []
    for generated in pipeline(narration, voice=voice):
        audio = getattr(generated, "audio", None)
        if (
            audio is None
            and isinstance(generated, (tuple, list))
            and len(generated) >= 3
        ):
            audio = generated[2]
        if audio is None:
            raise RuntimeError("Kokoro returned an unexpected audio chunk.")
        if hasattr(audio, "detach"):
            audio = audio.detach().cpu().numpy()
        chunk = np.asarray(audio, dtype=np.float32).reshape(-1)
        if chunk.size:
            chunks.append(chunk)
    if not chunks:
        raise RuntimeError("Kokoro returned no audio for the scene.")

    waveform = np.concatenate(chunks)
    if not np.isfinite(waveform).all() or float(np.max(np.abs(waveform))) < 1e-5:
        raise RuntimeError("Kokoro returned invalid or silent scene audio.")

    wav_path = output_path.with_suffix(".wav")
    try:
        sf.write(str(wav_path), waveform, 24000, subtype="PCM_16")
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(wav_path),
            "-codec:a",
            "libmp3lame",
            "-b:a",
            "128k",
            "-y",
            str(output_path),
        ]
        try:
            subprocess.run(command, check=True, capture_output=True, text=True)
        except FileNotFoundError as error:
            raise RuntimeError(
                "Kokoro requires FFmpeg with libmp3lame to encode scene MP3 files."
            ) from error
        except subprocess.CalledProcessError as error:
            detail = (error.stderr or error.stdout or "").strip()[-1000:]
            raise RuntimeError(
                f"FFmpeg could not encode Kokoro audio: {detail}"
            ) from error
    finally:
        wav_path.unlink(missing_ok=True)


def generate_scene_audio(
    *,
    database_path: str | Path,
    video_id: int,
    scenes: Iterable[Any],
    output_dir: str | Path,
    provider: str | None = None,
    api_key: str | None = None,
    voice_id: str | None = None,
    progress_callback: Callable[[int, str], None] | None = None,
) -> list[SceneAudio]:
    """Create or reuse one verified MP3 per script scene, persisting exact text counts."""
    selected_provider = (provider or os.environ.get("TTS_PROVIDER", "mock")).strip().lower()
    if selected_provider not in {"mock", "kokoro", "elevenlabs", "cartesia"}:
        raise ValueError(
            "TTS_PROVIDER must be one of: mock, kokoro, elevenlabs, cartesia."
        )

    if selected_provider == "elevenlabs":
        api_key = api_key or os.environ.get("ELEVENLABS_API_KEY")
        voice_id = voice_id or os.environ.get("ELEVENLABS_VOICE_ID")
        if not api_key:
            raise RuntimeError("ELEVENLABS_API_KEY is required for ElevenLabs TTS.")
    elif selected_provider == "cartesia":
        api_key = api_key or os.environ.get("CARTESIA_API_KEY")
        voice_id = voice_id or os.environ.get("CARTESIA_VOICE_ID")
        if not api_key:
            raise RuntimeError("CARTESIA_API_KEY is required for Cartesia TTS.")

    settings = {
        "provider": selected_provider,
        "voice_id": voice_id or "silent-mock",
    }
    if selected_provider == "kokoro":
        settings.update(
            model_id="Kokoro-82M",
            language_code=os.environ.get("KOKORO_LANG", "a").strip().lower(),
            voice=os.environ.get("KOKORO_VOICE", "af_heart").strip(),
            output_format="mp3_24000_128",
        )
    elif selected_provider == "elevenlabs":
        settings.update(
            model_id=os.environ.get("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2"),
            output_format=os.environ.get("ELEVENLABS_OUTPUT_FORMAT", "mp3_44100_128"),
            stability=0.5,
            similarity_boost=0.75,
        )
    elif selected_provider == "cartesia":
        settings.update(
            model_id=os.environ.get("CARTESIA_MODEL_ID", "sonic-3.6"),
            api_version=os.environ.get("CARTESIA_API_VERSION", "2026-08-14"),
            output_format="mp3_44100_128",
        )
    settings_hash = hashlib.sha256(
        json.dumps(settings, sort_keys=True).encode("utf-8")
    ).hexdigest()

    audio_directory = Path(output_dir)
    audio_directory.mkdir(parents=True, exist_ok=True)
    cached = {asset.scene_id: asset for asset in get_tts_scene_assets(database_path, video_id)}
    outputs: list[SceneAudio] = []
    seen_scene_ids: set[int] = set()
    scene_list = list(scenes)
    report = progress_callback or (lambda _progress, _message: None)

    for index, scene in enumerate(scene_list, start=1):
        scene_id = int(_scene_value(scene, "scene_id"))
        report(
            round(100 * (index - 1) / len(scene_list)),
            f"Preparing narration audio {index}/{len(scene_list)}",
        )
        narration = str(_scene_value(scene, "narration"))
        if scene_id < 1 or scene_id in seen_scene_ids:
            raise ValueError("Script scene IDs must be unique positive integers.")
        if not narration.strip():
            raise ValueError(f"Scene {scene_id} has empty narration.")
        seen_scene_ids.add(scene_id)

        text_hash = hashlib.sha256(narration.encode("utf-8")).hexdigest()
        destination = audio_directory / f"scene_{scene_id}.mp3"
        previous = cached.get(scene_id)
        if (
            previous is not None
            and previous.provider == selected_provider
            and previous.text_sha256 == text_hash
            and previous.settings_sha256 == settings_hash
            and Path(previous.audio_path) == destination
            and destination.is_file()
            and _valid_mp3_file(destination)
        ):
            outputs.append(
                SceneAudio(
                    scene_id,
                    destination,
                    narration,
                    len(narration),
                    selected_provider,
                )
            )
            continue

        temporary = audio_directory / f"scene_{scene_id}.tmp.mp3"
        try:
            if selected_provider == "mock":
                _mock_audio(narration, temporary)
            elif selected_provider == "kokoro":
                _kokoro_audio(narration, temporary)
            elif selected_provider == "elevenlabs":
                temporary.write_bytes(
                    _elevenlabs_audio(narration, api_key or "", voice_id or "")
                )
            else:
                temporary.write_bytes(
                    _cartesia_audio(narration, api_key or "", voice_id or "")
                )
            if not _valid_mp3_file(temporary):
                raise RuntimeError(
                    f"TTS provider did not produce valid audio for scene {scene_id}."
                )
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)

        char_count = len(narration)
        record_tts_scene_asset(
            database_path,
            video_id=video_id,
            scene_id=scene_id,
            text_sha256=text_hash,
            settings_sha256=settings_hash,
            provider=selected_provider,
            audio_path=destination,
            tts_char_count=char_count,
        )
        outputs.append(
            SceneAudio(scene_id, destination, narration, char_count, selected_provider)
        )
        report(round(100 * index / len(scene_list)), f"Narration audio ready {index}/{len(scene_list)}")

    if not outputs:
        raise ValueError("Cannot create TTS audio for an empty scene list.")
    reconcile_tts_scene_assets(database_path, video_id, seen_scene_ids)
    return outputs
