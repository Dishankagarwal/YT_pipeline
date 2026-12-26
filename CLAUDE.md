# Project context and development log

This file is the durable handoff for work on the YouTube Tier-1 Engine. Update it
when project scope, implementation status, design decisions, or validation results
change.

## Product intent

Build a human-reviewed workflow for original, researched, long-form technology
case-study videos. The intended first area is computing, semiconductors, and
technology-company decisions. Treat audience, publishing, and monetization
assumptions as hypotheses; do not imply that automation guarantees reach, policy
approval, or revenue.

## MVP boundaries

- Start with a single end-to-end video and automated ingestion/research from the
  updated specification.
- Keep human approval before paid generation/rendering and before scheduling.
- Downstream infrastructure can be built and tested offline with fixtures, but
  live production remains gated on human review of research and scripts.
- Use Python 3.11+ and SQLite; prefer the standard library until a dependency is
  needed by an implemented feature.
- Keep credentials, generated media, and runtime databases local.

## Current implementation

- Python package: `src/yt_tier1_engine`.
- SQLite tables for topics and videos, with an explicit video-state transition
  graph.
- CLI commands:
  - `yt-tier1 ingest --limit <count>`
  - `yt-tier1 queue`
  - `yt-tier1 research [--video-id <id>]` (defaults to the highest-scored
    `DISCOVERED` topic)
  - `yt-tier1 draft [--video-id <id>] [--allow-uncorroborated]` (defaults to
    the highest-scored `RESEARCHED` topic)
  - `python -m yt_tier1_engine` is the portable entry point if the installed
    scripts directory is not on `PATH`.
- The default database path is `data/pipeline.db`; override it with
  `--database <path>` before the subcommand.
- CLI loads `.env` from the project/environment search path without overriding
  shell-provided values.
- Ingestion uses six configured benchmark YouTube handles plus TechCrunch,
  Ars Technica, Hacker News, and SEC EDGAR feeds; candidates are scored by Gemini
  and inserted via the shared atomic topic/video helper. Academic arXiv ingestion
  is disabled; previously queued arXiv topics remain in the local database.
- Existing topic schemas are migrated additively to store source type, horizon,
  summary, and relevance score. Duplicate source URLs are skipped.
- Evergreen/trending queue selection targets the configured ratio; when one
  horizon is short, it fills remaining slots from other eligible candidates and
  reports the unmet mix as a warning.
- Gemini scoring is capped and balanced across both horizons to keep scoring
  requests bounded and avoid exhausting the candidate budget on one feed type.
- Scoring and research use ordered model chains from `config/niche_config.yaml`.
  Scoring prioritizes high-throughput Flash-Lite models; research prioritizes
  stronger Flash models, then falls back to Flash-Lite models. Script generation
  uses its own similarly ordered chain. 429 / `RESOURCE_EXHAUSTED` errors retry
  up to three times before failover; 503 / `UNAVAILABLE` errors retry once and
  then fail over to the next configured model. Other API errors remain explicit.
- Research first uses Gemini Google Search grounding with bounded quota retries
  and configured model failover. On exhausted 429 or 503 responses it extracts the
  topic's primary source with browser headers and trafilatura, then retries
  dossier generation using `models.direct_research` without search tools. If that URL is
  blocked, an RSS title/summary-only draft is permitted and all evidence is
  marked uncorroborated with the exact manual-fact-check uncertainty flag.
- Pydantic validates claim-level source/corroboration/uncertainty fields locally.
  Dossier citations are checked against fetched or grounding-metadata URLs;
  unsupported URLs abort without advancing state.
- Successful research saves the dossier and extracted article excerpts and
  advances its video to `RESEARCHED` atomically. Exclude RSS blurbs from review.
- `prepare --video-id <id>` resumes through Gate 1 using validated SQLite
  checkpoints for packaging, script body and review. Allow single-source drafts
  with manual verification. With excerpts, `models.reviewer` gets one attempt
  to check packaging and scenes. Validate citations and figures locally.
  Missing or failed review requires manual checks. Never auto-approve either gate.
- Script generation uses a packaging pass followed by a dossier-grounded body
  pass, persists `script.json` and advances `RESEARCHED` -> `PACKAGED`.
- Script scenes cite dossier claim references; chart specs and description
  sources are copied from the dossier. Generated scripts remain unapproved and
  persist `fact_check_required` when any dossier evidence is uncorroborated.
