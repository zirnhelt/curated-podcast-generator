# Operations: scheduling, stages, money, Brave spend and the roadmap

*Moved verbatim from CLAUDE.md on 2026-09-23. CLAUDE.md keeps the standing rules; this file keeps the incidents and the reasoning behind them. Read it before changing the code it describes.*

## Who starts the run

The pipeline runs on GitHub Actions; the *trigger* comes from Cloudflare. GitHub's
cron is best-effort — it delays scheduled workflows under load and drops the tick
outright once the delay passes the next window — and a trigger arriving after the
6:30 AM Pacific listener wakeup has missed the day. So the 1:05 / 2:05 / 3:05 AM
Pacific ladder is now Cron Triggers on a Worker (`cloudflare/scheduler/`,
shared with `super-rss-feed`) that `workflow_dispatch` the workflow with a
`run_slot` input. Since 2026-12-15 each ladder is one trigger listing its hours
(`5 8,9,10 * * *`), the rung picked by the scheduled hour: the free plan's limit is
five *expressions*, and folding the ladders freed room for super-rss-feed's hourly
hot refresh, which GitHub's cron ran two or three times a day out of twelve.

Only the trigger moved. Workers cannot host the pipeline — 128 MB, no
subprocesses, no ffmpeg, and audio assembly alone peaks at 300–600 MB.

**The Worker starts runs; it does not decide whether one is needed.**
`check-episode` still owns that, and must stay the only implementation of it: a
second copy in the Worker is a second source of truth for "did today ship?",
whose failure mode when the two drift is a silently skipped day.

**`daily-podcast.yml` keeps one GitHub cron** — `5 11 * * *`, 4:05 AM Pacific —
as the backstop for the *Worker* being down. It costs ~20 s on a normal night
and is what keeps the schedule from depending on one vendor. Do not remove it,
and do not add ladder slots back to it.

**Anything that used to branch on `github.event.schedule` must now read
`inputs.run_slot`.** The `review` job is the one that already did, and it is the
quiet failure to watch for: the episode ships fine without it, so a broken gate
shows up only as a roadmap that stopped updating.

Deploy with **Actions → Deploy Cloudflare Scheduler**; there is no local wrangler
path. See `cloudflare/scheduler/README.md` for the token scopes, the recorded PAT
expiry, and the rollback.

### Digest clicks: a second Worker, not the scheduler (2026-11-20)

super-rss-feed's "Also in the news" digest lists the widely covered stories no feed
carried. The producer approved recording which of them they open (Proposals tab,
2026-11-20), as the evidence for the audit's `headline-misses` question. That needs a
public URL, and the scheduler is cron-only with `workers_dev: false` on purpose: a bug
or a bad deploy there skips the show. So the clicks live in their own Worker,
`cloudflare/clicks/`, deployed by **Actions → Deploy Cloudflare Clicks**, with no
triggers (the free plan's five crons belong to the scheduler).

It stores the article URL, the Kagi category, the digest date and the time; nothing
about the reader's device. A link is followed only with a valid signature (HMAC with
`CLICKS_KEY`, shared with super-rss-feed), so it is never an open redirect, and a
prefetch or `HEAD` is not counted. super-rss-feed's nightly reads the clicks into
`feedback/clicks/`. Using them to train scoring waits until there are enough of them.

## Stages and Segments

The pipeline is split at two levels: **stages** are separate processes with a git commit
between them, **segments** are named phases inside one process with their own failure policy.

### Stages (`--stage`)

| Stage | Entry point | Steps | Notes |
|-------|-------------|-------|-------|
| `script` | `run_script_stage` | 1–6 | Where the API spend lives |
| `recover` | `run_recover_stage` | — | `_recover_orphaned_episodes`, 3-day lookback |
| `render` | `run_render_stage` | 7–8 | TTS + pydub assembly + sidecars |
| `publish` | `run_publish_stage` | 9 | Transcript, RSS, `index.html`, R2 |
| `audio` | `run_audio_stage` | 7–9 | `recover` + `render` + `publish` (back-compat) |
| `all` | — | 1–9 | Default; behaves like the original single-process run |

The stages fail differently, which is the whole reason they are separate. Script generation
is where the API spend lives; rendering is where the runner dies (an unbounded-memory ffmpeg
render once OOM-killed the VM); publishing fails on credentials, network and disk, and used
to force a full 40-minute re-render to retry. The daily workflow commits between each, so a
failure costs only its own stage.

Because stages are separate processes, some values cannot ride in locals and are carried in
the script file's `#` header instead, read back by `read_script_metadata`:
- **`# Theme:`** — the feed can override the weekday theme, which changes the filename slug,
  so the audio stages must never recompute it. Audio paths are derived from the script's own
  filename (`_episode_paths`).
- **`# Brave:`** — gates one sentence in the spoken credits. Scripts predating this header
  degrade to `no`.
