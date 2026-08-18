"""Stable native-client projection for a processed YouTube card.

The web UI historically stores timestamp pills inline as ``[t=NN]`` markdown.
Native browser clients need a bounded, typed representation.  This module
prefers structured data produced by the current summarizer and safely derives
it from legacy markdown for older cards.
"""

from __future__ import annotations

import re
from collections.abc import Iterable


_TIMESTAMP_RE = re.compile(r"\[t=(\d{1,7})\]")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_MAX_ITEMS = 64
_MAX_SECONDS = 7 * 24 * 60 * 60


def valid_segment_seconds(segments: Iterable[dict] | None) -> set[int]:
    values: set[int] = set()
    for segment in segments or []:
        try:
            start = float(segment.get("start", 0))
        except (TypeError, ValueError):
            continue
        if 0 <= start <= _MAX_SECONDS:
            values.add(int(start))
    return values


def normalize_structured_items(
    raw_items: object,
    *,
    allowed_seconds: set[int],
    kind: str,
) -> list[dict]:
    """Validate stored/model-produced timed items against real segments."""

    if not isinstance(raw_items, list) or not allowed_seconds:
        return []
    output: list[dict] = []
    seen: set[tuple[int, str]] = set()
    for item in raw_items[:_MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        try:
            seconds = int(item.get("start_seconds"))
        except (TypeError, ValueError):
            continue
        if seconds not in allowed_seconds:
            continue
        if kind == "chapter":
            title = _clean_text(item.get("title"), maximum=200)
            summary = _clean_text(item.get("summary"), maximum=2_000)
            if not title or not summary:
                continue
            key = (seconds, title)
            candidate = {
                "start_seconds": seconds,
                "title": title,
                "summary": summary,
            }
        else:
            value = _clean_text(item.get("text"), maximum=2_000)
            if not value:
                continue
            key = (seconds, value)
            candidate = {"start_seconds": seconds, "text": value}
        if key in seen:
            continue
        seen.add(key)
        output.append(candidate)
    return sorted(output, key=lambda row: row["start_seconds"])


def legacy_key_points(
    takeaways: object,
    *,
    allowed_seconds: set[int],
) -> list[dict]:
    if not isinstance(takeaways, list) or not allowed_seconds:
        return []
    output: list[dict] = []
    for raw in takeaways[:_MAX_ITEMS]:
        if not isinstance(raw, str):
            continue
        seconds = _first_valid_timestamp(raw, allowed_seconds)
        text = _clean_text(_TIMESTAMP_RE.sub("", raw), maximum=2_000)
        if seconds is None or not text:
            continue
        output.append({"start_seconds": seconds, "text": text})
    return _deduplicated(output, text_key="text")


def legacy_chapters(
    markdown: str | None,
    *,
    allowed_seconds: set[int],
) -> list[dict]:
    """Turn timestamped markdown sections into native chapter rows."""

    if not markdown or not allowed_seconds:
        return []
    sections: list[tuple[str, list[str]]] = []
    title = "Zusammenfassung"
    body: list[str] = []
    for line in markdown.splitlines():
        match = _HEADING_RE.match(line.strip())
        if match:
            if body:
                sections.append((title, body))
            title = _clean_text(match.group(1), maximum=200) or "Abschnitt"
            body = []
        elif line.strip():
            body.append(line.strip())
    if body:
        sections.append((title, body))

    output: list[dict] = []
    for section_title, lines in sections[:_MAX_ITEMS]:
        joined = "\n".join(lines)
        seconds = _first_valid_timestamp(joined, allowed_seconds)
        summary = _clean_text(_TIMESTAMP_RE.sub("", joined), maximum=2_000)
        if seconds is None or not summary:
            continue
        output.append(
            {
                "start_seconds": seconds,
                "title": section_title,
                "summary": summary,
            }
        )
    return _deduplicated(output, text_key="title")


def _first_valid_timestamp(value: str, allowed_seconds: set[int]) -> int | None:
    for match in _TIMESTAMP_RE.finditer(value):
        seconds = int(match.group(1))
        if seconds in allowed_seconds:
            return seconds
    return None


def _clean_text(value: object, *, maximum: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split()).strip()[:maximum]


def _deduplicated(rows: list[dict], *, text_key: str) -> list[dict]:
    seen: set[tuple[int, str]] = set()
    output: list[dict] = []
    for row in sorted(rows, key=lambda item: item["start_seconds"]):
        key = (row["start_seconds"], row[text_key])
        if key in seen:
            continue
        seen.add(key)
        output.append(row)
    return output
