# Evolution policy: design

Date: 2026-12-04. Repos: `curated-podcast-generator` (podcast) and `super-rss-feed` (feed).
Builds on [`docs/evolution-map.md`](../../evolution-map.md), which maps every loop that exists today.

## Intent

The two repos already find their own problems (nightly run review, weekly script reviewer, feedback
trainer, calibration agent) and route taste and direction to the producer through `proposals/`. The
producer wants the system to evolve more assertively: small tuning changes inside a defined envelope
merge on their own, are measured, and revert themselves if they hurt, so the producer reviews only
what matters.

Priorities, in order: (1) reliability: fewer failed runs, faster self-repair; (2) output quality:
higher script grades, better curation.

## Goals

- A change inside the envelope goes from hypothesis to merged PR with no human step, after CI passes.
- Every change is measured against a 7-day baseline and reverted automatically when it hurts.
- Every change, outcome and reason is in an append-only ledger, summarised weekly in the review feed.
- Exactly one auto-tune change is live **across both repos** at a time, so any movement has one candidate cause.

## Non-goals

- Changing prompts, personas, mission, editorial rules or anything that shapes tone. Those stay proposals.
- Replacing the roadmap fixer, the weekly triage or the Proposals tab. They keep their jobs.
- Speeding evolution past about one change a week combined. Attribution beats speed.

## Anti-goals (failure even if it works)

- **Death by small steps**: a run of individually-fine changes that walks a knob to the edge of its range
  and quietly lowers quality. Guarded by a cumulative drift cap (below), not just a step size.
- **A guardrail loosened by tuning**: a "threshold" that is really a check (a research call limit of 0
  disables research; a quality floor lowered lets more weak stories air).
- **Machinery that edits itself**: any path by which an auto-tune PR changes `evolution/`, its workflow,
  bounds, permissions or secrets.
- **A revert that never fires** because the metric is too slow or too noisy to cross its threshold.

## Decisions made with the producer (2026-12-04)

| Topic | Decision |
|---|---|
| Spend | **$25/month combined is the target; $35/month is the hard cap.** A change whose projected monthly spend would cross $35 is a proposal. While spend is above $25, only cost-neutral or cost-reducing changes auto-merge. The ledger summary reports progress toward $25. |
| Scoring weights (feed) | **Fitting-only tunable**: an auto-tune may change `scoring_weights.json` only to values produced by the weekly ratings fit, within bounds. Changes the feed repo's NEVER rule on weights in the calibration envelope; that rule is rewritten to say this. |
| Grade cadence | **Nightly Haiku 5.5 grade per episode**, anchored to the weekly Sonnet reviewer. |
| Lock | **One live auto-tune across both repos.** |
| Approach | **A: Actions-native** workflow and `evolution/` module in each repo. Cross-repo is read-only. |
| CI | **In-workflow tests**: the auto-tune job runs the full suite and the envelope check itself before merging. No new secret. |
| Existing auto paths (feed) | **Calibration becomes the feed's one-change proposer under the lock. Discovery auto-adds become source-enable auto-tunes under the lock. Feed-health `--heal` stays automatic (repair) and is logged as a confounder.** |
| Roadmap fixer | Read (done). A prompt edit is drafted for the producer's approval: never change a key listed in either repo's `tunables.yaml` (hand it to auto-tune as a hypothesis note on the Proposals queue instead), never touch `evolution/`. Its merges are logged as confounders automatically. |
| Starting thresholds | Grade: revert if 3 consecutive episodes fall more than `max(1σ of baseline, 0.3)` below the baseline mean (1-5 scale). Run health: revert on an extra failed night, cost per episode +15% or more, or median self-repair +60 min or more, over the 7 days after the change. Revisited after the shadow week. |

## Approaches considered

- **A. Actions-native in each repo (chosen).** Versioned, tested, changed only by reviewed PR;
  cross-repo stays read-only by construction.
- **B. Extend the roadmap fixer.** Least code, but the deciding logic would live outside version control
  (breaks hard stop 4), and scheduled-task usage limits can skip runs.
- **C. One orchestrator in the podcast repo.** Simplest lock, but needs a token that merges into the
  feed repo, widening a secret and blurring "cross-repo is proposal-only".

## Design

### Layout (same in both repos)

