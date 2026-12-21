"""Stock media, evidence visuals, and thumbnail generation."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont

from yt_tier1_engine.db import get_asset_licenses, record_asset_license

PEXELS_API_URL = "https://api.pexels.com/videos/search"
PIXABAY_API_URL = "https://pixabay.com/api/videos/"
PEXELS_LICENSE_URL = "https://www.pexels.com/license/"
PIXABAY_LICENSE_URL = "https://pixabay.com/service/license-summary/"
RIGHTS_NOTE = (
    "Platform license permits commercial use subject to its terms; verify "
    "identifiable-person, trademark, property, and intended-use rights before "
    "publishing."
)
_USER_AGENT = "YT-Tier1-Engine/0.1 (local media assembly)"
_ALLOWED_MEDIA_HOSTS = {
    "pexels": {"videos.pexels.com"},
    "pixabay": {"cdn.pixabay.com"},
}
_MAX_STOCK_DOWNLOAD_BYTES = 500 * 1024 * 1024


@dataclass(frozen=True)
class SceneVisual:
    scene_id: int
    media_path: Path
    is_video: bool


@dataclass(frozen=True)
class StockCandidate:
    provider: str
    media_url: str
    source_url: str
    license_name: str
    license_url: str
    attribution: str
    width: int
    height: int


def _value(scene: Any, name: str) -> Any:
    if isinstance(scene, dict):
        return scene[name]
    return getattr(scene, name)


def _http_json(url: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    request = Request(
        url,
        headers={"User-Agent": _USER_AGENT, **(headers or {})},
    )
    try:
        with urlopen(request, timeout=30) as response:
            data = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(
            f"Stock media API returned HTTP {error.code}: {detail or error.reason}"
        ) from error
    except (URLError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Unable to read stock media search response: {error}") from error
    if not isinstance(data, dict):
        raise RuntimeError("Stock media API returned an unexpected response.")
    return data


def _is_landscape_1080p(width: Any, height: Any) -> bool:
    try:
        w, h = int(width), int(height)
    except (TypeError, ValueError):
        return False
    return w >= 1920 and h >= 1080 and w / h >= 1.7


def _pexels_candidates(data: dict[str, Any]) -> list[StockCandidate]:
    candidates: list[StockCandidate] = []
    for video in data.get("videos", []):
        if not isinstance(video, dict):
            continue
        files = video.get("video_files", [])
        eligible = [
            item
            for item in files
            if isinstance(item, dict)
            and _is_landscape_1080p(item.get("width"), item.get("height"))
            and item.get("file_type") == "video/mp4"
            and isinstance(item.get("link"), str)
        ]
        if not eligible:
            continue
        selected = min(
            eligible,
            key=lambda item: (
                int(item["width"]) * int(item["height"]),
                abs(int(item["width"]) / int(item["height"]) - 16 / 9),
            ),
        )
        user = video.get("user") or {}
        name = str(user.get("name") or "Pexels contributor")
        candidates.append(
            StockCandidate(
                provider="pexels",
                media_url=str(selected["link"]),
                source_url=str(video.get("url") or "https://www.pexels.com/videos/"),
                license_name="Pexels License",
                license_url=PEXELS_LICENSE_URL,
                attribution=f"Video by {name} on Pexels",
                width=int(selected["width"]),
                height=int(selected["height"]),
            )
        )
    return candidates


def _pixabay_candidates(data: dict[str, Any]) -> list[StockCandidate]:
    candidates: list[StockCandidate] = []
    for video in data.get("hits", []):
        if not isinstance(video, dict):
            continue
        videos = video.get("videos") or {}
        eligible = [
            item
            for item in videos.values()
            if isinstance(item, dict)
            and _is_landscape_1080p(item.get("width"), item.get("height"))
            and isinstance(item.get("url"), str)
        ]
        if not eligible:
            continue
        selected = min(
            eligible,
            key=lambda item: (
                int(item["width"]) * int(item["height"]),
                abs(int(item["width"]) / int(item["height"]) - 16 / 9),
            ),
        )
        name = str(video.get("user") or "Pixabay contributor")
        candidates.append(
            StockCandidate(
                provider="pixabay",
                media_url=str(selected["url"]),
                source_url=str(video.get("pageURL") or "https://pixabay.com/videos/"),
                license_name="Pixabay Content License",
                license_url=PIXABAY_LICENSE_URL,
                attribution=f"Video by {name} on Pixabay",
                width=int(selected["width"]),
                height=int(selected["height"]),
            )
        )
    return candidates


def _safe_media_url(provider: str, media_url: str) -> None:
    parsed = urlsplit(media_url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in _ALLOWED_MEDIA_HOSTS[provider]
        or parsed.username
        or parsed.password
    ):
        raise ValueError(f"{provider} returned an untrusted media download URL.")


def _download(candidate: StockCandidate, destination: Path) -> None:
    _safe_media_url(candidate.provider, candidate.media_url)
    request = Request(
        candidate.media_url,
        headers={"User-Agent": _USER_AGENT, "Accept": "video/mp4"},
    )
    temporary = destination.with_name(destination.stem + ".tmp.mp4")
    download_complete = False
    try:
        with urlopen(request, timeout=120) as response, temporary.open("wb") as file:
            total_bytes = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > _MAX_STOCK_DOWNLOAD_BYTES:
                    raise RuntimeError("Stock clip exceeds the 500 MB download limit.")
                file.write(chunk)
        download_complete = True
    except HTTPError as error:
        raise RuntimeError(
            f"Unable to download {candidate.provider} clip (HTTP {error.code})."
        ) from error
    except URLError as error:
        raise RuntimeError(f"Unable to download stock clip: {error.reason}") from error
    finally:
        if not download_complete:
            temporary.unlink(missing_ok=True)

    if not _is_valid_mp4(temporary):
        temporary.unlink(missing_ok=True)
        raise RuntimeError(f"{candidate.provider} returned an invalid MP4 clip.")
    temporary.replace(destination)


def _is_valid_mp4(path: Path) -> bool:
    try:
        if path.stat().st_size < 256:
            return False
        with path.open("rb") as media:
            header = media.read(16)
    except OSError:
        return False
    return len(header) >= 8 and header[4:8] == b"ftyp"


def _query_stock(
    query: str,
    *,
    pexels_api_key: str | None,
    pixabay_api_key: str | None,
) -> StockCandidate:
    normalized_query = " ".join(query.split())[:100] or "technology"
    errors: list[str] = []
    if pexels_api_key:
        url = PEXELS_API_URL + "?" + urlencode(
            {
                "query": normalized_query,
                "orientation": "landscape",
                "size": "large",
                "per_page": 15,
            }
        )
        try:
            candidates = _pexels_candidates(
                _http_json(url, {"Authorization": pexels_api_key})
            )
        except RuntimeError as error:
            errors.append(f"Pexels: {error}")
        else:
            if candidates:
                return candidates[0]
            errors.append("Pexels returned no landscape 1080p MP4 clips.")

    if pixabay_api_key:
        url = PIXABAY_API_URL + "?" + urlencode(
            {
                "key": pixabay_api_key,
                "q": normalized_query,
                "video_type": "film",
                "orientation": "horizontal",
                "safesearch": "true",
                "per_page": 20,
            }
        )
        try:
            candidates = _pixabay_candidates(_http_json(url))
        except RuntimeError as error:
            errors.append(f"Pixabay: {error}")
        else:
            if candidates:
                return candidates[0]
            errors.append("Pixabay returned no landscape 1080p clips.")

    if not pexels_api_key and not pixabay_api_key:
        raise RuntimeError(
            "Stock scenes require PEXELS_API_KEY or PIXABAY_API_KEY in .env."
        )
    raise RuntimeError("No suitable stock clip found. " + " ".join(errors))


def fetch_stock_clip(
    *,
    database_path: str | Path,
    video_id: int,
    scene_id: int,
    query: str,
    output_dir: str | Path,
    pexels_api_key: str | None = None,
    pixabay_api_key: str | None = None,
) -> Path:
    destination = Path(output_dir) / f"stock_{scene_id}.mp4"
    for asset in get_asset_licenses(database_path, video_id):
        if (
            asset.scene_id == scene_id
            and Path(asset.local_path) == destination
            and _is_valid_mp4(destination)
        ):
            return destination

    candidate = _query_stock(
        query,
        pexels_api_key=pexels_api_key or os.environ.get("PEXELS_API_KEY"),
        pixabay_api_key=pixabay_api_key or os.environ.get("PIXABAY_API_KEY"),
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    _download(candidate, destination)
    try:
        record_asset_license(
            database_path,
            video_id=video_id,
            scene_id=scene_id,
            provider=candidate.provider,
            source_url=candidate.source_url,
            license_name=candidate.license_name,
            license_url=candidate.license_url,
            attribution=candidate.attribution,
            commercial_ok=True,
            local_path=destination,
            rights_note=RIGHTS_NOTE,
        )
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return destination


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf"]
        if bold
        else [r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"]
    )
    candidates.extend(
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
            if bold
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        ]
    )
    for candidate in candidates:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size=size)
    return ImageFont.load_default(size=size)


def _wrap_pixels(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    words = text.split()
    lines: list[str] = []
    line = ""
    for word in words:
        trial = f"{line} {word}".strip()
        if line and draw.textlength(trial, font=font) > max_width:
            lines.append(line)
            line = word
        else:
            line = trial
    if line:
        lines.append(line)
    return lines


def _draw_wrapped(
    draw: ImageDraw.ImageDraw,
    text: str,
    position: tuple[int, int],
    font: ImageFont.ImageFont,
    fill: tuple[int, int, int],
    max_width: int,
    line_spacing: int,
    max_lines: int | None = None,
) -> int:
    lines = _wrap_pixels(draw, text, font, max_width)
    if max_lines is not None and len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(" .") + "…"
    y = position[1]
    for line in lines:
        draw.text((position[0], y), line, font=font, fill=fill)
        y += line_spacing
    return y


def _source_urls(scene: Any, dossier: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    chart_spec = _value(scene, "chart_spec")
    if chart_spec and isinstance(chart_spec, dict):
        for point in chart_spec.get("points", []):
            if point.get("source_url"):
                urls.append(str(point["source_url"]))
            urls.extend(str(url) for url in point.get("supporting_source_urls", []))
    if not urls:
        urls.extend(str(url) for url in dossier.get("source_urls", []))
    return list(dict.fromkeys(urls))


def _render_chart(scene: Any, selected_title: str, dossier: dict[str, Any], path: Path) -> None:
    chart = _value(scene, "chart_spec")
    if not isinstance(chart, dict):
        raise ValueError(f"Chart scene {_value(scene, 'scene_id')} has no chart_spec.")
    points = chart.get("points")
    if not isinstance(points, list) or len(points) < 2:
        raise ValueError(f"Chart scene {_value(scene, 'scene_id')} needs two data points.")
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as error:
        raise RuntimeError(
            "Matplotlib is required for chart scenes; install project dependencies."
        ) from error

    labels = [str(point.get("label", f"Point {index}")) for index, point in enumerate(points, 1)]
    values = [float(point["value"]) for point in points]
    chart_type = chart.get("chart_type")
    if chart_type not in {"bar", "line", "scatter"}:
        raise ValueError(f"Unsupported chart type: {chart_type!r}.")

    figure, axis = plt.subplots(figsize=(19.2, 10.8), dpi=100)
    figure.patch.set_facecolor("#101722")
    axis.set_facecolor("#151f2c")
    x_values = list(range(len(values)))
    if chart_type == "bar":
        axis.bar(x_values, values, color="#70d8a7", width=0.62)
    elif chart_type == "line":
        axis.plot(x_values, values, color="#70d8a7", linewidth=4, marker="o", markersize=11)
    else:
        axis.scatter(x_values, values, color="#70d8a7", s=140)
    axis.set_xticks(x_values, labels, color="#dce6f2", fontsize=13)
    axis.tick_params(axis="y", colors="#b8c5d5", labelsize=12)
    axis.grid(axis="y", color="#435064", alpha=0.55, linewidth=1)
    axis.set_axisbelow(True)
    axis.set_ylabel(str(chart.get("unit", "")), color="#b8c5d5", fontsize=14)
    axis.set_title(str(chart.get("title") or selected_title), color="#f0f4fa", fontsize=26, pad=24)
    for spine in axis.spines.values():
        spine.set_color("#435064")
    urls = _source_urls(scene, dossier)
    footer = "Sources: " + " | ".join(urls[:3])
    figure.text(0.06, 0.035, footer[:260], color="#a6b5c7", fontsize=9, wrap=True)
    figure.subplots_adjust(left=0.08, right=0.97, top=0.90, bottom=0.18)
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=100, facecolor=figure.get_facecolor())
    plt.close(figure)


def _render_evidence_card(
    scene: Any,
    selected_title: str,
    dossier: dict[str, Any],
    path: Path,
) -> None:
    width, height = 1920, 1080
    image = Image.new("RGB", (width, height), "#101722")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((70, 70, 1850, 1010), radius=42, fill="#172333", outline="#33465d", width=3)
    draw.rounded_rectangle((105, 105, 1815, 120), radius=7, fill="#70d8a7")
    scene_type = str(_value(scene, "visual_type")).upper().replace("_", " ")
    draw.text((135, 175), scene_type, font=_font(23, True), fill="#70d8a7")
    draw.text((135, 235), selected_title[:100], font=_font(42, True), fill="#f2f5fa")
    draw.line((135, 315, 1780, 315), fill="#35465b", width=2)
    visual_brief = str(_value(scene, "visual_brief"))
    narration = str(_value(scene, "narration"))
    content_x = 140
    content_width = 1580
    if scene_type == "CALLOUT CARD":
        content_x = 230
        content_width = 1450
        draw.line((160, 390, 160, 825), fill="#70d8a7", width=6)
        draw.ellipse((140, 370, 180, 410), fill="#70d8a7")
        draw.ellipse((146, 790, 174, 818), fill="#f0bd69")
        draw.text(
            (205, 350),
            f"KEY BEAT  {int(_value(scene, 'scene_id')):02}",
            font=_font(20, True),
            fill="#70d8a7",
        )
    y = _draw_wrapped(
        draw,
        visual_brief,
        (content_x, 405 if scene_type == "CALLOUT CARD" else 370),
        _font(55, True),
        "#e8eef6",
        content_width,
        72,
        max_lines=5,
    )
    detail = narration if narration.casefold() != visual_brief.casefold() else ""
    if detail:
        _draw_wrapped(
            draw,
            detail,
            (content_x, min(y + 55, 790)),
            _font(29),
            "#aebdd0",
            content_width,
            43,
            max_lines=4,
        )
    urls = _source_urls(scene, dossier)
    if urls:
        draw.text((140, 910), "SOURCE", font=_font(18, True), fill="#70d8a7")
        _draw_wrapped(
            draw,
            " · ".join(urls[:2]),
            (250, 905),
            _font(17),
            "#9cb0c6",
            1470,
            26,
            max_lines=2,
        )
    image.save(path, format="PNG", optimize=True)


def render_scene_visuals(
    *,
    database_path: str | Path,
    video_id: int,
    script: Any,
    dossier: dict[str, Any],
    output_dir: str | Path,
    pexels_api_key: str | None = None,
    pixabay_api_key: str | None = None,
) -> dict[int, SceneVisual]:
    visual_directory = Path(output_dir)
    visual_directory.mkdir(parents=True, exist_ok=True)
    generated: dict[int, SceneVisual] = {}
    selected_title = str(_value(script, "selected_title"))

    for scene in _value(script, "scenes"):
        scene_id = int(_value(scene, "scene_id"))
        visual_type = str(_value(scene, "visual_type"))
        if scene_id in generated or scene_id < 1:
            raise ValueError("Script scene IDs must be unique positive integers.")
        if visual_type == "stock_video":
            path = fetch_stock_clip(
                database_path=database_path,
                video_id=video_id,
                scene_id=scene_id,
                query=f"{selected_title} {_value(scene, 'visual_brief')}",
                output_dir=visual_directory,
                pexels_api_key=pexels_api_key,
                pixabay_api_key=pixabay_api_key,
            )
            generated[scene_id] = SceneVisual(scene_id, path, True)
            continue

        path = visual_directory / f"scene_{scene_id}.png"
        if visual_type == "custom_chart":
            _render_chart(scene, selected_title, dossier, path)
        elif visual_type in {"callout_card", "primary_doc"}:
            _render_evidence_card(scene, selected_title, dossier, path)
        else:
            raise ValueError(f"Unsupported scene visual type: {visual_type}.")
        generated[scene_id] = SceneVisual(scene_id, path, False)
    if not generated:
        raise ValueError("Script contains no scenes to illustrate.")
    return generated


def generate_thumbnails(
    *,
    script: Any,
    output_dir: str | Path,
) -> list[Path]:
    concepts = list(_value(script, "thumbnail_concepts"))
    if len(concepts) != 3:
        raise ValueError("Script package must contain exactly three thumbnail concepts.")
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    palettes = [
        ("#10233a", "#70d8a7", "#f5f0d4"),
        ("#321d31", "#ffba62", "#fff3de"),
        ("#132d2b", "#7bbaff", "#f4f7ff"),
    ]
    title = str(_value(script, "selected_title"))
    paths: list[Path] = []
    digests: set[str] = set()
    for index, (concept, palette) in enumerate(zip(concepts, palettes), start=1):
        background, accent, foreground = palette
        image = Image.new("RGB", (1280, 720), background)
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 1280, 20), fill=accent)
        draw.ellipse((825, -190, 1470, 455), fill=accent)
        draw.ellipse((945, -65, 1350, 340), fill=background)
        draw.rounded_rectangle((770, 360, 1195, 670), radius=36, fill="#0b121d")
        draw.text((72, 55), "TECHNOLOGY / CASE STUDY", font=_font(18, True), fill=accent)
        draw.rounded_rectangle((70, 116, 720, 124), radius=4, fill=accent)
        text_overlay = str(_value(concept, "text_overlay"))
        y = _draw_wrapped(
            draw,
            text_overlay,
            (72, 165),
            _font(63, True),
            foreground,
            665,
            77,
            max_lines=4,
        )
        _draw_wrapped(
            draw,
            title,
            (75, min(y + 28, 590)),
            _font(25),
            "#aebed0",
            650,
            34,
            max_lines=2,
        )
        draw.text((815, 445), f"ANGLE 0{index}", font=_font(17, True), fill=accent)
        visual = str(_value(concept, "visual_concept"))
        _draw_wrapped(
            draw,
            visual,
            (815, 485),
            _font(28, True),
            foreground,
            325,
            38,
            max_lines=4,
        )
        fact_ref = str(_value(concept, "fact_ref"))
        draw.text((75, 670), f"FACT CHECKED · {fact_ref}", font=_font(15, True), fill="#8496ac")
        path = destination / f"thumbnail_{index}.png"
        image.save(path, format="PNG", optimize=True)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest in digests:
            raise RuntimeError("Thumbnail generator produced duplicate candidates.")
        digests.add(digest)
        paths.append(path)
    return paths
