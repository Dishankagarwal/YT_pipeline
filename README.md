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
- Approved-script media assembly with scene-level TTS, licensed stock assets,
  generated evidence visuals, captions, and thumbnails.
- A CLI and local browser dashboard for topic submission, workflow actions, and
  dossier/script review.
- A local test suite with mocked APIs and no live service calls.

The CLI supports Gate 2 approval, private or unlisted uploads, and analytics feedback.
Research dossiers and script packages still require human review before any paid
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
The configured sources are the six benchmark channels, TechCrunch, Ars Technica,
Hacker News, and SEC EDGAR; academic arXiv feed ingestion is disabled. This
affects new ingestion only—older arXiv topics already in `data/pipeline.db`
remain queued and may still be selected for research.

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
`DISCOVERED` topic (or accepts an explicit `--video-id`) and first tries Gemini
with native Google Search grounding. With multiple research models, each 429
switches to the next model after one second. A single model gets one retry.
If grounding exhausts all models on 429 or 503, it fetches the topic's primary source
with browser request headers and trafilatura, then uses `models.direct_research` for a
source-only dossier without Google Search. If the primary URL is blocked, the
RSS title and summary can still produce a clearly labeled summary-only draft;
every evidence item is marked uncorroborated and requires manual fact-checking.
It validates the structured result locally with Pydantic, stores
`data/runs/<video-id>/dossier.json`, and advances the video to `RESEARCHED`.
Model chains are ordered in `config/niche_config.yaml`. Topic scoring starts with
the high-throughput `gemini-3.5-flash-lite`; grounded research starts with the
stronger `gemini-3.8-flash`. For calls without Search, the client retries 429 errors
with bounded backoff, then advances through the remaining configured models.
Script generation uses its own configured chain with the same failover policy.
Other API errors do not trigger the direct-source fallback. Google Search
grounding may have separate quotas or billing from model RPM/RPD limits.
API-backed scoring and research can incur usage charges. Claims carry source
URLs, corroboration status, and uncertainty flags; model output is not a
substitute for editorial verification.

## Prepare for Gate 1

Select a story under Discover and click **Prepare for Gate 1**, or run

```powershell
python -m yt_tier1_engine prepare --video-id 1
```

This runs research, drafting and source review, then stops for human approval.
It allows single-source drafts and keeps their warnings. Retry with the same ID
to resume from saved research. SQLite checkpoints reuse validated packaging,
body and review responses when the prompt, schema and model settings match.

With saved article excerpts the reviewer uses at most one extra Gemini request
per attempt. It receives the excerpts and script, checks packaging and scenes,
and suggests corrections. Local checks flag missing quotes and mismatched
figures. Matching text does not guarantee a correct interpretation. Open
**Review script** to inspect flags and citations before approving.
Older dossiers without excerpts, summary-only drafts and reviewer failures
require manual verification. Set `models.reviewer` to `null` in
`config/niche_config.yaml` to skip the extra request.

## Generate a script draft

```powershell
python -m yt_tier1_engine draft --video-id 1
python -m yt_tier1_engine draft --video-id 1 --allow-uncorroborated
```

`draft` requires a saved `RESEARCHED` dossier and `GEMINI_API_KEY`. It runs a
packaging pass first (three title options, three thumbnail concepts, and a
75–90-word hook), then a body pass targeting 1,300–1,600 words. Word count is
informational and shown during Gate 1 review; any non-empty narration can be
approved by a human if its script checks pass. Scene claim
references and source URLs are derived from the dossier; chart specifications
are copied from its verified datasets. The format rotates among case-study,
chronological, and comparison styles. Optional `data/weekly_feedback.md` informs
future drafts.

