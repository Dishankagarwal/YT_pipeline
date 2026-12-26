"""Assemble approved scene assets into a 1080p video and captions."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Callable

from yt_tier1_engine.db import (
    get_asset_licenses,
    get_dashboard_video,
    get_script_package,
    get_tts_scene_assets,
    transition_video,
)
from yt_tier1_engine.script_gen import ScriptArtifact
from yt_tier1_engine.tts import SceneAudio, generate_scene_audio
from yt_tier1_engine.visuals import (
    SceneVisual,
    generate_cutaway,
    generate_thumbnails,
    render_scene_visuals,
)

FPS = 30
LOUDNORM = "loudnorm=I=-14:TP=-1.5:LRA=11"
REMOTION_TRANSITION_FRAMES = 12
VISUAL_BEAT_SECONDS = 7


@dataclass(frozen=True)
class RenderResult:
    video_id: int
    final_video: Path
    captions: Path
    thumbnails: tuple[Path, Path, Path]
    tts_char_count: int


def _require_media_tools(tts_provider: str) -> None:
    missing = [name for name in ("ffmpeg", "ffprobe") if shutil.which(name) is None]
    if missing:
        raise RuntimeError(
            "Media assembly requires FFmpeg and ffprobe on PATH; missing: "
            + ", ".join(missing)
        )
    try:
        encoders = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        subprocess.run(
            ["ffprobe", "-version"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise RuntimeError(f"Unable to inspect FFmpeg installation: {error}") from error
    required_encoders = {"libx264", "aac"}
    if tts_provider in {"mock", "kokoro"}:
        required_encoders.add("libmp3lame")
    missing_encoders = sorted(
        encoder for encoder in required_encoders if encoder not in encoders
    )
    if missing_encoders:
        raise RuntimeError(
            "FFmpeg is missing required encoders: " + ", ".join(missing_encoders)
        )


def _render_engine() -> str:
    engine = os.environ.get("RENDER_ENGINE", "ffmpeg").strip().lower()
    if engine not in {"ffmpeg", "remotion"}:
        raise ValueError("RENDER_ENGINE must be either 'ffmpeg' or 'remotion'.")
    return engine


def _require_remotion_tools() -> tuple[str, Path]:
    node = shutil.which("node")
    npx = shutil.which("npx") or shutil.which("npx.cmd")
    if not node or not npx:
        missing = [name for name, path in (("node", node), ("npx", npx)) if not path]
        raise RuntimeError(
            "Remotion rendering requires Node.js and npm/npx on PATH; missing: "
            + ", ".join(missing)
            + ". Install Node.js 20+ and restart the terminal."
        )
    project_dir = Path(__file__).resolve().parents[2] / "remotion"
    if not (project_dir / "node_modules" / "remotion" / "package.json").is_file():
        raise RuntimeError(
            "Remotion dependencies are not installed. Run "
            "`cd remotion; npm install` from the project root."
        )
    return npx, project_dir


def _require_tts_credentials(provider: str) -> None:
    normalized = provider.strip().lower()
    if normalized == "mock":
        return
    if normalized == "kokoro":
        missing = [
            module
            for module in ("kokoro", "numpy", "soundfile")
            if find_spec(module) is None
        ]
        if missing:
            raise RuntimeError(
                "Kokoro dependencies are not installed ("
                + ", ".join(missing)
                + '). Install with `python -m pip install -e ".[kokoro]"`.'
            )
        return
    if normalized == "elevenlabs":
        if not os.environ.get("ELEVENLABS_API_KEY"):
            raise RuntimeError("ELEVENLABS_API_KEY is required for ElevenLabs TTS.")
        if not os.environ.get("ELEVENLABS_VOICE_ID"):
            raise RuntimeError("ELEVENLABS_VOICE_ID is required for ElevenLabs TTS.")
        return
    if normalized == "cartesia":
        if not os.environ.get("CARTESIA_API_KEY"):
            raise RuntimeError("CARTESIA_API_KEY is required for Cartesia TTS.")
        if not os.environ.get("CARTESIA_VOICE_ID"):
            raise RuntimeError("CARTESIA_VOICE_ID is required for Cartesia TTS.")
        return
    raise ValueError(
        "TTS_PROVIDER must be one of: mock, kokoro, elevenlabs, cartesia."
    )


def _run(command: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as error:
        raise RuntimeError(f"Required media tool is unavailable: {command[0]}") from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip()[-2000:]
        raise RuntimeError(f"Media command failed ({command[0]}): {detail}") from error


def _probe_duration(audio_path: Path) -> float:
    result = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ]
    )
    try:
        duration = float(result.stdout.strip())
    except ValueError as error:
        raise RuntimeError(f"Unable to determine audio duration: {audio_path}") from error
    if duration <= 0:
        raise RuntimeError(f"Audio track has no playable duration: {audio_path}")
    return duration


def _beat_count(seconds: float) -> int:
    if seconds < 10:
        return 1
    return max(math.ceil(seconds / 8), round(seconds / VISUAL_BEAT_SECONDS))


def _zoompan_filter(beat_seconds: float = 12.0, fps: int = 30) -> str:
    if beat_seconds <= 0 or fps <= 0:
        raise ValueError("Visual beat duration and frame rate must be positive.")
    beat_frames = round(beat_seconds * fps)
    if beat_frames < 1:
        raise ValueError("Visual beat duration must contain at least one frame.")
    beat_index = f"mod(floor(on/{beat_frames}),2)"
    within_beat = f"mod(on,{beat_frames})"
    zoom = (
        f"if(eq({beat_index},0),"
        f"min(1+{within_beat}*0.000277778,1.1),"
        f"max(1.1-{within_beat}*0.000277778,1.0))"
    )
    x = f"(iw-iw/zoom)*if(eq({beat_index},0),0.22,0.78)"
    y = f"(ih-ih/zoom)*if(eq({beat_index},0),0.3,0.7)"
    return (
        f"zoompan=z='{zoom}':x='{x}':y='{y}':d=1:s=1920x1080:fps=30"
    )


def render_scene_segment(
    *,
    audio: SceneAudio,
    visual: SceneVisual,
    duration: float,
    output_path: Path,
) -> Path:
    if audio.scene_id != visual.scene_id:
        raise ValueError("Scene audio and visual IDs do not match.")
    if duration <= 0:
        raise ValueError("Scene segment duration must be positive.")
    if visual.media_path is None:
        raise ValueError("FFmpeg scene rendering requires a visual asset path.")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    beat = duration / _beat_count(duration)
    zoompan = _zoompan_filter(beat) if visual.cutaway else _zoompan_filter()
    if visual.is_video:
        visual_filter = (
            "[0:v]scale=1920:1080:force_original_aspect_ratio=increase,"
            "crop=1920:1080,fps=30,setsar=1,"
            f"{zoompan},trim=duration={duration:.3f},setpts=PTS-STARTPTS,"
            "format=yuv420p[v]"
        )
        input_args = ["-stream_loop", "-1", "-i", str(visual.media_path)]
    else:
        visual_filter = (
            f"[0:v]{zoompan},"
            f"trim=duration={duration:.3f},setpts=PTS-STARTPTS,"
            "format=yuv420p[v]"
        )
        input_args = ["-loop", "1", "-framerate", "30", "-i", str(visual.media_path)]
    cutaway_args = []
    if visual.cutaway and beat < duration:
        # Keep the original track running underneath a short dissolve.
        cutaway_args = ["-loop", "1", "-framerate", "30", "-i", str(visual.cutaway)]
        # Evaluate one tiny opacity mask per frame, not a formula per HD pixel.
        # Hold the final image through the last frame.
        time = f"min(T+0.4,{duration - 0.4})"
        mask = f"255*clip(({beat/2}-abs(mod({time},{2*beat})-{1.5*beat}))/0.4,0,1)"
        visual_filter = visual_filter.removesuffix("[v]") + (
            f"[base];[2:v]scale=1920:1080,setsar=1,format=yuv420p[art];"
            f"nullsrc=s=16x16:r=30:d={duration:.3f},geq=lum='{mask}':cb='{mask}':cr='{mask}',"
            "scale=1920:1080:flags=neighbor[mask];[base][art][mask]maskedmerge[v]"
        )
    audio_filter = (
        "[1:a]aresample=48000,apad,"
        f"atrim=duration={duration:.3f},"
        "asetpts=PTS-STARTPTS[a]"
    )
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        *input_args,
        "-i",
        str(audio.audio_path),
        *cutaway_args,
        "-filter_complex",
        f"{visual_filter};{audio_filter}",
        "-map",
        "[v]",
        "-map",
        "[a]",
        "-t",
        f"{duration:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        "-r",
        "30",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-movflags",
        "+faststart",
        "-y",
        str(output_path),
    ]
    _run(command)
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError(f"FFmpeg did not create scene {audio.scene_id} video.")
    return output_path


def _concat_segments(segments: list[Path], run_dir: Path, output_path: Path) -> Path:
    if not segments:
        raise ValueError("Cannot render a video without scene segments.")
    manifest = run_dir / "scene_segments.txt"
    manifest.write_text(
        "".join(f"file 'segments/{segment.name}'\n" for segment in segments),
        encoding="utf-8",
    )
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        manifest.name,
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        "-r",
        "30",
        "-pix_fmt",
        "yuv420p",
        "-af",
        LOUDNORM,
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-movflags",
        "+faststart",
        "-y",
        output_path.name,
    ]
    _run(command, cwd=run_dir)
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError("FFmpeg did not create the final video.")
    return output_path


def _timestamp(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"


def _caption_chunks(text: str, max_words: int = 11, max_chars: int = 76) -> list[str]:
    words = re.findall(r"\S+", text.strip())
    chunks: list[str] = []
    current: list[str] = []
    for word in words:
        if current and (
            len(current) >= max_words
            or len(" ".join([*current, word])) > max_chars
        ):
            chunks.append(" ".join(current))
            current = []
        current.append(word)
    if current:
        chunks.append(" ".join(current))
    return chunks


def write_script_captions(
    audio_tracks: list[SceneAudio],
    durations: dict[int, float],
    output_path: Path,
) -> Path:
    """Write deterministic script-synced SRT captions without model downloads."""
    entries: list[str] = []
    offset = 0.0
    sequence = 1
    for audio in audio_tracks:
        duration = durations[audio.scene_id]
        chunks = _caption_chunks(audio.narration)
        if not chunks:
            offset += duration
            continue
        total_chars = sum(max(len(chunk), 1) for chunk in chunks)
        elapsed = 0.0
        for index, chunk in enumerate(chunks):
            cue_duration = (
                duration - elapsed
                if index == len(chunks) - 1
                else duration * max(len(chunk), 1) / total_chars
            )
            start = offset + elapsed
            elapsed += cue_duration
            end = min(offset + duration, offset + elapsed)
            entries.append(
                f"{sequence}\n{_timestamp(start)} --> {_timestamp(end)}\n{chunk}\n"
            )
            sequence += 1
        offset += duration
    if not entries:
        raise ValueError("Cannot create captions from empty narration.")
    output_path.write_text("\n".join(entries), encoding="utf-8")
    return output_path


def write_whisper_captions(
    audio_tracks: list[SceneAudio],
    output_path: Path,
    model_size: str = "base",
) -> Path:
    try:
        from faster_whisper import WhisperModel
    except ImportError as error:
        raise RuntimeError(
            "faster-whisper is not installed. Install with "
            "`python -m pip install -e .[whisper]`, or omit --whisper-captions "
            "to use script-synced captions."
        ) from error

    model = WhisperModel(
        model_size,
        device=os.environ.get("WHISPER_DEVICE", "cpu"),
        compute_type=os.environ.get("WHISPER_COMPUTE_TYPE", "int8"),
    )
    entries: list[str] = []
    offset = 0.0
    sequence = 1
    for audio in audio_tracks:
        segments, _info = model.transcribe(
            str(audio.audio_path),
            vad_filter=True,
            beam_size=3,
        )
        latest_end = 0.0
        for segment in segments:
            text = str(segment.text).strip()
            if not text:
                continue
            start = max(0.0, float(segment.start))
            end = max(start + 0.05, float(segment.end))
            latest_end = max(latest_end, end)
            entries.append(
                f"{sequence}\n{_timestamp(offset + start)} --> "
                f"{_timestamp(offset + end)}\n{text}\n"
            )
            sequence += 1
        offset += max(latest_end, _probe_duration(audio.audio_path))
    if not entries:
        raise RuntimeError("faster-whisper returned no caption segments.")
    output_path.write_text("\n".join(entries), encoding="utf-8")
    return output_path


def _srt_time_to_seconds(value: str) -> float:
    hours, minutes, seconds = value.replace(",", ".").split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _read_srt_captions(path: Path, fps: int) -> list[dict[str, Any]]:
    try:
        content = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        raise RuntimeError(f"Unable to read captions for Remotion: {path}") from error
    captions: list[dict[str, Any]] = []
    for block in re.split(r"\r?\n\s*\r?\n", content.strip()):
        lines = block.splitlines()
        timing_index = next(
            (index for index, line in enumerate(lines) if "-->" in line),
            None,
        )
        if timing_index is None:
            continue
        match = re.fullmatch(
            r"\s*(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*"
            r"(\d{2}:\d{2}:\d{2}[,.]\d{3})(?:\s+.*)?",
            lines[timing_index],
        )
        if match is None:
            raise ValueError(f"Invalid SRT timing line: {lines[timing_index]}")
        text = " ".join(line.strip() for line in lines[timing_index + 1 :] if line.strip())
        if not text:
            continue
        start = _srt_time_to_seconds(match.group(1))
        end = _srt_time_to_seconds(match.group(2))
        if end <= start:
            raise ValueError("SRT caption end time must be after its start time.")
        captions.append(
            {
                "startFrame": max(0, round(start * fps)),
                "endFrame": max(1, round(end * fps)),
                "text": text,
            }
        )
    return captions


def build_remotion_manifest(
    *,
    script: Any,
    audio_tracks: list[SceneAudio],
    durations: dict[int, float],
    visuals: dict[int, SceneVisual],
    captions_path: Path,
    public_dir: Path,
    asset_licenses: list[Any] | None = None,
    bg_music_path: Path | None = None,
    fps: int = FPS,
    opening: bool = True,
) -> dict[str, Any]:
    if fps <= 0:
        raise ValueError("Remotion frame rate must be positive.")
    if not audio_tracks:
        raise ValueError("Remotion manifest requires at least one audio track.")
    public_dir.mkdir(parents=True, exist_ok=True)
    licenses_by_scene = {
        int(record.scene_id): record for record in (asset_licenses or [])
    }
    script_scenes = {
        int(scene.scene_id): scene for scene in script.scenes
    }
    if set(script_scenes) != {track.scene_id for track in audio_tracks}:
        raise ValueError("Script scenes and audio tracks must have matching IDs.")
    if set(visuals) != set(script_scenes):
        raise ValueError("Script scenes and rendered visuals must have matching IDs.")

    def stage_asset(source: Path, target_name: str) -> str:
        if not source.is_file():
            raise FileNotFoundError(f"Remotion asset is missing: {source}")
        destination = public_dir / target_name
        if source.resolve() != destination.resolve():
            shutil.copy2(source, destination)
        return target_name

    scenes: list[dict[str, Any]] = []
    audio_start_frame = 0
    layout_names = ("left", "right", "center")
    for scene_index, track in enumerate(audio_tracks):
        scene_id = track.scene_id
        scene = script_scenes[scene_id]
        duration = durations.get(scene_id)
        if duration is None or duration <= 0:
            raise ValueError(f"Scene {scene_id} has no positive audio duration.")
        audio_frames = max(1, round(duration * fps))
        visual_start_frame = max(
            0,
            audio_start_frame
            - (REMOTION_TRANSITION_FRAMES if scene_index else 0),
        )
        visual_duration = audio_frames + (
            REMOTION_TRANSITION_FRAMES if scene_index else 0
        )
        chart_spec = scene.chart_spec
        if chart_spec:
            scene_type = "chart"
            asset_path = None
            asset_type = None
        elif scene_index == 0 and opening:
            scene_type = "hook"
            visual = visuals[scene_id]
            use_visual_asset = (
                scene.visual_type not in {"callout_card", "primary_doc"}
                and visual.media_path is not None
                and not visual.media_path.stem.endswith("_fallback")
                and visual.media_path.is_file()
            )
            asset_path = (
                stage_asset(
                    visual.media_path,
                    f"visual_{scene_id:03}{visual.media_path.suffix.lower()}",
                )
                if use_visual_asset
                else None
            )
            asset_type = (
                "video" if visual.is_video else "image"
            ) if asset_path else None
        elif scene.visual_type in {"callout_card", "primary_doc"}:
            scene_type = "callout"
            asset_path = None
            asset_type = None
        else:
            scene_type = "broll"
            visual = visuals[scene_id]
            use_visual_asset = (
                visual.media_path is not None
                and not visual.media_path.stem.endswith("_fallback")
                and visual.media_path.is_file()
            )
            asset_path = (
                stage_asset(
                    visual.media_path,
                    f"visual_{scene_id:03}{visual.media_path.suffix.lower()}",
                )
                if use_visual_asset
                else None
            )
            asset_type = (
                "video" if visual.is_video else "image"
            ) if asset_path else None

        license_record = licenses_by_scene.get(scene_id)
        attribution = None
        source_url = None
        if license_record:
            attribution = str(license_record.attribution)
            source_url = str(license_record.source_url)
        elif scene.source_urls:
            source_url = str(scene.source_urls[0])

        on_screen_text = str(getattr(scene, "on_screen_text", "") or "").strip()
        if not on_screen_text:
            if chart_spec:
                on_screen_text = str(chart_spec.get("title", ""))
            elif scene_index == 0:
                on_screen_text = ""
            elif scene.visual_type == "primary_doc":
                on_screen_text = "The source document"
            elif scene.visual_type == "callout_card":
                on_screen_text = "The key comparison"
            else:
                on_screen_text = "Visual context for this story"
        key_takeaway = str(getattr(scene, "key_takeaway", "") or "").strip()

        scenes.append(
            {
                "sceneId": scene_id,
                "sceneType": scene_type,
                "visualType": scene.visual_type,
                "startFrame": visual_start_frame,
                "durationInFrames": visual_duration,
                "audioStartFrame": audio_start_frame,
                "audioDurationInFrames": audio_frames,
                "audioPath": stage_asset(
                    track.audio_path,
                    f"audio_{scene_id:03}{track.audio_path.suffix.lower()}",
                ),
                "assetPath": asset_path,
                "assetType": asset_type,
                "onScreenText": " ".join(on_screen_text.split()[:8]),
                "keyTakeaway": " ".join(key_takeaway.split()[:20]),
                "narration": track.narration,
                "visualBrief": str(scene.visual_brief),
                "chartSpec": chart_spec,
                "sourceAttribution": attribution,
                "sourceUrl": source_url,
                "layout": layout_names[scene_index % len(layout_names)],
                "zoomDirection": "in" if scene_index % 2 == 0 else "out",
            }
        )
        audio_start_frame += audio_frames

    visual_beats: list[dict[str, Any]] = []
    for scene_index, scene in enumerate(scenes):
        length = scene["audioDurationInFrames"]
        count = _beat_count(length / fps)
        artwork = visuals[scene["sceneId"]].cutaway
        art_path = stage_asset(artwork, f"cutaway_{scene['sceneId']}.png") if artwork and count > 1 else None
        for beat_index in range(count):
            # Divide the audio evenly and overlap every adjacent pair, including
            # the middle beats. This avoids tiny tail shots and gaps in the fade.
            boundary = scene["audioStartFrame"] + round(length * beat_index / count)
            start = max(0, boundary - REMOTION_TRANSITION_FRAMES)
            end = scene["audioStartFrame"] + round(length * (beat_index + 1) / count)
            direction = scene["zoomDirection"]
            if beat_index % 2:
                direction = "out" if direction == "in" else "in"
            visual_beats.append(
                {
                    **scene,
                    "startFrame": start,
                    "durationInFrames": end - start,
                    "cutawayPath": art_path if beat_index % 2 else None,
                    "layout": layout_names[
                        (scene_index + beat_index) % len(layout_names)
                    ],
                    "zoomDirection": direction,
                    "beatIndex": beat_index,
                }
            )

    music_asset = None
    if bg_music_path is not None:
        music_asset = stage_asset(bg_music_path, "background_music" + bg_music_path.suffix.lower())
    return {
        "width": 1920,
        "height": 1080,
        "fps": fps,
        "durationInFrames": audio_start_frame,
        "selectedTitle": str(script.selected_title),
        "audioPath": scenes[0]["audioPath"],
        "captions": _read_srt_captions(captions_path, fps),
        "scenes": scenes,
        "visualBeats": visual_beats,
        "backgroundMusicPath": music_asset,
    }


def write_remotion_manifest(
    manifest: dict[str, Any],
    manifest_path: Path,
) -> Path:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest_path


def render_with_remotion(
    *,
    manifest_path: Path,
    public_dir: Path,
    output_path: Path,
) -> Path:
    npx, project_dir = _require_remotion_tools()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        npx,
        "remotion",
        "render",
        "src/index.ts",
        "DocumentaryVideo",
        str(output_path.resolve()),
        "--props",
        str(manifest_path.resolve()),
        "--public-dir",
        str(public_dir.resolve()),
        "--codec",
        "h264",
        "--crf",
        "20",
        "--pixel-format",
        "yuv420p",
        "--color-space=bt709",
        "--image-format=png",
        "--overwrite",
    ]
    try:
        subprocess.run(
            command,
            cwd=project_dir,
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as error:
        raise RuntimeError(
            "Unable to start Remotion. Ensure Node.js/npm are installed and "
            "run `cd remotion; npm install`."
        ) from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip()[-4000:]
        raise RuntimeError(f"Remotion render failed: {detail}") from error
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError("Remotion did not create a non-empty final MP4.")
    return output_path


def _normalize_remotion_audio(path: Path) -> None:
    """Normalize the complete mix while copying the encoded video unchanged."""
    normalized = path.with_suffix(".normalized.mp4")
    try:
        _run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path),
            "-c:v", "copy", "-af", LOUDNORM, "-c:a", "aac", "-b:a", "192k",
            "-ar", "48000", "-movflags", "+faststart", "-y", str(normalized),
        ])
        normalized.replace(path)
    finally:
        normalized.unlink(missing_ok=True)


def _verify_final_video(path: Path) -> None:
    if not path.is_file() or path.stat().st_size < 1024:
        raise RuntimeError("Final MP4 is missing or unexpectedly small.")
    result = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,r_frame_rate,pix_fmt",
            "-of",
            "json",
            str(path),
        ]
    )
    try:
        streams = json.loads(result.stdout)["streams"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise RuntimeError("Unable to verify final MP4 streams.") from error
    video_streams = [stream for stream in streams if stream.get("codec_type") == "video"]
    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    if not video_streams or not audio_streams:
        raise RuntimeError("Final MP4 must contain video and audio streams.")
    video = video_streams[0]
    if (
        video.get("width") != 1920
        or video.get("height") != 1080
        or video.get("pix_fmt") != "yuv420p"
        or video.get("codec_name") != "h264"
        or video.get("r_frame_rate") != "30/1"
    ):
        raise RuntimeError("Final MP4 does not meet the 1080p/30fps H.264 output spec.")
    if audio_streams[0].get("codec_name") != "aac":
        raise RuntimeError("Final MP4 audio is not AAC.")


def _verify_outputs(video_path: Path, captions_path: Path, thumbnails: list[Path]) -> None:
    _verify_final_video(video_path)
    if not captions_path.is_file() or captions_path.stat().st_size == 0:
        raise RuntimeError("SRT captions are missing or empty.")
    if len(thumbnails) != 3:
        raise RuntimeError("Exactly three thumbnail candidates are required.")
    for thumbnail in thumbnails:
        if not thumbnail.is_file():
            raise RuntimeError(f"Thumbnail is missing: {thumbnail.name}")
        try:
            from PIL import Image

            with Image.open(thumbnail) as image:
                if image.format != "PNG" or image.width < 1280 or image.height < 720:
                    raise RuntimeError(
                        f"Thumbnail must be a PNG of at least 1280x720: {thumbnail.name}"
                    )
        except OSError as error:
            raise RuntimeError(f"Thumbnail is invalid: {thumbnail.name}") from error


def preview_scene(
    database_path: Path, video_id: int, scene_id: int, output_dir: Path,
    engine: str, seconds: float | None = None,
) -> Path:
    """Render a bounded preview from local assets, leaving the approved run intact."""
    if engine not in {"ffmpeg", "remotion"}:
        raise ValueError("Unknown preview engine.")
    video = get_dashboard_video(database_path, video_id)
    if not video or video.status not in {"SCRIPT_APPROVED", "RENDERED", "QA_APPROVED", "UPLOADED", "ANALYZED"}:
        raise ValueError("Preview requires an approved script.")
    script = ScriptArtifact.model_validate_json(get_script_package(database_path, video_id) or "{}")
    scene = next((s for s in script.scenes if s.scene_id == scene_id), None)
    if scene is None:
        raise ValueError(f"Unknown scene {scene_id}.")
    cached = next((a for a in get_tts_scene_assets(database_path, video_id) if a.scene_id == scene_id), None)
    if not cached or cached.text_sha256 != hashlib.sha256(scene.narration.encode()).hexdigest():
        raise ValueError("This scene needs cached narration matching the approved script.")
    run = output_dir / str(video_id)
    source = run / "audio" / f"scene_{scene_id}.mp3"
    if not source.is_file() or source.resolve() != Path(cached.audio_path).resolve():
        raise ValueError("Cached scene audio is missing from this run.")
    full_duration = _probe_duration(source)
    duration = full_duration
    if seconds is not None:
        if not 0 < seconds <= duration:
            raise ValueError(f"Preview seconds must be positive and at most {duration:.2f}.")
        duration = seconds
    out = run / "previews" / f"{engine}_{scene_id}"
    out.mkdir(parents=True, exist_ok=True)
    audio = SceneAudio(scene_id, source, scene.narration, len(scene.narration), cached.provider)
    visual_dir = run / "visuals"
    media = next((p for p in (
        visual_dir / f"stock_{scene_id}.mp4", visual_dir / f"commons_{scene_id}.png",
        visual_dir / f"scene_{scene_id}.png", visual_dir / f"scene_{scene_id}_fallback.png",
    ) if p.is_file() and p.stat().st_size), None)
    if media is None and engine == "ffmpeg":
        raise ValueError("FFmpeg preview requires an existing scene visual.")
    visual = SceneVisual(scene_id, media, bool(media and media.suffix == ".mp4"),
                         generate_cutaway(scene, script.selected_title, out))
    path = out / "preview.mp4"
    if engine == "remotion":
        captions = out / "captions.srt"
        write_script_captions([audio], {scene_id: full_duration}, captions)
        script.scenes = [scene]
        manifest = build_remotion_manifest(
            script=script, audio_tracks=[audio], durations={scene_id: duration},
            visuals={scene_id: visual}, captions_path=captions, public_dir=out / "assets",
            asset_licenses=get_asset_licenses(database_path, video_id), opening=scene_id == 1,
        )
        render_with_remotion(manifest_path=write_remotion_manifest(manifest, out / "manifest.json"),
                             public_dir=out / "assets", output_path=path)
    else:
        render_scene_segment(audio=audio, visual=visual, duration=duration, output_path=path)
    _normalize_remotion_audio(path)
    _verify_final_video(path)
    return path


def build_approved_video(
    *,
    database_path: str | Path,
    video_id: int,
    output_dir: str | Path = "data/runs",
    use_whisper: bool = False,
    progress_callback: Callable[[int, str], None] | None = None,
) -> RenderResult:
    """Build outputs for one SCRIPT_APPROVED video, then advance it to RENDERED."""
    report = progress_callback or (lambda _progress, _message: None)
    report(1, "Checking approval and render settings")
    video = get_dashboard_video(database_path, video_id)
    if video is None:
        raise LookupError(f"Video #{video_id} was not found.")
    if video.status != "SCRIPT_APPROVED":
        raise ValueError(
            f"Video #{video_id} must be SCRIPT_APPROVED before rendering; "
            f"current status is {video.status}."
        )
    if use_whisper and find_spec("faster_whisper") is None:
        raise RuntimeError(
            "faster-whisper is not installed. Install with "
            "`python -m pip install -e .[whisper]`."
        )
    engine = _render_engine()

    report(5, "Loading the approved script and research files")
    raw_script = get_script_package(database_path, video_id)
    if raw_script is None:
        raise LookupError(f"Video #{video_id} has no saved script package.")
    script = ScriptArtifact.model_validate_json(raw_script)
    provider = os.environ.get("TTS_PROVIDER", "mock").strip().lower()
    _require_tts_credentials(provider)
    _require_media_tools(provider)
    if engine == "remotion":
        _require_remotion_tools()

    run_directory = Path(output_dir) / str(video_id)
    run_directory.mkdir(parents=True, exist_ok=True)
    dossier_path = run_directory / "dossier.json"
    if not dossier_path.is_file():
        raise FileNotFoundError(f"Research dossier is missing: {dossier_path}")
    try:
        dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"Research dossier is not valid JSON: {dossier_path}") from error
    if not isinstance(dossier, dict):
        raise ValueError("Research dossier must contain a JSON object.")

    report(10, "Generating scene visuals and charts")
    visuals = render_scene_visuals(
        database_path=database_path,
        video_id=video_id,
        script=script,
        dossier=dossier,
        output_dir=run_directory / "visuals",
        render_charts=engine == "ffmpeg",
        progress_callback=lambda percent, message: report(
            10 + round(percent * 0.22), message
        ),
    )
    report(32, "Creating thumbnail options")
    thumbnails = generate_thumbnails(script=script, output_dir=run_directory)
    report(37, "Generating narration audio for each scene")
    audio_tracks = generate_scene_audio(
        database_path=database_path,
        video_id=video_id,
        scenes=script.scenes,
        output_dir=run_directory / "audio",
        provider=provider,
        progress_callback=lambda percent, message: report(
            37 + round(percent * 0.21), message
        ),
    )
    report(58, "Checking scene audio and matching visuals")
    if set(visuals) != {audio.scene_id for audio in audio_tracks}:
        raise ValueError("Each scene must have exactly one visual and one audio track.")

    durations: dict[int, float] = {}
    for index, audio in enumerate(audio_tracks, start=1):
        durations[audio.scene_id] = _probe_duration(audio.audio_path)
        report(58 + round(7 * index / len(audio_tracks)), f"Measuring audio {index}/{len(audio_tracks)}")

    final_video = run_directory / "final.mp4"
    captions_path = run_directory / "captions.srt"
    if engine == "remotion":
        report(67, "Building captions and Remotion project")
        if use_whisper:
            write_whisper_captions(audio_tracks, captions_path)
        else:
            write_script_captions(audio_tracks, durations, captions_path)
        configured_music_path = os.environ.get("BG_MUSIC_PATH")
        music_path = Path(configured_music_path) if configured_music_path else None
        if music_path is not None and not music_path.is_file():
            raise FileNotFoundError(
                f"BG_MUSIC_PATH does not point to a readable music file: {music_path}"
            )
        public_dir = run_directory / "remotion_assets"
        manifest = build_remotion_manifest(
            script=script,
            audio_tracks=audio_tracks,
            durations=durations,
            visuals=visuals,
            captions_path=captions_path,
            public_dir=public_dir,
            asset_licenses=get_asset_licenses(database_path, video_id),
            bg_music_path=music_path,
        )
        manifest_path = write_remotion_manifest(
            manifest,
            run_directory / "render_manifest.json",
        )
        report(73, "Rendering the assembled video with Remotion")
        render_with_remotion(
            manifest_path=manifest_path,
            public_dir=public_dir,
            output_path=final_video,
        )
        report(89, "Normalizing the final audio mix")
        _normalize_remotion_audio(final_video)
    else:
        segments_directory = run_directory / "segments"
        segments: list[Path] = []
        report(67, "Rendering video scenes with FFmpeg")
        for index, audio in enumerate(audio_tracks, start=1):
            segment_path = segments_directory / f"scene_{audio.scene_id}.mp4"
            segments.append(
                render_scene_segment(
                    audio=audio,
                    visual=visuals[audio.scene_id],
                    duration=durations[audio.scene_id],
                    output_path=segment_path,
                )
            )
            report(67 + round(20 * index / len(audio_tracks)), f"Rendered scene {index}/{len(audio_tracks)}")
        report(89, "Combining scenes and writing captions")
        _concat_segments(segments, run_directory, final_video)
        if use_whisper:
            write_whisper_captions(audio_tracks, captions_path)
        else:
            write_script_captions(audio_tracks, durations, captions_path)

    report(96, "Validating video, captions, and thumbnails")
    _verify_outputs(final_video, captions_path, thumbnails)
    transition_video(database_path, video_id, "RENDERED")
    return RenderResult(
        video_id=video_id,
        final_video=final_video,
        captions=captions_path,
        thumbnails=tuple(thumbnails),
        tts_char_count=sum(audio.tts_char_count for audio in audio_tracks),
    )
