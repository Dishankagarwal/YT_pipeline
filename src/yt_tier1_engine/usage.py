"""Local Gemini request accounting shared by the dashboard and CLI."""

import json
import math
import os
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from yt_tier1_engine.db import _connect


def set_daily_limit(database: Path, limit: int | None) -> None:
    if limit is not None and (type(limit) is not int or not 0 <= limit < 2**63):
        raise ValueError("Use a non-negative whole number or leave the daily limit blank.")
    with _connect(database) as db:
        db.execute("INSERT OR REPLACE INTO gemini_limits VALUES (1, ?)", (limit,))


def _daily_limit(db):
    row = db.execute("SELECT daily_limit FROM gemini_limits WHERE id=1").fetchone()
    return row[0] if row else None


def _estimate(model: str, metadata: Any, tokens: int) -> float | None:
    """Use operator-supplied INR rates per million input/output tokens."""
    prompt = getattr(metadata, "prompt_token_count", None)
    if type(prompt) is not int or not 0 <= prompt <= tokens:
        return None
    try:
        rates = json.loads(os.getenv("GEMINI_RATES_INR", "{}"))[model]
        if not isinstance(rates, list) or len(rates) != 2:
            return None
        if not all(type(n) in (int, float) and math.isfinite(n) and n >= 0 for n in rates):
            return None
        value = (prompt * rates[0] + (tokens - prompt) * rates[1]) / 1_000_000
        return value if math.isfinite(value) else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


@contextmanager
def track_request(
    database: str | Path | None, *, model: str, task: str, video_id: int | None,
    retry: bool, fallback: bool,
) -> Iterator[dict]:
    result = {}
    if database is None:
        yield result
        return
    # Reserve before sending. Release the lock before network I/O or retry sleep.
    with _connect(database) as db:
        db.execute("BEGIN IMMEDIATE")
        day = date.today().isoformat()
        limit = _daily_limit(db)
        if limit is not None:
            count = db.execute("SELECT count(*) FROM gemini_usage WHERE day=?", (day,)).fetchone()[0]
            if count >= limit:
                raise RuntimeError(
                    f"Daily Gemini limit reached ({count}/{limit}). Change it in Settings "
                    "or retry after local midnight."
                )
        request_id = db.execute(
            """INSERT INTO gemini_usage(day, task, model, video_id, retry, fallback, status)
               VALUES (?, ?, ?, ?, ?, ?, 'pending')""",
            (day, task, model, video_id, retry, fallback),
        ).lastrowid
    status = "failed"
    try:
        yield result
        status = "success"
    finally:
        metadata = getattr(result.get("response"), "usage_metadata", None)
        tokens = getattr(metadata, "total_token_count", None)
        if type(tokens) is not int or not 0 <= tokens < 2**63:
            tokens = None
        estimate = _estimate(model, metadata, tokens) if tokens is not None else None
        with _connect(database) as db:
            db.execute(
                "UPDATE gemini_usage SET status=?, tokens=?, estimated_inr=? WHERE id=?",
                (status, tokens, estimate, request_id),
            )


def usage_summary(database: Path) -> dict:
    day = date.today().isoformat()
    with _connect(database) as db:
        def totals(start: str) -> dict:
            return dict(db.execute("""
                SELECT count(*) AS requests, count(tokens) AS measured,
                       coalesce(sum(tokens),0) AS tokens, count(estimated_inr) AS priced,
                       sum(estimated_inr) AS estimated_inr,
                       count(*) FILTER (WHERE status='failed') AS failed,
                       count(*) FILTER (WHERE status='pending') AS pending,
                       count(*) FILTER (WHERE retry) AS retries,
                       count(*) FILTER (WHERE fallback) AS fallbacks
                FROM gemini_usage WHERE day BETWEEN ? AND ?
            """, (start, day)).fetchone())

        breakdown = db.execute("""
            SELECT video_id, task, model, count(*) AS requests, sum(tokens) AS tokens
            FROM gemini_usage WHERE day=? GROUP BY video_id, task, model ORDER BY max(id) DESC
        """, (day,)).fetchall()
        return {
            "day": day, "daily_limit": _daily_limit(db), "today": totals(day),
            "month": totals(day[:8] + "01"), "breakdown": [dict(row) for row in breakdown],
        }
