"""Stock media, evidence visuals, and thumbnail generation."""

from __future__ import annotations

import html
import json
import logging
import os
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont, ImageOps

from yt_tier1_engine.db import get_asset_licenses, record_asset_license

PEXELS_API_URL = "https://api.pexels.com/videos/search"
PIXABAY_API_URL = "https://pixabay.com/api/videos/"
WIKIMEDIA_API_URL = "https://commons.wikimedia.org/w/api.php"
PEXELS_LICENSE_URL = "https://www.pexels.com/license/"
PIXABAY_LICENSE_URL = "https://pixabay.com/service/license-summary/"
RIGHTS_NOTE = (
    "Platform license permits commercial use subject to its terms; verify "
    "identifiable-person, trademark, property, and intended-use rights before "
    "publishing."
)
_USER_AGENT = (
    "YT-Tier1-Engine/0.1 (local media assembly; "
    "https://github.com/Dishankagarwal/YT_pipeline)"
)
_LOGGER = logging.getLogger(__name__)
_ALLOWED_MEDIA_HOSTS = {
    "pexels": {"videos.pexels.com"},
    "pixabay": {"cdn.pixabay.com"},
    "wikimedia_commons": {"upload.wikimedia.org"},
}
_MAX_STOCK_DOWNLOAD_BYTES = 500 * 1024 * 1024
_MAX_COMMONS_IMAGE_BYTES = 40 * 1024 * 1024


@dataclass(frozen=True)
class SceneVisual:
    scene_id: int
    media_path: Path | None
    is_video: bool
    cutaway: Path | None = None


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


@dataclass(frozen=True)
class CommonsCandidate:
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


def _optional_value(scene: Any, name: str, default: Any = None) -> Any:
    if isinstance(scene, dict):
        return scene.get(name, default)
    return getattr(scene, name, default)


_SEARCH_STOP_WORDS = {
    "a", "an", "and", "at", "b-roll", "by", "cinematic", "clip", "footage",
    "for", "from", "in", "of", "on", "shot", "show", "showing", "the", "video",
    "with",
}


