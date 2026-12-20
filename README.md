# YouTube Tier-1 Engine

A semi-automated workflow for producing researched, original long-form technology
and corporate case-study videos. Human review remains mandatory before rendering
and before any video is scheduled for publication.

## MVP scope

The initial foundation includes:

- A Python package and SQLite-backed video state machine.
- A configurable niche profile.
- A local test suite using Python's standard library.

Topic discovery, research, script generation, media production, uploads, and
analytics are not implemented yet. Do not put API keys, OAuth tokens, or generated
media in Git.

## Setup

Requires Python 3.11 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m unittest discover -s tests -v
```

The SQLite database is created on demand at `data/pipeline.db` by the database
module. Generated data and local credentials are ignored by Git.

## Initial development order

1. Validate this foundation and agree on the first video/topic.
2. Build the manual topic-to-research-to-script path.
3. Add a pre-TTS human approval step.
4. Produce and review one complete local video before automating uploads.

The channel focus and publishing assumptions in `config/niche_config.yaml` are
starting hypotheses, not guarantees of audience reach, monetization, or revenue.