- **`# Weather:`** — gates the spoken weather-provider credit. The weather check is read on
  air in the welcome, and the episode description had credited Open-Meteo since the segment
  existed while the spoken credits never did (2026-08-17). Gated on the flag rather than on
  config, because on a day the fetch fails there is no weather segment to credit. Scripts
  predating this header degrade to `no`.
  **A day the fetch fails now says so.** `fetch_weather()` handles its own failure and returns
  `None`, so `script/weather` finished clean and the run report called the phase fine on an
  episode with no weather check in it — the exact silent fallback `degrade()` exists to catch.
  Open-Meteo is free, keyless and normally answers in well under a second, and had no retry at
  all until all five locations hit their 10 s read timeout inside one window on 2026-09-06; it
  now re-asks once on a transport failure (never on a malformed body, which would come back
  malformed) and `degrade()`s when the sweep comes back empty.
  **Environment Canada stands in when Open-Meteo doesn't answer (2026-11-21).** Two nights
  running (11-20, 11-21) every Open-Meteo call from the runner timed out, after 30 clean
  nights; from another shared cloud address it answered `429 "Daily API request limit
  exceeded"` (10,000 a day per IP, shared by every project on the address). A retry can't fix
  a cap, so on the producer's call a failed Horsefly fetch now goes straight to Environment
  Canada's city pages (`fetch_eccc_weather`: Williams Lake, 100 Mile House, Quesnel; free,
  keyless, Open Government Licence – Canada) instead of waiting out four more timeouts.
  Today's forecast is found by weekday, because at 1 AM the page still leads with last night,
  and the morning figure is the hourly forecast's 8 AM row. There is no Horsefly page, so
  Williams Lake leads and the prompt forbids a Horsefly figure (SOURCED OR UNSAID). The
  provider rides the header as `# Weather: Environment Canada` (`yes` still means the
  configured Open-Meteo credit), so both credits name it, and the night `degrade()`s as
  `script/weather-fallback`. Only when both providers fail does `script/weather` degrade.
  **MET Norway gives Horsefly its figure on those nights (2026-12-05, the producer's call).**
  The cap struck about one night in five (11-21, 12-01, 12-04), and each time the welcome led
  with Williams Lake. `fetch_fallback_weather` now asks MET Norway's location forecast
  (`fetch_met_horsefly`: free, keyless, CC BY 4.0) for Horsefly's coordinates first, then
  Environment Canada's three pages for the region. MET Norway's terms refuse a generic client,
  so the User-Agent names the show and its public site. Its symbol codes map onto the WMO
  codes Open-Meteo uses (sleet adds WMO 68/69), so the Horsefly lead, the slide and the
  driving vocabulary read the same. The compact forecast has no precipitation odds, so only
  an amount is read. The header carries `# Weather: MET Norway and Environment Canada` (or
  `MET Norway` when the city pages fail), both credits name each provider with its licence
  (`WRITTEN_CREDITS`), and the night still `degrade()`s `script/weather-fallback`, so the
  review keeps counting the cap. Without MET Norway's figure, the Environment Canada night
  above stands.
- **`# Anchor:`** — the week's anchor question, which is named on air and appears in the
  episode description. Whitespace-collapsed to one line, since the header parser reads one
  key per line. Scripts predating this header degrade to `None`.

### Segments (`segment()`)

Every phase inside a stage runs in a `with segment(name, critical=...)` block — a context
manager, not an extracted function, so wrapping existing code changes no variable lifetimes.

- **`critical=True`** (default): the exception propagates; pass `exit_code=` to convert it
  into a distinct process exit status instead of a traceback.
- **`critical=False`**: the exception is swallowed and the run continues. **The caller must
  pre-assign the block's outputs to their fallback value before the `with`** — a non-critical
  segment must never be the only place a downstream variable gets bound.
- `SystemExit` always passes through untouched, so the deliberate aborts keep their codes.

Roughly: article acquisition, script generation and saving the script are critical; weather,
Brave research, PSA selection, polish, cold open, quality scoring, publishing surfaces and
every individual state-file write are not. Each memory/state file gets its own segment — a
failure partway through the persistence run used to mark seeds and email consumed while
leaving three memory files unwritten, with nothing in the log naming which.

### Handled degradations (`degrade()`)

`segment()` can only downgrade a phase whose exception *escapes* the block, but most
fallbacks handle their own: the TTS provider fallback, music-less mode, a missing R2
credential, an episode dropped from the feed. The phase then finished "successfully"
having produced a materially different result, and the run went green — on 2026-08-02 a
whole episode was re-rendered on OpenAI after Gemini died, visible only in stdout.

`degrade(name, detail)` records that. Passing the enclosing segment's own name downgrades
that phase in place; any other name gets its own row, which is how a fallback with no
segment of its own still reaches the table. Repeat calls under one name merge, so a
failure inside a per-episode loop is one row rather than fifty. Every call emits a
`::warning::` annotation.

**When you add a fallback, add a `degrade()` call.** A silent fallback is the failure mode
this exists to prevent — the fallback itself is usually right, the silence never is.
`run_publish_stage` derives `EXIT_PUBLISH_DEGRADED` from these records, so a publish
surface that swallows its own failure makes that exit code unreachable.

`write_run_report()` appends a per-segment table (status, duration, error) to
`$GITHUB_STEP_SUMMARY`, printing to stdout when that is unset. It is called from a `finally`
in `main()`, so a crashed run still reports which segment died.

### Exit codes

| Code | Meaning |
|------|---------|
| 75 | `EXIT_BUDGET_EXHAUSTED` — Anthropic usage limit; the workflow skips the day as a warning |
| 76 | `EXIT_NO_ARTICLES` — upstream feed gave us nothing usable; the workflow skips the day as a warning |
| 77 | `EXIT_RENDER_FAILED` — no audio produced; the run goes red |
| 78 | `EXIT_PUBLISH_DEGRADED` — audio is safe, one or more publish surfaces failed |
| 79 | `EXIT_CREDITS_EXHAUSTED` — a provider is out of credits; the run goes **red** |

**75 and 79 are the same outage to the listener and a different one to the operator**, which
is the whole reason they are separate codes. A usage limit lifts itself on a stated date, so
skipping the day quietly is right. An empty credit balance lifts only when a human tops it up
— and a `::warning::` on a green run reaches nobody. On 2026-08-26 three crons skipped exactly
that way with both TTS providers dry, and the outage was found by hand hours later. 79 goes
red so GitHub's own failed-run notification does the alerting: the alert is an exit code, not
a service to build and keep alive.

### Preflighting the money (`check_api_budget`, `_check_tts_budget`)

`_billing_wall()` recognizes both walls across all three providers, because each words it
differently and none of them says "usage limit" — `_usage_limit_reset` alone matched only
Anthropic's, so the 2026-08-23 credit-balance 400 read as "preflight inconclusive" and each of
the three crons spent 40 article fetches, ~37 Brave lookups and a research call before dying at
the script call. **Match on the credit wording, never the status code**: Gemini answers an
ordinary per-minute rate limit with the same 429 `RESOURCE_EXHAUSTED`, and reading that as a
wall would skip a day a retry would have shipped.

**TTS is preflighted in the script stage, not at the render**, because the script stage is
where both the money and the day's state go: its commit rotates the PSA, consumes seeds and the
email queue, pins the week's anchor, and marks every chosen article as cited, which is what
stops dedup offering them again. On 2026-08-26 all of that was spent for an episode that could
never air.

*(Until 2027-01; Chirp is now the only nightly voice and is probed every night, see
[chirp-tts.md](chirp-tts.md).)* OpenAI was the universal fallback, so its health alone answered "can this day ship?" — the common
path was one ~1-character synthesis, well under a hundredth of a cent. **The configured primary
was probed only once OpenAI was already walled** (Azure, removed 2026-09-23, was never aborted
on: a subscription has no equivalent cheap probe). Skipping a day that Gemini would have rendered is worse than
the wasted run this exists to prevent, so the abort fires only when nothing left can render.

**A wall can arrive mid-run, after the preflight passed.** On 2026-09-30 the balance ran out
inside the research loop, which caught the 400 as an ordinary "Agentic loop error" and carried
on to the script call. **Any `except` around a Claude call that returns a fallback must call
`_abort_if_billing_wall(e)` first**; `_run_agentic_loop` now does.

### What a run costs (`_log_claude_usage`, the polish batch)

Every Claude response goes through `_log_claude_usage`, which logs fresh input, cache write,
cache read and output tokens, an estimate of thinking (output minus visible text at ~4
characters a token — the API reports no separate count), and the list-price cost from
`_CLAUDE_PRICES`. The run report and `episode_review.py` carry the day's total. Refresh the
price table from the pricing page, never by assumption.

September 2026's bill ($31.21 across both repos) had one outsized leak: the polish batch.
`BATCH_POLL_TIMEOUT` was 600s, and 12 of 29 batches were still processing at the deadline. Each
timeout fell back to the real-time polish, which at 16000 tokens and medium effort truncated and
ran a second time, and **a cancelled batch still bills every request that finished before the
cancel** (6 of the 12). That was about $5–6 of the month, close to a fifth. The timeout is now
20 minutes (the script step's `timeout-minutes` went to 45 to hold it), and the fallback runs at
the batch's own budget: `POLISH_MAX_TOKENS` (64000 since 2026-10-12), low effort.

### Model moves (Opus 5.5, Sonnet 5.5)

**Opus 5.5 replaced Opus 5 for the polish escalation on 2026-09-30**: $4/$20 against $5/$25,
and Anthropic reports it cites sources more reliably, which is the job it does here. The
polish routes already set effort explicitly (Opus 5.5 defaults to `medium`, not `high`) and
never turn thinking off (Opus 5.5 can't). Moving `cache_control` markers in the agentic loop
does not count as editing history under preserved thinking, and the account predates the
2026-08-31 enforcement anyway.

**Sonnet 5.5 is staged, not switched.** Same price as Sonnet 5, but three things differ for
this show: `{"type": "disabled"}` is a 400 (hence `thinking_off()`); effort levels are
recalibrated, so `medium` no longer means the same script; and it declines in five categories,
including a broad `general_harms`, which the API's server-side `fallbacks` option does not
retry. A news show reads crime and election stories weekly, and a declined script call is a day
with no episode, so `send_claude` retries any decline once on the predecessor model and
`degrade()`s. The server-side option was skipped for that coverage gap and because the client
retry is testable offline. The cold open's 300-token call now turns thinking off: Sonnet 5.5
thinks before almost every reply at its default effort and would spend the budget.

To switch: set the `CLAUDE_SONNET_MODEL` repository variable to `claude-sonnet-5-5`, after a
baseline week of `_log_claude_usage` totals on Sonnet 5. Compare script length, AI-tell hits,
short-script retries, `claude/refusal` rows and cost per run in the nightly review; start
`CLAUDE_THINKING_EFFORT` at `medium` and try `low`. Unset the variable to go back.

**Sonnet 5.6 and Opus 5.6 are supported, not switched (2026-12-22).** Same token prices as 5.5.
The case for a trial is the polish: source fidelity is the weakest grade (3.39 mean over 18
episodes, every other dimension 3.9 or more), and Anthropic's launch post reports better error-finding
and editing than 5.5. Those are vendor-chosen results on other kinds of work, so the show's own
grades decide. Five things would have broken, and are handled:

- Thinking can't be turned off, so `thinking_off()`'s `disabled` was a 400. `quick_call()` sends
  low effort and 4,000 tokens of headroom instead; on every other model it sends what was sent before.
- The agentic loop dropped `tools` on its last turn. The 5.6 models check that `system`, `tools`
  and earlier turns are unchanged and 400 otherwise, so the loop now keeps them and sends
  `tool_choice: none`. This applies to every model. `cache_control` moves aren't compared.
- A schema the model can't match ends as a billed 200, `schema_enforcement_failed`, possibly with
  cut-short JSON. `send_claude` sends it once more; a batch hands over to its real-time fallback.
- A decline goes to Sonnet 5 or Opus 5, not 5.5, whose classifiers would likely decline it too.
- `_CLAUDE_PRICES` matched them as Sonnet 5 and Opus 5, with the wrong cache and Opus rates.

To trial: set `CLAUDE_POLISH_MODEL` to `claude-sonnet-5-6` for two weeks with no other model change,
then compare source fidelity, `claude/refusal` and `claude/schema` rows and cost per episode. Then
the storyboard (`CLAUDE_STORYBOARD_MODEL`) on its own. Set the old value to go back. Opus 5.6
(`CLAUDE_OPUS_REVIEW_MODEL`, not passed through by the workflow) also requires 30-day data retention.

### A lost section header is put back (2026-11-15)

The Sunday script reached the render with no `**NEWS ROUNDUP**` header: the roundup's 27 turns
ran on from the Welcome, the parser found no news section ("Segment parsing failed"), and
`render/music-fallback` shipped one TTS-only track with no music beds or section breaks. The
header was already gone at the citations step, which runs after the polish (`News: 0
segments`). That polish was Opus (one deep-dive source escalated it), and `_polish_valid`
checked host tags and length, never headers. The draft is not kept, so whether the writer or
the polish dropped it is unknown. It was the first script without the header since the
February format change (1 in about 280).

Two guards, both pure Python:

- `_polish_valid` refuses a polish that loses any section header the draft had (`WELCOME`,
  `NEWS ROUNDUP`, `COMMUNITY SPOTLIGHT`, `META MOMENT`, `DEEP DIVE`); the draft airs and
  `script/polish` degrades, as for any refused polish.
- `restore_roundup_header`, in its own `script/structure` segment after the polish, puts the
  header back before the first speaker turn after the Welcome that opens with a pause of 1200
  ms or more. The prompt opens every roundup story with `[pause:1200]`, and across 125 scripts
  no Welcome turn used one. A restored header `degrade()`s `script/structure`; a script with
  no such turn is left alone and degrades with the TTS-only warning. On the 2026-11-15 script
  it lands before the Spanish Mountain Gold story and the episode parses into all its sections;
  it changes no other October-November script.

### The script writer stays on Haiku (2026-11-14)

The weekly triage (#539, 2026-11-08) found every night's first draft 20-25% short (2.5k-2.7k
of 3.4k words, repaired by the expand pass) and the script writer on `claude-haiku-5-5`, while
the manifesto's row 24 said `CLAUDE_SCRIPT_MODEL` was Sonnet 5.5. The citations settle it: the
script has been Haiku 5.5 since 2026-10-09; the polish has been Sonnet 5.5 since 2026-10-13
(`CLAUDE_POLISH_MODEL`, Opus on thinly sourced days) and the storyboard Sonnet 5.5 since
2026-10-31. Row 24 was wrong and is corrected.

The triage priced the switch from logged tokens: the first script call costs $0.025-0.036 on
Haiku 5.5 and would cost about $0.50-0.71 on Sonnet 5.5, taking the night from $0.21-0.30 to
about $0.7-1.0. The producer kept Haiku: "staying with haiku until an equivalently priced
alternative appears." `CLAUDE_SCRIPT_MODEL` stays unset. The short first draft is a known cost
of that choice, paid for by the one expand pass, not a defect to fix by changing models.
Revisit when a new model lands at Haiku 5.5's price ($0.10 / $0.50 per million).

### Committing between stages

Every workflow that commits uses the `./.github/actions/commit-push` composite action —
never an inline `git add`/`commit`/`push` block. It stages each pathspec separately (a
single unmatched glob used to abort the whole `git add` and stage nothing), commits only
when the index is non-empty, then rebases with `--autostash` and retries the push three
times. `fatal: 'true'` makes a push that never lands fail the step; the default is a
`::warning::`.

`--autostash` is load-bearing: the render and publish stages rewrite tracked files the
commit step does not stage, and a plain `git pull --rebase` refuses to start against a
dirty tree. That refusal was swallowed by `|| true`, which sent the push out un-rebased —
the 2026-07-26 triple render and the 2026-08-02 sidecar failure.

**If a stage writes a tracked file, some step must stage it.** `index.html` was
regenerated on every publish and staged by nothing, so it sat permanently dirty and broke
the rebase on every single run.

### Atomic state writes

Every memory/state/feed write goes through `config_loader.atomic_write_text` /
`atomic_write_json` (temp file + `os.replace`). It lives in `config_loader` so
`psa_selector` can share it without a circular import. This is not optional: the loaders
swallow a truncated JSON as `{}`, so a crash mid-write silently discarded a 35- or 90-day
history, and a truncated `podcast-feed.xml` breaks every podcast client at once.

**Memory state** (JSON files in `podcasts/`):
- `episode_memory.json` — 35-day sliding window for story continuity (spans a full 4-week super cycle; entries record the day's focus slug)
- `host_personality_memory.json` — Evolving host traits
- `debate_memory.json` — 90-day window to avoid repeating debate angles; must-differ filter keys on (theme, focus)
- `psa_rotation_state.json` — Round-robin PSA org rotation state
- `article_holding.json` — Super-cycle holding pen + aired-early callback ledger
- `weekly_anchor_state.json` — This week's pinned anchor question + the no-repeat ledger (ids forever, dimensions for 26 weeks)
- `phrase_ledger.json` — 21-episode rolling phrase-frequency window + the burned list
- `roadmap_ledger.json` — findings distilled from the daily reviews, with their recurrence
  counts and closed/retired records; renders the managed block of `ROADMAP.md`
- `native_land_cache.json` — place name → coordinates + territory names. A lookup
  cache, not history: losing it costs repeat lookups, never a claim
- `youtube_uploads.json` — date → YouTube video id. The upload idempotency record:
  a lost entry re-uploads that day, so it goes through `atomic_write_json`. Absent
  until the `YT_*` secrets exist (render-only mode writes nothing)

## The video step (`video_generator.py`, `youtube_upload.py`)

Additive, and last: it runs after deploy so an OOM-killed render can't take the
episode with it (2026-07-15/16), and it always exits 0. Its failures therefore
can't turn a run red, so each one prints a `degrade()` row itself —
`video/render`, `video/upload`, `video/captions` — in the exact log format
`episode_review` parses. It can't import `degrade()` (it is its own process after
the run report is written), so the row format is the contract, and a test pins it.

The step only runs for the day it generated, so a day whose upload failed
(quota, network) was never retried. With credentials present it now retries the
last `BACKLOG_DAYS` days that have audio on disk but no ledger entry, oldest
first; the workflow fetches the last five episodes' audio, which bounds it.
Render-only mode skips the backlog: it would re-render the same days nightly for
nobody.

**A recorded upload is not a watchable video** (2026-11-18). `videos.insert` returns an ID
before YouTube processes the file, so the ledger said "uploaded" for twelve days while YouTube
abandoned every video as too long: the channel was not phone-verified, which caps uploads at
15 minutes. The review now asks YouTube for the day's video after the run
(`episode_review.check_youtube` → `youtube_upload.video_status`, one `videos.list`). The review
job therefore carries the `YT_*` secrets; without them its row reads "unchecked" rather than
nothing. `failed` and `missing` raise the `youtube-failed` signal, and so does a video held
private when `YT_PRIVACY` asked for more (the unaudited-project lock). The ledger itself is
untouched: deleting a day's entry is what makes the next run retry it.

## Brave spend (`_brave_search`, `_BRAVE_WALLS`, the four call budgets)

**Two plans, two meters** (since 2026-08-29). Search is $5/1000 requests against a
**$15 monthly** spend limit — 3,000 requests, of which Brave's $5 credit covers 1,000 and the
producer pays for the other $10 — and Answers is $4/1000 queries plus
$5/MTok each way, held to its **monthly free credit** with no paid overage. Both refuse past
their limit rather than billing on, so a 402 can arrive on any day of the month. The pipeline's
job is to spend each month's calls on work that reaches the listener, and to stop instantly
once one of them has nothing left.

**The fallback crons are the multiplier that spends a month.** The workflow fires at 1:05, 2:05
and 3:05 Pacific; the later two exit on the idempotency check and cost nothing — unless the
first run failed *after* spending, when the day costs three full sets of calls (2026-08-23).
Triple-cron days are the pathology the per-run ceilings exist to bound, not the ordinary one.

**The Search cap is shared with `super-rss-feed`, and the estimate here was a third of the
truth.** Brave's per-key export for 2026-09-01..22 put one Search key — used by both repos —
at ~103 requests a day, ~2,260 for the period, already past $10 at list price. This file said
a normal day was ~16. The feed's own log accounts for ~47 a night, which left the podcast at
40–55, above the 28 its two ceilings allow: `_filter_sparse_news_articles` searched through
`_brave_search` directly, once per thin article, and body fetching stops at 40 of a ~80-article
pool, so everything past #40 bought an unmetered search. It now tries the feed's free
`_excerpt` first and charges the rest to the SEARCH budget. **Only the two rate-limit wrappers
may call `_brave_search`.** Read the per-key export in the Brave dashboard before trusting any
figure in this section, including this one.

**A 402 is a wall and closes that meter for the run** (`_is_brave_billing_wall`,
`_trip_brave_wall(error, meter)`, `_brave_walled(meter)`). Unlike a 429 a 402 has no throttle
reading — Brave words it plainly, `current_spend` past `usage_limit`. The Answers endpoint had
disabled itself on a rejection since it was written; Search had no equivalent, so on 2026-08-29
the Search plan hit its cap (then $15) on the **first call of the run** and the pipeline made 17
more, every one refused. The wall is checked inside `_brave_search` rather than in the rate-limit
wrappers, so the paths that call straight through (`_resolve_script_questions_with_brave`) get
it too.

**Two plans means two keys.** A Brave subscription token is scoped to one plan — subscribing to
a second requires generating a key under it — so the Search token does not authenticate against
Answers. `_brave_answers_key()` reads `BRAVE_ANSWERS_API_KEY` and falls back to
`BRAVE_SEARCH_API_KEY`, which is what every deployment had set and what is right while one plan
serves both endpoints. **`_brave_summarize` resolves its own key rather than taking the
caller's**: every caller in the pipeline holds the Search token, so passing it through was how a
wrong-subscription request would have looked deliberate. A 401/403 is a verdict on the key
(`_is_brave_auth_failure`), not on the payload — it disables the endpoint without spending the
second request shape, and the degradation names the env var to set rather than reporting an
outage.

**The two walls are separate because the two plans are.** They shared one flag while they
shared one meter, and keeping that after the split would cost an episode its research twice
over — the 2026-08-29 Search cap would have closed an Answers plan that had just been paid for.
**A spent meter is now a reason to ask the other one, not to give up:** once the Search plan
is out — walled, or over its deep-dive budget (`_brave_deep_dive_open`) —
`_web_search_tool_executor` routes every query to Answers regardless of the `mode` the model
asked for, and snippets remain the documented fallback when Answers is the one that is out.

**A dead search endpoint must not be reported as an editorial finding.** The agentic research
pass's only tool is web search, so with *both* meters closed it is skipped rather than run to a
`NONE` it was always going to reach — on 2026-08-29 it made four refused searches and printed
`No research warranted for this deep dive`, which reads as a judgment about the material. One
meter going out is not that, since the executor asks the other, so both the pre-gate and the
mid-pass `NONE` attribution read `_brave_research_available()` rather than a single flag.

**Three budgets, because the three kinds of call are not worth the same.**

| Budget | Path | Nature |
|--------|------|--------|
| `BRAVE_SEARCH_CALL_LIMIT` | `_filter_sparse_news_articles` thin-body backfill | **Bounded by the cut** — runs on the thin stories holding a roundup slot; a spare only once it takes one (`_research_roundup_cut`, 2026-12-31) |
| `BRAVE_DEEP_DIVE_CALL_LIMIT` | research, deep-dive enrichment, script-question resolution | **Demand-driven** — runs on material already selected |
| `BRAVE_ANSWERS_CALL_LIMIT` | `_brave_summarize` — the same demand-driven paths, on the other plan | **Credit-bound** — one small monthly credit to spread over ~30 days of runs |

The first two were one counter until 2026-08-29 (`_brave_deep_dive_rate_limit` was written for
this and never called), and **the speculative path runs first** — so any single limit would have
been spent entirely on backfill for stories the roundup then dropped, before the deep dive
asked for anything. Splitting them is what makes a limit safe to set at all; both defaulted
to `0` (disabled) and bounded nothing. The defaults (12/16) bound a runaway day rather than a
normal one — 2026-08-29 used 10 and ~6 — so a budget that bites is a signal the pool was
unusually thin, and it says so in the run report. The demand-driven ceiling went 10→16 for the
election roster sweep (`EVENT_RESEARCH_SEARCH_LIMIT`, see the `event_focus` section), which
fires only on a day whose `event_focus` carries a `research` brief; on every other day nothing
asks for the headroom.

**Answers is never reached from the speculative path.** A synthesized prose answer is the wrong
instrument for thin-body backfill and the expensive one to run over 40 pre-curation candidates,
so only the demand-driven callers ask it. Its budget counts **every request sent**, not each
query answered — a shape probe is metered like an answer. Measured (September: 77 queries for
$3.11; October 1–8: 43 for $1.82) a query costs about $0.041, ~90% of it input tokens, so the
$5 credit buys ~120 queries a month and the default is **4 a run** (it was 8 until 2026-10-12,
which at October's pace would have spent the credit by about the 22nd). Every call logs the
`usage` block Brave returns (`_log_api_call("brave-answers", …)`); refit the limit off a
measured month the way `_SPEECH_RATE_FIT` was refitted from the sidecars, not off appetite.

**Backfill runs after curation, not before** (2026-09-27). The 2026-09-26 review flagged the
12-call body-backfill budget: it ran over up to 40 pre-curation candidates, the airtime cap
then cut 38 of 53, and 46 lookups for stories still in the running were refused. Curation
reads `_body` in one place (`body_theme_hits`, the `theme_adjacent` block) and the deep-dive
substance swap picks from news bodies, so the **free** steps (direct fetch, the feed's
`_excerpt`) still run over the whole pool; only the paid title search moved. The roundup is
curated to `pool_size + ROUNDUP_BACKFILL_SPARES`, thin survivors are searched, then it is cut to
size so a sparse story's slot goes to the next in line. `_fetch_article_body`'s title+URL
search now runs for the deep dive only.

**Answers was the unused meter** (2026-09-27). September's export: ~2,750 Search, ~65
Answers. The only caller that asked Answers first was `_resolve_script_questions_with_brave`,
capped at 3, and the research agent almost never chose `mode="answer"`, so 5 of the 8 Answers
slots a run were unreachable. The cap is now `SCRIPT_QUESTION_LIMIT` (5) and the tool
description makes `answer` the default for direct factual questions, `results` for context or
anything that must be attributed to an outlet (SOURCED OR UNSAID: an answer carries no URL).
Answers stays off the speculative path and off the election roll call.

**The fourth budget is the election roll call** (`BRAVE_EVENT_CALL_LIMIT`, 40, via
`_brave_event_rate_limit`), added 2026-09-26 after a 21-name ballot got 8 searches. It is its
own meter so that ~30 roll-call searches cannot starve `_resolve_script_questions_with_brave`.
It spends only while an election window is open: ~31 on a Saturday (local ballot plus the two
provincial ridings), ~4-12 on a weekday whose episode carries provincial material. That is
roughly 300-400 extra Search requests (~$1.50-2) a month against the **$15 cap shared with
`super-rss-feed`**. The producer approved the spend for election season. Read Brave's per-key
export before raising it. `_brave_search` now logs every request as `brave-search` in the cost
snapshot, which used to count Answers alone.

**Getting more out of each paid call** (2026-10-02). The ceilings stayed where they were.
What changed is how much each call returns, and which pass spends which meter.
- **The election meter now also carries the weekday election pass's follow-ups**
  (`_research_event_ballot`; see curation.md, all-week events). Before, those follow-ups ran
  on the deep-dive meter and fell through to Answers. 09-29 made 24 such searches,
  emptied the deep-dive meter, then spent all 8 Answers calls before fact resolution ran. A
  weekday election pass is ≤ ~18 calls (roll call, a fallback re-query per race whose
  campaign-window search came back empty, 12 follow-ups) against the meter's 40.
- **Allowances are enforced in code** (`_budgeted`). "Up to N searches" lived in the prompt
  and in `max_iterations`, and a model that issues parallel tool calls walks past both.
- **A paid call returns more.** Brave bills per request, not per result. Agent searches now
  take `AGENT_SEARCH_RESULTS` (8, was 4) at `AGENT_SNIPPET_CHARS` (400, was 200), and roll-call
  searches `EVENT_ROLL_CALL_RESULTS` (6, was 3). The cost is Claude input tokens, mostly
  re-read from cache inside the loop: about +$0.05 on a Saturday, less on a weekday.
- **Page reads are free and now run every day.** `fetch_page` is a plain HTTP GET on no Brave
  meter. Only election days had it, so the deep dive's own pass saw 200-character snippets.
  It now gets `TOPIC_PAGE_FETCH_LIMIT` (3) on its own counter.
- **Fact resolution never read a deep dive.** `_resolve_script_questions_with_brave` sent Haiku
  `script[:5000]`: the cold open, the welcome and a few roundup stories. The deep dive starts
  near character 10,000, and that's where the hosts ask "What does it cost?". It now reads the
  deep dive first, then the rest (`_script_question_excerpt`, capped at
  `SCRIPT_QUESTION_SCAN_CHARS`), for under a cent of Haiku. Its queries go into the citations
  `research` log as `question`. The same week, `_extract_deep_dive_section` turned out to key
  on the first "deep dive" anywhere, which is the cold open's tease. The debate summary and
  the personality clues were reading 97% of the script instead of ~30%. It now keys on the
  section header.

**The remaining lever is structural, not a limit:** the backfill spends up to two queries per
article (title, then URL) across 40 candidates before curation cuts to 15. Moving it after
curation is not free — `theme_adjacent` classification reads the body — so it is a real
change, not a config tweak.

## Daily Review → Roadmap (`episode_review.py`, `podcasts/roadmap_ledger.json`)

The review narrates each night's run; the distillation turns it into work. That distillation
was being done by hand (7d3fd10, four reviews in), which is the part that stops happening.

**Recurrence is the signal, and it is counted locally.** What made the hand-written section
worth reading was not any one night's narrative — it was that the same items came back. So
the Claude call is narrow: one day's labelled facts in, candidate findings out. The dedup,
the counting and the rendering are Python, because they are arithmetic and a model that can
restate a number can also restate it wrong (the same reason `render_numbers_table` is
templated). One Haiku call a night, ~3.5k input tokens, schema-constrained via
`json_output_config`.

**An item reaches ROADMAP.md on its `ROADMAP_MIN_OCCURRENCES`'th sighting, not its first.**
One bad night is an incident. This is also what makes "return an empty list" a safe answer
for the model, and the prompt says so twice — a distiller that must find something finds
something, and a roadmap that grows every night is one nobody reads.

**The file is read before it is written.** `episode_review.py` owns only what lies between
`<!-- reviews:begin -->` and `<!-- reviews:end -->`; everything else in ROADMAP.md is
untouched, and a file missing the markers is left alone entirely. A human answers by checking
a box: `harvest_checked` closes that item and resets its counter, so tomorrow's review
mentioning it again cannot reopen it — but a problem that is genuinely still happening earns
its way back after `ROADMAP_MIN_OCCURRENCES` more sightings. Never blocklisted, never
resurrected on one mention.

- **Seeding, not competing.** `parse_section` is the inverse of `render_section`, so the
  hand-written items became the ledger's first entries on first run rather than being
  duplicated by a second list underneath them. It also means no id is ever written into the
  markdown — an item is matched back by its title.
  **Until 2026-10-09 it was only the inverse for short titles.** The render wraps at
  `ROADMAP_WRAP`, and the parser matched `**title**` one line at a time, so any title whose
  closing `**` wrapped onto a continuation line was never read back: checking its box closed
  nothing, and the next night's render unchecked it. Four of the six open items were like
  that. The parser now rejoins an item's box line with its indented lines before matching.
- **Findings are keyed on signals, because ids and titles both drift.** The model coins the
  id, and the same finding came back as `credit-balance-preflight` and
  `credit-balance-not-usage-limit` in testing. Title matching was the fallback, and titles
  carry the night's numbers: by 2026-09-23 the ledger held three items for the Brave body
  budget ("48 roundup articles", "55 roundup articles", "recurring"), five for deep-dive
  citations and seven for script expansion, 24 open in all. `run_signals` reads stable keys off the facts —
  `degraded:<segment>` for each `degrade()` row, `short-script`, `citations:<segment>` below
  `CITATION_FLOOR`, `ai-tells-shipped` (above `AI_TELL_SIGNAL_ABOVE`, the Opus escalation line), `voice-ratio` (Casey's share of the deep dive's words outside `VOICE_SHARE_BAND`),
  `run-failed` — and the schema pins each finding's `signal` to that day's set plus `other`.
  `_match` goes signal, then id, then a `difflib` ratio ≥ 0.72 on the title; a signalled
  finding never title-matches an item under a different signal.
- **`citations:deep-dive` reads the deep dive the way the hosts use it.** The roundup reads
  headlines back, so a title match finds its stories; the deep dive argues from its sources
  and paraphrases them ("Prop 45", "the first big Santa Ana event"), and the same matcher
  found 25 of 38 hand-labelled October deep-dive sources, with 2 false positives — sources
  it missed were filed under "Additional sources provided" in the public notes.
  `match_deep_dive_to_script` reads only the deep-dive section and wants
  `_DEEP_MATCH_MIN_TOKENS` (3) title-or-summary words in one host turn, each rare there
  (`_MATCH_RARE_MAX`): 35 of 38, none false. Naming the outlet was tried and left out (one
  gained, one false). "who" and "which" joined `_MATCH_STOPWORDS`; no October roundup match moved. **The source a deep dive is *about* gets its own path** (2026-11-06, `_deep_dive_subject_match`): its subject words are the section's most used ("bear" 18 times), so the rarity rule matched a one-source deep dive 0 of 1, and three same-story pipeline reports 1 of 3 the night before. One host turn saying half the headline's words (`_DEEP_SUBJECT_TITLE_RATIO`, at least 3), however often, now counts too; words the welcome says don't (`_welcome_words`: the weather's town names gave the one false credit found, "changes / Williams / Lake"). Over the 896 committed deep-dive sources it credits 71 more, and the 12 from July on all check out. Same-story reports whose headlines share few words with the script (2026-11-05's APTN and My Cariboo Now) still miss. **Two adjacent turns count together for the headline test** (2026-11-19, producer-approved): on 2026-11-13 the deep dive was about The Tyee's "After a Megafire, Clinton Faces Floods and Landslide Warnings", but the hosts passed the story back and forth and no one turn held 3 of its words. Replayed over 922 committed sources the pair window credits 18 more; about three ride on generic words ("money / build / tools", "react / study / problem"), 3 of the 4 from July on check out. Run on the summary-word (rarity) test it credited 46, with "call / change / day" and "stop / past / like" among them, so pairs stay off that test. The roundup's matcher keeps one turn: there adjacent turns are often different stories. **A named outlet counts as one of the three words** (2026-12-02, `_outlet_pattern`): the 12-02 review reported 1 of 4 deep-dive sources matched when the hosts had told three, by name ("Hackaday's builder wired an Arduino Nano into ... an XJ Cherokee's", "WIRED, reprinting Grist, describes a warehouse behind a church"). "Jeep" and "café" were the section's most used words, the script said "engine computer", never "ECU", and the theme's own words ("repair", "culture") are welcome boilerplate. The October finding (one gained, one false) predates the hosts naming their sources. The name must appear as whole words: a prefix match let "BC Gov News" credit two turns that said "government", and "My Cariboo Now" one that said "Cariboo-Chilcotin ... now". Replayed over 976 committed sources it credits 7 more (The Narwhal, EarthSky, Boing Boing, Hackaday twice, My Cariboo Now, WIRED), each read against its turn, and loses none. De-pluralising tokens was tried too: 13 gained but 4 lost, because a stem is more frequent and so less often rare. **The outlet's short name counts too** (2026-12-12, roadmap `citations:deep-dive`): the hosts say "APTN" and "Al Jazeera", not "APTN News" or "Al Jazeera English". `_outlet_pattern` also accepts the name without a generic last word (`_OUTLET_GENERIC_TAIL`: news, english, online) when what is left is two words or an acronym of 4+ letters, never an ordinary word ("Global" from Global News, "Hackster"). A placeholder source ("Unknown Source", "Seeded Content", a masked newsletter address) falls back to the title's outlet: 12-10's My Cariboo Now source was matched on the words "unknown source". Replayed over 1,017 committed deep-dive sources it credits one more (10-19's Al Jazeera story, told and named) and loses none. It does not clear 12-10: APTN's source was named in three turns, but its feed summary is a teaser and the hosts told the story's body (the committee vote, the consent amendments, Section 35), so no turn held a rare title word. Crediting an outlet named in two or more turns was tried and left out: it credited 12-10's APTN, and 10-17's My Cariboo Now listing, whose two mentions were other My Cariboo Now items from the election research.
- **The review reads the job log as UTF-8** (`fetch_job_log`, 2026-11-13). GitHub serves it as `text/plain` with no charset, and `requests` falls back to ISO-8859-1, so the script's "Pâtur'ajuste" reached the review as "PÃ¢tur'ajuste"; every nation name in a finding, evidence line or roadmap title would have been mangled the same way. It now decodes the bytes itself.
- **`voice-ratio` reads who spoke, not how long a turn runs.** The Casey/Riley voice ratio
  compares average deep-dive turn length, and the persona gives Casey the shorter turns, so the
  symmetric (0.8, 1.25) band fired 11 nights in 60 (0.68–0.79 low, one 1.26) with Casey on
  39–54% of the deep dive's words every time: no night where one host carried it. The signal
  now keys on that share (`Deep dive words Casey: N%`, `VOICE_SHARE_BAND` 35–65, zero
  firings over the same 60 nights); the ratio stays in the numbers table.
- **`short-script` fires on what shipped, not on the first draft.** It keyed on the
  "Script complete but short" line, so a draft the expand pass carried past target
  (2026-09-28: 2,877 → 3,548) still counted as a sighting and the item could never go quiet.
  It now needs `quality.script_words` under the target too. The same review (20 sightings to
  2026-10-09) showed one section pass recovering about three quarters of its ask (2,517 →
  3,272), so the expand retry runs up to `EXPAND_MAX_PASSES` (2) and stops on a pass that adds
  nothing. On Haiku 5.5 the second pass is about $0.002 a run that needs it.
- **`short-script` fires only under `SHORT_EPISODE_WORDS` (2,800) since 2026-10-27.** The
  manifesto made a thin day shipping short the design (one expand pass, a 2,400-word floor),
  so under target is no longer a problem by itself. The old publish floor is the line where
  a short episode still is one.
- **The polish is given the draft's word count and a floor** (`polish_length_floor`,
  `_polish_length_addendum`). After the expand pass reached target, the polish still cut 4–14%
  (2026-10-26: 3,659 → 3,272, no aired repeats to remove) against a prompt that already said
  "do not shorten". `EXPAND_POLISH_ALLOWANCE` (6%) covered the small trims only. The floor is
  the target, or the draft itself when the expand loop fell short.
- **The first sighting's wording is kept for the life of the item.** A detail rewritten
  nightly is a daily diff on a file nobody asked to change. For the same reason the block is
  in ledger order rather than sorted by recurrence, and its header dates the *reviews that
  produced the items shown* rather than the run — dating it by the run put a one-line diff on
  ROADMAP.md every night, which is how a generated file teaches its reader to skip it.
- **An item closes when its signal stops appearing** — `SIGNAL_QUIET_DAYS` (3) days absent
  from the facts, not when the model stops mentioning it; and a present signal keeps its item
  open on nights the model says nothing. A day whose log could not be read closes nothing: no
  facts is not a fix. Items without a signal fall back to `ROADMAP_RETIRE_DAYS` (14) of
  silence, **pending ones included** — twenty single sightings from August were still in the
  prompt in late September. Only items the tool wrote (`source: "review"`) retire; seeded and
  hand-written items are exempt, a human wrote them and only a human closes them. A retired
  item stays in the ledger with its count restarted, and `ROADMAP_MIN_OCCURRENCES` new
  sightings bring it back. The prompt shows only the `_CLOSED_SHOWN` most recent closed items.
- **The review's facts about runs must match the schedule.** Until 2026-09-23 the trigger
  labels still mapped the retired three-cron ladder: the backstop read as "Fallback 2, 291
  minutes late", the review's own run as a trigger that never finished, and the Worker's
  rungs as manual dispatches — and the most-sighted roadmap item (ten reviews) was that
  mislabelling. `_trigger_label` now reads the event: `schedule` is the backstop, a dispatch
  within `DISPATCH_WINDOW_MINUTES` of a rung is the Worker, anything else is a person; the
  row for `GITHUB_RUN_ID` is marked as the review's own. When there is no successful run the
  log comes from the newest failed one. The backstop passes `--skip-if-reviewed`, so a night
  rung 3 already reviewed is not reviewed twice.
- **It runs after the review is on disk**, inside a `try`, and `main()` swallows what escapes.
  A day without a distillation costs the roadmap a day; a distillation that raises would cost
  the review. Skip it with `--no-roadmap`; `--no-llm` and `--dry-run` already imply it.

The `review` job stages `ROADMAP.md` and the ledger alongside the review — a stage that writes
a tracked file that no step stages sits permanently dirty and breaks the next rebase.

**Two roadmap items were the check's own bugs (2026-10-08).** Both sat open for days, each
recurring every night, which is what prompted a weekly agent pass over the open items:
- `degraded:script/cohere` (5 sightings): `cohere` was in `requirements.txt` but never in
  `requirements-lock.txt`, which is what every workflow installs, so turning `USE_COHERE` on
  on 2026-10-03 produced a nightly `ModuleNotFoundError`. `tests/test_requirements_lock.py`
  (ported from `super-rss-feed`) now fails when a requirement is missing from the lock or
  outside its specifier.
- `degraded:publish/r2-sync` (12 sightings): the feed-reference check matched every
  `url=`/`href=` with `/podcasts/` in its path, so a cited `vox.com/podcasts/...` article in
  the 2026-09-22 show notes read as a missing R2 object every night. Only the show's own
  `url` / `audio_base_url` name R2 objects now, and the degrade row names the unresolved keys
  instead of counting them. The review had said "restore the object to R2": the narrative
  describes symptoms well and diagnoses them badly, so the fix starts from the signal and the
  log, never the review's suggested remedy.

### The review reaches `feed-local` the morning it is written (2026-10-10)

`super-rss-feed` reads `episode-reviews.xml` into `feed-local.json`, but its nightly runs at
04:00 UTC (06:00 from 2026-10-18) and this review lands at about 10:05, so every review reached the reader beside the
*next* day's episode. The review job now waits until the review is live on Pages (it publishes
a minute or more after the gh-pages push), then dispatches that repo's `refresh-editorial.yml`
with the scheduler PAT, the one token with Actions write on both repos. The refresh spends
nothing. The step is `continue-on-error`: a miss costs only the same-morning copy, because the
nightly still picks the review up.

### A failed run's review names why it stopped (2026-12-11)

On 2026-12-11 OpenAI's prepaid balance ran out partway through the 08:05 UTC render, after the script stage had committed. The 1-character TTS preflight had passed: a few cents is enough for one character and not for an episode. All three rungs exited 79, and the producer topped up and re-ran by hand at 13:18 UTC. The log said all of it ("💳 OpenAI billing quota exceeded" and "Process completed with exit code 79"), but `scan_log` collected only ⚠️ and `::warning::` lines. The review said the facts recorded no reason and sent the producer to check the credentials and the focus rotation. `scan_log` now reads the job's exit code and the credit-wall line, and the `run-failed` evidence names them ("exit 79: a provider is out of credits; only a top-up restores service (OpenAI billing quota exceeded)"). `EXIT_MEANINGS` mirrors `podcast_generator`'s `EXIT_*` codes, with a test that keeps the two in step. The balance forecast that warns before the wall is #648's `openai-balance-low`.

### The review lists what Brave and Kagi were spent on (2026-11-18)

The producer asked for the episode report to show what each Brave and Kagi lookup was spent on.
The citations JSON already kept the research pass's log (`research.log`: agent searches, the
election roll call, Answers questions), but the roundup's body research wrote nothing: the
Kagi Extract reads (`_extract_roundup_stories`) and the Brave title searches
(`_research_roundup_story`) were visible only as totals in the run log. Both now log one row per
page or search, with its story and outcome (`used`, `read`, `refused`, `unmatched`, `failed`;
`no results`, `nothing longer`, `used (via host)`). A title search is logged only when the call
went out: the wrapper answers `[]` for a walled or spent meter as well. `render_research` lists
the paid rows under their service on the review page (not the RSS copy); pages read, candidate
profiles and a reused ballot pass cost nothing and stay off it.

**The list says what it misses (2026-12-31).** The page showed "Brave Search (7)" on a night the run
counted 13. The other six were the deep dive's thin pages: `_fetch_article_body` searches a story's
title, then its address, when the free fetch comes back short, and it never logged either. It now
logs a `page-search` row per call sent, and `render_research` prints the run's own call count
(`calls_by_service`) whenever the list is shorter. The lookups #705 answers from what the run already
had were only in the job log; the section now ends with them.

## Third-party text in the episode notes, and fetches of outside URLs (2026-10-03)

The episode description is HTML inside a CDATA section of the public RSS feed, and it quoted
feed titles, bylines and links verbatim (`<a href="{url}">{title}</a>`). A title carrying markup
reached Apple Podcasts and Spotify as markup, a `javascript:` link as a link, and a single `]]>`
would have closed the CDATA early and made the whole feed unparseable. `super-rss-feed` now
sanitizes its feeds at the source (its `docs/decisions/sources.md`), but seeded and emailed items
do not pass through it, so the show escapes at its own boundary too: text is
`html.escape(..., quote=False)`, a link needs `_public_http_url`, and CDATA goes through
`_cdata_safe`. Past episodes keep their stored notes until they are re-published.

`_public_http_url` also guards every fetch whose URL came from outside: article author and
metadata lookups (feed links) and `_fetch_page_text`, which serves the research pass's
`fetch_page` tool with a URL the model chose. What those reads return is saved in the public
citations JSON, so a loopback, private or link-local (cloud metadata) address is refused, and so is
a redirect that lands on one. It checks the literal host only; DNS is not resolved.

**2026-10-04: the fetches go through `_get_public`, and the bespoke feed through `_cdata_safe`.**
`_get_public` resolves each hop's hostname and refuses it unless every address is global (an
unresolvable name too), and follows redirects by hand (at most five, cookies carried), so a hop into
a private address is never requested rather than requested and then not read. On GitHub-hosted
runners this buys little today (nothing listens on the runner's private addresses, and Azure's
metadata service needs a `Metadata: true` header these fetches never send); it was built because the
reads are published, `fetch_page`'s URL is the model's choice and so steerable by any page it read
earlier, it cost about 30 lines and no dependency, and a self-hosted runner on a home network would
turn the gap into a way to publish a LAN admin page. It checks but does not pin: `requests` resolves
again, so a rebinding DNS server with a zero TTL can still slip between the two lookups. Behind a
proxy that does its own DNS, a name the runner cannot resolve is refused. `super-rss-feed` has the
same guard as `sanitize.get_public`.

The parked bespoke feed's two CDATA bodies now go through `_cdata_safe` too. Every value
interpolated into that description was already `saxutils.escape`d, which turns `>` into `&gt;`, so
`]]>` could not reach it; the wrap keeps the invariant uniform, and a test fails on any f-string
CDATA in the repo that is not wrapped.

## Haiku 5.5 for every Haiku and Sonnet role (2026-10-08)

Haiku 5.5 costs $0.10 / $0.50 per million tokens for prompts up to 100K: a tenth of
Haiku 4.5 and a twentieth of Sonnet 5. In September Sonnet 5 script writing and polish
were about $15 of the show's $21. Every Haiku call moved to it (`HAIKU_MODEL`), and so
did every Sonnet role, by changing what an unset `CLAUDE_SONNET_MODEL` means. The roles
kept their name so the repository variable and the per-role overrides still work.
There was no trial: the producer accepted a few odd episodes as the price of learning
the model.

What protects quality:

- **The Opus polish escalation is unchanged.** If Haiku drafts trip more tells,
  `select_review_model` sends polish to Opus more often. That is the backstop working,
  and it costs far less than a Sonnet draft every day. Watch the escalation rate.
- **Declines retry on Sonnet 5.** Haiku 5.5 runs safety classifiers that Haiku 4.5 did
  not, and it has no server-side fallback. The show reads crime, election and health
  news, so `send_claude` retries a decline once on `claude-sonnet-5` and `degrade()`s.
  Haiku calls made directly through `client.messages.create` get no retry. A decline
  there reads as an empty reply, and each caller's existing fallback handles it.
- **Thinking stays off on small calls.** Haiku 5.5 thinks by default and thinking
  shares `max_tokens`, so every Haiku call passes `thinking_off(model)`.

To move the Sonnet roles back: set the `CLAUDE_SONNET_MODEL` repository variable to
`claude-sonnet-5`, or set `CLAUDE_SCRIPT_MODEL` alone to move only the script writer.
The same text counts as about 30% more tokens on Haiku 5.5's tokenizer, so token
totals in the run log jumped that day without the workload changing.

**What the first four nights showed (2026-10-12).** Two of the protections above did not
hold. The escalation never fired: Haiku drafts scored 0–1 pre-polish tells, under the >3
threshold, so 0 of 4 episodes reached Opus (Sonnet 5: 17 of 85). And the token budgets were
still sized for Sonnet:

- **Fact questions** (`_resolve_script_questions_with_brave`) cut its JSON at
  `max_tokens=300` every night, and its `except` only printed. No Answers query ran from
  10-09 to 10-12. It now has 1000 tokens, asks for at most `SCRIPT_QUESTION_LIMIT`, and
  `degrade()`s as `script/fact-questions`.
- **The debate summary** (`extract_debate_summary` and its batch twin) had 1000. On
  2026-11-26 both paths cut the JSON mid-string ("Unterminated string ... char 2939") and
  the memory got the keyword fallback; the 11-15..11-25 summaries had already run 2,290 to
  2,992 characters, right at the cap. `DEBATE_SUMMARY_MAX_TOKENS` is 2000 on both paths;
  the cap bills only what is used.
- **The script** spent all 24000 tokens thinking at Haiku's default `medium` effort, so
  every aired draft was the low-effort retry. It now has 64000, as do its retries.
- **Polish** used 18,418 of 24000 at low effort, so `POLISH_MAX_TOKENS` is 64000 on both
  paths. **The research agent** truncated at 12000 on the 10-10 ballot pass and was doubled.

`BRAVE_ANSWERS_CALL_LIMIT` was refit from 8 to 4 off the measured months (about $0.041 a
query, mostly input tokens) so the $5 Answers credit lasts the month.

**Two Answers plans, failover on 402 (2026-11-26).** The producer added a prepaid Answers plan
($3 plus its own $5 monthly free credit) beside the free-credit-only postpaid one. Brave scopes
a key to one plan, so the prepaid credit was unreachable with one key. `BRAVE_ANSWERS_API_KEY`
stays the postpaid key and `BRAVE_ANSWERS_FALLBACK_API_KEY` is the prepaid one: a 402 on the
primary moves the rest of the run to the fallback (`script/brave-answers-failover`). Postpaid
goes first so both free allowances are spent before the paid $3. The limit went back to 8 a
run (~$10/mo), the paid $3 is the buffer for heavy weeks. Each run starts on the primary, so
once it is spent for the month a night costs one refused (unbilled) request before failing over.

**The polish now says how it ended (2026-10-13).** `models.review` in the citations is the model
`select_review_model` *chose*, not proof its text aired. From 2026-10-07 the batch polish was
discarded on about four nights in seven (the rewrite landed under `MIN_SCRIPT_WORDS` in
`_polish_valid`), after which a second, real-time polish was paid for or the unpolished draft
shipped, with no degrade row and a credit naming a model that never edited the script. Three
changes, none of which alters what airs:

- **`episode.models.polish`** is `batch`, `realtime`, `skipped` (the clean-draft fast path) or
  `original`. A polish-model trial groups episodes by (model, outcome), never by model alone.
- **`original` calls `degrade('script/polish')`**, so it reaches the job summary, the nightly review's
  facts and the roadmap as `degraded:script/polish`. The credit then reads
  `Script Review Model: none (unpolished draft)` instead of naming a model; so does `skipped`,
  where no model was selected at all (`_review_credit_label`). A discarded polish `degrade()`s every
  night it happens, so `degraded:script/polish` will sit on the roadmap while the pattern lasts: the
  cause is known (the rewrite lands under `MIN_SCRIPT_WORDS`), and the item is the trial's scoreboard.
- **The weekly reviewer records its own model** (`*Reviewed by: …*`). `CLAUDE_REVIEW_MODEL` pins it;
  until 2026-10-13 it followed `CLAUDE_SONNET_MODEL`, which changed to Haiku 5.5 on 2026-10-08, so
  the grades on either side of that date came from different graders.

**The weekly review also prints the reader's own verdicts, by polish arm** (2026-10-14).
Story-choice ratings cannot grade a polish model, because the polish never changes which stories
air; the reader's keep / meh / skip on each episode can (`review.html` in `super-rss-feed`,
"How was the episode?", saved as `rating: 'episode'` rows in its `feedback/` files). The report
opens with a table built in Python, not by the model (`verdict_table`): the last 28 days of
verdicts joined by date to each episode's citations and grouped by `models.review` and
`models.polish` (`original` is the unpolished draft; `not recorded` is every episode before
2026-10-14). It sits first because the issue body keeps the first 65,000 characters, so a cut
takes the long model report, never the table. It reads the feed repo's files over the GitHub
contents API, one request per save date (the step passes `GH_TOKEN`: unauthenticated, a shared
runner IP gets 60 an hour). A failed read does not stop the others, and is counted; finding no
file at all in the window is reported too, because the reader reviews articles most days, so
"no episode verdicts" would otherwise hide a changed repo, path or token. A failure building the
table is one line in the report, never a failed review.