- Script prompts require a concrete opening hook, conversational active-voice
  narration, at most one natural spoken caveat for uncorroborated dossiers,
  3-8 word on-screen headlines, concise takeaways, and 2-4 word stock-search
  keywords. The body prompt targets 1,300-1,600 words, but word count is not a
  validation gate; non-empty narration is shown to the human reviewer, who
  decides whether it is complete. These prompts are currently inline in
  `script_gen.py`.
- A local Python-served dashboard presents Discover, Research, Script, and
  Video as sequential tabs, with a shield popover for connection readiness and
  recent activity retained below the active stage.
- The dashboard supports topic submission, background ingest/research/draft
  jobs, dossier/script review, and explicit `PACKAGED` -> `SCRIPT_APPROVED`
  human approval. Recent activity shows a progress bar and latest stage for
  active jobs; render jobs report phase and per-scene progress. Ingest, research,
  and draft report local workflow phases around their existing Gemini requests;
  no extra model calls are made to report progress. The Video tab queues
  rendering only from `SCRIPT_APPROVED` and previews or
  downloads local rendered MP4/captions using a contained, byte-range-capable
  media route.
- Failed background tasks expose a Retry task button in Recent activity. Retried
  jobs preserve the original operation and video/ingest parameters, and each
  failed attempt remains individually visible.
- Script drafting accepts `--allow-uncorroborated`; dossiers with no
  corroborated facts are allowed automatically. The dashboard enables the
  override with a visible warning, and Gate 1 displays the saved fact-check flag.
- Dashboard binds to `127.0.0.1`, exposes credential presence and selected TTS
  provider but never key values, and checks same-origin writes. It does not
  render automatically after approval or publish/schedule videos. The
  responsive dashboard presents one focused workflow stage at a time.
- Scene TTS supports local Kokoro-82M, ElevenLabs, Cartesia, and silent FFmpeg
  mock audio. Kokoro is lazy-loaded from the optional `kokoro` dependency extra;
  its language and voice settings participate in audio caching. Audio files are
  cached by scene text/provider settings and exact character usage is stored per
  scene and aggregated on the video row.
- Stock scenes prefer Pexels/Pixabay landscape 1080p+ clips, then use Wikimedia
  Commons landscape photos at least 1280px wide under CC0, Public Domain, CC BY,
  or CC BY-SA licenses. External assets record source, license, attribution,
  commercial flag, and a rights-review note in `asset_licenses`. Failed searches
  fall back to a styled local evidence card that shows only the short headline
  and takeaway, never visual prompts or narration. Charts have bold point-value
  labels and larger fonts; three thumbnails are generated locally.
- `build --video-id <id>` accepts only `SCRIPT_APPROVED`, assembles 1920×1080
  30-fps H.264/AAC output with FFmpeg, writes script-synced SRT captions (or
  optional faster-whisper output), alternates subtle zoom-in/zoom-out motion
  with illustrated cutaways in long scenes, verifies all deliverables, then
  advances to `RENDERED`.
- `RENDER_ENGINE=ffmpeg|remotion` selects video assembly; the default remains
  FFmpeg. Remotion runs from the self-contained `remotion/` React/TypeScript
  project, with per-video manifests and staged local assets under the run
  directory. Both engines divide scenes of at least 10 seconds into 5–8 second
  intervals with a 0.4-second dissolve. Remotion varies the layout and zoom. The original
  scene audio is still played once. Scenes use animated charts from dossier
  data, timed captions, transitions, and optional `BG_MUSIC_PATH`. Text-heavy
  fallback cards are not layered beneath Remotion graphics, and old scripts
  never use visual prompts or narration as display-copy fallbacks. Remotion
  chart values reveal in sequence and cycle a subtle point highlight.
- Missing B-roll/callout assets use a subtle animated grid-and-glow background;
  chart labels are centered/wrapped for one- and many-point charts, value units
  remain visible, and source attribution sits at the upper-right.
- Gate 2 approval and optional YouTube uploads precede weekly analytics.
  Run `analytics --days 28` to refresh `data/weekly_feedback.md` for future drafts.

## Development and validation

```powershell
python -m pip install -e .
python -m unittest discover -s tests -v
python -m yt_tier1_engine --help
python -m yt_tier1_engine dashboard --help
python -m yt_tier1_engine build --help
```

Keep tests focused on user-visible behavior and state transitions. Run the tests
and `git diff --check` after code changes. Avoid committing secrets or generated
files.

## Decisions and known repository-specific notes

