# Evolution map: feedback loops in `curated-podcast-generator` and `super-rss-feed`

Written 2026-12-04 from a read of both repos (rules, workflows, the loop scripts, config, logs). It
describes what exists today, before any evolution machinery is added. "Verified" means I read the
code or the data; "not traced" means I did not.

## In short

- Both repos already have a lot of loops, but they mostly **observe and report**. Only the feed repo's
  calibration agent, feed-health and discovery jobs change anything on their own, and none of them
  measures whether the change helped.
- Three things the new policy needs do not exist yet: a **machine-readable per-episode grade**, a
  **before/after measurement** of any change, and a **PR + CI path** for self-made changes (today they
  push straight to `main` or are merged by a scheduled task that lives outside the repos).
- The feed repo already has an envelope: `config/calibration_bounds.json` (whitelist, min/max, max
  step, caps, flip-flop guard, `forbidden`). `tunables.yaml` should absorb it, not sit next to it.

## Podcast repo (`curated-podcast-generator`)

| Loop | Cadence | Reads | Can change | Falls short |
|---|---|---|---|---|
| **Run self-repair**: `segment()`/`degrade()`, `api_retry` (3 retries, 2 s base), budget preflight, billing-wall detection, exit codes 75-79, `recover` stage (re-renders the last 3 days' orphaned episodes), Worker ladder + 4:05 cron backstop | Every run | Provider errors, run state | The current run only (fallbacks, skipped segments, re-renders) | Retry counts, delays and timeouts are code constants, not config, so nothing can tune them safely. Time to self-repair is derivable from run timestamps but never recorded. |
| **`episode_review.py`** nightly review | Nightly, after the last cron rung | Actions run logs and job logs, script, citations, storyboard; judges storyboard fidelity | The review page, `episode-reviews.xml`, the `ROADMAP.md` block between markers, `podcasts/roadmap_ledger.json`, per-night metrics (`audio_minutes`, `script_words`, `tell_hits`, cite %, `cost_usd`) and the adherence heatmap | Findings are prose. Metrics are saved per night but never compared to a baseline, and a finding is never tied to the change that caused it. Closes items by absence of a signal for 3 days, not by measuring a fix. |
| **`review_scripts.py`** weekly script reviewer | Sunday 09:00 UTC | Last N days of scripts (excerpted to 8000 chars each), mission/config, recent prompt/code diffs, the producer's keep/meh/skip verdicts from `curator-data` | `reviews/review_<date>.md`, a `script-review` GitHub issue, a verdict table in `curator-data` | Scores (1-5 per dimension) exist only inside markdown tables: **no structured per-episode grade**. Weekly, so up to 7 days of latency. Blind spot: the 2026-11-29 review notes the News Roundup was omitted from every script it saw ("omitted for length") and could not be scored. The grader model follows `CLAUDE_REVIEW_MODEL` or `SONNET_MODEL`, so a model change shifts the baseline (the report records the grader, which helps). |
| **`standing_notes.py`** | Weekly | Listener/correction email | Opens a PR for `config/standing_notes.txt`; never auto-merged | Fine as is. This is the proposal pattern the new policy should copy. |
| **Content memory**: phrase ledger, episode memory (35 days), host personality memory, aired ledger, dedup against 7 days of citations | Every run | Past scripts and citations | In-run prompt context | Per-run learning, not config evolution. Out of scope for the envelope. |
| **Roadmap fixer / triage** (scheduled Claude tasks) | Daily / weekly | Reviews, `ROADMAP.md`, `proposals/decisions.json` | Per the feed repo's CLAUDE.md: opens and **merges** `claude/roadmap-*` PRs in both repos, writes `proposals/queue.json` | **Lives in your scheduled tasks, not in either repo.** I have not read its prompt. It is a second auto-merge path outside any envelope, and it would collide with a "one auto-tune at a time" rule. |
| Other: `tts-eval.yml` (`evaluate_tts.py`), `backfill-adherence.yml`, `security-audit.yml` | Scheduled / manual | TTS samples, logs | Reports | Not wired to any change. |

Podcast-side tunables today: almost none are in config. `config/` is hosts, themes, prompts, credits,
psa, pronunciations. Word targets and retry settings are constants in `podcast_generator.py`.

## Feed repo (`super-rss-feed`)

| Loop | Cadence | Reads | Can change | Falls short |
|---|---|---|---|---|
| **Calibration agent** (`calibration_agent.py`, Haiku 5.5) | Sat 13:23 UTC | 14-day run stats, the feedback audit, its own memory | Whitelisted knobs in `limits.json`, `podcast_schedule.json`, `scoring_modifiers.json`, `feed_slots.json`; keyword additions. Clamped to bounds and max step, max 6 changes and 3 files per run, flip-flop guard | Live (the workflow sets `CALIBRATION_DRY_RUN=false` unless dispatched dry). **Commits straight to `main`, `[skip ci]`, no PR.** Up to 6 changes at once, so no attribution. `change_history.json` records rationale only: no after-metrics, no rollback. Its own 2026-11-28 log: no changes, and the remaining problems (news relevance, mid-band discrimination, theme routing) are all in forbidden prompt-level territory. |
| **Feedback trainer** / **feedback archive** | Weekly | Your article ratings (`curator-data`) | `config/feedback_examples.txt` (few-shot examples inside the scoring prompt), archive and ledger | Changes the scoring prompt's context weekly with no before/after check. |
| **`standing_preferences.py`** | Weekly | "Bad" ratings with notes | Opens a proposal PR; merge adopts, close declines | Human-gated already. Keep. |
| **`article_review_audit.py`** (+ `fit_reader_model`) | Weekly | Ratings vs pipeline scores | `reports/`, audit summary (feeds calibration), review-batch order | `scoring_weights.json` is described as fitted against ratings; **I did not trace what writes it.** |
| **Feed discovery / integrate / feed-health `--heal`** | Weekly | Candidate feeds, fetch health | `feeds.opml`: discovery PR **auto-merged** (threshold 65), heal committed to `main` | Source enable/disable is already automatic, outside any ledger, with no outcome check. |
| **Weekly report** (`generate_weekly_report.py`) | Weekly | All of the above | `weekly-state-article.json` (`_changes`, `_actions`, `_verdict`) | Read by the podcast's Sunday Meta Moment and the roadmap fixer. The natural place for a ledger summary. |
| **Proposals** (`proposals/queue.json`, `decisions.json`) | Daily | Fixer writes queue, you decide in `review.html` | The fixer acts on your decisions | This is the "taste and direction" gate you described. It stays as is. |
| `refresh-hot`, `validate_podcast_feeds.py`, `FEED_LOG.md`, `FEED_HEALTH_LOG.md` | Various | Feed state | Feeds / logs | Observability only. |

## Gaps that shape the plan

1. **No grade series.** Signal (a) needs a per-episode number in a file. Today it is prose in a weekly
   report. Backfill is possible from the `reviews/*.md` score tables (26+ weeks), which gives a real
   baseline on day one.
2. **No attribution.** Calibration batches up to 6 changes weekly; the policy needs exactly one in flight.
3. **No PR/CI on self-made changes.** Bot pushes and `GITHUB_TOKEN` PRs trigger no workflows (documented in the
   feed repo's CI rule), so "CI must pass" needs a PAT-triggered run or the job running the suite itself.
4. **Auto-merge paths outside the envelope**: roadmap fixer (outside the repos), discovery PR, feed-health heal.
5. **Podcast tunables are in code**, not config. An envelope over code constants is not enforceable by diff.
6. **Cross-repo coupling.** A feed change moves the podcast's grades a day later, so the podcast's baseline is
   contaminated while a feed change is in flight.
7. **A standing rule conflicts with the brief**: the feed repo's CLAUDE.md NEVER list forbids putting scoring
   weights in `calibration_bounds.json`.
