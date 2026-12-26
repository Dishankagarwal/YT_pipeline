"""Build weekly script feedback from channel-owned YouTube uploads."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from yt_tier1_engine.db import uploaded_videos
from yt_tier1_engine.upload_yt import youtube_credentials

METRICS = (
    "views,estimatedMinutesWatched,averageViewDuration,"
    "averageViewPercentage,subscribersGained"
)
TIER_ONE = {"US", "GB", "CA", "AU"}
SAMPLE_HEADER = "# Sample YouTube feedback"


@dataclass(frozen=True)
class Performance:
    label: str
    views: int
    minutes: float
    duration: float
    percentage: float
    subscribers: int
    share: float | None
    drop: tuple[float, float, float] | None


def _service() -> Any:
    try:
        from googleapiclient.discovery import build
    except ImportError as error:
        raise RuntimeError('Install YouTube support with pip install ".[youtube]"') from error
    return build("youtubeAnalytics", "v2", credentials=youtube_credentials(analytics=True))


def _measure(service: Any, label: str, video_id: str, start: date, end: date) -> Performance | None:
    def query(metrics: str, **options: str) -> list[list[Any]]:
        result = service.reports().query(
            ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(),
            filters=f"video=={video_id}", metrics=metrics, **options,
        ).execute()
        return result.get("rows") or []

    totals = query(METRICS)
    if not totals or not totals[0][0]:
        return None
    views, minutes, duration, percentage, subscribers = totals[0]
    countries = query("views", dimensions="country")
    tier_views = sum(count for country, count in countries if country in TIER_ONE)
    curve = sorted(query("audienceWatchRatio", dimensions="elapsedVideoTimeRatio"))
    drops = [
        (100 * (before - after), 100 * left, 100 * right)
        for (left, before), (right, after) in zip(curve, curve[1:])
        if before > after
    ]
    return Performance(
        label, views, minutes, duration, percentage, subscribers,
        100 * tier_views / views if countries else None, max(drops, default=None),
    )


def _report(rows: list[Performance], missing: list[str], start: date, end: date, sample: bool) -> str:
    lines = [
        SAMPLE_HEADER if sample else "# YouTube feedback", "",
        f"{start} through {end} (inclusive)", "",
    ]
    if sample:
        lines.extend(["**Offline example. All figures are fictional.**", ""])
    ranked = sorted(rows, key=lambda item: (item.percentage, item.views), reverse=True)
    if len(ranked) > 1:
        for name, item in (("Top", ranked[0]), ("Bottom", ranked[-1])):
            lines.append(f"- {name} by average viewed — {item.label} ({item.percentage:.1f}%)")
    elif ranked:
        lines.append("Only one video has views. No comparison yet.")
    else:
        lines.append("No uploaded videos with reported views in this window.")
    if missing:
        lines.append("No views or missing YouTube ID for " + ", ".join(missing) + ".")

    declines = [item for item in ranked if item.drop]
    advice = "Introduce the first unanswered question within 15 seconds."
    if declines:
        item = max(declines, key=lambda row: row.drop[0])
        _, left, right = item.drop
        advice = (f"Review {item.label} at {left:.0f}–{right:.0f}% of runtime. "
                  "Move the next reveal ahead of that transition and trim the setup.")
    example = f" from {ranked[0].label}" if len(ranked) > 1 else ""
    lines.extend([
        "", "## Three experiments for the next batch", "",
        f"1. Test the opening structure{example} with a title and thumbnail promising one concrete outcome.",
        f"2. {advice}",
        "3. Explain the stakes with a US, UK, Canadian or Australian example supported by the sources. "
        "Compare Tier-1 share in the next report.",
        "", "## Per-video results", "",
        "Tier-1 share uses reported US/GB/CA/AU views divided by all views. "
        "Hidden geography may lower it. Drop-offs show the largest decline between "
        "successive audience watch ratios in percentage points (pp). "
        "A dash means unavailable or no observed decline.", "",
        "| Video | Views | Watch min | Avg sec | Avg viewed | Subs gained | Tier-1 | Retention drop-off |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ])
    for item in ranked:
        share = "—" if item.share is None else f"{item.share:.1f}%"
        drop = "—"
        if item.drop:
            points, left, right = item.drop
            drop = f"{points:.1f} pp at {left:.0f}–{right:.0f}%"
        lines.append(
            f"| {item.label} | {item.views} | {item.minutes:.1f} | {item.duration:.1f} | "
            f"{item.percentage:.1f}% | {item.subscribers} | {share} | {drop} |"
        )
    return "\n".join(lines) + "\n"


def write_feedback(database_path: Path, output: Path, *, days: int = 28, dry_run: bool = False) -> Path:
    if days < 1 or days >= date.today().toordinal():
        raise ValueError("--days must be a positive number of days within the calendar.")
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    rows = []
    missing = []
    if dry_run:
        rows = [
            Performance("Sample A", 1200, 7200, 360, 60, 18, 72, (7, 22, 23)),
            Performance("Sample B", 800, 2400, 180, 30, 4, 41, (15, 4, 5)),
        ]
    else:
        service = None
        for local_id, video_id in uploaded_videos(database_path):
            label = f"#{local_id}"
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", video_id):
                missing.append(label)
                continue
            if service is None:
                service = _service()
            try:
                item = _measure(service, label, video_id, start, end)
            except Exception as error:
                raise RuntimeError(f"YouTube Analytics failed for {label}: {error}") from error
            if item:
                rows.append(item)
            else:
                missing.append(label)

    report = _report(rows, missing, start, end, dry_run)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report, encoding="utf-8")
    return output
