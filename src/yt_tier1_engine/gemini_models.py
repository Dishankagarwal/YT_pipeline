"""Quota-aware Gemini model selection and failover."""

from __future__ import annotations

import logging
import time
from typing import Any

from google import genai
from google.genai import types

MAX_RATE_LIMIT_RETRIES = 3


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
) -> tuple[Any, str]:
    logger = logging.getLogger(__name__)
    for model_index, model in enumerate(model_chain):
        for retry_index in range(MAX_RATE_LIMIT_RETRIES + 1):
            try:
                response = client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )
                return response, model
            except genai.errors.APIError as error:
                if error.code != 429 and error.status != "RESOURCE_EXHAUSTED":
                    raise
                if retry_index < MAX_RATE_LIMIT_RETRIES:
                    delay = 2**retry_index
                    logger.warning(
                        "Gemini model %s hit a rate limit; retrying %s in %s "
                        "seconds (retry %s/%s).",
                        model,
                        task,
                        delay,
                        retry_index + 1,
                        MAX_RATE_LIMIT_RETRIES,
                    )
                    time.sleep(delay)
                    continue
                if model_index + 1 < len(model_chain):
                    next_model = model_chain[model_index + 1]
                    logger.warning(
                        "Gemini model %s remains rate-limited; switching %s to %s.",
                        model,
                        task,
                        next_model,
                    )
                    break
                raise
    raise RuntimeError(f"No Gemini model was available for {task}.")
