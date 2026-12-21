# YouTube Tier-1 Engine

A semi-automated workflow for producing researched, original long-form technology
and corporate case-study videos. Human review remains mandatory before rendering
and before any video is scheduled for publication.

## MVP scope

The initial foundation includes:

- A Python package and SQLite-backed video state machine.
- A configurable niche profile.
- Topic ingestion from configured YouTube benchmarks and free feeds.
- Gemini-grounded research with source-linked, Pydantic-validated dossiers.
- A CLI for one-topic research runs and queue inspection.
- A local test suite using Python's standard library.

Script generation, media production, uploads, and analytics are not implemented
yet. Dossiers require human review. Do not put API keys, OAuth tokens, or generated
media in Git.

## Setup

Requires Python 3.11 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m unittest discover -s tests -v
```

The SQLite database is created on demand at `data/pipeline.db`. Keep local
credentials and generated data out of Git.

## Ingest topics

```powershell
python -m yt_tier1_engine ingest --limit 10
python -m yt_tier1_engine queue
```

The CLI loads a project `.env` file automatically (process environment variables
take precedence). Configure `GEMINI_API_KEY` and `YOUTUBE_API_KEY` there or in the
process environment.
Benchmark-channel ingestion uses the YouTube Data API; feed ingestion can still
run without a YouTube key. SEC requests require an identifying `SEC_USER_AGENT`
contact string. Gemini scores candidates 1–10. Ingestion avoids duplicate source
URLs and targets the configured evergreen/trending ratio; if one type is
unavailable, it queues fewer items and reports a warning instead of silently
breaking the target mix.

## Run grounded research

```powershell
$env:GEMINI_API_KEY = "your-key"
python -m yt_tier1_engine ingest --limit 5
python -m yt_tier1_engine queue
python -m yt_tier1_engine research
```

Set `YOUTUBE_API_KEY` to include benchmark mining. Set `SEC_USER_AGENT` to an
identifying contact string for SEC requests. Ingestion also uses configured free
feeds, scores candidates with Gemini, and prints the IDs of queued videos.

The `research` command is the one-video live test: it selects the highest-scored
`DISCOVERED` topic (or accepts an explicit `--video-id`) and calls Gemini with
native Google Search grounding, extracts selected grounded pages with trafilatura,
validates the structured result with Pydantic, stores
`data/runs/<video-id>/dossier.json`, and advances the video to `RESEARCHED`.
API-backed scoring and research can incur usage charges. Claims carry source
URLs, corroboration status, and uncertainty flags; model output is not a
substitute for editorial verification.

## Initial development order

1. Validate ingestion on configured feeds and benchmark channels.
2. Research one `DISCOVERED` topic and review its dossier and citations.
3. Build script generation from the reviewed dossier.
4. Add a pre-TTS human approval step.
5. Produce and review one complete local video before automating uploads.

The channel focus and publishing assumptions in `config/niche_config.yaml` are
starting hypotheses, not guarantees of audience reach, monetization, or revenue.