- `CLAUDE.md` is the project progress and handoff log; update it in the same
  change as related code/documentation.
- `.gitignore` and `.env.example` currently exist locally but are intentionally
  excluded from Git in this clone's `.git/info/exclude` following the user's
  request. Do not force-add, modify, or commit them without asking.
- The repository is connected to `https://github.com/Dishankagarwal/youtube_pipeline`
  and the current implementation branch is `feature/free_voice`.
- Do not commit or push changes unless the user asks.

## Work log

### 2026-12-26 — Analytics and retention

- Added per-upload YouTube Analytics reports with geography, retention curves
  and three suggested changes. Offline examples are excluded from draft prompts.
- Body prompts connect questions and payoffs across acts. Only the first visual
  beat can show the opening pills. Both engines target -14 LUFS on the final mix.
- Validation passed with 107 pytest tests, Remotion TypeScript and an offline
  sample report. Live YouTube OAuth and channel data were not exercised.

### 2026-12-21 — Manual topic queue

- Added a CLI to add a manually selected source topic and list queued videos.
- Topic plus `DISCOVERED` video insertion is one SQLite transaction.
- Added URL validation and user-facing duplicate-source handling.
- Added standard-library tests for add/list, empty queue, invalid URL, and duplicate
  URL behavior.
- Updated README setup/use instructions. This manual add-topic command remains
  available for local testing, but automated ingestion is the intended production
  path.
- Validation: 8 unit tests pass; module CLI help and empty-queue smoke checks pass.

### 2026-12-21 — Automated ingestion and grounded research

- Added benchmark mining for the six configured YouTube handles using channel
  uploads, long-form duration filtering, recent-view outliers, and a channel
  median baseline.
- Added RSS, Hacker News, SEC EDGAR, and arXiv feed ingestion plus Gemini 1–10
  Tier-1 relevance scoring and evergreen/trending queue selection.
- Added Gemini Google Search-grounded research, trafilatura extraction,
  Pydantic-validated dossiers, grounded-source URL checks, and atomic persistence
  with `DISCOVERED` -> `RESEARCHED` state progression.
- Added `ingest` and one-video live `research [--video-id <id>]` CLI commands.
- Added mocked unit tests for APIs, source parsing, outlier detection, ratio
  selection, validation, citation enforcement, and state updates.
- Validation: 27 tests pass; SDK Pydantic response-schema construction and CLI
  help pass. Live Gemini execution remains unrun until a user
  configures a key and a discovered topic.

### 2026-12-21 — Load local environment file

- The user had Gemini and SEC environment variable names in `.env`, but the CLI
  only read process environment variables.
- Added `python-dotenv` loading at CLI startup with shell values taking precedence.
- Found and closed an unmatched double quote on the SEC user-agent line without
  exposing or changing its value.
- Confirmed `GEMINI_API_KEY` and `SEC_USER_AGENT` load; `YOUTUBE_API_KEY` is not
  present, so benchmark-channel discovery will be skipped until configured.
- Validation: 28 tests pass; environment availability was checked without
  printing secret values. No API calls were made.

### 2026-12-21 — Gemini response schema compatibility

- The user’s live Gemini call rejected Pydantic's `additionalProperties` schema
  field, so candidate scoring returned no topics.
- An initial mitigation removed `extra="forbid"` from Gemini response models;
  the follow-up below replaces it while retaining strict local validation.
- Added regression checks that outgoing schemas omit unsupported
  `additionalProperties`.
- Validation: 29 tests pass; both Gemini schemas construct without the rejected
  field. No additional live API calls were made.

### 2026-12-21 — Gemini schema compatibility hardening

- Added a shared recursive schema sanitizer and switched scoring and research
  consolidation to Gemini's `response_json_schema`, stripping both
  `additionalProperties` and `additional_properties` before requests.
- Kept `extra="forbid"` on the Pydantic models for strict local
  `model_validate_json` validation.
- Verified research Step A uses Google Search grounding without a response
  schema, while Step B uses a sanitized structured schema without search tools.
- Validation: `python -m pytest -q` passes 30 tests; SDK schema construction and
  `git diff --check` pass. No live Gemini calls were made.

### 2026-12-21 — First live-run refinements

- Updated arXiv ingestion to `https://rss.arxiv.org/rss/cs.AI` and use an
  identifying app User-Agent on requests, including RSS/feed fetches.
- Ingestion now fills the requested limit from the remaining eligible topics
  when the available pool cannot satisfy the configured horizon mix, and reports
  the mix shortfall.
