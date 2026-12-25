"""Compatibility helpers for Gemini's restricted JSON Schema support."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


def gemini_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Return a compact Gemini schema; Pydantic remains the validation authority."""
    # Gemini's schema translator can reject otherwise valid JSON Schemas when
    # nested arrays carry many size bounds. Keep structural types and enums for
    # generation, then enforce all length/range constraints locally with Pydantic.
    generation_only_constraints = {
        "additionalProperties",
        "additional_properties",
        "minItems",
        "maxItems",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
    }

    def sanitize(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: sanitize(item)
                for key, item in value.items()
                if key not in generation_only_constraints
            }
        if isinstance(value, list):
            return [sanitize(item) for item in value]
        return value

    return sanitize(model.model_json_schema())
