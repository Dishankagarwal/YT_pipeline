"""Quota-aware Gemini model selection and failover."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types

from yt_tier1_engine.usage import track_request

MAX_RATE_LIMIT_RETRIES = 3
MAX_UNAVAILABLE_RETRIES = 1


def gemini_client(api_key: str) -> genai.Client:
    # Only this module should retry, so each attempt gets a quota reservation.
    return genai.Client(api_key=api_key, http_options={"retry_options": {"attempts": 1}})


def configured_model_chain(value: Any, *, task: str) -> tuple[str, ...]:
    if isinstance(value, str):
        configured = [value]
    elif isinstance(value, list):
        configured = value
    else:
        raise ValueError(
            f"models.{task} must be a model name or a non-empty list of model names."
        )

    chain: list[str] = []
    for model in configured:
        if not isinstance(model, str) or not model.strip():
            raise ValueError(
                f"models.{task} must contain only non-empty model names."
            )
        normalized = model.strip()
        if normalized not in chain:
            chain.append(normalized)
    if not chain:
        raise ValueError(f"models.{task} must contain at least one model name.")
    return tuple(chain)


def generate_content_with_fallback(
    client: Any,
    *,
    model_chain: tuple[str, ...],
    contents: str,
    config: types.GenerateContentConfig,
    task: str,
    database_path: str | Path | None = None,
    video_id: int | None = None,
    single_attempt: bool = False,
) -> tuple[Any, str]:
    logger = logging.getLogger(__name__)
    for model_index, model in enumerate(model_chain):
        for retry_index in range(MAX_RATE_LIMIT_RETRIES + 1):
            try:
                with track_request(
                    database_path, model=model, task=task, video_id=video_id,
                    retry=retry_index > 0, fallback=model_index > 0 and retry_index == 0,
                ) as result:
                    response = client.models.generate_content(
                        model=model, contents=contents, config=config,
                    )
                    result["response"] = response
                return response, model
            except genai.errors.APIError as error:
                if single_attempt:
                    raise
                quota_error = error.code == 429 or error.status == "RESOURCE_EXHAUSTED"
                unavailable_error = error.code == 503 or error.status == "UNAVAILABLE"
                if not quota_error and not unavailable_error:
                    raise
                retry_limit = (
                    MAX_RATE_LIMIT_RETRIES if quota_error else MAX_UNAVAILABLE_RETRIES
                )
                # Don't spend four identical requests per model on a shared
                # Search quota. A single configured model still gets a retry.
                if quota_error and config.tools and task == "grounded research":
                    retry_limit = 0 if len(model_chain) > 1 else 1
                if retry_index < retry_limit:
                    delay = 2**retry_index
                    logger.warning(
                        "Gemini model %s is temporarily unavailable for %s; retrying in %s "
                        "seconds (retry %s/%s).",
                        model,
                        task,
                        delay,
                        retry_index + 1,
                        retry_limit,
                    )
                    time.sleep(delay)
                    continue
                if model_index + 1 < len(model_chain):
                    next_model = model_chain[model_index + 1]
                    if retry_limit == 0:
                        time.sleep(1)
                    logger.warning(
                        "Gemini model %s failed with %s; switching %s to %s.",
                        model,
                        error.status or error.code,
                        task,
                        next_model,
                    )
                    break
                raise
    raise RuntimeError(f"No Gemini model was available for {task}.")