def _visual_search_query(scene: Any, selected_title: str) -> str:
    search_terms = _optional_value(scene, "visual_search_terms")
    sources = (
        [str(search_terms)]
        if search_terms
        else [
            str(_optional_value(scene, "visual_brief", "")),
            selected_title,
        ]
    )
    words: list[str] = []
    seen: set[str] = set()
    for source in sources:
        for word in re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", source):
            normalized = word.casefold()
            if normalized not in _SEARCH_STOP_WORDS and normalized not in seen:
                words.append(word)
                seen.add(normalized)
            if len(words) == 4:
                break
        if len(words) == 4:
            break
    while len(words) < 2:
        words.append(("technology", "company")[len(words) % 2])
    return " ".join(words)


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
            f"Media search API returned HTTP {error.code}: {detail or error.reason}"
        ) from error
    except (URLError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Unable to read media search response: {error}") from error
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


def _metadata_text(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("value", "")
    text = re.sub(r"<[^>]*>", " ", str(value or ""))
    return " ".join(html.unescape(text).split())


def _allowed_commons_license(name: str) -> bool:
    normalized = name.casefold().strip()
    return (
        normalized.startswith("public domain")
        or re.match(r"^cc0(?:\s|$)", normalized) is not None
        or re.match(r"^cc by-sa(?:\s+\d|$)", normalized) is not None
        or re.match(r"^cc by(?:\s+\d|$)", normalized) is not None
    )


def _commons_candidates(data: dict[str, Any]) -> list[CommonsCandidate]:
    query = data.get("query")
    pages = query.get("pages", {}) if isinstance(query, dict) else {}
    page_values = (
        pages.values()
        if isinstance(pages, dict)
        else pages
        if isinstance(pages, list)
        else []
    )
    candidates: list[CommonsCandidate] = []
    for page in page_values:
        if not isinstance(page, dict):
            continue
        imageinfo = page.get("imageinfo")
        if not isinstance(imageinfo, list) or not imageinfo:
            continue
        info = imageinfo[0]
        if not isinstance(info, dict):
            continue
        try:
            width, height = int(info.get("width", 0)), int(info.get("height", 0))
        except (TypeError, ValueError):
            continue
        if width < 1280 or width <= height:
            continue
        metadata = info.get("extmetadata")
        if not isinstance(metadata, dict):
            continue
        license_name = _metadata_text(metadata.get("LicenseShortName"))
        license_url = _metadata_text(metadata.get("LicenseUrl"))
        if not _allowed_commons_license(license_name) or not license_url:
            continue
        media_url = str(info.get("thumburl") or info.get("url") or "")
        title = _metadata_text(page.get("title")) or "Wikimedia Commons image"
        source_url = str(page.get("canonicalurl") or "")
        if not source_url and title != "Wikimedia Commons image":
            source_url = (
                "https://commons.wikimedia.org/wiki/"
                + quote(title.replace(" ", "_"), safe="()_,")
            )
        artist = (
            _metadata_text(metadata.get("Artist"))
            or _metadata_text(metadata.get("Credit"))
            or "Unknown contributor"
        )
        attribution_detail = _metadata_text(metadata.get("Attribution"))
        if not media_url or not source_url:
            continue
        candidates.append(
            CommonsCandidate(
                media_url=media_url,
                source_url=source_url,
                license_name=license_name,
                license_url=license_url,
                attribution="; ".join(
                    value
                    for value in (title, artist, attribution_detail, license_name)
                    if value
                ),
                width=width,
                height=height,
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


def _is_valid_image(path: Path) -> bool:
    try:
        with Image.open(path) as image:
            image.verify()
        return True
    except (OSError, ValueError):
        return False


def _download_commons_image(candidate: CommonsCandidate, destination: Path) -> None:
    _safe_media_url("wikimedia_commons", candidate.media_url)
    request = Request(
        candidate.media_url,
        headers={"User-Agent": _USER_AGENT, "Accept": "image/*"},
    )
    temporary = destination.with_name(destination.stem + ".tmp.png")
    complete = False
    try:
        with urlopen(request, timeout=60) as response:
            payload = response.read(_MAX_COMMONS_IMAGE_BYTES + 1)
        if len(payload) > _MAX_COMMONS_IMAGE_BYTES:
            raise RuntimeError("Wikimedia Commons image exceeds the 40 MB limit.")
        with Image.open(BytesIO(payload)) as source:
            source.load()
            if source.width < 1280 or source.width <= source.height:
                raise RuntimeError(
                    "Wikimedia Commons returned an image below landscape 1280px."
                )
            image = ImageOps.fit(
                source.convert("RGB"),
                (1920, 1080),
                method=Image.Resampling.LANCZOS,
            )
            image.save(temporary, format="PNG", optimize=True)
        complete = True
    except HTTPError as error:
        raise RuntimeError(
            f"Unable to download Wikimedia Commons image (HTTP {error.code})."
        ) from error
    except URLError as error:
        raise RuntimeError(
            f"Unable to download Wikimedia Commons image: {error.reason}"
        ) from error
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise RuntimeError(
            f"Unable to decode Wikimedia Commons image: {error}"
        ) from error
    finally:
        if not complete:
            temporary.unlink(missing_ok=True)
    temporary.replace(destination)


def _query_commons_image(query: str) -> CommonsCandidate | None:
    normalized_query = " ".join(query.split())[:100] or "technology"
    data = _http_json(
        WIKIMEDIA_API_URL
        + "?"
        + urlencode(
            {
                "action": "query",
                "generator": "search",
                "gsrsearch": f"{normalized_query} filetype:bitmap",
                "gsrnamespace": 6,
                "gsrlimit": 30,
                "prop": "imageinfo",
                "inprop": "url",
                "iiprop": "url|size|extmetadata",
                "iiurlwidth": 1920,
                "format": "json",
                "formatversion": 2,
            }
        )
    )
    candidates = _commons_candidates(data)
    return candidates[0] if candidates else None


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
) -> Path | None:
    destination = Path(output_dir) / f"stock_{scene_id}.mp4"
    for asset in get_asset_licenses(database_path, video_id):
        if (
            asset.scene_id == scene_id
            and Path(asset.local_path).parent == destination.parent
        ):
            cached_path = Path(asset.local_path)
            if (
                cached_path.suffix.casefold() == ".mp4"
                and _is_valid_mp4(cached_path)
            ) or (
                cached_path.suffix.casefold() == ".png"
                and _is_valid_image(cached_path)
            ):
                return cached_path

    destination.parent.mkdir(parents=True, exist_ok=True)
    pexels_key = pexels_api_key or os.environ.get("PEXELS_API_KEY")
    pixabay_key = pixabay_api_key or os.environ.get("PIXABAY_API_KEY")
    if pexels_key or pixabay_key:
        try:
            candidate = _query_stock(
                query,
                pexels_api_key=pexels_key,
                pixabay_api_key=pixabay_key,
            )
            _download(candidate, destination)
        except (RuntimeError, ValueError, OSError) as error:
            _LOGGER.warning(
                "Stock video unavailable for scene %s; trying Wikimedia Commons: %s",
                scene_id,
                error,
            )
        else:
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
            return destination

    commons_destination = Path(output_dir) / f"commons_{scene_id}.png"
    try:
        candidate = _query_commons_image(query)
        if candidate is None:
            _LOGGER.warning(
                "No suitable Wikimedia Commons image found for scene %s; "
                "using a generated evidence card.",
                scene_id,
            )
            return None
        _download_commons_image(candidate, commons_destination)
    except (RuntimeError, ValueError, OSError) as error:
        _LOGGER.warning(
            "Wikimedia Commons fallback failed for scene %s; "
            "using a generated evidence card: %s",
            scene_id,
            error,
        )
        commons_destination.unlink(missing_ok=True)
        return None

    record_asset_license(
        database_path,
        video_id=video_id,
        scene_id=scene_id,
        provider="wikimedia_commons",
        source_url=candidate.source_url,
        license_name=candidate.license_name,
        license_url=candidate.license_url,
        attribution=candidate.attribution,
        commercial_ok=True,
        local_path=commons_destination,
        rights_note=(
            "Creative Commons or public-domain image; retain required attribution "
            "and review the source page and license terms before publishing."
        ),
    )
    return commons_destination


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
    axis.margins(y=0.18)
    unit = str(chart.get("unit", ""))
    for x_value, value in zip(x_values, values):
        axis.annotate(
            _chart_value_label(value, unit),
            (x_value, value),
            xytext=(0, 14),
            textcoords="offset points",
            ha="center",
            va="bottom",
            color="#f0f4fa",
            fontsize=20,
            fontweight="bold",
            clip_on=False,
        )
    axis.set_xticks(x_values, labels, color="#dce6f2", fontsize=19)
    axis.tick_params(axis="y", colors="#b8c5d5", labelsize=17)
    axis.grid(axis="y", color="#435064", alpha=0.55, linewidth=1)
    axis.set_axisbelow(True)
    axis.set_ylabel(unit, color="#b8c5d5", fontsize=21)
    axis.set_title(str(chart.get("title") or selected_title), color="#f0f4fa", fontsize=34, pad=28)
    for spine in axis.spines.values():
        spine.set_color("#435064")
    urls = _source_urls(scene, dossier)
    footer = "Sources: " + " | ".join(urls[:3])
    figure.text(0.06, 0.035, footer[:260], color="#a6b5c7", fontsize=14, wrap=True)
    figure.subplots_adjust(left=0.08, right=0.97, top=0.90, bottom=0.18)
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=100, facecolor=figure.get_facecolor())
    plt.close(figure)


def _chart_value_label(value: float, unit: str) -> str:
    normalized_unit = unit.strip().casefold()
    if normalized_unit in {"%", "percent", "percentage"}:
        return f"{value:,.1f}%"
    if normalized_unit in {"$", "usd"}:
        return f"${value:,.1f}"
    return f"{value:,.1f}"


def _evidence_card_copy(scene: Any, selected_title: str) -> tuple[str, str]:
    headline = " ".join(str(_optional_value(scene, "on_screen_text", "")).split())
    if not headline:
        headline = " ".join(selected_title.split()[:8])
    headline_words = headline.split()
    if len(headline_words) < 3:
        headline = "A Key Decision"
        headline_words = headline.split()
    headline = " ".join(headline_words[:8])

    takeaway = " ".join(str(_optional_value(scene, "key_takeaway", "")).split())
    if not takeaway:
        takeaway = "Review the cited evidence for context."
    words = takeaway.split()
    if len(words) > 20:
        takeaway = " ".join(words[:20]).rstrip(".,;:") + "…"
    return headline, takeaway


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
    headline, takeaway = _evidence_card_copy(scene, selected_title)
    y = _draw_wrapped(
        draw,
        headline,
        (160, 300),
        _font(76, True),
        "#f2f5fa",
        1580,
        96,
        max_lines=2,
    )
    draw.line((160, y + 35, 1760, y + 35), fill="#35465b", width=3)
    _draw_wrapped(
        draw,
        takeaway,
        (160, y + 90),
        _font(42),
        "#b9c9dc",
        1550,
        62,
        max_lines=3,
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
    render_charts: bool = True,
    progress_callback: Callable[[int, str], None] | None = None,
) -> dict[int, SceneVisual]:
    visual_directory = Path(output_dir)
    visual_directory.mkdir(parents=True, exist_ok=True)
    generated: dict[int, SceneVisual] = {}
    selected_title = str(_value(script, "selected_title"))

    scenes = list(_value(script, "scenes"))
    report = progress_callback or (lambda _progress, _message: None)
    for index, scene in enumerate(scenes, start=1):
        scene_id = int(_value(scene, "scene_id"))
        visual_type = str(_value(scene, "visual_type"))
        report(
            round(100 * (index - 1) / len(scenes)),
            f"Preparing visual {index}/{len(scenes)} ({visual_type.replace('_', ' ')})",
        )
        if scene_id in generated or scene_id < 1:
            raise ValueError("Script scene IDs must be unique positive integers.")
        cutaway = generate_cutaway(scene, selected_title, visual_directory)
        if visual_type == "stock_video":
            path = fetch_stock_clip(
                database_path=database_path,
                video_id=video_id,
                scene_id=scene_id,
                query=_visual_search_query(scene, selected_title),
                output_dir=visual_directory,
                pexels_api_key=pexels_api_key,
                pixabay_api_key=pixabay_api_key,
            )
            if path is None:
                path = visual_directory / f"scene_{scene_id}_fallback.png"
                _render_evidence_card(scene, selected_title, dossier, path)
                generated[scene_id] = SceneVisual(scene_id, path, False, cutaway)
            else:
                generated[scene_id] = SceneVisual(
                    scene_id,
                    path,
                    path.suffix.casefold() == ".mp4",
                    cutaway,
                )
            continue

        path = visual_directory / f"scene_{scene_id}.png"
        if visual_type == "custom_chart":
            if not render_charts:
                generated[scene_id] = SceneVisual(scene_id, None, False, cutaway)
                continue
            _render_chart(scene, selected_title, dossier, path)
        elif visual_type in {"callout_card", "primary_doc"}:
            _render_evidence_card(scene, selected_title, dossier, path)
        else:
            raise ValueError(f"Unsupported scene visual type: {visual_type}.")
        generated[scene_id] = SceneVisual(scene_id, path, False, cutaway)
    if not generated:
        raise ValueError("Script contains no scenes to illustrate.")
    report(100, f"Prepared {len(generated)} scene visuals")
    return generated


def generate_cutaway(scene: Any, title: str, directory: Path) -> Path:
    scene_id = int(_value(scene, "scene_id"))
    path = directory / f"cutaway_{scene_id}.png"
    headline, takeaway = _evidence_card_copy(scene, title)
    text = takeaway if _value(scene, "visual_type") == "custom_chart" else headline
    _poster(text, scene_id - 1, thumbnail=False).save(path)
    return path


def _illustration(index: int) -> Image.Image:
    """Draw a technology motif on the right, keeping the left clear for copy."""
    accent, base = [
        ("#a9fb68", "#183e32"), ("#ffb654", "#50243d"), ("#6de7ff", "#162f68")
    ][index % 3]
    gradient = Image.radial_gradient("L").resize((1100, 1100))
    image = Image.new("RGB", (1280, 720), "#080e19")
    image.paste(ImageOps.colorize(gradient, base, "#080e19"), (385, -190))
    draw = ImageDraw.Draw(image)
    for x in range(660, 1280, 32):
        for y in range(8, 720, 32):
            draw.ellipse((x, y, x+2, y+2), fill="#435068")
    cx, cy = 950, 360
    if index % 3 == 0:
        # Layered neural network
        layers = [
            [(cx + 119*(i-2), cy + 82*j - 41*(n-1)) for j in range(n)]
            for i, n in enumerate((3, 5, 7, 5, 1))
        ]
        for left, right in zip(layers, layers[1:]):
            for a in left:
                for b in right:
                    draw.line([a, b], "#47796a", width=2)
            draw.line([left[len(left)//2], right[len(right)//2]], accent, width=6)
        for layer in layers:
            for x, y in layer:
                r = 28 if len(layer) == 1 else 15
                draw.ellipse((x-r, y-r, x+r, y+r), accent if y == cy else "#0e2030", accent, 4)
    elif index % 3 == 1:
        # Fingerprint ridges, broken up at the scan line.
        for i in range(1, 19):
            r = 13*i
            draw.arc((cx-r, cy-1.2*r, cx+r, cy+1.2*r), 106+i*3, 421-i*2,
                     accent if i % 4 else "#fff0c4", width=6)
        draw.rectangle((674, 353, 1226, 367), "#200f24")
        draw.line((680, 360, 1220, 360), "#fff4c4", 4)
    else:
        for axis in range(-4, 5):
            for sign in (-1, 1):
                for vertical in (True, False):
                    points = [(axis*36, sign*174), (axis*36, sign*218), (axis*58, sign*304)]
                    draw.line([(cx+x, cy+y) if vertical else (cx+y, cy+x) for x,y in points],
                              "#57adce", width=4)
        for r in (186, 160, 116):
            draw.rounded_rectangle((cx-r, cy-r, cx+r, cy+r), 22, "#0d1931", accent, 5)
        for i in range(4):
            for j in range(4):
                x, y = cx-92+i*48, cy-92+j*48
                draw.rounded_rectangle((x,y,x+40,y+40), 5, accent if i >= j else "#2669ac")
    return image


def _poster(text: str, index: int, *, thumbnail: bool) -> Image.Image:
    image = _illustration(index)
    draw = ImageDraw.Draw(image)
    text = " ".join(text.split())
    for size in range(118 if thumbnail else 68, 15, -2):
        font = _font(size, True)
        lines = _wrap_pixels(draw, text, font, 600)
        step = round(size * 1.24)
        if len(lines)*step <= 510 and all(draw.textlength(line, font=font) <= 600 for line in lines):
            break
    else:
        raise ValueError("Display text is too long to fit the artwork.")
    y = (720 - len(lines)*step)//2
    accent = ("#a9fb68", "#ffb654", "#6de7ff")[index % 3]
    draw.rectangle((58, y-22, 162, y-15), accent)
    for line in lines:
        draw.text((54, y), line, font=font, fill=accent if line == lines[-1] else "#ffffff")
        y += step
    return image


def generate_thumbnails(*, script: Any, output_dir: str | Path) -> list[Path]:
    concepts = list(_value(script, "thumbnail_concepts"))
    if len(concepts) != 3:
        raise ValueError("Script package must contain exactly three thumbnail concepts.")
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    paths = []
    for index, concept in enumerate(concepts):
        path = destination / f"thumbnail_{index+1}.png"
        _poster(str(_value(concept, "text_overlay")), index, thumbnail=True).save(path)
        paths.append(path)
    return paths
