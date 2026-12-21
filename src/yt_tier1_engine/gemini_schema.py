"""Compatibility helpers for Gemini's restricted JSON Schema support."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


def gemini_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Return a Pydantic schema without unsupported additional-properties keys."""

    def sanitize(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: sanitize(item)
                for key, item in value.items()
                if key not in {"additionalProperties", "additional_properties"}
            }
        if isinstance(value, list):
            return [sanitize(item) for item in value]
        return value

    return sanitize(model.model_json_schema())