- Research now creates the validated dossier in one Google Search-grounded
  Gemini request, extracts the topic and top grounded pages with trafilatura,
  verifies citations, and retries 429 / `RESOURCE_EXHAUSTED` responses using
  bounded exponential backoff.
- Validation: focused ingest/research tests pass; full-suite validation pending.
  No live API calls were made.

### 2026-12-21 — Select quota-appropriate Gemini model

- Initially updated scoring and grounded research to `gemini-3.5-flash-lite`,
  the account's highest-volume listed text model at 15 RPM / 500 RPD.
- Verified the model supports structured output and Google Search grounding in
  the Gemini API model documentation. Grounding may still have separate quota
  or billing limits; no live request was made.

### 2026-12-21 — Add model quota failover

- Added ordered four-model chains for scoring and grounded research. Scoring
  prioritizes Flash-Lite models with higher request allowances; research
  prioritizes higher-capability Flash models.
- Added shared 429 / `RESOURCE_EXHAUSTED` handling: bounded exponential retries
  for the active model, followed by the next configured model. Non-quota API
  failures remain explicit and do not silently switch models.
- Added unit tests for retry timing, fallback order, and non-quota error handling.
- Google Search grounding can have separate project quota or billing; model
  fallback cannot bypass a shared grounding limit.

### 2026-12-21 — Packaging-first script generation

- Added `draft` CLI workflow consuming only a saved `RESEARCHED` dossier; it uses
  mocked Gemini tests and requires no live keys during development.
- Added packaging and body passes with title/hook constraints, rotating formats,
  narration and visual-ratio bounds, dossier claim references, source-linked
  scenes, and chart specs copied directly from dossier datasets.
- Added persistent `script_packages` storage and atomic `RESEARCHED` ->
  `PACKAGED` transition. The workflow never approves a script or starts TTS.
- Validation: `python -m pytest -q` passes 42 tests; root and `draft` CLI help
  smoke checks and `git diff --check` pass. No live API calls were made.

### 2026-12-22 — Local workflow dashboard

- Added a Python-served local dashboard for pipeline counts, topic submission,
  status-filtered queue, dossier/script review, and recent background jobs.
- Added dashboard actions for ingestion, grounded research, script drafting, and
  explicit script approval; approval does not start rendering or publishing.
- Dashboard binds to loopback, uses same-origin checks for writes, reports only
  credential presence, and renders model-produced content as text.
- Added CLI `dashboard` command and packaged static assets. Updated README setup.
- Validation: `python -m pytest -q` passes 49 tests; dashboard JavaScript syntax,
  CLI help, and `git diff --check` pass. No live API calls were made.

### 2026-12-21 — Approved-video media assembly

- Added scene-level ElevenLabs and Cartesia REST TTS plus silent FFmpeg mock
  audio, MP3 validation/caching, and exact `tts_char_count` database accounting.
- Added Pexels/Pixabay landscape 1080p+ clip downloads, per-asset license and
  attribution records, Matplotlib charts, Pillow evidence cards, and three
  distinct 1280×720+ thumbnail candidates.
- Added FFmpeg 1080p/30fps H.264/AAC scene normalization and concat, subtle
  zoom/pan for still visuals, script-synced SRT captions, optional
  faster-whisper transcription, output verification, and gated `RENDERED`
  state transition.
- Added `build --video-id <id>` and optional `whisper` dependency extra.
- Validation: `python -m pytest -q` passes 64 tests; the conditional synthetic
  encode smoke test is skipped because FFmpeg/ffprobe are not installed.
  Python/JavaScript syntax, CLI help, `git diff --check`, and `pip check` pass.
  No paid API calls were made.

### Kokoro local voiceover

- Added the optional `kokoro` dependency extra and local Kokoro-82M synthesis.
  Kokoro chunks are joined into 24 kHz WAV audio and encoded as per-scene MP3
  files with FFmpeg; the model is loaded lazily and cached by language.
- Added configurable `KOKORO_LANG` / `KOKORO_VOICE`, with American-English and
  British-English examples, cache-key coverage, dependency preflight, and
  regression tests for local generation, caching, chunk encoding, and character
  accounting.
- Kept installation optional. The current PyPI Kokoro/Misaki packages require
  Python 3.12 or older; the extra pins PyTorch below 2.16 because the English
  phonemizer dependencies use `torch.jit.script`. Use a Python 3.12 virtual
  environment on machines whose system Python is 3.13.
