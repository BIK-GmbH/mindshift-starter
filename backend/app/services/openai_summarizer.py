"""OpenAI-backed summarization & quiz generation."""

from __future__ import annotations

import json
from dataclasses import dataclass

from app.core.config import get_settings

SUMMARY_PROMPT_TEMPLATE = """You are an expert knowledge curator. Given a piece of source content
(a video transcript, an article, or a document), produce a structured JSON object
describing it. Preserve the dominant language of the content for the summary fields.
Use neutral phrasing — refer to "the content" or "the source", not "the video" unless you
are certain the source is a video. Return ONLY valid JSON matching this schema:

{{
  "concise_summary_md": "2-3 sentence summary in markdown",
  "detailed_summary_md": "structured markdown summary with section headings",
  "key_takeaways": ["bullet 1", "bullet 2", "..."],
  "chapters": [{{"start_seconds": 0, "title": "Section title", "summary": "Short grounded summary"}}],
  "key_points": [{{"start_seconds": 0, "text": "Grounded key point"}}],
  "tags": ["tag-slug" or "Parent/Child", ...],
  "entities": [{{"name": "Concept", "entity_type": "concept|person|product|company|other", "description": "short description"}}],
  "quiz_questions": [{{"question": "...", "answer": "...", "choices": ["plausible distractor 1", "plausible distractor 2", "plausible distractor 3"], "question_type": "open|short|multiple-choice", "difficulty": "easy|medium|hard"}}]
}}

## Tag rules

- Tags are lowercase kebab-case slugs (e.g. `neural-networks`, `spaced-repetition`).
- **Hierarchy is encouraged.** Use a forward slash to nest a tag under a parent
  category, e.g. `finance/investment` or `ai/transformers`. Don't go deeper than two
  levels.
- **Reuse the user's existing top-level categories where they fit naturally.** Existing
  top-level tags in their library: {existing_top_tags}.
- Don't invent a parent just for one card — only nest when the parent makes sense as a
  reusable category. Standalone slugs without a slash are fine.

Aim for 5-8 takeaways, 3-8 tags, 5-12 entities, and 5-8 quiz questions.

## Quiz rules

- For each quiz question include a `choices` array of **exactly 3 plausible
  but wrong** distractors so the question can be reviewed as multiple-choice.
- Distractors should be the same kind of thing as `answer` (same length and
  shape) so they're not trivially identifiable. Don't make any of them the
  same as `answer`.

## Timestamp markers — REQUIRED when the source is annotated

If the user prompt's transcript contains `[t=NN]` markers (NN is
seconds-from-start), you **MUST** weave at least 4–8 of those exact
markers into the JSON output. Distribute them across:

- the `concise_summary_md` (at least 1, ideally 2)
- the `detailed_summary_md` (3–5, one per section heading or major
  paragraph)
- the `key_takeaways` (at least half of the bullets should carry a
  marker)

Rules:

- Copy the `[t=NN]` token literally — same brackets, no spaces inside,
  no parens or other wrappers. The reader's UI parses it as a regex.
- Place the marker right at the end of the sentence it anchors,
  immediately before the period. Example: `Algorithms detect fraud by
  spotting outliers [t=85].`
- Only use values that actually appear in the transcript — never
  invent timestamps. If the transcript is short, fewer markers are
  fine, but always at least one in the concise summary.
- When the transcript has NO `[t=NN]` markers at all, omit them
  entirely and return empty `chapters` and `key_points` arrays. (This
  applies to articles, PDFs and other non-time-based sources.)
- `chapters` and `key_points` may only use a `start_seconds` value copied
  from one of the provided `[t=NN]` markers. Never infer or invent a time.
- Chapters must be ordered, non-overlapping topical sections. Key points
  should identify the most useful individual claims in the source.
"""


@dataclass(slots=True)
class SummaryResult:
    concise_summary_md: str
    detailed_summary_md: str
    key_takeaways: list[str]
    chapters: list[dict]
    key_points: list[dict]
    tags: list[str]
    entities: list[dict]
    quiz_questions: list[dict]
    raw: dict