The output is `data/runs/<video-id>/script.json`; the database advances to
`PACKAGED`, not `SCRIPT_APPROVED`. Review and approve it in the local dashboard
before any future rendering workflow. This command does not start TTS or rendering.
If the dossier has some corroborated facts, uncorroborated facts in packaging
require `--allow-uncorroborated`. A dossier with no corroborated facts may
proceed automatically, but the saved package sets `fact_check_required` and
adds a Gate 1 review warning. The dashboard enables this option with a visible
single-source warning; fact-check the script before approval.

## Review a rendered video

Under **Video**, select a rendered item. Review the video, upload text,
citations and thumbnail options. Choose the intended audience and disclosure
for that specific video. Approval records the choices without uploading.
The following example is for a general-audience video with synthetic content.

```powershell
python -m yt_tier1_engine approve-video --video-id $videoId --made-for-kids no --synthetic-disclosure yes --thumbnail 2
python -m yt_tier1_engine upload --video-id $videoId --privacy private --dry-run
```

Existing CLI workflows can omit the audience flag to leave the designation
unset. Without a thumbnail selection the first available thumbnail is used.
The uploader adds chapters when caption text matches the script and supports
at least three chapters of ten seconds or more, starting at 00:00. Review
the preview before upload. Local checks cannot confirm channel eligibility.

## Connect a YouTube channel

Enable YouTube Data API v3 and YouTube Analytics API in the same Google
Cloud project. Configure Google Auth Platform and add your account as a
test user if the app is external and in testing. Create a Desktop app OAuth
client and save the downloaded JSON as `data/youtube_client_secrets.json`.
Keep the file private. From the project root on Windows, run

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[youtube]"
.\.venv\Scripts\python.exe -m yt_tier1_engine youtube-connect
```

Choose the account for your channel in the browser. The first connection
requests read-only YouTube and Analytics access. Check the channel name and
ID printed in the terminal. The command does not upload or change video
state. The token is saved locally in `data/youtube_token.json`. Override the
two locations with `YOUTUBE_CLIENT_SECRETS_PATH` and `YOUTUBE_TOKEN_PATH`.
Keep them separate and outside version control.

Live uploads request additional consent when needed. Caption insertion
requires the broader `youtube.force-ssl` scope. Dry runs skip authorization.
See [Google's Python quickstart](https://developers.google.com/youtube/v3/quickstart/python)
and [caption permissions](https://developers.google.com/youtube/v3/docs/captions/insert).

## Weekly YouTube feedback

Preview the report offline with fictional metrics in a separate file.

```powershell
python -m yt_tier1_engine analytics --days 28 --dry-run --output data/weekly_feedback.sample.md
```

For live reports, enable the YouTube Analytics API and YouTube Data API v3
in the OAuth project. Use the uploader's local desktop client and token paths
(`YOUTUBE_CLIENT_SECRETS_PATH` and `YOUTUBE_TOKEN_PATH`). The first analytics
request may prompt for YouTube and Analytics read access.

```powershell
python -m pip install -e ".[youtube]"
python -m yt_tier1_engine analytics --days 28
```

The report covers the requested calendar days through yesterday for SQLite
videos marked `UPLOADED`. It ranks average percentage viewed and identifies
the largest drop between reported retention points. Both modes replace the
chosen output file (default `data/weekly_feedback.md`). Script generation
ignores sample reports. Reporting leaves the videos available for future runs.

## Local dashboard

```powershell
python -m yt_tier1_engine dashboard
```

Open the printed `127.0.0.1` address in your browser. The responsive creator
dashboard separates the workflow into Discover, Research, Script, and Video
tabs. The shield button opens connection readiness and the selected voice
provider; it shows only whether credentials are configured, never their values.
Research, script generation, and approved-video builds run as background jobs.
Review the dossier and script before approval; approval only advances to
`SCRIPT_APPROVED`. Rendering is a separate action on the Video tab, and the
resulting local MP4 and captions can be previewed or downloaded there.

Open **Settings** at `http://127.0.0.1:8765/#settings` for local tool,
credential presence and storage checks. Restart the server after editing
`.env`. Diagnostics do not authenticate with providers. **Back up database**
saves a verified SQLite snapshot to `backups/` beside the database. Copy
snapshots to separate storage to protect against drive failure. Back up
media and configuration separately.