What the table can and cannot say. The arms of a polish trial differ in `models.review`; the
outcome splits each arm into nights the polish shipped (`batch`, `realtime`) and nights the draft
aired unpolished (`original`), so read the `batch`/`realtime` rows against each other. Count the
**Rated** column, not Episodes: at 7 rated per arm only about a 5-keep gap shows (1 against 6, or
2 against 7); at 14 per arm about 6 (6 against 12 is p = 0.046, 7 against 11 is p = 0.24); a row
with fewer than about 5 rated is an anecdote. Rows pool by review model and outcome only, so the
report warns when the window holds more than one script model. `models.review` is the model
selected for the polish: a Haiku refusal retried on the fallback model (a `claude/refusal` row),
and other calls that use `POLISH_MODEL` (the roundup-order repair), are not separated in `models`.

`CLAUDE_REVIEW_MODEL` is also read by `episode_review.py` (the nightly review, and the roadmap
distiller through `ROADMAP_MODEL`). It is passed only to `periodic-review.yml`; passing it to
`daily-podcast.yml` would move both off Haiku.

## Theme-fit signals for the nightly review (2026-11-03)

The 2026-11-03 nightly review said "Nothing. The run needs no follow-up." for an episode the producer
flagged the same morning: four stories in the roundup's theme block at the 4th-41st charter
percentile, and a deep dive that aired one source at p58 while candidates at p85-98 went unused. The
review reads the run's own facts, and by those the run was clean: nothing degraded, curation did what
it was written to do. Only the producer's ear, then a manual comparison of the feed's charter scores,
found it.

