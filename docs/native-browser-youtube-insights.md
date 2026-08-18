# Native browser YouTube Insights contract

Mindshift exposes a compact authenticated contract for the native
DesktopBrowser clients:

- `GET /api/youtube/insights?url=<youtube-url>` looks up the current user's
  existing card without creating work. A valid unsaved video returns
  `status: "missing"`.
- `POST /api/youtube/insights` with `{ "url": "…" }` reuses the normal
  idempotent YouTube ingestion path and returns its current state.
- `POST /api/auth/browser-token` exchanges a normal short-lived login token
  for the current long-lived native-client credential.

The insights response contains the canonical video ID/URL, card state,
summaries, segment-grounded chapters and key points, and the bounded transcript.
Every native timestamp is checked against a real transcript segment. Existing
cards without structured metadata remain compatible: their valid `[t=NN]`
markers are projected into typed chapter/key-point rows.

New YouTube ingestions ask the summarizer for structured chapters and key
points and store them under `Source.metadata_json.youtube_insights`. For long
transcripts, a bounded map/reduce pass covers all consecutive transcript
parts, including the end, instead of silently truncating after 60,000
characters.

The native client must still validate that the active YouTube tab contains the
same video ID before seeking. The API never receives browser cookies, YouTube
login state or page HTML.

The current `browser-token` is deliberately a compatibility step. Before
external distribution it will move behind the same endpoint to scoped,
individually revocable device credentials without changing native clients.