- Kept mock and paid provider paths unchanged. Kokoro weights are Apache-2.0
  licensed upstream; local voice generation does not remove possible Gemini or
  stock-service costs.
- Validation: 68 tests pass with system Python 3.13 and 68 pass in the Python
  3.12 Kokoro environment; FFmpeg's synthetic encode test runs successfully.
  Generated a real local Kokoro MP3 smoke sample (54 narration characters,
  about 4 seconds) and verified it with ffprobe. `pip check`, CLI help, and
  `git diff --check` pass. A complete video build remains pending an approved
  script.

### 2026-12-21 — Zero-key stock visual fallback

- Added Wikimedia Commons image search with a descriptive User-Agent, landscape
  1280px minimum filtering, and allowlisted CC0/Public Domain/CC BY/CC BY-SA
  license metadata.
- Commons images are normalized to 1920×1080 stills and recorded with source,
  license, attribution, and rights-review status; existing render zoom/pan gives
  them subtle motion.
- Stock APIs now fall back to Commons on missing keys or failed stock calls; if
  no eligible photo is found, the scene uses a generated evidence card.
- Added mocked HTTP coverage for license filtering, metadata/image fetch and
  User-Agent headers, attribution persistence, API-failure fallback, and card
  fallback.
- Validation: `python -m pytest -q` passes 72 tests on Python 3.13 and
  `python -m unittest discover -s tests -q` passes 72 tests in the Python 3.12
  environment. Python compile and `git diff --check` pass; no live Wikimedia
  requests were made.

### 2026-12-21 — Creator dashboard refresh

- Refreshed dashboard copy and responsive layout for story discovery, queue,
  research/script review, recent jobs, and setup status.
- Added clearer next-action hints, local privacy messaging, optional-vs-required
  credential states, and a visible no-key Wikimedia Commons fallback status.
- Preserved existing dashboard actions and same-origin local-only behavior.
- Validation: `python -m pytest -q` passes 72 tests; dashboard assets and
  overview API return successfully, queue selection exposes the research action,
  desktop and mobile layouts are responsive, JavaScript syntax, Python compile,
  and `git diff --check` pass.

### 2026-12-21 — Grounding quota direct-source fallback

- When grounded research exhausts retries and configured models on 429 /
  `RESOURCE_EXHAUSTED`, log a warning and extract the topic's primary source with
  trafilatura before requesting a structured dossier from `gemini-2.5-flash`
  without Google Search.
- Enforce uncorroborated status and uncertainty flags for single-source claims,
  timeline entries, counter-arguments, and chart points. Citation checks remain
  limited to fetched source URLs; non-quota failures remain explicit.
- Updated README workflow notes and added regression coverage for quota fallback,
  no-tool structured generation, citation limits, and all evidence entry types.
- Validation: `python -m pytest -q` passes 72 tests with 1 skipped; `git diff
  --check` passes. No live Gemini calls were made.

### 2026-12-21 — Blocked-source research fallback

- Added browser-style `User-Agent`, `Accept`, and `Accept-Language` headers for
  urllib source reads, with a trafilatura fetch retry configured with the
  identifying User-Agent.
- When both fetch paths fail, direct-source research can use the RSS title and
  summary for a draft. Every evidence item is forced uncorroborated with the
  required manual-fact-check uncertainty flag; missing summaries still fail
  explicitly.
- Added mocked tests for request headers and HTTP 405 -> RSS summary fallback.
- Validation: focused research tests pass (13); `python -m pytest -q` passes
  74 tests with 1 skipped. `git diff --check` passes; no live Gemini requests
  were made.

### 2026-12-21 — Single-source script drafting

- Added `--allow-uncorroborated` for script generation while retaining the
  packaging guard for mixed dossiers by default. Dossiers with no corroborated
  evidence proceed automatically.
- Persisted `fact_check_required` and a review flag on script packages whenever
  dossier evidence is uncorroborated. The dashboard's draft action enables the
  override, labels single-source drafts, and displays a Gate 1 fact-check warning.
- Added generator, CLI, and dashboard regression tests.
- Validation: `python -m pytest -q` passes 79 tests with 1 skipped;
  dashboard JavaScript syntax and `git diff --check` pass. No live Gemini calls
  were made.

### 2026-12-21 — Sequential dashboard and video preview

- Split the dashboard into Discover, Research, Script, and Video tabs, with
  stage-specific queues and a shield-button connections popover.
