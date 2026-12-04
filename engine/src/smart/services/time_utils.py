"""Lightweight UTC timestamp parsing and formatting helpers (Python 3.8 compatible)."""

from __future__ import annotations

from datetime import datetime, timezone


def utc_now_iso_z() -> str:
    return format_utc(datetime.now(timezone.utc))


def parse_utc(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    text = str(value).strip()
    if not text:
        raise ValueError("UTC text cannot be empty.")
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"

    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_utc(value: str | datetime, *, timespec: str = "seconds") -> str:
    return parse_utc(value).isoformat(timespec=timespec).replace("+00:00", "Z")