```
evolution/
  tunables.yaml      # the envelope; protected (hard stop 4)
  ledger.jsonl       # append-only; one JSON object per event
  state.json         # this repo's live change, if any (derived from the ledger, cached)
  grades.jsonl       # podcast repo only: one row per episode
  evolve.py          # CLI: propose | check | evaluate | revert | summary
.github/workflows/evolve.yml
```

`evolve.py` is one module per repo with a shared shape, not a shared package: the repos stay
independent (ponytail: duplicate ~300 lines rather than add a cross-repo dependency). A test in each
repo pins the shared ledger schema so the copies cannot drift apart silently.

### The envelope (`tunables.yaml`)

Allowlist. Anything not listed is out of bounds. Each entry:

```yaml
- id: limits.min_claude_score
  file: config/limits.json
  path: [min_claude_score]
  type: int
  min: 20          # hard bounds
  max: 30
  max_step: 2      # per change
  max_drift: 4     # cumulative |value - anchor| over the last 60 days
  anchor: 25       # value on the day the envelope was approved; moves only by human PR
  direction: both  # both | up_only | down_only (which way auto-tune may move it)
  guards: quality  # null | quality | reliability | cost  -> documents why a direction is set
  cost_effect: none # none | up | down  -> drives the spend rule
```

- **`max_drift` + `anchor`** stop death by small steps: auto-tune can never move a knob more than
  `max_drift` away from the producer-approved anchor, however many steps it takes.
- **`direction`** stops a tunable from loosening a guardrail: quality floors are `up_only`;
  research/call limits have `min > 0` so no tune can disable a check.
- **`cost_effect: up`** changes are blocked while trailing-30-day spend is above $25, and blocked
  outright if the projected spend crosses $35.

**Feed repo** absorbs `config/calibration_bounds.json` into `tunables.yaml` (then deletes it; the
calibration agent reads the YAML). Starting envelope: the existing knobs, tightened (bounds narrowed
around current values, `max_drift` added; quality floors `up_only`), plus source enable/disable for
discovery candidates (`feeds.opml`, add only, max 2 per change, score ≥ 65), plus `scoring_weights.json`
with `fitting_only: true`. The `forbidden` list carries over as documentation; the allowlist is what
enforces it.

**Podcast repo**: tunables must live in config, not code. A preparatory PR (normal review, no behaviour
change) moves these constants into `config/podcast.json` → `"tunables"`, read by `podcast_generator.py`
with the current values as defaults:
- Reliability: `api_retry` max retries and base delay, `BATCH_POLL_TIMEOUT`.
- Research volume (cost): `BRAVE_SEARCH_CALL_LIMIT`, `BRAVE_DEEP_DIVE_CALL_LIMIT`,
  `BRAVE_ANSWERS_CALL_LIMIT`, `KAGI_EXTRACT_CALL_LIMIT`, `TOPIC_PAGE_FETCH_LIMIT` (all `min ≥ 1`).
- Curation: `HOLD_MAX_DAYS`, `HOLD_MIN_FOCUS_HITS`, `URGENT_SCORE_THRESHOLD`, `ROUNDUP_MIN_STORY_WORDS`.
- Quality checks (`up_only` or tighten-only): `OPUS_QUALITY_HIT_THRESHOLD`, `CLEAN_POLISH_MAX_HITS`.

Exact bounds per knob are in the implementation plan, each with a one-line reason; the producer
approves `tunables.yaml` itself in the setup PR.

### Hard stops: how they are enforced

Enforced by `evolve.py check`, run in CI on every PR labelled `auto-tune` and inside `evolve.yml`
before merge. It fails unless **all** hold:

1. Every changed file is a `file:` named in `tunables.yaml`.
2. In each changed file, every changed JSON path is a listed `path:` (structural diff, not text diff);
   no key added or removed.
3. Each new value is within `min`/`max`, `|Δ| ≤ max_step`, `|value − anchor| ≤ max_drift`, and moves
   in the allowed `direction`.
4. Exactly one tunable changed (two for an add-only source batch, which is one tunable).
5. No path under `evolution/`, `.github/`, `requirements*`, `CLAUDE.md`, `.claude/`, `docs/`,
   `config/prompts.json`, `config/hosts.json`, `config/credits.json`, `config/standing_*`,
   `config/*interests*`, `config/quality_charter.txt`, any `*.py` changed.
