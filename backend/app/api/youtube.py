"""YouTube-Vorschläge — per-card + global Discover.

Both surfaces share the same service (`services.youtube_suggest`) and
cache table; only the scope key changes. The router intentionally does
NOT proxy "save this video to Mindshift" — clients reuse the existing
`POST /api/cards/from-youtube` for that, which already does all the
heavy lifting (transcript, summary, embeddings, tags).
"""

from __future__ import annotations

import math
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    HTTPException,
    Query,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.db.session import get_db
from app.models.card import Card
from app.models.source import Source
from app.models.transcript import Transcript
from app.models.user import User
from app.schemas.card import FromYouTubeRequest
from app.schemas.youtube import (
    CardSuggestionsOut,
    CustomSearchOut,
    DiscoverOut,
    DiscoverThemeOut,
    YouTubeSuggestionOut,
    YouTubeInsightSummaryOut,
    YouTubeInsightTranscriptOut,
    YouTubeInsightsCreate,
    YouTubeInsightsOut,
)
from app.services.youtube import extract_video_id
from app.services.youtube_insights import (
    legacy_chapters,
    legacy_key_points,
    normalize_structured_items,
    valid_segment_seconds,
)
from app.services.youtube_suggest import (
    discover_for_user,
    search_custom,
    suggest_for_card,
)

router = APIRouter(prefix="/youtube", tags=["youtube"])


