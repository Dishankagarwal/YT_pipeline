"""Shared validation for user-supplied topic data."""

from __future__ import annotations

from urllib.parse import urlsplit


def validate_topic(title: str, url: str) -> tuple[str, str]:
    cleaned_title = title.strip()
    if not cleaned_title:
        raise ValueError("Topic title must not be empty.")

    cleaned_url = url.strip()
    parsed_url = urlsplit(cleaned_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ValueError("Source URL must be an absolute http:// or https:// URL.")
    if parsed_url.username or parsed_url.password:
        raise ValueError("Source URL must not contain embedded credentials.")

    return cleaned_title, cleaned_url