6. Spend rule (above) holds, using the change's `cost_effect` and the trailing-30-day spend.
7. The change is not blocked by the 14-day retry rule.

Since the allowlist is file-and-path exact, prompt text, personas, TRACE and attribution rules
(citations, credits, `generate_citations_file`, the SOURCED OR UNSAID rule), permissions, secrets,
dependencies and the machinery itself are unreachable without a human PR. Changing `tunables.yaml`
bounds is a human PR by rule 5.

### Lock (one live change across both repos)

A change is **live** from its merge until its evaluation closes (kept or reverted). Before proposing
and again immediately before merging, `evolve.py` reads its own ledger and the **sibling's**
`evolution/ledger.jsonl` on `main` (GitHub contents API with the job's token for this repo, a public
read for the sibling). If either has a live change, or an open `auto-tune` PR exists in either repo, it
stops. The two `evolve.yml` schedules are offset (podcast Tue 15:00 UTC, feed Sat 15:00 UTC, after
calibration) so they cannot race; the re-check before merge covers manual runs.

### Proposing a change

- **Feed**: the calibration agent (already Haiku 5.5, already bounded) is refactored to return a ranked
  list and the single best change with a hypothesis and target metric; `evolve.py propose` takes the
  first candidate that passes `check`. Discovery adds feed in the same queue as a source-enable tune.
- **Podcast**: a new Haiku 5.5 call, thinking off, reads the last 14 days of grades, run health and
  the ledger, and returns one change as JSON (tunable id, new value, hypothesis, target metric,
  expected direction). Local logic filters the envelope first so the model sees only legal moves.

The PR: branch `auto-tune/<id>-<date>`, label `auto-tune`, body states hypothesis, target metric,
baseline values, the diff, and the projected cost effect.

### CI and merge

`GITHUB_TOKEN` PRs don't trigger `tests.yml`, so `evolve.yml` runs, in the same job, the repo's full
`pytest` suite and the config validator on the PR branch, then `evolve.py check`, then merges (squash)
only if all pass. Shadow mode (below) stops before the merge.

Repo settings this needs (in the setup PR's checklist, done by the producer): Actions may create PRs
(already on for standing-notes), and an `auto-tune` label.

### Evidence

**Grade (signal a)**: `review_scripts.py --nightly` grades the night's full script (no 8000-char
excerpt; the roundup is included) with Haiku 5.5, thinking off, against the weekly reviewer's own
rubric dimensions, and appends to `evolution/grades.jsonl`: date, grade (mean of dimensions, 1-5),
per-dimension scores, grader model, rubric hash. Runs in the episode review job. Cost: about a
thousandth of a dollar a night (~8K input tokens). Backfill: parse the score tables in
`reviews/review_*.md` into the same file with `grader: weekly-sonnet` so the baseline exists on day one.
The weekly Sonnet review stays; its scores land in the same file and the summary reports drift between
the two graders. A rubric or grader-model change resets the baseline (rubric hash/model compared).

The feed repo uses the same grade (read from the podcast repo), plus its own run health.

**Run health (signal b)**, from data that exists today:
- Failure rate: nights with no shipped episode (podcast) / failed `generate-feed` nightly (feed), from
  the Actions API.
- Time to self-repair: first failed rung to shipped episode, from the run table `episode_review.py`
  already builds; written into the review index `metrics` as `repair_minutes`.
- Cost per episode: `metrics.cost_usd` (podcast) and `api_usage` totals (feed).

### Evaluation and rollback

`evolve.py evaluate` runs nightly after the episode review. For the live change:

- **Effective from**: podcast: the first episode after merge. Feed: the first episode after the first
  feed nightly after merge.
- **Baseline**: the 7 episodes / nights before `effective_from`, frozen into the ledger at merge time.
- **Revert** when any holds:
  - 3 consecutive episodes with grade < baseline mean − `max(σ, 0.3)`;
  - within 7 days: failed nights > baseline failed nights; or mean cost per episode ≥ baseline × 1.15;
    or median repair minutes ≥ baseline + 60.
- **Keep** when 7 episodes pass with no revert trigger. The lock releases.
- **Missing data**: a night with no grade (episode missing) does not count toward the 3; a change whose
  window has fewer than 5 graded episodes after 10 days is reverted as **inconclusive** (fail safe).