@router.get("/insights", response_model=YouTubeInsightsOut)
def get_insights(
    url: str = Query(min_length=1, max_length=2_048),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> YouTubeInsightsOut:
    video_id = extract_video_id(url)
    if video_id is None:
        raise HTTPException(
            status_code=400,
            detail="Could not parse YouTube video ID from URL",
        )
    card = _find_youtube_card(db, current_user.id, video_id)
    return _insights_response(db, video_id, card)


@router.post("/insights", response_model=YouTubeInsightsOut)
def create_insights(
    payload: YouTubeInsightsCreate,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> YouTubeInsightsOut:
    raw_url = str(payload.url)
    video_id = extract_video_id(raw_url)
    if video_id is None:
        raise HTTPException(
            status_code=400,
            detail="Could not parse YouTube video ID from URL",
        )
    card = _find_youtube_card(db, current_user.id, video_id)
    if card is None:
        # Keep one ingestion implementation and all of its dedup guarantees.
        # The local import avoids coupling the two router modules at startup.
        from app.api.cards import create_card_from_youtube

        result = create_card_from_youtube(
            FromYouTubeRequest(url=payload.url),
            background_tasks,
            current_user,
            db,
        )
        card = db.get(Card, result.card.id)
    return _insights_response(db, video_id, card)


def _find_youtube_card(
    db: Session,
    user_id: UUID,
    video_id: str,
) -> Card | None:
    return db.execute(
        select(Card)
        .join(Source, Source.id == Card.source_id)
        .where(
            Card.user_id == user_id,
            Card.source_type == "youtube",
            Source.external_id == video_id,
        )
        .limit(1)
    ).scalar_one_or_none()


def _insights_response(
    db: Session,
    video_id: str,
    card: Card | None,
) -> YouTubeInsightsOut:
    canonical_url = f"https://www.youtube.com/watch?v={video_id}"
    empty_summary = YouTubeInsightSummaryOut()
    if card is None:
        return YouTubeInsightsOut(
            video_id=video_id,
            canonical_url=canonical_url,
            status="missing",
            summary=empty_summary,
        )

    source = db.get(Source, card.source_id) if card.source_id else None
    transcript = db.execute(
        select(Transcript).where(Transcript.card_id == card.id).limit(1)
    ).scalar_one_or_none()
    raw_segments = transcript.segments_json if transcript is not None else None
    segments = _safe_transcript_segments(raw_segments)
    allowed_seconds = valid_segment_seconds(segments)

    metadata = dict(source.metadata_json or {}) if source is not None else {}
    stored = metadata.get("youtube_insights")
    stored = stored if isinstance(stored, dict) else {}
    chapters = normalize_structured_items(
        stored.get("chapters"),
        allowed_seconds=allowed_seconds,
        kind="chapter",
    )
    if not chapters:
        chapters = legacy_chapters(
            card.detailed_summary_md,
            allowed_seconds=allowed_seconds,
        )
    key_points = normalize_structured_items(
        stored.get("key_points"),
        allowed_seconds=allowed_seconds,
        kind="key_point",
    )
    if not key_points:
        key_points = legacy_key_points(
            card.key_takeaways_json,
            allowed_seconds=allowed_seconds,
        )

    transcript_out = None
    if transcript is not None:
        transcript_out = YouTubeInsightTranscriptOut(
            language=transcript.language,
            provider=transcript.provider,
            text=(transcript.text or "")[:2_000_000],
            segments=segments,
        )

    return YouTubeInsightsOut(
        video_id=video_id,
        canonical_url=canonical_url,
        card_id=card.id,
        status=card.status,
        title=card.title,
        thumbnail_url=card.thumbnail_url,
        summary=YouTubeInsightSummaryOut(
            concise_markdown=card.concise_summary_md,
            detailed_markdown=card.detailed_summary_md,
        ),
        chapters=chapters,
        key_points=key_points,
        transcript=transcript_out,
        error=card.error_message,
        updated_at=card.updated_at,
    )


def _safe_transcript_segments(raw: object) -> list[dict]:
    if not isinstance(raw, list):
        return []
    output: list[dict] = []
    total_characters = 0
    for item in raw[:20_000]:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item.get("start", 0))
            duration = max(0.0, float(item.get("duration", 0)))
        except (TypeError, ValueError):
            continue
        text = " ".join(str(item.get("text") or "").split()).strip()[:4_000]
        if (
            not text
            or not math.isfinite(start)
            or not math.isfinite(duration)
            or start < 0
            or start > 7 * 24 * 60 * 60
        ):
            continue
        if total_characters + len(text) > 1_000_000:
            break
        output.append({"start": start, "duration": duration, "text": text})
        total_characters += len(text)
    return output


@router.get("/suggest/card/{card_id}", response_model=CardSuggestionsOut)
def get_card_suggestions(
    card_id: UUID,
    refresh: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CardSuggestionsOut:
    card = db.get(Card, card_id)
    if card is None or card.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Card not found")

    settings = get_settings()
    api_enabled = bool(settings.youtube_api_key.strip())
    if not api_enabled:
        return CardSuggestionsOut(query="", results=[], from_cache=False, api_enabled=False)

    query, results, from_cache = suggest_for_card(
        db, current_user.id, card, force_refresh=refresh
    )
    return CardSuggestionsOut(
        query=query,
        results=[YouTubeSuggestionOut(**r) for r in results],
        from_cache=from_cache,
        api_enabled=True,
    )


@router.get("/discover", response_model=DiscoverOut)
def get_discover(
    refresh: bool = Query(default=False),
    freshness: str = Query(default="month"),
    accept_language: str | None = Header(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DiscoverOut:
    settings = get_settings()
    api_enabled = bool(settings.youtube_api_key.strip())
    if not api_enabled:
        return DiscoverOut(api_enabled=False, themes=[], freshness=freshness)

    # Two-letter language code passed to YouTube's `relevanceLanguage`
    # — derived from the browser's Accept-Language header so German
    # users get DE-leaning results without an explicit preference.
    ui_lang = _pick_ui_lang(accept_language)
    bundles = discover_for_user(
        db,
        current_user.id,
        force_refresh=refresh,
        ui_lang=ui_lang,
        freshness=freshness,
    )
    # All bundles share the same effective freshness — pick from the
    # first, fall back to the request value if there are no themes.
    effective_freshness = bundles[0]["freshness"] if bundles else freshness
    return DiscoverOut(
        api_enabled=True,
        freshness=effective_freshness,
        themes=[
            DiscoverThemeOut(
                slug=b["slug"],
                label=b["label"],
                query=b["query"],
                queries=b.get("queries", []),
                card_count=b["card_count"],
                from_cache=b["from_cache"],
                results=[YouTubeSuggestionOut(**r) for r in b["results"]],
            )
            for b in bundles
        ],
    )


@router.get("/search", response_model=CustomSearchOut)
def get_custom_search(
    q: str = Query(min_length=1, max_length=200),
    freshness: str = Query(default="month"),
    refresh: bool = Query(default=False),
    accept_language: str | None = Header(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CustomSearchOut:
    settings = get_settings()
    api_enabled = bool(settings.youtube_api_key.strip())
    if not api_enabled:
        return CustomSearchOut(
            query=q,
            freshness=freshness,
            from_cache=False,
            api_enabled=False,
            results=[],
        )
    ui_lang = _pick_ui_lang(accept_language)
    results, from_cache = search_custom(
        db,
        current_user.id,
        q,
        freshness=freshness,
        ui_lang=ui_lang,
        force_refresh=refresh,
    )
    return CustomSearchOut(
        query=q,
        freshness=freshness,
        from_cache=from_cache,
        api_enabled=True,
        results=[YouTubeSuggestionOut(**r) for r in results],
    )


def _pick_ui_lang(accept_language: str | None) -> str:
    if not accept_language:
        return "en"
    first = accept_language.split(",")[0].strip().lower()
    short = first.split("-")[0]
    return short[:2] or "en"
