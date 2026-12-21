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
- Packaging-first, dossier-grounded script drafts with claim-linked scenes.
- A CLI and local browser dashboard for topic submission, workflow actions, and
  dossier/script review.
- A local test suite using Python's standard library.

TTS, media production, uploads, and analytics are not implemented yet. Research
dossiers and script packages still require human review before any paid
production. Do not put API keys, OAuth tokens, or generated media in Git.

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
Script generation uses its own configured chain with the same failover policy.
Other API errors do not trigger failover. Google Search grounding may have
separate quotas or billing from model RPM/RPD limits.
API-backed scoring and research can incur usage charges. Claims carry source
URLs, corroboration status, and uncertainty flags; model output is not a
substitute for editorial verification.

## Generate a script draft

```powershell
python -m yt_tier1_engine draft --video-id 1
```

`draft` requires a saved `RESEARCHED` dossier and `GEMINI_API_KEY`. It runs a
packaging pass first (three title options, three thumbnail concepts, and a
75–90-word hook), then a body pass for a 1,300–1,600-word script. Scene claim
references and source URLs are derived from the dossier; chart specifications
are copied from its verified datasets. The format rotates among case-study,
chronological, and comparison styles. Optional `data/weekly_feedback.md` informs
future drafts.

The output is `data/runs/<video-id>/script.json`; the database advances to
`PACKAGED`, not `SCRIPT_APPROVED`. Review and approve it in the local dashboard
before any future rendering workflow. This command does not start TTS or rendering.

## Local dashboard

```powershell
python -m yt_tier1_engine dashboard
```

Open the printed `127.0.0.1` address in your browser. The dashboard shows pipeline
counts, credentials as configured/not configured (never their values), queued
and completed local jobs, and topic details. Add a source manually or run
automated discovery, review grounded dossiers and script packages, and approve a
packaged script after human review. Research and script generation run as
background jobs so the page remains responsive. Approval only advances the
workflow to `SCRIPT_APPROVED`; it does not start rendering or publishing.

The server binds only to loopback, uses same-origin checks for write requests,
and does not enable CORS. Use `--port` to select another local port, or
`--database`, `--config`, and `--output-dir` before the `dashboard` subcommand to
choose local data paths.

## Initial development order

1. Validate ingestion and grounded research when project quotas are available.
2. Review a dossier and a generated script package for quality.
3. Implement TTS, rendering, and quality checks behind the dashboard's approval
   gate.
4. Produce and review one complete local video before automating uploads.

The channel focus and publishing assumptions in `config/niche_config.yaml` are
starting hypotheses, not guarantees of audience reach, monetization, or revenue.
