from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.models.card import Card
from app.models.source import Source
from app.models.transcript import Transcript
from app.services.openai_summarizer import (
    _annotated_transcript_chunks,
    _validated_timed_items,
)
from app.services.youtube_insights import (
    legacy_chapters,
    legacy_key_points,
    normalize_structured_items,
    valid_segment_seconds,
)


def _client() -> TestClient:
    return TestClient(app)


def _headers(user) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


def test_legacy_markers_become_typed_items_and_reject_invented_times():
    allowed = valid_segment_seconds(
        [
            {"start": 0.0, "duration": 2, "text": "Intro"},
            {"start": 65.2, "duration": 2, "text": "Main point"},
        ]
    )
    chapters = legacy_chapters(
        "## Intro\nOpening [t=0].\n\n## Topic\nUseful claim [t=65].\n\n## Bad\nNope [t=99].",
        allowed_seconds=allowed,
    )
    points = legacy_key_points(
        ["First [t=0].", "Second [t=65].", "Invented [t=99]."],
        allowed_seconds=allowed,
    )
    assert [row["start_seconds"] for row in chapters] == [0, 65]
    assert [row["start_seconds"] for row in points] == [0, 65]
    assert all("[t=" not in row["summary"] for row in chapters)
    assert all("[t=" not in row["text"] for row in points)


def test_structured_items_are_bounded_sorted_and_segment_grounded():
    rows = normalize_structured_items(
        [
            {"start_seconds": 65, "title": "B", "summary": "Second"},
            {"start_seconds": 0, "title": "A", "summary": "First"},
            {"start_seconds": 99, "title": "Fake", "summary": "No"},
        ],
        allowed_seconds={0, 65},
        kind="chapter",
    )
    assert rows == [
        {"start_seconds": 0, "title": "A", "summary": "First"},
        {"start_seconds": 65, "title": "B", "summary": "Second"},
    ]


def test_summarizer_discards_model_timestamps_not_present_in_prompt():
    rows = _validated_timed_items(
        [
            {"start_seconds": 10, "text": "Grounded"},
            {"start_seconds": 11, "text": "Invented"},
        ],
        allowed_seconds={10},
        kind="key_point",
    )
    assert rows == [{"start_seconds": 10, "text": "Grounded"}]


def test_long_transcript_chunks_cover_beginning_middle_and_end():
    segments = [
        {"start": index * 5, "duration": 5, "text": f"segment-{index} " * 20}
        for index in range(120)
    ]
    chunks = _annotated_transcript_chunks(
        segments,
        target_characters=1_000,
        maximum_chunks=4,
    )
    combined = " ".join(chunks)
    assert 1 < len(chunks) <= 4
    assert "segment-0" in combined
    assert "segment-60" in combined
    assert "segment-119" in combined


def test_get_insights_returns_missing_without_creating_card(authed_user):
    response = _client().get(
        "/api/youtube/insights",
        params={"url": "https://www.youtube.com/watch?v=abcdefghijk"},
        headers=_headers(authed_user),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["video_id"] == "abcdefghijk"
    assert body["status"] == "missing"
    assert body["card_id"] is None
    assert body["transcript"] is None


def test_get_insights_returns_owned_summary_and_transcript(db, authed_user):
    source = Source(
        source_type="youtube",
        url="https://www.youtube.com/watch?v=zyxwvutsrqp",
        canonical_url="https://www.youtube.com/watch?v=zyxwvutsrqp",
        external_id="zyxwvutsrqp",
        metadata_json={
            "youtube_insights": {
                "chapters": [
                    {"start_seconds": 0, "title": "Start", "summary": "Intro"},
                    {"start_seconds": 99, "title": "Fake", "summary": "Drop"},
                ],
                "key_points": [
                    {"start_seconds": 42, "text": "The useful point"}
                ],
            }
        },
    )
    db.add(source)
    db.flush()
    card = Card(
        user_id=authed_user.id,
        source_id=source.id,
        title="Insight test",
        source_type="youtube",
        status="completed",
        concise_summary_md="Short [t=0].",
        detailed_summary_md="## Start\nIntro [t=0].",
        key_takeaways_json=["The useful point [t=42]."],
    )
    db.add(card)
    db.flush()
    db.add(
        Transcript(
            card_id=card.id,
            language="en",
            provider="test",
            text="Intro The useful point",
            segments_json=[
                {"start": 0.0, "duration": 2.0, "text": "Intro"},
                {"start": 42.0, "duration": 3.0, "text": "The useful point"},
            ],
        )
    )
    db.commit()

    response = _client().get(
        "/api/youtube/insights",
        params={"url": "https://youtu.be/zyxwvutsrqp?si=tracking"},
        headers=_headers(authed_user),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["card_id"] == str(card.id)
    assert body["status"] == "completed"
    assert body["chapters"] == [
        {"start_seconds": 0, "title": "Start", "summary": "Intro"}
    ]
    assert body["key_points"] == [
        {"start_seconds": 42, "text": "The useful point"}
    ]
    assert [segment["start"] for segment in body["transcript"]["segments"]] == [
        0.0,
        42.0,
    ]


def test_browser_token_is_available_after_normal_login(authed_user):
    response = _client().post(
        "/api/auth/browser-token",
        headers=_headers(authed_user),
    )
    assert response.status_code == 200
    assert response.json()["token_type"] == "bearer"
    assert response.json()["access_token"]