While the dashboard runs, it checks at startup and hourly for today's
local SQLite snapshot. The first check each day creates a verified
`backups/daily-<database filename>-YYYY-MM-DD.sqlite3` beside the database.
Manual snapshots are independent. No copies are automatically deleted.

### Gemini usage and request limits

In **Settings → Gemini usage**, save a daily request limit shared by the
dashboard and CLI using this database. Blank means unlimited (default).
Zero pauses new Gemini requests. The count resets at local midnight.
Each scoring, research and drafting attempt reserves a slot before network
access. Failures, retries and model switches consume slots. A crash can
leave an interrupted reservation counted for the rest of the day.

Open Settings or run diagnostics to refresh today's breakdown and monthly
totals. Tracking starts with this version. The usage table stores counts
and task identifiers without prompts, responses or API keys. Token totals
cover only calls with usage metadata. This local cap does not control
other applications or Google billing.

Optional: define `GEMINI_RATES_INR` in the environment as a JSON object
mapping each exact model ID to a pair of input and output prices in INR
per million tokens. For example, the fictional rate entry
`{"example-model":[10,20]}` means ₹10 per million prompt tokens and ₹20
per million remaining tokens. Rates apply when requests complete. The
dashboard leaves today's estimate unavailable if any attempt lacks rates
or metadata. Estimates exclude search fees, cache discounts and pricing tiers.

The server binds only to loopback, uses same-origin checks for write requests,
and does not enable CORS. Use `--port` to select another local port, or
`--database`, `--config`, and `--output-dir` before the `dashboard` subcommand to
choose local data paths.

## Build an approved video

Install FFmpeg and ffprobe on `PATH` with H.264 (`libx264`) and MP3 (`libmp3lame`)
support. Python dependencies include Matplotlib and Pillow for generated visuals.
Pexels/Pixabay keys are optional: the builder first tries configured stock video
providers, then searches Wikimedia Commons for eligible landscape photos with
commercially usable attribution licenses. If neither source yields a suitable
asset, it generates a styled evidence card and continues. Review recorded
attribution and license terms before publishing. Configure `.env` as needed:

```text
RENDER_ENGINE=ffmpeg
BG_MUSIC_PATH=
TTS_PROVIDER=kokoro
KOKORO_LANG=a
KOKORO_VOICE=af_heart
ELEVENLABS_API_KEY=
ELEVENLABS_VOICE_ID=
CARTESIA_API_KEY=
CARTESIA_VOICE_ID=
PEXELS_API_KEY=
PIXABAY_API_KEY=
```