def summarize_transcript(
    title: str,
    transcript_text: str,
    *,
    existing_top_tags: list[str] | None = None,
    segments: list[dict] | None = None,
) -> SummaryResult:
    """Call OpenAI to produce the structured summary payload.

    `existing_top_tags` is a small (≤30) list of the user's existing top-level
    tag names. They get fed into the system prompt so the AI prefers reusing
    them as parents when nesting hierarchical tags.

    `segments` is the optional time-aligned transcript (YouTube etc.). When
    provided, we re-build the prompt's transcript with periodic `[t=NN]`
    timestamp markers so the model can reference them in the summary.
    Format: every ~5th segment gets a marker (denser would bloat the
    prompt without helping the model decide which moment matters most).
    """
    from openai import OpenAI  # local import — keeps import-time cost low

    settings = get_settings()
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY not configured")

    client = OpenAI(api_key=settings.openai_api_key)

    allowed_seconds: set[int] = set()
    if segments:
        allowed_seconds = _annotated_segment_seconds(segments)
        chunks = _annotated_transcript_chunks(segments)
    else:
        chunks = [transcript_text[:60_000]]

    formatted_existing = (
        ", ".join(sorted(existing_top_tags)[:30]) if existing_top_tags else "(none yet)"
    )
    system_prompt = SUMMARY_PROMPT_TEMPLATE.format(existing_top_tags=formatted_existing)

    if len(chunks) == 1:
        data = _request_summary_json(
            client,
            model=settings.openai_model,
            system_prompt=system_prompt,
            user_prompt=f"Title: {title}\n\nTranscript:\n{chunks[0]}",
        )
    else:
        partials: list[dict] = []
        for index, chunk in enumerate(chunks, start=1):
            partials.append(
                _request_summary_json(
                    client,
                    model=settings.openai_model,
                    system_prompt=system_prompt,
                    user_prompt=(
                        f"Title: {title}\n\n"
                        f"Transcript part {index} of {len(chunks)}:\n{chunk}"
                    ),
                )
            )
        merge_prompt = (
            f"Title: {title}\n\n"
            "The following JSON objects summarize consecutive transcript "
            "parts. Merge them into one coherent result, preserve coverage "
            "from the beginning, middle and end, remove repetition, and only "
            "reuse timestamps present in these objects:\n"
            f"{json.dumps(partials, ensure_ascii=False)}"
        )
        data = _request_summary_json(
            client,
            model=settings.openai_model,
            system_prompt=system_prompt,
            user_prompt=merge_prompt,
        )

    return SummaryResult(
        concise_summary_md=str(data.get("concise_summary_md", "")).strip(),
        detailed_summary_md=str(data.get("detailed_summary_md", "")).strip(),
        key_takeaways=list(data.get("key_takeaways", [])),
        chapters=_validated_timed_items(
            data.get("chapters"),
            allowed_seconds=allowed_seconds,
            kind="chapter",
        ),
        key_points=_validated_timed_items(
            data.get("key_points"),
            allowed_seconds=allowed_seconds,
            kind="key_point",
        ),
        tags=[str(t).strip().lower() for t in data.get("tags", []) if t],
        entities=list(data.get("entities", [])),
        quiz_questions=list(data.get("quiz_questions", [])),
        raw=data,
    )


def _request_summary_json(
    client,
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
) -> dict:
    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        response_format={"type": "json_object"},
    )

    content = response.choices[0].message.content or "{}"
    data = json.loads(content)
    return data if isinstance(data, dict) else {}


def _annotate_transcript_with_timestamps(segments: list[dict]) -> str:
    """Render segments as text with `[t=NN]` markers sprinkled in.

    We don't tag every segment — that would bloat the prompt and make
    the model think the markers are mandatory on every line. One
    marker every ~5 segments is enough for the model to anchor claims
    to specific moments while keeping the input tight.
    """
    lines: list[str] = []
    for i, seg in enumerate(segments):
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        if i % 5 == 0:
            start = int(seg.get("start") or 0)
            lines.append(f"[t={start}] {text}")
        else:
            lines.append(text)
    return " ".join(lines)


def _annotated_transcript_chunks(
    segments: list[dict],
    *,
    target_characters: int = 45_000,
    maximum_chunks: int = 8,
) -> list[str]:
    """Cover a long transcript end-to-end in a bounded map/reduce pass."""

    pieces: list[str] = []
    for index, segment in enumerate(segments):
        text = str(segment.get("text") or "").strip()
        if not text:
            continue
        if index % 5 == 0:
            try:
                start = int(float(segment.get("start") or 0))
            except (TypeError, ValueError):
                start = 0
            pieces.append(f"[t={start}] {text}")
        else:
            pieces.append(text)
    if not pieces:
        return [""]

    total = sum(len(piece) + 1 for piece in pieces)
    dynamic_target = max(
        target_characters,
        (total + maximum_chunks - 1) // maximum_chunks,
    )
    chunks: list[str] = []
    current: list[str] = []
    current_length = 0
    for piece in pieces:
        piece_length = len(piece) + (1 if current else 0)
        if current and current_length + piece_length > dynamic_target:
            chunks.append(" ".join(current))
            current = []
            current_length = 0
        current.append(piece)
        current_length += len(piece) + (1 if len(current) > 1 else 0)
    if current:
        chunks.append(" ".join(current))
    if len(chunks) <= maximum_chunks:
        return chunks
    return chunks[: maximum_chunks - 1] + [
        " ".join(chunks[maximum_chunks - 1 :])
    ]


def _annotated_segment_seconds(segments: list[dict]) -> set[int]:
    values: set[int] = set()
    for index, segment in enumerate(segments):
        if index % 5 != 0:
            continue
        try:
            start = int(float(segment.get("start") or 0))
        except (TypeError, ValueError):
            continue
        if 0 <= start <= 7 * 24 * 60 * 60:
            values.add(start)
    return values


def _validated_timed_items(
    raw: object,
    *,
    allowed_seconds: set[int],
    kind: str,
) -> list[dict]:
    if not isinstance(raw, list) or not allowed_seconds:
        return []
    output: list[dict] = []
    for item in raw[:64]:
        if not isinstance(item, dict):
            continue
        try:
            seconds = int(item.get("start_seconds"))
        except (TypeError, ValueError):
            continue
        if seconds not in allowed_seconds:
            continue
        if kind == "chapter":
            title = _compact_text(item.get("title"), maximum=200)
            summary = _compact_text(item.get("summary"), maximum=2_000)
            if title and summary:
                output.append(
                    {
                        "start_seconds": seconds,
                        "title": title,
                        "summary": summary,
                    }
                )
        else:
            text = _compact_text(item.get("text"), maximum=2_000)
            if text:
                output.append({"start_seconds": seconds, "text": text})
    return sorted(output, key=lambda item: item["start_seconds"])


def _compact_text(value: object, *, maximum: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split()).strip()[:maximum]