Revert: `git revert` of the squash commit on `auto-tune-revert/<id>`, run through the same in-workflow
tests, merged automatically, ledger entry `reverted` with the trigger and numbers. Instead of the
envelope check, `evolve.py check --revert` verifies the revert diff is exactly the inverse of the
recorded auto-tune commit, so a revert can restore the old value and nothing else. The tunable is
blocked for 14 days (`retry_after` in the ledger; `check` enforces it). In shadow mode nothing merges,
so nothing is reverted; the evaluator records `would_revert`.

**Confounders**: every merge to `main` during a live window that is not the change itself (roadmap
fixer, other sessions, heal, a model change) is listed in the ledger entry. A confounded revert still
reverts (fail safe), and the summary says so.

### Ledger (`ledger.jsonl`)

One JSON object per event: `proposed`, `merged`, `evaluated` (nightly, compact), `kept`, `reverted`,
`blocked` (check failed, with reason), `shadow`. Every object carries `change_id`, `repo`,
`tunable`, `old`, `new`, `hypothesis`, `target_metric`, `pr`, `sha`, `baseline`, `after`,
`confounders`, `outcome`, `reason`, `at`. Writes go through the repo's `atomic_write_text`
(read-and-rewrite). The ledger is under `evolution/`, which auto-tune PRs may not touch; only
`evolve.yml` commits it via `./.github/actions/commit-push` (podcast) / `git_push_retry.sh` (feed).

**Weekly summary**: `evolve.py summary` writes the last 7 days (changes, outcomes, trailing spend vs
$25 target and $35 cap) into the Sunday episode review, so it rides `episode-reviews.xml` and lands in
`feed-local` like any source. The feed's ledger is read into the same summary. The curator treats
it like any other editorial item, so it can reach the show's Sunday Meta Moment.

### Cross-repo learning

`proposals/queue.json` belongs to the roadmap fixer, so `evolve.py` does not write it. It writes
`evolution/cross_repo.json` in its own repo (findings that apply to the sibling, with evidence), and
the roadmap fixer lists them on the Proposals tab under its existing rules. Nothing in either repo ever
merges into the other, so cross-repo changes stay proposal-only with no new token or cross-repo write.

### Rollout

1. Setup PRs (one per repo, human-reviewed, because they add workflows, permissions and the envelope):
   machinery, envelope, tests, CLAUDE.md section. Podcast also gets the constants-to-config prep PR
   first.
2. Backfill grades; run the nightly grader for at least 7 nights so the baseline is Haiku-graded too.
3. **Shadow mode, 7 days**: `EVOLUTION_MODE=shadow` (a repo variable, default `shadow`). Everything runs,
   PRs are opened as drafts and never merged; the ledger records `shadow` / `would_merge` /
   `would_revert`. Calibration also stops pushing to main and goes through this path.
   A shadow change never reaches the air, so shadow mode cannot measure its effect. What it does
   measure: that proposing, the envelope check, the lock and CI work end to end, and **how often the
   rollback rules would fire on unchanged nights** (the false-revert rate, i.e. the grade's real
   noise). The shadow draft holds the lock for its 7-day window, then is closed with outcome
   `shadow-closed`. The shadow report gives the producer those numbers and the proposals that would
   have merged.
4. After the producer approves the shadow-week results, they set `EVOLUTION_MODE=live` (a human step,
   by design), and the next nightly review says auto-merge is on.

### Standing CLAUDE.md section (both repos)

A short "Evolution policy" section: what may auto-merge (only via `evolve.yml` and `tunables.yaml`), the
hard stops, the lock, that sessions never edit `evolution/` or `tunables.yaml` bounds except by an
explicit producer request, and pointers to this design and the decision record.

## Left to the builder

- Exact bounds per knob, with reasons (the producer approves them in the setup PR).
- Ledger field types and the schema test.
- How the Haiku grader prompt is compressed and cached (rubric is static: cache it).
- The draft roadmap-fixer prompt edit (shown to the producer, not applied).

## Risks the producer should know

- Throughput is about one change a week combined, judged on ~7 graded episodes. Enough to catch a bad
  change, not to prove a small good one.
- A Haiku grade is noisier than Sonnet's; the shadow week measures that noise, and the threshold is
  revisited with it.
- Feed changes reach the podcast a day late and only through the day's themed pool, so a feed change
  is judged mostly on the days it touches; a "kept" there is weaker evidence than a podcast keep.
