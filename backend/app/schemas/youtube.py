from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, HttpUrl


class YouTubeInsightsCreate(BaseModel):
    url: HttpUrl


class YouTubeInsightChapterOut(BaseModel):
    start_seconds: int = Field(ge=0)
    title: str
    summary: str


class YouTubeInsightKeyPointOut(BaseModel):
    start_seconds: int = Field(ge=0)
    text: str


class YouTubeInsightSummaryOut(BaseModel):
    concise_markdown: str | None = None
    detailed_markdown: str | None = None


class YouTubeInsightTranscriptSegmentOut(BaseModel):
    start: float = Field(ge=0)
    duration: float = Field(ge=0)
    text: str


class YouTubeInsightTranscriptOut(BaseModel):
    language: str | None = None
    provider: str | None = None
    text: str
    segments: list[YouTubeInsightTranscriptSegmentOut]


class YouTubeInsightsOut(BaseModel):
    video_id: str
    canonical_url: str
    card_id: UUID | None = None
    status: str
    title: str | None = None
    thumbnail_url: str | None = None
    summary: YouTubeInsightSummaryOut
    chapters: list[YouTubeInsightChapterOut] = Field(default_factory=list)
    key_points: list[YouTubeInsightKeyPointOut] = Field(default_factory=list)
    transcript: YouTubeInsightTranscriptOut | None = None
    error: str | None = None
    updated_at: datetime | None = None


class YouTubeSuggestionOut(BaseModel):
    video_id: str
    title: str
    channel: str
    description: str
    thumbnail_url: str
    published_at: str
    duration_iso: str | None
    already_saved_card_id: str | None


class CardSuggestionsOut(BaseModel):
    query: str
    results: list[YouTubeSuggestionOut]
    from_cache: bool
    api_enabled: bool


class DiscoverThemeOut(BaseModel):
    slug: str
    label: str
    query: str
    queries: list[str] = []
    card_count: int
    from_cache: bool
    results: list[YouTubeSuggestionOut]


class DiscoverOut(BaseModel):
    api_enabled: bool
    themes: list[DiscoverThemeOut]
    freshness: str = "month"


class CustomSearchOut(BaseModel):
    query: str
    freshness: str
    from_cache: bool
    api_enabled: bool
    results: list[YouTubeSuggestionOut]