- Added a Video-tab build job gated on `SCRIPT_APPROVED`; approval itself still
  does not render. Rendered MP4 and captions are previewable/downloadable from
  the dashboard using fixed local paths and HTTP byte-range delivery.
- Added tests for build gating, rendered media visibility, range requests, and
  serialization of nested output paths.
- Validation: `python -m pytest -q` passes 81 tests with 1 skipped;
  `node --check` and `git diff --check` pass. Local dashboard HTTP/API and
  tab/popover behavior were verified in the browser. No video build was
  triggered; the existing video #3 is `SCRIPT_APPROVED` and has no `final.mp4`.

### 2026-12-21 — First approved video rendered

- Confirmed the project `.venv` uses Python 3.12.10 and has Kokoro and
  soundfile installed. FFmpeg 9.1 was installed through WinGet; its `bin`
  directory was added to the process `PATH` used for rendering and the
  dashboard.
- Built approved video #3 with local Kokoro voice generation. The verified MP4
  is 1920×1080 H.264/AAC, 686 seconds long, with script-synced captions and
  three 1280×720 thumbnails; TTS usage was 10,450 characters.
- Wikimedia Commons did not return eligible images for several stock scenes,
  so those scenes used the local evidence-card fallback.
- Restarted the dashboard under the project `.venv`; its Video tab now previews
  and downloads the rendered MP4 and captions. The media endpoint returned HTTP
  206 for a byte-range playback request.
- No Gemini or paid TTS API calls were made. FFprobe and dashboard API checks
  verified the output and `RENDERED` state.

### 2026-12-21 — Preserve active video during dashboard polling

- Fixed video playback restarting when the four-second overview poll rebuilt an
  unchanged detail panel and replaced its `<video>` element.
- Dashboard detail rendering now skips DOM replacement when both the selected
  workflow step and video detail are unchanged.
- Validation: dashboard unit tests pass (10); JavaScript syntax and
  `git diff --check` pass. Browser playback advanced over 6.5 seconds across
  the refresh interval without resetting.

### 2026-12-22 — Improve video pacing and visual clarity

- Script generation now validates 3-8 word on-screen headlines and 2-4 word
  stock-search keywords, while its inline prompts request concise, conversational
  narration and a single natural caveat for uncorroborated evidence.
- Script packages persist one global Gate 1 fact-check warning instead of
  repeating uncertainty notes per scene and chart point.
- Fallback evidence cards display only the short headline and takeaway; stock
  searches use sanitized keywords. Charts label every value in bold and use
  larger, mobile-readable typography.
- FFmpeg zoompan now alternates zoom direction and crop focus every 10 seconds
  inside each scene without splitting or re-encoding its audio into separate
  chunks.
- Validation: full `python -m pytest -q` passes 86 tests (the FFmpeg synthetic
  encode smoke test ran with the installed FFmpeg on `PATH`); the Python 3.12
  `unittest` suite passes 86 tests. `git diff --check` passes. No live API
  requests or production video build were run.

### 2026-12-21 — Retry failed dashboard tasks

- Added a Retry task button to each retryable failed item in Recent activity.
- Added a same-origin `POST /api/jobs/<job-id>/retry` action that reuses the
  original task callable and parameters, creates a linked job attempt, and
  prevents retries of non-failed or already-retried attempts.
- Validation: `python -m pytest -q` passes 87 tests with the FFmpeg smoke test
  enabled; dashboard assets pass `node --check`; `git diff --check` passes.

### 2026-12-25 — Optional Remotion render engine

- Added `RENDER_ENGINE=ffmpeg|remotion` with FFmpeg as the default and documented
  optional `BG_MUSIC_PATH`; shell environment values continue to take precedence
  over `.env`.
- Added a Remotion/React/TypeScript documentary composition, local asset staging,
  SRT-frame parsing, timed scene manifest generation, animated chart rendering,
  caption overlays, crossfades, varied motion/layouts, and ducked optional music.
- Python continues to generate TTS and fetch/generate visual assets. Remotion
  mode skips static Matplotlib chart images and animates the script's chart data.
- Added manifest, engine selection, and mocked CLI dispatch tests. Installed
  Remotion dependencies inside `remotion/` and added `remotion/node_modules/`
  to the local ignore rules.
- Validation: `python -m pytest -q` passes 91 tests; TypeScript check,
  composition discovery, and `git diff --check` pass. A synthetic 10-second
  1920×1080/30fps MP4 rendered successfully on Windows using the downloaded
  Headless Shell. npm reported zero dependency vulnerabilities.
