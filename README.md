# Cariboo Signals — Podcast Generator

AI-generated daily podcast about technology and society in rural BC. Two hosts (Riley and Casey) discuss curated news and a themed deep dive, assembled from the [Super RSS Feed](https://github.com/zirnhelt/super-rss-feed) system.

**Live:** [https://podcast.cariboosignals.ca/](https://podcast.cariboosignals.ca/) · **Feed:** [podcast-feed.xml](https://podcast.cariboosignals.ca/podcast-feed.xml)

**In short:** a GitHub Actions pipeline, kicked off each morning by a Cloudflare Worker, curates a news roundup, writes a two-host script with Claude, renders it with Google Chirp 3 HD, and publishes the audio to R2 and the site to GitHub Pages.

---

## The Show

### Cariboo Signals (Daily)

Riley and Casey cover a news roundup and one themed deep dive every day. The week runs on seven themes (see [Themes](#themes)), and each theme has its own deep-dive lens and, where one applies, a multi-week focus.

Episodes are produced by the `daily-podcast.yml` workflow. The schedule is covered in [How It Works](#how-it-works).

---

## How It Works

### Schedule

The episode is started by a Cloudflare Worker in `cloudflare/scheduler/`, which dispatches the workflow on a ladder of times (1:05, 2:05 and 3:05 AM Pacific). A GitHub cron at 4:05 AM Pacific is the backstop for the Worker being down. Each run checks whether today's episode is already in the feed and exits if it is, so extra triggers are harmless. The show must land before the 6:30 AM Pacific listener wakeup.

### Pipeline

```
super-rss-feed (scored articles, per-day themed feed)
        │
        ▼
  Dedup against the last 7 days of citations (dedup_articles.py)
  Cohere (on by default): embedding dedup + same-story clustering
        │
        ▼
  Super-cycle routing, roundup selection, deep-dive selection
  Cohere Rerank orders deep-dive candidates by theme relevance
        │
        ▼
  Claude storyboards the roundup and deep dive (planning, not writing)
        │
        ▼
  Claude writes the two-host script to that storyboard
        │
        ▼
  Polish and fact-check pass (Claude; Opus escalation for thin sourcing)
        │
        ▼
  Google Chirp 3 HD renders each speaker turn (Kokoro, on the runner, if Chirp fails)
        │
        ▼
  pydub assembles audio:
  cold open → intro → welcome → interval → news roundup → interval → deep dive → outro
        │
        ▼
  Transcript, RSS entry, citations JSON, memory files
  → commit to main, deploy site to gh-pages, upload audio to R2, YouTube (if configured)
```

### Stages

Each stage can run on its own, and the workflow commits between them, because they fail differently: the script stage is where the API spend is, render is where the runner can die, and publish fails on credentials or network.

| Stage | What it does |
|---|---|
| `script` | Curate, storyboard, write, polish; save the script file. Spends API money. |
| `render` | TTS and audio assembly |
| `publish` | Transcript, RSS, `index.html`, R2 sync |
| `recover` | Re-render the last 3 days' episodes that have a script but no audio |
| `audio` | `recover` + `render` + `publish` (kept for back-compat) |
| `all` | Everything, in order. **This is the default and it publishes.** |

Values that must cross from the script stage to later stages travel in the script file's `#` header (`# Theme:`, `# Brave:`, `# Weather:`, `# Anchor:`).

### Exit codes

| Code | Meaning | Outcome |
|---|---|---|
| 75 | Anthropic usage limit reached; skip the day | Skipped as a warning (lifts itself) |
| 76 | Upstream feed gave nothing usable; skip the day | Skipped as a warning |
| 77 | Render failed; no audio | Run fails |
| 78 | Audio is safe, but a publish surface failed | Degraded |
| 79 | A provider is out of credits | Run fails (needs a human to top up) |

### Cohere Enrichment

Three pipeline stages use Cohere by default. Set the repository variable `USE_COHERE` to `0` to turn it off without a commit. Every public function returns `None` on failure or when disabled, and callers fall back automatically.

| Stage | What Cohere does | Fallback |
|---|---|---|
| Evolving-story detection | Embeds title+summary pairs, flags semantically similar past episodes | Trigram/Levenshtein string matching |
| Intra-batch dedup | Clusters same-story articles by embedding similarity, suppresses lower-scoring copies | Exact-title and URL matching |
| Deep-dive selection | Reranks theme candidates with `rerank-english-v3.0` | Keyword frequency sort |

**Why Cohere and not OpenAI embeddings?**

- **Purpose-fit.** `embed-english-v3.0` is built for retrieval and similarity; for clustering same-story articles it gives tighter groups than a general-purpose model.
- **Rerank is a first-class API.** Getting the same result from OpenAI takes two round-trips and a hand-rolled sort. Cohere's rerank returns calibrated relevance scores in one call.
- **Cost.** At 200–400 articles a day, embed plus rerank is well under $0.01/day.

Thresholds are tunable without code changes:

| Env var | Default | Controls |
|---|---|---|
| `COHERE_DEDUP_THRESHOLD` | `0.88` | Minimum cosine similarity to flag a past-episode match |
| `COHERE_CLUSTER_THRESHOLD` | `0.85` | Minimum cosine similarity to merge two articles into one cluster |

---

## Dependencies

The generator reads from the sibling [super-rss-feed](https://github.com/zirnhelt/super-rss-feed) repo at runtime:

- **Day-specific feed:** `feed-podcast-{dayname}.json` — pre-scored, theme-sorted articles for that weekday.
- **Fallbacks, in order:** `scored_articles_cache.json` (article scores), then the category feeds `feed-{local,ai-tech,climate,homelab,news,science,scifi}.json`.

If the feed is missing or empty, the run exits with code 76 and is skipped as a warning. See [SIBLING_REPOS.md](SIBLING_REPOS.md) for coordinating changes across both repos.

---

## Setup

### 1. Fork and clone

```bash
git clone git@github.com:zirnhelt/curated-podcast-generator.git
cd curated-podcast-generator
```

### 2. Add secrets

Go to **Settings → Secrets and variables → Actions**.

**Required**

| Secret | Value |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key (script, storyboard, polish, fact-check) |
| `GEMINI_TTS_CLOUD_SA_KEY` | Google Cloud service-account key with the Text-to-Speech API enabled (the nightly voices) |
| `OPENAI_API_KEY` | OpenAI API key (the listening check and the outside grader; no voices) |

**Optional — research and enrichment**

| Secret | Value |
|---|---|
| `BRAVE_SEARCH_API_KEY` | Brave Search key — the agentic research and fact-check loop |
| `BRAVE_ANSWERS_API_KEY` | Brave **Answers** token. Brave keys are scoped per plan, so Answers needs its own. Falls back to `BRAVE_SEARCH_API_KEY`; a 401/403 means it is unset or scoped to Search |
| `BRAVE_ANSWERS_FALLBACK_API_KEY` | A second Answers plan, used only after the first returns 402 |
| `KAGI_API_KEY` | Kagi Extract reads thin roundup stories' own pages before the Brave title search. Absent, that step is skipped |
| `COHERE_API_KEY` | Enables the Cohere enrichment above (on by default once the key is present) |
| `NATIVE_LAND_API_KEY` | Territory confirmation for on-air nation names. Absent, the check runs without a key and a refusal is logged, not fatal |

**Optional — Cloudflare R2 audio hosting**

| Secret | Value |
|---|---|
| `CF_ACCOUNT_ID` | Cloudflare account ID |
| `R2_ACCESS_KEY_ID` | R2 access key |
| `R2_SECRET_ACCESS_KEY` | R2 secret key |

**Scheduler**

| Secret | Value |
|---|---|
| `SCHEDULER_GITHUB_TOKEN` | Used by the scheduler deploy workflow (see `cloudflare/scheduler/README.md`) |

**Optional — YouTube video upload** (see below)

| Secret | Value |
|---|---|
| `YT_CLIENT_ID` | Google OAuth desktop-app client ID |
| `YT_CLIENT_SECRET` | Google OAuth client secret |
| `YT_REFRESH_TOKEN` | Refresh token from `scripts/youtube_oauth_setup.py` |

The other `GEMINI_*` secrets and variables in the workflow belong to the parked Gemini TTS path (see `docs/decisions/gemini-tts.md`). Google Chirp 3 HD is the nightly provider (`docs/decisions/chirp-tts.md`).

### Repository variables

Under the **Variables** tab, not Secrets. Each is inert when unset.

| Variable | Value |
|---|---|
| `CLAUDE_SONNET_MODEL` | Model for every Sonnet role. Unset means `claude-haiku-5-5` |
| `CLAUDE_HAIKU_MODEL` | Model for every Haiku role. Unset means `claude-haiku-5-5` |
| `CLAUDE_SCRIPT_MODEL` | Script writer alone. Unset means the script writer's default (Haiku 5.5) |
| `CLAUDE_STORYBOARD_MODEL` | Storyboard alone. The daily workflow defaults it to `claude-sonnet-5-5` |
| `CLAUDE_POLISH_MODEL` | Polish and fact-check alone. Opus escalation still overrides it |
| `CLAUDE_REVIEW_MODEL` | Weekly script reviewer alone. Set a fixed model so grades stay comparable |
| `USE_COHERE` | `0` turns Cohere off |

Per-role model routing and the escalation rules are in [`.claude/rules/api-cost.md`](.claude/rules/api-cost.md).

### 3. Enable GitHub Pages

**Settings → Pages → Source:** Deploy from branch `gh-pages`, root `/`

### 4. Run it

The workflow runs on its schedule. To run it by hand: **Actions → Daily Podcast Generation → Run workflow**. The `force` input regenerates an episode that already exists.

**YouTube video (optional).** Every run renders a slide-based MP4 (section slides synced to the audio, speaker badges, waveform). With the `YT_*` secrets unset, the run is in *test mode*: the MP4 is attached to the workflow run as the `episode-video` artifact (3-day retention) and nothing is uploaded. To go live:

1. Create a Google Cloud project and enable **YouTube Data API v3**.
2. Configure the OAuth consent screen (External) and **publish** the app. Apps left in "Testing" expire refresh tokens after 7 days.
3. Create an OAuth client ID of type **Desktop app**.
4. Run `python scripts/youtube_oauth_setup.py` locally and copy the refresh token.
5. Add the three `YT_*` secrets. The next run uploads automatically, attaches the transcript as closed captions, and records the video ID in `podcasts/youtube_uploads.json`.

Until the Cloud project passes YouTube's API audit, uploads are forced to **private**. Publish them manually from YouTube Studio in the meantime.

---

## Configuration

Everything lives in `config/`. Most content and tone changes need no code edits.

| File | What it controls |
|---|---|
| `podcast.json` | Title, description, RSS metadata, URLs, cover image |
| `hosts.json` | Riley and Casey: bios, TTS voices, voice instructions, debate stances |
| `themes.json` | The seven weekly themes: names, keywords, deep-dive lens |
| `prompts.json` | Claude prompt templates |
| `credits.json` | Credits text for RSS descriptions and the website |
| `interests.txt` | Scoring interests passed to Claude for article relevance |
| `standing_notes.txt` | Standing producer rules applied to every episode |
| `ai_tells.json` | Speech-pattern corpus for script scoring and the banned-phrase gate |
| `pronunciations.json` | Respellings, and exact sounds (IPA) for some, so place and nation names are spoken correctly |
| `indigenous_nations.json` | Nations the show may name on air, for the territory check |
| `disciplines.json` | Topic groups that keep same-field stories together in the roundup |
| `super_cycles.json` | Multi-week rotating focus within each theme |
| `weekly_anchors.json` | The running weekly case each deep dive checks in on |
| `meta_moment_briefs.json` | Sunday Meta Moments written ahead, by air date, and aired word for word |
| `psa_organizations.json` | Community organizations for PSA rotation |
| `psa_events.json` | Awareness events tied to PSA selection |
| `notable_dates.json` | Local holidays and awareness dates |
| `blocklist.json` | Domains or articles to exclude |
| `twit_sources.json` | Feeds harvested by `twit_harvest.py` |
| `ambient.json` | Ambient chime configuration per theme |

### Themes

Themes rotate on a weekly cycle. Each day has its own themed feed and deep-dive lens.

| Day | Theme | Description |
|---|---|---|
| Monday | Arts, Culture & Digital Storytelling | Local arts, festivals, creative economy, media |
| Tuesday | Working Lands & Industry | Forestry, ranching, mining, agriculture tech |
| Wednesday | Repair Culture & Practical Tech | Right to repair, DIY fixes, tools and gear built to last |
| Thursday | Indigenous Lands & Innovation | First Nations governance, land stewardship, language tech |
| Friday | Wild Spaces & Outdoor Life | Conservation, wildfire, backcountry recreation |
| Saturday | Cariboo Local Affairs | Williams Lake, CRD, SD27, Quesnel, 100 Mile: civic and community stories |
| Sunday | Science, Wonder & the Natural World | Scientific discovery, ecology, natural history |

### Hosts

- **Riley** (`nova` voice, she/her) — tech optimist with an engineering background and rural roots. Backs technology adoption where communities are involved, and asks "How can this work here?"
- **Casey** (`echo` voice, they/them) — community development advocate and skeptic of tech promises. Asks "Who actually benefits?" and "Who's still maintaining this in year five?"

Both are AI hosts. The script avoids personal or family references and keeps the focus on rural tech perspectives. Voice instructions and full bios are in `config/hosts.json`.

---

## Key Files

| File | Purpose |
|---|---|
| `podcast_generator.py` | Main pipeline: curate, storyboard, script, polish, render, publish (~15K lines; use `grep -n "^def name"` to navigate) |
| `cohere_enrichment.py` | Cohere embedding dedup, clustering and deep-dive reranking |
| `dedup_articles.py` | Cross-episode deduplication against the last 7 days of citations |
| `config_loader.py` | Config loader, model routing (`HAIKU_MODEL`, `thinking_off`) |
| `episode_review.py` | Weekly episode review and the review report |
| `review_scripts.py` | Script quality review (weekly, `periodic-review.yml`) |
| `weekly_anchor.py` | Weekly anchor case schedule (`--preview` shows the schedule without spending) |
| `standing_notes.py` | Loads `config/standing_notes.txt` into the script and fact-check prompts |
| `native_land.py` | Territory check for on-air nation names |
| `weather.py` | Cariboo weather from Open-Meteo; MET Norway (Horsefly) and Environment Canada stand in when it is capped (no API keys) |
| `twit_harvest.py` | Harvests the TWiT feeds in `config/twit_sources.json` |
| `email_ingest.py` | Gmail ingest: classifies feedback, corrections and newsletters |
| `seed.py` | Bookmark articles or log thoughts for future episodes |
| `psa_selector.py` | Selects a community PSA organization for each episode |
| `ambient.py` | Theme-aware ambient transition sounds (falls back to interval music) |
| `video_generator.py` | Slide-based MP4 render for YouTube |
| `youtube_upload.py` | YouTube upload and the upload ledger |
| `generate_html.py` | Generates `index.html` from config |
| `validate_feed.py` | Validates `podcast-feed.xml` against Apple Podcasts requirements |
| `gemini_tts.py` | Gemini multi-speaker TTS (parked; Chirp 3 HD is the nightly provider) |
| `kokoro_tts.py` | The backup voice: installs Kokoro-82M on the runner when Chirp fails, and runs it |
| `evaluate_tts.py` | TTS output evaluation |
| `cloudflare/scheduler/` | Cloudflare Worker that dispatches the daily workflow on time |
| `cloudflare/clicks/` | Separate Worker for click tracking |
| `podcasts/episode_memory.json` | Recent episodes for continuity (35-day window) |
| `podcasts/host_personality_memory.json` | Evolving host personality state |
| `podcasts/debate_memory.json` | Recent debate angles, to avoid repetition (90-day window) |
| `cariboo-signals-{intro,interval,outro}.mp3` | Music segments |
| `cariboo-signals-full.mp3` | Full theme song (credited in the RSS) |
| `ambient/` | Themed ambient chime MP3s |

### Per-Episode Outputs

Each run writes these to `podcasts/`, where `{date}_{theme}` is the episode slug:

- `podcast_script_{date}_{theme}.txt` — the script (the script stage's output and the source for later stages)
- `podcast_audio_{date}_{theme}.mp3` — the rendered episode
- `citations_{date}_{theme}.json` — sources, descriptions and structured metadata

The published transcript and RSS entry are built from these in the publish stage.

---

## Tests

About 1,900 unit tests. No API keys or network access required; heavy dependencies (anthropic, openai, pydub, cohere) are stubbed by `tests/conftest.py`. CI runs them on every push and PR (`.github/workflows/tests.yml`).

```bash
pip install -r requirements-lock.txt pytest
python -m pytest tests/ -q
```

Tests must not leave changes in the live state files under `podcasts/`. An autouse fixture redirects the PSA state file; any new test that touches another `podcasts/` state file must redirect it to `tmp_path` itself. After a local run, check `git status`, and revert any modified `podcasts/` file rather than committing it.

---

## Local Testing

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt        # ffmpeg must be installed separately
export ANTHROPIC_API_KEY='your-key'
export OPENAI_API_KEY='your-key'

# Bare command = --stage all = PUBLISHES (feeds, index.html, R2 sync if credentials are set).
# Don't run it to try a change.
python podcast_generator.py

# Generate without publishing (both stages still spend API money, and the script
# stage rewrites the podcasts/ memory files: revert them, don't commit them)
python podcast_generator.py --stage script
python podcast_generator.py --stage render
```

ffmpeg must be installed for pydub. On Debian/Ubuntu/Mint: `sudo apt install ffmpeg`.

The run exits early if today's episode is already in the RSS feed. Use the workflow's `force` input to regenerate.

### Rebuild the RSS feed

The publish stage rebuilds the feed from the citations files:

```bash
python podcast_generator.py --stage publish
```

To re-render or re-publish a past episode:

```bash
python podcast_generator.py --stage render --date 2026-07-24
python podcast_generator.py --stage publish --date 2026-07-24
```

### Other tools

```bash
python generate_html.py     # rebuild index.html
python validate_feed.py     # validate podcast-feed.xml
python weekly_anchor.py --preview 12   # preview the anchor schedule, no spend or state writes
```

---

## What the Workflow Actually Does

`.github/workflows/daily-podcast.yml`, in order:

1. **Check** whether today's episode already exists; exit if it does
2. **Download** the memory files and `podcast-feed.xml` from the live site (they are not reliably in git history)
3. **Generate** the script (curate, storyboard, write, polish)
4. **Commit** the script, citations and memory files to `main` through `.github/actions/commit-push`
5. **Authenticate** to Google Cloud if a cloud TTS backend is selected (parked path)
6. **Recover** orphaned episodes from the last 3 days
7. **Render** the episode audio, then commit the audio sidecars
8. **Publish** the transcript, RSS and `index.html`, then R2 sync
9. **Commit** the memory and cache files
10. **Deploy** the site to `gh-pages`
11. **Render** the video and upload to YouTube (or upload it as an artifact in test mode)
12. **Review** the episode, on the last ladder slot or the backstop run

The weekly script review (`periodic-review.yml`) runs Sundays.

---

## Costs

- **Claude:** the September 2026 baseline was $31.21 a month at list price across both API keys (the show plus the sibling feed's scoring), roughly $1 a day. The script writer runs on Haiku 5.5, and storyboard and polish run on Sonnet 5.5. Current prices and the model routing are in [`.claude/rules/api-cost.md`](.claude/rules/api-cost.md).
- **Google Chirp 3 HD:** free up to 1M characters a month; the show uses about 640K.
- **OpenAI:** about a cent a night, for the listening check and the outside grader.
- **Cohere (optional):** well under $0.01 a day at typical volumes.

---

## TRACE Scorecard

Cariboo Signals' accountability self-assessment, as published in `config/podcast.json`: **Community Content Compact, Track A (Community-Insider): 18/20, Exemplary.**

| Dimension | Score |
|---|---|
| Transparency | 4 / 4 |
| Source Integrity | 3 / 3 |
| Displacement | 2 / 2 |
| Consent & Attribution | 3 / 4 |
| Benefit Flow | 4 / 5 |
| Accountability | 2 / 2 |

Corrections and PSA opt-outs go to feedback@cariboosignals.ca. The corrections policy is in [docs/corrections-policy.md](docs/corrections-policy.md) and the PSA policy in [docs/psa-policy.md](docs/psa-policy.md).

*TRACE was developed through this project. Citation: Cariboo Signals. (2026). TRACE Content Accountability Standard, v1.0. https://tracestandard.org*

---

## License

MIT