`theme_fit_line` now prints those comparisons in the script stage (pure Python over `_theme_score` and
`_theme_score_raw`, no API call), and `run_signals` turns them into three signals:

- `off-charter-theme-block`: a story filed `theme`/`theme_adjacent` under p`THEME_BLOCK_MIN_PCT`. The
  charter gate in `_annotate_roundup_blocks` should make this impossible, so the signal is its guard.
- `off-theme-deep-dive`: a non-local deep-dive lead under p70, the Cariboo bar's floor.
- `thin-deep-dive`: one source while 2+ non-local candidates at the promotion bar (p85, raw 40) sat in
  the roundup or the cut list. A one-source deep dive on a day with nothing better is not a signal.

The tail and the kicker are off-theme by design and never counted. Thresholds mirror
`podcast_generator`'s constants; a test pins them together.

## Outside fetches are bounded in size and time (2026-11-11)

A code review found `_get_public` checked where a URL pointed but not how much it sent or for how
long: `timeout=` bounds each socket read, not the call, so a page that drips bytes holds the run.
The first fix read the body in chunks and checked a deadline between them. It did not work: requests
yields a chunk only once it is full, so a server sending one byte every half second never reached the
check (a 2-second cap took 20 seconds against a local test server). The clock is now a daemon thread
and `join(MAX_FETCH_SECONDS)`; an overrun is abandoned and returns None, like a refused URL. The size
cap (`MAX_BODY_BYTES`) is still enforced while reading. `generate_bespoke.py` and `twit_harvest.py`
fetched page URLs with a bare `requests.get`; both now go through the guard.