`TTS_PROVIDER` accepts `mock`, `kokoro`, `elevenlabs`, or `cartesia` and defaults
to `mock` when unset to avoid unexpected generation. Mock creates silent scene
MP3s for assembly testing; it is not publishable narration. Kokoro runs locally
without a voice API key. Install the optional dependencies with:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
python -m pip install -e ".[kokoro]"
```

The Kokoro extra installs PyTorch and model dependencies, so it is a sizeable
download. The currently published Kokoro/Misaki packages require Python 3.12 or
older, so use the Python 3.12 virtual environment above if your system Python is
3.13. PyTorch is capped below 2.16 because the current English phonemizer
dependencies still use `torch.jit.script`. Its first run downloads model weights
and may take time; the 82M model is Apache-2.0 licensed upstream. The default
`KOKORO_LANG=a` and
`KOKORO_VOICE=af_heart` select American English. For British English, use
`KOKORO_LANG=b` and a compatible British voice such as `bf_emma`. Install
eSpeak-NG on Windows for English out-of-domain phonemization fallback (see the
[Kokoro Windows installation instructions](https://github.com/hexgrad/kokoro#windows-installation)).
Kokoro voice generation itself has no per-request API charge, but other workflow
services such as Gemini may still incur costs; a free voice does not make the
entire production pipeline cost-free. For paid providers, set their API key and
voice ID, then explicitly select that provider.

`RENDER_ENGINE` accepts `ffmpeg` (default) or `remotion`; shell variables take
precedence over the root `.env` file. The Remotion option keeps Python in charge
of research, script preparation, audio, and visual assets, then renders those
assets with the local Remotion/React composition:

```powershell
cd remotion
npm install
cd ..
$env:RENDER_ENGINE = "remotion"
python -m yt_tier1_engine build --video-id 1
```

For a fresh Remotion run, ingest and queue candidates, research and draft one
video ID, review and approve its script in the dashboard, then build it:

```powershell
$env:RENDER_ENGINE = "remotion"
python -m yt_tier1_engine ingest --limit 10
python -m yt_tier1_engine queue
$videoId = 1 # Replace with the selected ID from the queue.
python -m yt_tier1_engine research --video-id $videoId
python -m yt_tier1_engine draft --video-id $videoId
# Review and approve Gate 1 in the dashboard before rendering.
python -m yt_tier1_engine build --video-id $videoId
```

The Remotion project renders a 1920×1080, 30-fps MP4 with animated dossier
charts, scene transitions, Ken Burns motion, and SRT-synced captions. Long
scenes use the same narration throughout. Both engines alternate the main
visual and a locally illustrated takeaway every 5–8 seconds in scenes lasting
at least 10 seconds. The images overlap for a 0.4-second dissolve. FFmpeg
remains the default.

To preview a single scene with cached narration and local visuals, run

```powershell
python -m yt_tier1_engine preview-scene --video-id 4 --scene-id 4 --seconds 16 --engine remotion
```

Use `--engine ffmpeg` for the default renderer. Omit `--seconds` for the
entire scene. A shortened preview redistributes visual changes across the
requested duration. Preview files go under
`data/runs/<video-id>/previews/<engine>_<scene-id>/`. Repeating the command
replaces the preview. It leaves the final video and approval status intact
and requires no Gemini or speech generation calls.

Existing rendered videos are not modified by this setting. Set
`BG_MUSIC_PATH` to an owned or properly licensed local music file to add a quiet
music bed that is reduced while narration plays. Node.js 20+ and a working
Chromium installation are needed for Remotion; on first use, if Remotion reports
that its browser is missing, run
`cd remotion; npx remotion browser ensure` and retry. The default FFmpeg path is
unchanged.

Approve a packaged script in the dashboard, then run:

```powershell
python -m yt_tier1_engine build --video-id 1
```

This writes `data/runs/<id>/final.mp4` (1920×1080, 30 fps, H.264 CRF 20 with
AAC 192 kb/s), one cached `audio/scene_<id>.mp3` per scene, `captions.srt`, and
three distinct 1280×720 PNG thumbnails. Default captions are script-synced to
the generated scene audio durations. Optional transcription can use
faster-whisper:

```powershell
python -m pip install -e ".[whisper]"
python -m yt_tier1_engine build --video-id 1 --whisper-captions
```

The first faster-whisper run may download a model. Stock clips are selected at
landscape 1080p or higher; photos from Wikimedia Commons must be landscape and
at least 1280 pixels wide. Source, license, attribution, and commercial-use
status are recorded in SQLite `asset_licenses`. `commercial_ok` reflects the
identified license only—review the source and license conditions before
publishing. The video advances to `RENDERED` only after the MP4 streams,
captions, and all thumbnails pass verification.

## Initial development order

1. Validate ingestion and grounded research when project quotas are available.
2. Review a dossier and a generated script package for quality.
3. Build and review one complete video behind the script-approval gate.
4. Implement automated quality checks before considering uploads.

The channel focus and publishing assumptions in `config/niche_config.yaml` are
starting hypotheses, not guarantees of audience reach, monetization, or revenue.