- Follow-up demo: rendered the first 10 seconds of existing video #3 to
  `data/runs/3/remotion_preview.mp4` from cached scene audio, captions, and its
  existing fallback visual. FFprobe verified H.264/AAC at 1920×1080/30fps and
  10.005 seconds; the original `final.mp4` and `RENDERED` database state were
  preserved. No new TTS or Gemini calls were made.
- Created a separate 36-second multi-scene Remotion demo at
  `data/runs/3/remotion_demo.mp4`, using cached audio from hook, callout,
  architecture, chart, and transfer scenes. Captions use short matching script
  excerpts; chart/architecture overlays explicitly retain the single-source
  verification caveat. FFprobe confirms H.264/AAC, 1920×1080, 30fps. The earlier
  chart preview, production render, and database state remain unchanged.
- Fixed the preview's duplicate/overlapping text by suppressing baked-in fallback
  cards in Remotion and removing visual-brief/narration fallbacks for on-screen
  copy. Hook cards now use a clean animated grid; charts reveal bars and rotate
  focus across data points. Re-rendered `remotion_preview.mp4` as a 10-second
  scene-6 chart demo with matching cached narration/captions. The original
  `final.mp4` remains unchanged and video #3 remains `RENDERED`.
- Validation: `python -m pytest -q` passes 92 tests (one FFmpeg smoke test is
  skipped because FFmpeg is not on PATH); Remotion composition discovery,
  Windows H.264/AAC preview render, 1920×1080/30fps/10.005-second probe, and
  `git diff --check` pass. No paid API calls were made.

### 2026-12-25 — Improve topic and Remotion quality

- Removed the arXiv AI RSS source so new ingestion focuses on the six benchmark
  channels, TechCrunch, Ars Technica, Hacker News, and SEC EDGAR. Existing
  database entries are not removed.
- Confirmed configured Gemini model IDs against Google's current model catalog
  and added regression coverage for supported IDs without changing model order.
- Tightened packaging/body prompts for a concrete first-15-second cold open,
  plain conversational language, and at most one spoken uncertainty caveat.
- Moved Remotion source attribution above captions, preserved non-percent chart
  units, balanced/wrapped chart axes for small and large datasets, and added an
  animated ambient backdrop when B-roll/callout assets are absent.
- Validation: `python -m pytest -q` passes 93 tests; `cd remotion; npx tsc
  --noEmit` and `git diff --check` pass. A 12-second Remotion smoke render
  verified a 10-point `$B` chart, visible wrapped labels, and ambient backdrops
  for asset-free callout/B-roll scenes. One existing pytest plugin deprecation
  warning remains.

### 2026-12-27 — Gate 2 upload preview

- YouTube accepted thumbnail 1 for the existing private video 7 after
  verification. No duplicate upload. Audience and description stayed unchanged.
- Gate 2 records audience and thumbnail choice. Local checks preview metadata
  and derive chapters from matching SRT cues. New packaging requests include
  an optional viewer-facing intro. Google Search 429 errors now advance
  through the four models once each. Other tasks retain their retry policy.
- Verified desktop and mobile Gate 2 controls, ten chapter starts on video 7,
  and the Python suite. No extra live Gemini generation was required.

### 2026-12-26 — Private end-to-end test for video 7

- Discovery succeeded. Search grounding exhausted all four model quotas and
  the direct-source fallback returned 503. A run-local recovery used three
  separately extracted articles, Gemini Flash Lite and editorial revisions.
  The normal validators and both human approvals ran. No global model settings
  changed. All five stock scenes used locally generated fallback cards.
- Kokoro and FFmpeg produced a 207-second video with 58 caption cues. The
  private upload succeeded. YouTube rejected custom thumbnails with HTTP
  403. Reconciled the existing upload in SQLite, attached English captions,
  verified the disclosure in the write response, and ran live analytics.
- Uploader now records the remote ID before attempting optional attachments,
  logs individual attachment failures, and avoids duplicate generated source
  lists. CLI prints the Studio link using just the video ID.

### 2026-12-26 — Local Gemini accounting and backups

- SQLite records attempts across scoring, research and both script passes.
  Settings controls a shared daily cap. Blank is unlimited and zero pauses.
  Retry and fallback attempts consume slots. Optional per-model INR estimates
  are documented in README. No live Gemini calls were needed for validation.
