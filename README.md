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
unavailable, it fills the requested limit from other eligible candidates when
possible and reports that the target mix could not be met.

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
native Google Search grounding once, retries 429 rate-limit responses with
bounded exponential backoff, extracts the original and top grounded pages with
trafilatura, validates the structured result locally with Pydantic, stores
`data/runs/<video-id>/dossier.json`, and advances the video to `RESEARCHED`.
Model chains are ordered in `config/niche_config.yaml`. Topic scoring starts with
the high-throughput `gemini-3.5-flash-lite`; grounded research starts with the
stronger `gemini-3.8-flash`. On 429 / `RESOURCE_EXHAUSTED`, the client retries
with bounded backoff, then advances through the remaining configured models.
Other API errors do not trigger failover. Google Search grounding may have
separate quotas or billing from model RPM/RPD limits.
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