`super-rss-feed` carries the same guard (`sanitize.get_public`) and got the same change.

## Fact questions come from the script, never the prompt's example (2026-12-08, the producer's call on 12-07's note)

`_resolve_script_questions_with_brave` asks Haiku for the script's unanswered factual questions
as search queries, and its prompt gave one example query about a truck battery's weight. Haiku
returned that example, or close to it, on 2026-12-03, 12-05 and 12-07, with no such truck in any
of the three scripts. Each time it spent a Brave lookup (Answers is held to 8 a run) and handed the
polish an answer about trucks. The example is gone; the prompt asks for queries built from the
script's own names and terms. In Python, `_question_in_script` keeps a query only when at least
half its capitalised words, and half its words of four letters or more, appear in the script as
whole words; a dropped query is printed. Same lesson as the cold open: the model copies its
instructions' examples. Saves up to one lookup a night; no new call.

## The weekly review blanks any run of a note's words (2026-12-08, the producer's call)

The weekly script review is public (`reviews/` and its issue), and `scrub_notes` blanked a producer
note only where the reviewer quoted the whole of it. The reviewer quoted single sentences instead,
in other case, punctuation and markdown, and every weekly report from 2026-10-18 to 12-06 carried parts of the
producer's notes; the older ones listed every note in a verdict table. `scrub_note_runs` now blanks
any run of `SCRUB_MIN_WORDS` (5) consecutive words from a note, case- and punctuation-blind, when the
run holds a word of five letters or more (so "at the end of the" is nobody's quote), and a quotation
left holding a blank becomes the marker alone. The published reports in `reviews/` were rescrubbed
with the same function against the notes in `curator-data`, and the leftover note fragments in code
comments, tests, rule files and decision records (about thirty, missed by the 12-05 paraphrase pass)
were paraphrased with their dates. The issue bodies of past weekly reviews still carry the quotes.


## Billed cost beats the estimate (2026-12-16)

Every cost figure here was list price × counted calls: `_CLAUDE_PRICES`, `_OPENAI_TTS_USD_PER_M_CHARS` and `_FLAT_USD_PER_UNIT`. The providers' own exports disagreed in both directions. Brave Answers billed $5.94 for 115 requests in November ($0.0517 each, not the $0.041 here), and Kagi billed far less than the curator's per-call price. The $35/month cap covers every vendor, so the evolution policy's cost-per-episode signal was measuring our price table, not our spend.

A scheduled Claude task now downloads each console's CSV export weekly and pushes it to `zirnhelt/API-cost-manager/exports/<date>/`. That repo attributes each key's spend to a repo (shared Brave Search and Cohere keys split by each repo's counted calls that day) and writes `costs/billed_daily.json` and `costs/calibration.json` to `curator-data`. It reads this repo's estimates from `podcasts/reviews/index.json`, so the index keeps `cost_by_service` and `calls_by_service`.

`evolution_policy` (1.0.5) prices each day billed first. A day the exports don't cover yet uses estimate × the repo's 28-day "all" ratio when that ratio is in [0.25, 4] and under 21 days old, otherwise the plain estimate. Billed figures rewrite the last 35 days of `health.jsonl`. A window that mixes billed and estimated days is not judged on cost, because the change would be the basis switching, not the spend. Design: `zirnhelt/API-cost-manager` `docs/superpowers/specs/2026-12-15-billed-cost-feed-design.md`.

## Fact resolution reuses the night's research, and Answers is priced on tokens (2026-12-30)

Fact resolution sent its four detected questions to Brave Answers every night. Dec 17-30, 25 of the 56 re-asked something the deep-dive research pass had already searched that night with nearly the same words, or a fact its block already stated (12-27: the Global Burden of Disease figures, the SFU autism study). `_answer_from_research` now answers such a question from that research: a block line holding 80% of the question's content words, from its best-matching sentence, or else the saved result of a research query sharing 60% of them (`_RESEARCH_RESULTS`). The polish gets that text in the same `Q:` slot and still sees the whole block as research insights. Questions of under four content words are always asked. Expect about two fewer Answers calls a night (~$0.07 of Answers credit). The run report counts the reuse ("Lookups reused, not paid for").

The Answers estimate was a flat $0.041 a call, refit in October, although each call logs its `total_tokens` and the plan bills $4/1000 queries plus $5 per million tokens. It is now that formula per call (`_BRAVE_ANSWERS_USD`), and the flat figure only for a call whose usage block was missing. At ~7,400 tokens a call the two agree; November billed $0.0517 a request, which a heavier token count explains and a flat price can't.

## A green run is not the run that made the episode (2026-12-27)

The 12-27 episode shipped at 1:24 AM, then "Check the Sunday Meta Moment aired", the last step, turned its run red. The 2:05 rung found the episode, skipped `generate-podcast` and went green. `_generating_run` took the first green run, so the review read a log that does not exist: no spend chart, no script or citation numbers, no fallback rows, and no cost for the night in `index.json` or `openai_balance.json`. It now takes the first run, green before red, whose generating job was not skipped, and the page's run link and "Done at" tile follow the same choice. Costs one or two extra Actions API calls a night. The Meta Moment check still goes red: that is its job.

## The branch cleanup deletes only finished work (2026-12-27)

"Cleanup Merged Branches" never asked whether a branch was merged: its daily scan deleted every `claude/*` branch without an open PR. On 12-27 it deleted an unmerged branch under three minutes after its push; the commit survived only in the session's container. The scan now deletes a branch that adds nothing to `main`, or whose tip is the head of a closed PR (squash merges never look merged to git). Anything else, a failed lookup included, is kept with a notice. The cost is that abandoned branches with no PR stay until someone deletes them.

## A second grader from outside, beside Haiku's (2026-12-31, the producer's request)

Haiku writes the script and Haiku grades it. Over the first 27 graded nights the grade hardly moved: show_values was 4 on 26, mission on 25, host_differentiation on 22. source_fidelity was scored without the sources. The producer asked for the script to be graded outside, and approved a second grader shown beside Haiku's rather than replacing it.

`outside_grader.py` asks `gpt-6-luna` for the same six scores and, for any at 3 or lower, the script line behind it. A quote that is not in the script is blanked.

**Why the script stage and not the review job.** The writer worked from page text of up to 8,000 characters a story. Only 200-character summaries reach the citations, and judging fidelity on those would call true claims invented. Keeping the full text for the review job would mean committing other outlets' articles, or uploading them as an artifact of a public repo. In the script stage the text is already in memory, the claim check has just read it, and the OpenAI key is there. The call is the stage's last step, after every file is written, with one try and a 90-second limit.

**What stays private.** The review is public, and the claim check never publishes a claim it doubts. The line behind a low source_fidelity score follows that rule: it goes to curator-data (`podcasts/outside_grade_lines.json`, 90 days) and the page says so. Lines behind the other five are shown.

**What it is not sent.** Listener mail and the producer's seeds, which the claim check does read: they would be going to a second company. The prompt tells it not to mark the script down for listener mail.

**Haiku stays in charge.** The evolution policy's undo rule rests on the Haiku series, so the outside scores live in their own file and feed nothing. The two-week comparison counts only nights on which Haiku also had the sources: rows with `grader_version` 2 or later, which PR #707 adds. Until then the page shows both scores and counts no night. After 14 the page says it is time to pick, with each grader's averages and how often they differed per dimension.

**Cost.** About 40K tokens in and 1K out: half a cent a night, $0.15 a month. The prepaid balance estimate now counts every `openai-*` service, not only TTS.

## The bespoke show is retired (2026-12-31, the producer's call)

The bespoke show ("Deep Dives") published one long-form debate episode, on 2026-03-15 (two earlier renders from that weekend were pulled from the feed, and their files are still on `gh-pages`). Its only voice was OpenAI's `tts-1`, which shuts off on 2027-01-06. Offered a move to Chirp or retirement, the producer chose retirement.

**What went.** `generate_bespoke.py`, its workflow, its settings (`config/bespoke_config.json`), its debate memory, the three theme cuts only it mixed in (`bespoke-theme-*.mp3`), and the trigger in `seed.py` and `seed-content.yml` that started it once three pending seeds shared a tag. `seed-content.yml` no longer needs `actions: write`.

**The web page went too, the same day and on the producer's word.** `bespoke.html`, its credits block in `config/credits.json`, and its lines in `refresh-html-pages.yml` and `security-audit.yml` are gone. No other page linked to it, and it held the site's only link to the feed. Deleting it from `main` leaves the live copies up (`gh-pages` deploys keep old files, and nothing prunes R2), so `take-down-bespoke-page.yml` removes both, once, when it lands on `main`. It ran on 2026-12-31 and the workflow is deleted.

**What stays, and why.**
- The March episode for anyone subscribed: `bespoke-feed.xml`, its cover `Deepdives.png`, its audio (on R2 and `gh-pages`, not on `main`), and its script, citations and notes in `podcasts/bespoke/`. The full theme song and its credit lines stay with it.
- `config/bespoke_hosts.json`. The daily show seeds each host's `bespoke_anchors` from it, so removing it would change Riley and Casey.
- The seed `tag`, as a plain label. The producer's iOS Shortcut picks from `tags.txt` and sends the field, and GitHub refuses a `workflow_dispatch` carrying an input the workflow doesn't declare: dropping it would lose his seeds without a word.
- The `config/bespoke_config.json` line in `evolution/tunables.yaml`. Only the producer edits that file, and a forbidden path with no file behind it does nothing.

**The trigger had been broken since March.** `check_bespoke_trigger` read `s.get("tag", "").lower()`, which fails on a seed stored with `"tag": null`, as every untagged seed has been since 2026-03-17. Any tagged seed then ended `seed.py` with an error before the workflow's commit step, so the seed was lost. No tagged seed has been saved since 2026-03-15. Removing the check fixes it, and `tests/test_seed.py` covers it.