- The dashboard checks at startup and hourly for a local daily SQLite backup.
  Verified the first automatic snapshot, manual backup separation, desktop
  and mobile layouts, and 119 Python tests. Media is excluded.

### 2026-12-26 — YouTube OAuth setup

- Installed the existing youtube extra in the project .venv. Added
  `youtube-connect` to verify channel identity with a read-only first grant.
  Captioned uploads request youtube.force-ssl. Token writes are atomic.
- 113 Python tests passed, including mocked consent and channel checks.
  Live read-only authorization verified for StoryFoundry via channels.list
  and an Analytics reports.query using the saved token. Both credential
  files are Git-ignored. Publishing permissions have not been requested.
  Dashboard checks file presence only.

### 2026-12-26 — Dashboard settings

- Open `/#settings` for on-demand local configuration, tooling and storage
  checks. OAuth file presence uses the same paths as the uploader. No external
  API calls or credential values are needed.
- Manual backups use SQLite's online backup API and quick_check before saving
  beside the database under `backups/`. Tested the first backup in Chrome,
  desktop and mobile layouts, and 111 passing Python tests.

### 2026-12-26 — Local quality previews on feature/video_quality

- Added `preview-scene` for one approved scene with matching cached audio.
  Outputs are isolated under the run's `previews/` folder. Short previews
  recalculate timing and omit optional background music.
- Replaced the earlier 12-second timing with balanced intervals. Each scene
  reuses one locally illustrated cutaway. Thumbnail artwork uses the overlay
  text without internal production directions. Future drafts get spoken
  rhythm guidance and a reminder to preserve units.
- Verified video 4 scene 4 using both engines, 16 seconds each, H.264/AAC
  1080p30. The first sample thumbnail corrects the percentage-point unit in
  the preview only. 109 tests passed and TypeScript passed.

### 12-second visual beats (historical)

- Added Remotion manifest visual beats capped at 12 seconds nominal duration.
  Beat transitions overlap by 12 frames, so the longest beat is 12.4 seconds;
  layout and zoom direction alternate while audio stays on the original scene
  and is never duplicated.
- Hook and callout layouts now respond to beat layout changes. Ken Burns motion
  scales with beat length; FFmpeg changes zoom direction and crop focus every
  12 seconds without splitting audio.
- Validation: `python -m pytest -q` passes 94 tests; Remotion TypeScript check
  and `git diff --check` pass. One existing pytest plugin deprecation warning
  remains. No production video was rebuilt.

## Next small steps

1. Human-review video #3's narration, captions, thumbnails, and asset rights
   before considering any scheduling or publication.
2. Research and draft another queued topic when Gemini capacity is available;
   review its dossier and citations before approval.

### 2026-12-26 — Gemini unavailable-model failover

- A live script draft reached Gemini but failed with `503 UNAVAILABLE` during
  high demand. The configured four-model script chain did not help because the
  shared fallback code previously advanced only for 429 / `RESOURCE_EXHAUSTED`.
- Added one retry for 503 / `UNAVAILABLE`, then advance to the next configured
  model. Existing three-retry rate-limit handling remains unchanged; other API
  errors such as invalid schemas still fail immediately.
- Added regression coverage for retrying and switching models after 503.
- Validation: focused Gemini fallback tests pass; `git diff --check` passes.

### 2026-12-26 — Dashboard activity progress

- Added progress and current-stage fields to background jobs. The Recent
  activity cards show workflow phases around existing research, draft, and
  ingestion operations, and per-scene progress for visuals, TTS audio, and
  FFmpeg video builds. No extra Gemini calls are used for progress.
- Added a regression test proving progress updates remain visible while a job is
  running and complete at 100 percent when it succeeds.
- Validation: focused dashboard tests pass; `git diff --check` passes.

### 2026-12-26 — Small script shortfall review

- Relaxed script length validation by 10 words (minimum 1,290) so a 1,290-1,299
  word result is saved as `PACKAGED` with a clear Gate 1 review note. Larger
  shortfalls and scripts over 1,600 words remain validation errors.
- No extra Gemini request is made to pad a short draft; Gate 1 approval is the
  human decision to accept the final script as written.

### 2026-12-26 — Remove script word-count gate

- Removed the hard narration word-count minimum and maximum. Any non-empty
  narration that passes scene, citation, and visual-ratio checks can be saved
  for Gate 1; the human reviewer sees the actual word count and decides whether
  to approve it.
- Updated the short-script regression case to verify a 1,154-word draft saves
  without a word-count warning or another Gemini request.
