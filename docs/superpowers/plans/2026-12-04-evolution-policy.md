# Evolution Policy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let tuning changes inside a declared envelope merge on their own in both repos, one at a time across both, measured against a 7-day baseline and reverted automatically, starting in shadow mode.

**Architecture:** Each repo gets `evolution/` (envelope YAML, append-only ledger, one `evolve.py` module with a CLI) and an `evolve.yml` workflow that proposes, checks, tests, merges (live mode only), evaluates nightly and reverts. The podcast adds a nightly Haiku grade per episode. The repos only read each other (sibling ledger and grades over raw.githubusercontent.com); nothing merges cross-repo.

**Tech Stack:** Python 3.11, PyYAML 6.0.3 (already in both lock files; added to `requirements.txt` explicitly), stdlib `urllib`, Anthropic SDK (Haiku 5.5), GitHub Actions, `gh api`.

**Spec:** `docs/superpowers/specs/2026-12-04-evolution-policy-design.md` (podcast repo). Read it first; this plan argues from it.

## Global Constraints

- Spend: target **$25/month** combined, hard cap **$35/month**. Raising cost is blocked while trailing-30-day spend > $25; any change projected to cross $35 is blocked.
- Lock: **one live auto-tune across both repos.** Sibling ledger unreadable (not 404) = locked (fail closed).
- Grade revert: **3 consecutive episodes** below baseline mean − `max(σ, 0.3)` (1-5 scale).
- Run-health revert, over the 7 days after `effective_from`: failed nights > baseline failed nights; mean cost/episode ≥ baseline × **1.15**; median repair minutes ≥ baseline + **60**.
- Inconclusive: fewer than **5** graded episodes **10 days** after `effective_from` → revert.
- Keep: **7** graded episodes with no trigger.
- Retry block: **14 days** after a revert, per tunable.
- Baseline: the **7** episodes/nights before `effective_from`, frozen into the ledger at merge.
- `EVOLUTION_MODE` repo variable, default **`shadow`**. Nothing merges unless it equals `live`. Only the producer sets it.
- Models: grader and proposer use `HAIKU_MODEL` with `thinking=thinking_off(model)` (podcast) / `extra_body=api_usage.HAIKU_EXTRA_BODY` (feed). Every call logs usage (`_log_claude_usage`-equivalent in `review_scripts.py`; `api_usage.record_claude_usage` in the feed).
- State writes: podcast `config_loader.atomic_write_text`; feed `cache.atomic_write_text`. Never `open(..., "w")`.
- Commits from workflows: podcast `./.github/actions/commit-push`; feed `.github/scripts/git_push_retry.sh`. `evolve.yml` uses `concurrency: evolve` so the ledger has one writer.
- Tests never touch live `evolution/*.jsonl` or `podcasts/` state: every test passes `tmp_path` files.
- Type hints on every function; PEP 8. Commits end with the session attribution lines.

## Review Focus

1. **Sibling unreachable or first run**: a 404 on the sibling ledger means "no ledger yet" (unlocked); any other failure or timeout means locked. Pinned in Task 3.
2. **A tunable whose current value already sits outside its new bounds** (several feed slots sit at their old max): `check` must allow a move back toward the anchor and refuse a move further out; `load_tunables` refuses an anchor outside `[min, max]`. Pinned in Task 2.
3. **A JSON file reformatted with no value change** (key order, whitespace): structural diff reports nothing; `check` fails with "no tunable changed", never passes an empty PR. Pinned in Task 2.
4. **The live change's episode is missing for a night** (budget skip exit 75, no articles 76): no grade that night; it neither counts toward the 3 nor resets the streak; inconclusive rule still applies. Pinned in Task 5.
5. **A grader model or rubric change mid-window**: rows whose `grader`/`rubric_hash` differ from the baseline's are excluded from both sides; if that leaves too few, the change is inconclusive and reverts. Pinned in Task 5.

---

## Part 1: podcast repo (`curated-podcast-generator`)

### Task 1: Lift tunable constants into config (no behaviour change)

**Files:**
- Modify: `config/podcast.json` (add top-level `"tunables"` object)
- Modify: `config_loader.py` (add `load_tunable_values`)
- Modify: `podcast_generator.py` (the constants at ~456, ~1018-1114, ~1550-1585, ~975-979, ~1650)
- Test: `tests/test_config_loader.py`

**Interfaces:**
- Produces: `config_loader.load_tunable_values() -> dict[str, int]` returning `config/podcast.json["tunables"]` (empty dict if absent). Keys below are the `path` leaves Task 2's `tunables.yaml` names.

Keys and current values (copy exactly): `api_retry_max_retries: 3`, `api_retry_base_delay: 2`, `batch_poll_timeout: 1200`, `brave_search_call_limit: 12`, `brave_deep_dive_call_limit: 16`, `brave_answers_call_limit: 8`, `kagi_extract_call_limit: 10`, `topic_page_fetch_limit: 3`, `hold_max_days: 14`, `hold_min_focus_hits: 2`, `urgent_score_threshold: 85`, `roundup_min_story_words: 70`, `opus_quality_hit_threshold: 3`, `opus_review_article_threshold: 3`.

Precedence where an env var exists today: **env > config > hard default** (keeps every existing override working; none are set in workflows today, verified 2026-12-04).

- [ ] **Step 1: Write failing tests** `test_load_tunable_values_matches_constants`: for each key above, `load_tunable_values()[key]` equals the corresponding `podcast_generator` constant (`api_retry`'s defaults are read via `inspect.signature(podcast_generator.api_retry)`), and `test_env_overrides_config_tunable`: with `monkeypatch.setenv("PODCAST_BRAVE_SEARCH_CALL_LIMIT", "5")` and a reload, `BRAVE_SEARCH_CALL_LIMIT == 5`.
- [ ] **Step 2: Run** `python -m pytest tests/test_config_loader.py -k tunable -v`. Expected: FAIL (`load_tunable_values` not defined).
- [ ] **Step 3: Implement** `load_tunable_values` and replace each constant's literal default with `_TUNABLES.get("<key>", <current literal>)`; `api_retry(func, max_retries=None, base_delay=None)` resolves `None` from config.
- [ ] **Step 4: Run** `python -m pytest tests/ -q`. Expected: all pass, `git status` shows no `podcasts/` changes.
- [ ] **Step 5: Commit** `refactor: read tunable constants from config/podcast.json`.

### Task 2: Envelope and the check

**Files:**
- Create: `evolution/__init__.py` (empty), `evolution/evolve.py`, `evolution/tunables.yaml`
- Modify: `requirements.txt` (add `PyYAML==6.0.3`; lock unchanged)
- Test: `tests/test_evolve_check.py`

**Interfaces:**
- Produces:
  - `MISSING: object` sentinel.
  - `load_tunables(path: Path = TUNABLES_FILE) -> list[dict]`. Raises `ValueError` when a required key is missing (`id, file, path, type, min, max, max_step, max_drift, anchor, direction, cost_when_raised`), `anchor` outside `[min, max]`, `max_drift < max_step`, `direction` not in `{"both","up_only","down_only"}`, or `cost_when_raised` not in `{"up","down","none"}`.
  - `json_leaf_changes(old: Any, new: Any, prefix: tuple = ()) -> list[tuple[tuple, Any, Any]]` (key added/removed shows `MISSING` on one side; lists compare as leaves).
  - `@dataclass CheckResult: ok: bool; reasons: list[str]; tunable_id: str | None = None; old: Any = None; new: Any = None; cost_up: bool = False`.
  - `PROTECTED: tuple[str, ...]` fnmatch globs: `evolution/*`, `.github/*`, `requirements*`, `CLAUDE.md`, `.claude/*`, `docs/*`, `*.py`, `config/prompts.json`, `config/hosts.json`, `config/credits.json`, `config/standing_*`, `config/*interests*`, `config/ai_tells.json`, `config/themes.json`, `config/super_cycles.json`, `config/weekly_anchors.json`, `podcasts/*`, `cloudflare/*`.
  - `check_change(changed: dict[str, tuple[str | None, str | None]], tunables: list[dict], events: list[dict], spend: Spend, today: date) -> CheckResult` where `changed` maps repo path → (old text, new text).
  - `check_revert(changed: dict[str, tuple[str | None, str | None]], recorded: dict[str, tuple[str, str]]) -> CheckResult`: ok iff `changed[p] == (recorded[p][1], recorded[p][0])` for exactly the recorded paths.
  - `@dataclass Spend: trailing_30d_usd: float; projected_delta_usd: float = 0.0` (used here, filled by Task 6).

`check_change` rules, in order, each failure appending a reason: protected path; file not a tunable `file`; any leaf change whose path is not a tunable `path` in that file (adds/removals included); count of changed tunables ≠ 1 ("no tunable changed" when 0); bounds; `|Δ| ≤ max_step`; `|new − anchor| ≤ max_drift`, except a move that strictly reduces `|value − anchor|` is always allowed; direction; `retry_blocked` (Task 3); spend: `cost_up = (Δ>0 and cost_when_raised=="up") or (Δ<0 and cost_when_raised=="down")`, refuse if `cost_up and spend.trailing_30d_usd > 25`, refuse if `spend.trailing_30d_usd + spend.projected_delta_usd > 35`.

`evolution/tunables.yaml` (podcast), every entry `file: config/podcast.json`, `path: [tunables, <key>]`, `type: int`, anchor = Task 1 value:

| key | min | max | step | drift | direction | cost_when_raised | reason |
|---|---|---|---|---|---|---|---|
| api_retry_max_retries | 2 | 5 | 1 | 2 | both | none | transient-error recovery; quota errors already never retry |
| api_retry_base_delay | 1 | 8 | 2 | 4 | both | none | backoff for 429/503 |
| batch_poll_timeout | 900 | 2400 | 300 | 900 | both | none | Batch API wait before realtime fallback |
| brave_search_call_limit | 6 | 16 | 2 | 4 | both | up | shared Brave cap; floor keeps research on |
| brave_deep_dive_call_limit | 10 | 20 | 2 | 4 | both | up | same |
| brave_answers_call_limit | 4 | 10 | 2 | 2 | both | up | same |
| kagi_extract_call_limit | 5 | 12 | 2 | 2 | both | up | floor keeps extraction on |
| topic_page_fetch_limit | 2 | 5 | 1 | 2 | both | none | plain GETs; floor keeps sourcing on |
| hold_max_days | 7 | 14 | 2 | 4 | down_only | none | longer holds air staler stories |
| hold_min_focus_hits | 2 | 4 | 1 | 2 | up_only | none | stricter evidence before holding |
| urgent_score_threshold | 80 | 92 | 2 | 6 | both | none | same-day airing bar |
| roundup_min_story_words | 60 | 100 | 10 | 20 | up_only | none | sparse-news floor is a quality floor |
| opus_quality_hit_threshold | 2 | 3 | 1 | 1 | down_only | down | lower = more Opus polish (tighter, costlier) |
| opus_review_article_threshold | 3 | 4 | 1 | 1 | up_only | up | higher = more Opus fact-checks (tighter, costlier) |

- [ ] **Step 1: Write failing tests** (all with tunables built in `tmp_path`):
  - `test_load_rejects_anchor_outside_bounds`, `test_load_rejects_drift_below_step`.
  - `test_reformat_only_is_no_change`: same JSON re-indented and keys reordered → `ok False`, reason contains `"no tunable changed"`.
  - `test_one_step_within_bounds_passes`: brave_search 12→14 with `Spend(20.0)` → `ok True`, `cost_up True`.
  - `test_cost_up_blocked_above_target`: same with `Spend(31.0)` → `ok False`.
  - `test_projected_over_cap_blocked`: brave_search 12→10 with `Spend(34.0, 2.0)` → `ok False`.
  - `test_step_too_large`: 12→16 → `ok False`.
  - `test_drift_cap_blocks_walk`: current file value 16 (anchor 12, drift 4), 16→18 → `ok False`; 16→14 → `ok True`.
  - `test_outside_bounds_may_move_back`: value 18 (beyond max 16), 18→16 → `ok True`; 18→20 → `ok False`.
  - `test_direction_up_only`: roundup_min_story_words 70→60 → `ok False`.
  - `test_two_tunables_rejected`, `test_unlisted_key_rejected` (adds `tunables.new_knob`), `test_protected_path_rejected` for each of `config/prompts.json`, `evolution/tunables.yaml`, `.github/workflows/evolve.yml`, `podcast_generator.py`, `requirements.txt`.
  - `test_revert_must_be_exact_inverse`: inverse passes; inverse plus one extra file fails; inverse with a different value fails.
  - `test_shipped_tunables_yaml_loads`: `load_tunables()` on the real file returns 14 entries and every anchor equals `load_tunable_values()`.
- [ ] **Step 2: Run** `python -m pytest tests/test_evolve_check.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** the interfaces above and write `evolution/tunables.yaml` from the table, with a header comment: "Changing anything in this file is a producer-reviewed PR (hard stop 4). auto-tune PRs that touch it fail `evolve.py check`."
- [ ] **Step 4: Run** `python -m pytest tests/test_evolve_check.py tests/test_requirements_lock.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(evolution): tunables envelope and change check`.

### Task 3: Ledger, lock and retry block

**Files:**
- Modify: `evolution/evolve.py`
- Create: `evolution/ledger.jsonl` (empty), `tests/fixtures/evolution_ledger_golden.jsonl` (one valid event per event type)
- Test: `tests/test_evolve_ledger.py`

**Interfaces:**
- Produces:
  - `LEDGER_KEYS: tuple[str, ...] = ("change_id","repo","event","tunable","old","new","hypothesis","target_metric","pr","sha","effective_from","baseline","after","confounders","outcome","reason","at")`
  - `EVENTS: tuple[str, ...] = ("proposed","blocked","merged","shadow","evaluated","kept","reverted","shadow-closed")`
  - `read_ledger(text: str) -> list[dict]` (skips blank lines; raises on bad JSON).
  - `append_event(path: Path, event: dict) -> dict` (fills missing keys with `None`, sets `at` to UTC ISO if absent, rejects unknown `event` or unknown keys, rewrites whole file atomically, returns the stored row).
  - `live_change(events: list[dict]) -> dict | None` (latest `merged` or `shadow` row whose `change_id` has no later `kept`/`reverted`/`shadow-closed`).
  - `retry_blocked(events: list[dict], tunable_id: str, today: date) -> bool` (a `reverted` row for the tunable with `at` within 14 days).
  - `fetch_text(url: str, timeout: float = 15.0) -> str | None` (returns `""` on HTTP 404, `None` on any other error).
  - `SIBLING_LEDGER_URL = "https://raw.githubusercontent.com/zirnhelt/super-rss-feed/main/evolution/ledger.jsonl"`
  - `lock_held(own: list[dict], sibling_text: str | None, open_autotune_prs: int) -> tuple[bool, str]`.

- [ ] **Step 1: Write failing tests**: `test_golden_ledger_schema` (every row's keys == `LEDGER_KEYS`; this test is copied verbatim into the feed repo in Task 9), `test_append_rejects_unknown_event`, `test_append_is_atomic_rewrite` (existing rows preserved, one appended), `test_live_change_open_until_closed`, `test_shadow_counts_as_live`, `test_retry_block_14_days` (blocked at day 13, free at day 15), `test_lock_sibling_404_is_free` (`sibling_text=""` → not held), `test_lock_sibling_error_is_held` (`None` → held, reason mentions sibling), `test_lock_open_pr_is_held`, `test_lock_sibling_live_is_held`.
- [ ] **Step 2: Run** `python -m pytest tests/test_evolve_ledger.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement**; wire `retry_blocked` into `check_change`.
- [ ] **Step 4: Run** `python -m pytest tests/test_evolve_ledger.py tests/test_evolve_check.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(evolution): ledger, cross-repo lock and retry block`.

### Task 4: Grades: nightly Haiku grader, weekly backfill, repair minutes

**Files:**
- Modify: `review_scripts.py` (add `parse_review_scores`, `grade_episode`, `--nightly` and `--backfill-grades` flags)
- Modify: `episode_review.py` (`repair_minutes`; add `repair_minutes` to `review_metrics` output via the runs it already has)
- Create: `evolution/grades.jsonl` (filled by the backfill run in Step 6)
- Modify: `.github/workflows/daily-podcast.yml` (review job: run `python review_scripts.py --nightly --date "$DATE"` after `episode_review.py`; add `evolution/grades.jsonl` to that job's commit-push `paths`)
- Modify: `.github/workflows/periodic-review.yml` (append the weekly scores with `--backfill-grades --since <review date>`; add the path)
- Test: `tests/test_review_scripts.py`, `tests/test_episode_review.py`

**Interfaces:**
- Produces:
  - Grade row: `{"date": "YYYY-MM-DD", "grade": float (mean of dims, 2 dp), "dims": {name: int}, "grader": str, "rubric_hash": str, "source": "nightly" | "weekly"}`.
  - `GRADES_FILE = Path("evolution/grades.jsonl")`; `RUBRIC_HASH = sha256(REVIEW_CRITERIA.encode()).hexdigest()[:12]`.
  - `parse_review_scores(md: str) -> list[dict]`: one row per `## YYYY-MM-DD — …` section that has a `| Dimension | Score |` table; handles both row shapes: `| 1 Mission Alignment | 3 | … |` and `| 5 | Evidence Honesty | 5 | … |`. Sections without a table are skipped.
  - `grade_episode(script: str, date: str, client: Any, config: dict) -> dict` returning a grade row with `source "nightly"`; prompt = `SYSTEM_PROMPT` + the formatted `REVIEW_CRITERIA` (cached, `cache_control` ephemeral) + the **full** script; asks for JSON `{dimension_name: score}` via `json_output_config`; logs usage; model `HAIKU_MODEL` with `thinking_off`. Refuses (raises `ValueError`) on a reply missing any dimension or a score outside 1-5.
  - `episode_review.repair_minutes(runs: list[dict]) -> float | None` on raw run dicts (`created_at`, `updated_at`, `conclusion`): `None` if no `success`; `0.0` if the first run of the day succeeded; else minutes from the first failed run's `created_at` to the successful run's `updated_at`.

- [ ] **Step 1: Write failing tests**: `test_parse_review_scores_both_row_shapes` (fixture strings with each shape → dims and grade), `test_parse_review_skips_sections_without_table`, `test_grade_episode_uses_full_script_and_haiku` (fake client records the request: model is `HAIKU_MODEL`, the script's last line is in the prompt, no 8000-char cut), `test_grade_episode_rejects_missing_dimension`, `test_repair_minutes` (success first → 0.0; fail at 09:05Z then success updated 10:20Z → 75.0; no success → None).
- [ ] **Step 2: Run** `python -m pytest tests/test_review_scripts.py tests/test_episode_review.py -k "grade or review_scores or repair" -v`. Expected: FAIL.
- [ ] **Step 3: Implement**; `--nightly` appends one row (skips if that date already has a `nightly` row); `--backfill-grades` parses every `reviews/review_*.md` (or those since `--since`) into `weekly` rows, skipping dates already present for that source.
- [ ] **Step 4: Run** `python -m pytest tests/ -q`. Expected: PASS; no `podcasts/` changes.
- [ ] **Step 5: Edit the two workflows** as listed; `python -c "import yaml,sys;[yaml.safe_load(open(f)) for f in sys.argv[1:]]" .github/workflows/daily-podcast.yml .github/workflows/periodic-review.yml` parses.
- [ ] **Step 6: Backfill** `python review_scripts.py --backfill-grades` (local, no API call). Expected: `evolution/grades.jsonl` has ≥ 20 `weekly` rows; spot-check one date against its review file.
- [ ] **Step 7: Commit** `feat(evolution): nightly episode grade, weekly backfill, repair minutes`.

### Task 5: Evaluation and the revert decision (pure)

**Files:**
- Modify: `evolution/evolve.py`
- Test: `tests/test_evolve_evaluate.py`

**Interfaces:**
- Consumes: grade rows (Task 4), ledger events (Task 3).
- Produces:
  - `@dataclass Night: date: str; grade: float | None; grader: str | None; rubric_hash: str | None; failed: bool; cost_usd: float | None; repair_minutes: float | None`.
  - `@dataclass Baseline: grade_mean: float; grade_sd: float; failed_nights: int; cost_mean: float | None; repair_median: float | None; grader: str; rubric_hash: str; dates: list[str]`.
  - `build_baseline(nights: list[Night]) -> Baseline | None` (last 7 nights with grades before `effective_from`; `None` if fewer than 5 graded).
  - `@dataclass Verdict: outcome: Literal["pending","keep","revert","inconclusive"]; reason: str; after: dict`.
  - `evaluate(baseline: Baseline, after: list[Night], days_elapsed: int) -> Verdict` implementing the Global Constraints in this order: grade streak, then (once 7 nights have elapsed) run health, then keep, then inconclusive at day 10. Nights whose `grader`/`rubric_hash` differ from the baseline's count as ungraded. An ungraded night neither extends nor breaks the streak.
  - `nights_from(grades: list[dict], review_index: list[dict], source_pref: str = "nightly") -> list[Night]` joins `evolution/grades.jsonl` with `podcasts/reviews/index.json` (`metrics.cost_usd`, `metrics.repair_minutes`, and `failed` = the index entry's summary level is the "not shipped" level or the date is absent from the index).

- [ ] **Step 1: Write failing tests (simulated regressions)** with baseline grades `[3.6, 3.7, 3.5, 3.6, 3.8, 3.6, 3.7]` (mean 3.643, sd ≈ 0.098, threshold drop 0.3 → bar 3.343):
  - `test_three_low_episodes_revert`: after `[3.2, 3.1, 3.3]` → `revert`, reason names the streak.
  - `test_two_low_then_recover_does_not_revert`: `[3.2, 3.1, 3.6, 3.2]` → `pending`.
  - `test_missing_night_does_not_break_streak`: `[3.2, None, 3.1, 3.3]` → `revert`.
  - `test_grader_change_excluded`: three low rows with `grader="other"` → `pending`, not `revert`.
  - `test_cost_regression_reverts`: 7 nights at grade 3.7 with cost 15% above baseline mean → `revert`.
  - `test_extra_failed_night_reverts`, `test_repair_regression_reverts` (+60 min median).
  - `test_seven_good_nights_keep`.
  - `test_inconclusive_at_day_10`: 4 graded nights at day 10 → `inconclusive`.
  - `test_build_baseline_needs_five_graded`.
- [ ] **Step 2: Run** `python -m pytest tests/test_evolve_evaluate.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** `sd` is the sample standard deviation (`statistics.stdev`).
- [ ] **Step 4: Run** the same. Expected: PASS.
- [ ] **Step 5: Commit** `feat(evolution): baseline, evaluation and revert decision`.

### Task 6: Proposer and CLI

**Files:**
- Modify: `evolution/evolve.py` (`propose_candidates`, `ask_proposer`, `trailing_spend`, `main`)
- Test: `tests/test_evolve_cli.py`

**Interfaces:**
- Consumes: Tasks 2, 3, 5.
- Produces:
  - `legal_moves(tunables: list[dict], current: dict[str, Any], events: list[dict], spend: Spend, today: date) -> list[dict]`: for each tunable, the values one `max_step` up and down that would pass `check_change`. Computed locally so the model only sees legal moves.
  - `ask_proposer(moves: list[dict], nights: list[Night], ledger_tail: list[dict], client: Any) -> dict | None`: one Haiku 5.5 call, thinking off, JSON schema `{tunable_id, new, hypothesis, target_metric, expected_direction, sibling_note}` (`sibling_note`: optional string, a finding that applies to the other repo); `None` if the reply is not one of `moves`. A non-empty `sibling_note` is appended to `evolution/cross_repo.json` (`[{date, note, evidence_change_id}]`, atomic rewrite); the roadmap fixer lists it (Task 11). This is the only cross-repo output.
  - `effective_from(merged_at: datetime) -> str`: the Pacific calendar date after the merge, for both repos (merges happen ~07:00 Pacific; the next episode runs 01:05 Pacific and reads a feed built at 23:00 Pacific).
  - An `inconclusive` verdict is recorded as event `reverted` with `outcome "inconclusive"` and does the revert (fail safe); it sets the 14-day block like any revert.
  - `trailing_spend(review_index: list[dict], sibling_cost_30d: float | None) -> float`: sum of the podcast's `metrics.cost_usd` over the last 30 days plus the feed's 30-day cost read from the sibling (`evolution/spend_30d.json` in the feed, written by Task 9); an unknown sibling cost uses **$15.00** (above the feed's recent ~$6-10/month) so the rule errs toward blocking.
  - CLI `python -m evolution.evolve <cmd>`; commands and exit codes:
    - `propose --mode shadow|live`: lock check → spend → legal moves → proposer → write files on a new branch `auto-tune/<id>-<date>` → `proposed` event (or `blocked` with reason). Exit 0 always; prints the branch name or `NONE`.
    - `check --base <ref>`: builds `changed` from `git diff --name-only <ref>...HEAD` plus `git show` of both sides; exit 1 with reasons on failure.
    - `check-revert --change-id <id>`: exit 1 unless the working diff is the exact inverse of that change's recorded `sha`.
    - `evaluate --mode shadow|live`: for the live change, writes `evaluated`; on a terminal verdict writes `kept`/`reverted` (live) or `shadow-closed` with the would-be outcome in `reason` (shadow). Also evaluates **unchanged nights** in shadow mode as if a change had gone live 7 nights ago and records a `shadow` row with `outcome "would_revert"` or `"would_keep"`: this is the false-revert-rate measurement the spec asks for.
    - `summary --days 7`: prints markdown (changes, outcomes, would-reverts, trailing spend vs $25 target and $35 cap, both repos' ledgers).
- [ ] **Step 1: Write failing tests**: `test_legal_moves_respects_drift_and_direction`, `test_ask_proposer_rejects_illegal_move` (fake client returns a value not in `moves` → `None`), `test_trailing_spend_unknown_sibling_uses_15`, `test_propose_writes_blocked_when_locked` (sibling ledger with a live change via monkeypatched `fetch_text`), `test_evaluate_shadow_closes_after_window`, `test_summary_mentions_target_and_cap`.
- [ ] **Step 2: Run** `python -m pytest tests/test_evolve_cli.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** PR body template: hypothesis, target metric, tunable, old → new, anchor, drift used, baseline (dates and means), cost effect, `EVOLUTION_MODE`.
- [ ] **Step 4: Run** `python -m pytest tests/ -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(evolution): proposer and evolve CLI`.

### Task 7: Workflow, summary, CLAUDE.md section, decision record (podcast)

**Files:**
- Create: `.github/workflows/evolve.yml`
- Modify: `episode_review.py` (Sundays: append `evolve.py summary` output to the review body so it rides `episode-reviews.xml`)
- Modify: `CLAUDE.md` (new section "Evolution policy" + a row in "Where the rules live")
- Create: `.claude/rules/evolution.md` (paths: `evolution/**`, `config/podcast.json`, `.github/workflows/evolve.yml`), `docs/decisions/evolution.md`
- Test: `tests/test_evolve_workflow.py`

`evolve.yml`:
- Triggers: `schedule: '0 15 * * 2'` (propose, Tue) and `'40 13 * * *'` (evaluate, daily, after the 11:05 UTC backstop's review); `workflow_dispatch` with `command` input.
- `concurrency: { group: evolve, cancel-in-progress: false }`; `permissions: contents: write, pull-requests: write`.
- Propose job: checkout (full depth on the branch), Python 3.11, install lock, `python -m evolution.evolve propose --mode "${{ vars.EVOLUTION_MODE || 'shadow' }}"`; if a branch was made: `python config_loader.py`, `python -m pytest tests/ -q`, `python -m evolution.evolve check --base origin/main`, push branch, `gh pr create --label auto-tune` (`--draft` unless mode is `live`), and **only if mode is `live`**: `gh pr merge --squash` then record `merged` with `effective_from` and the frozen baseline. Commit `evolution/ledger.jsonl` via `./.github/actions/commit-push`.
- Evaluate job: `python -m evolution.evolve evaluate --mode …`; on `reverted` in live mode: create `auto-tune-revert/<id>`, `git revert --no-edit <sha>`, `check-revert`, full tests, PR, merge. Commit the ledger.
- A missing `vars.EVOLUTION_MODE` means shadow.

- [ ] **Step 1: Write failing tests** in `test_evolve_workflow.py` (parse the YAML): `test_merge_steps_gated_on_live` (every step whose `run` contains `gh pr merge` has an `if:` requiring `== 'live'`), `test_default_mode_is_shadow`, `test_tests_run_before_merge` (pytest step index < merge step index), `test_concurrency_group_evolve`.
- [ ] **Step 2: Run**: FAIL (no workflow). **Step 3: Write** the workflow, the Sunday summary hook, and the docs below. **Step 4: Run** `python -m pytest tests/ -q`: PASS.
- [ ] CLAUDE.md section text (≤ 12 lines): only `evolve.yml` merges auto-tune PRs, and only for changes `evolve.py check` passes; anything not in `evolution/tunables.yaml` is out of bounds; the five hard stops verbatim from the producer's brief; one live change across both repos; sessions never edit `evolution/`, `tunables.yaml` bounds/anchors or `evolve.yml` unless the producer asks in that session; `EVOLUTION_MODE` is set only by the producer; pointer to the spec and `docs/decisions/evolution.md`.
- [ ] Decision record: why each threshold, why drift caps, why shadow can't measure effect, the summary reaching `feed-local` but **not** the podcast pool (`podcast_schedule.json` `excluded_sources` lists "Cariboo Signals Reviews"; this corrects the spec's Meta Moment remark).
- [ ] **Step 5: Commit** `feat(evolution): evolve workflow, weekly summary and standing policy`.

## Part 2: feed repo (`super-rss-feed`), branch `claude/evolution-policy`

### Task 8: Port the module and the shared schema

**Files:**
- Create: `evolution/__init__.py`, `evolution/evolve.py` (copy of the podcast module; imports `cache.atomic_write_text`; `SIBLING_LEDGER_URL` points at `curated-podcast-generator`; `GRADES_URL = "https://raw.githubusercontent.com/zirnhelt/curated-podcast-generator/main/evolution/grades.jsonl"`), `evolution/ledger.jsonl`, `tests/fixtures/evolution_ledger_golden.jsonl` (byte-identical copy)
- Modify: `requirements.txt` (`PyYAML==6.0.3`)
- Test: `tests/test_evolve_check.py`, `tests/test_evolve_ledger.py`, `tests/test_evolve_evaluate.py` (copies, with feed fixtures)

Feed `PROTECTED` adds: `config/news_interests.txt`, `config/standing_preferences.txt`, `config/quality_charter.txt`, `config/feedback_examples.txt`, `config/categories.json`, `config/category_rules.json`, `config/filters.json`, `config/source_preferences.json`, `config/system.json`, `config/topic_queries.json`, `config/calibration_bounds.json`, `proposals/*`, `feedback/*`, `reports/*`, `webapp/*`, `review.html`.

Feed spend: `trailing_spend` = the feed's own 30 days (`FEED_LOG.md`) + the podcast's 30 days of `metrics.cost_usd` from `https://raw.githubusercontent.com/zirnhelt/curated-podcast-generator/main/podcasts/reviews/index.json`; unreadable podcast cost counts as **$25.00** (its recent ~$21/month plus margin), so the rule errs toward blocking.

Feed nights: grades read from `GRADES_URL` (fail closed: unreadable → `evaluate` writes nothing and exits 0, so no keep is ever recorded without data); `failed` from the `generate-feed.yml` runs of that date (`gh api` in the workflow, passed in as JSON); cost from the `FEED_LOG.md` "est. cost $" line of that date.

- [ ] Steps: copy tests first and run them (FAIL), copy module and adapt, run `python -m pytest tests/ -q` with the venv from the SessionStart hook (PASS), commit `feat(evolution): port evolve module and shared ledger schema`.

### Task 9: Feed envelope, calibration as proposer, discovery under the lock

**Files:**
- Create: `evolution/tunables.yaml`, `evolution/spend_30d.json` (written by `evolve.yml`)
- Modify: `calibration_agent.py` (`_run` returns candidates instead of applying; delete `apply_bounded_adjustments` writes to config), `config_loader.py` (bounds now from `evolution/tunables.yaml`), `integrate_discoveries.py` (`--auto-add-threshold` writes candidates to `evolution/source_candidates.json` instead of `feeds.opml`)
- Delete: `config/calibration_bounds.json` (after `tunables.yaml` carries every non-keyword knob)
- Modify: `.github/workflows/weekly-maintenance.yml` (drop "Auto-merge discovery PR" and the calibration commit of `config/`; heal unchanged)
- Test: `tests/test_calibration_proposer.py`, `tests/test_evolve_check.py` (feed fixtures)

**Envelope rule** for every knob carried from `calibration_bounds.json`: `anchor` = the value in config today (inherited default where the key is absent: `holdover_threshold` → 15); `max_drift = 2 × max_step`; `min = max(old_min, anchor − max_drift)`, `max = min(old_max, anchor + max_drift)`; `cost_when_raised: none` except `limits.cohere_prefilter_threshold` (`down`: lower admits more to Haiku scoring). Direction: `up_only` for quality floors (`limits.min_claude_score`, `limits.min_score_by_category.*`, `limits.quality_gate.*`, `limits.haiku_scrub_floor`, `podcast.schedule.*.min_score`, `podcast.theme_routing_min_score`); `down_only` for `scoring_modifiers.wire_quality_penalty`; `both` for the rest.

Not carried (become `human_recommendations` in the calibration log): the `keyword_lists` (they decide which stories match a day's focus; the 2026-11-16 stray-word proposal shows they are editorial).

Additional entries:
- `sources.add`: `file: feeds.opml`, `type: opml_add`, at most **2** outlines added per change, candidate score ≥ **65**, never a removal, `cost_when_raised: up` (more items to score). `check_change` handles `opml_add` by parsing both OPMLs and requiring the diff to be only added `<outline>`s whose `xmlUrl` is in `evolution/source_candidates.json`.
- `scoring_weights.*` (`general`, `news`, `podcast` × their `w_quality`, `w_relevance`, `w_theme`; **not `w_local`**, which is hand-set and never zeroed): `fitting_only: true`. No fitter exists today (weights were last refitted by hand; see `docs/decisions/scoring.md`), so `check_change` **rejects every change to a `fitting_only` tunable unless the PR's ledger row carries `fit_ref`**, and nothing produces `fit_ref` yet. A weights fitter is a follow-up spec.

Calibration: `_run()` keeps its audit and Haiku call, returns `list[dict]` of candidate changes ranked by the model, each `{knob, new_value, rationale, linked_issue}`; `evolve.py propose` (feed) takes the first candidate that passes `check_change`, else the first source candidate that passes. `CALIBRATION_DRY_RUN` is removed (calibration never writes config now).

- [ ] **Step 1: Write failing tests**: `test_feed_tunables_cover_calibration_knobs` (every old knob id except keyword lists is present, anchors equal today's values), `test_quality_floor_cannot_drop`, `test_slot_at_max_can_only_fall`, `test_weights_rejected_without_fit_ref`, `test_w_local_not_tunable`, `test_opml_add_limited_to_candidates` (2 candidates ok; 3 fail; a removal fails; an unlisted URL fails), `test_calibration_run_returns_candidates_and_writes_no_config` (stub Haiku; `config/` unchanged).
- [ ] **Step 2: Run**: FAIL. **Step 3: Implement.** **Step 4: Run** `python config_loader.py && python -m pytest tests/ -q`: PASS.
- [ ] **Step 5: Commit** `feat(evolution): feed envelope; calibration and discovery propose under the lock`.

### Task 10: Feed workflow and CLAUDE.md

**Files:**
- Create: `.github/workflows/evolve.yml` (same shape as Task 7; propose on `'0 15 * * 6'`, after weekly maintenance's 13:23; evaluate daily `'50 13 * * *'`; also writes `evolution/spend_30d.json` from `FEED_LOG.md`'s last 30 days)
- Modify: `CLAUDE.md`: the same "Evolution policy" section; **rewrite the NEVER bullet** "Put scoring weights … into `calibration_bounds.json`" to: "Let auto-tune change `scoring_weights.json` except through a fit (`fitting_only`); never put `w_local`, the world lane or the podcast local lane in `evolution/tunables.yaml`." Update the calibration row in the Codebase table and the `weekly-maintenance` bullet (discovery no longer auto-merges).
- Modify: `.claude/rules/ci.md`, `.claude/rules/scoring.md` (one line each pointing to the policy), `docs/decisions/scoring.md` (why calibration lost direct writes)
- Create: `docs/evolution-map.md` (copy of the podcast's)
- Test: `tests/test_evolve_workflow.py` (copy of Task 7's)

- [ ] Steps: tests first (FAIL), workflow and docs, `python -m pytest tests/ -q` (PASS), commit `feat(evolution): feed evolve workflow and standing policy`.

## Part 3: hand-offs (no code merged by them)

### Task 11: Roadmap fixer prompt edit (draft only)

**Files:** Create `docs/evolution-fixer-prompt-edit.md` (podcast repo): the exact text to insert in step 2 ("Drop a candidate") and step 6 of the fixer's prompt:
- Never change a key listed in either repo's `evolution/tunables.yaml`; when the root cause is a tunable's value, add a Proposals item `note:<date>:tune-<id>` with the evidence instead.
- Never change `evolution/`, `evolve.yml` or `tunables.yaml`.
- Read `evolution/ledger.jsonl` in both repos: list a live auto-tune in the report; your merges during its window are recorded as confounders.
- The `evolution/cross_repo.json` findings in either repo are Proposals items (source "evolution").

Do not call `update_trigger`. Commit `docs: draft roadmap-fixer edit for the evolution policy`.

### Task 12: Setup PRs and the shadow week

- [ ] Run the full suite in both repos; `git status` clean of state files.
- [ ] Open one PR per repo with its template, all sections, stating: new dependency line (PyYAML, already locked), new workflow and permissions, the envelope tables for approval, cost impact (nightly grade ≈ $0.001/night; proposer ≈ $0.001/week per repo), and the producer's manual steps: create the `auto-tune` label in both repos; leave `EVOLUTION_MODE` unset (shadow); approve the fixer edit.
- [ ] After merge, the shadow week runs on its own. The shadow report (the Sunday summary) gives: proposals that would have merged, `would_revert` vs `would_keep` counts on unchanged nights (the false-revert rate), and grade noise (`sd` of nightly grades). Auto-merge stays off until the producer sets `EVOLUTION_MODE=live`.
