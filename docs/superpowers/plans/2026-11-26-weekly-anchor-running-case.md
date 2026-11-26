# Weekly Anchor Running Case Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace abstract weekly anchor questions with a real running case built from recent citations, carrying its own sources into every script prompt.

**Architecture:** `weekly_anchor.py` keeps its pick/pin/state machinery. The pool's entries become cases (`subject`, `sources`, `generated_at`); `top_up_pool` builds them from a local digest of `podcasts/citations_*.json`; `format_anchor_for_prompt` renders the case's sources. Prompts live in `config/prompts.json → weekly_anchor`.

**Tech Stack:** Python 3.11, Anthropic SDK (Sonnet, thinking off, schema output), pytest.

**Spec:** `docs/superpowers/specs/2026-11-26-weekly-anchor-running-case-design.md`

## Global Constraints

- Every state write via `atomic_write_json`; tests keep state and citations in `tmp_path` (conftest already patches `PODCASTS_DIR`/`ANCHOR_STATE_FILE`).
- The `question` key stays the on-air name so `# Anchor:` header, RSS and episode review need no new field.
- Sources are copied from citations locally, never model-written. The model returns indexes only.
- No change to article selection.
- Constants: `MIN_POOL_REMAINING = 2`, `TOP_UP_COUNT = 3`, `CASE_SOURCE_MAX_AGE_WEEKS = 8`, `CASE_POOL_MAX_AGE_WEEKS = 6`, `DIGEST_WEEKS = 8`.

## Review Focus

1. Citation file that's malformed JSON or missing `segments`: skipped, not raised.
2. Model returns out-of-range or duplicate `source_indexes`: dropped; a case left with <2 sources is discarded.
3. Source with empty/unparseable `date`: freshness falls back to `generated_at`; never crashes.
4. Legacy entries (no `sources`) in config or state: never selected; pruned from `generated`.
5. Braces in source summaries: don't break `str.format` of the on-air block.

---

### Task 1: Case pool — digest, top-up, eligibility, selection

**Files:** Modify `weekly_anchor.py`, `config/prompts.json` (`pool_top_up`, `framings`), `config/weekly_anchors.json` (pool → `[]`, comment). Test `tests/test_weekly_anchor.py`.

**Produces:** `citation_digest(today: date) -> list[dict]` (`title, source, url, date, summary`); `top_up_pool(client, used, count=TOP_UP_COUNT, log_usage=None, today: date | None = None) -> list[dict]`; `_eligible(candidates, used, now_week) -> list`; record from `select_anchor` gains `subject`, `sources`; used-ledger entries carry `subject`, `urls`.

- [ ] Rewrite the `pool` fixture to case entries with `subject` and a dated source; replace dimension tests with: `test_used_subject_is_never_reselected`, `test_source_url_overlap_blocks_a_case`, `test_case_with_stale_sources_is_ineligible`, `test_case_older_than_pool_age_is_ineligible`, `test_legacy_question_without_sources_is_ineligible`; top-up tests: `test_digest_reads_recent_citations_only`, `test_digest_skips_malformed_files`, `test_top_up_fills_sources_from_digest_indexes`, `test_invalid_indexes_dropped_and_thin_cases_discarded`, `test_no_citations_degrades_without_a_call`, `test_prune_drops_legacy_generated_entries`. Drop the seeded-pool tests (pool is empty).
- [ ] Run, see failures. Implement. Run `python -m pytest tests/test_weekly_anchor.py -v`, all pass. Commit.

### Task 2: On-air block, framings rendering, labels

**Files:** Modify `weekly_anchor.py:format_anchor_for_prompt`, `config/prompts.json` (`on_air_block` gains `{sources_block}`), `podcast_generator.py` (RSS label "THIS WEEK WE'RE FOLLOWING:", console line), `episode_review.py` ("This week's running case:"). Test `tests/test_weekly_anchor.py::TestPromptSurface`.

- [ ] Tests: `test_block_carries_case_sources_with_outlet_and_date`, `test_block_requires_a_sourced_line_every_day`, `test_block_keeps_the_no_manufactured_bridge_rule`, braces-in-summary test; drop the old "say the question out loud"/"DROP IT COMPLETELY" assertions.
- [ ] Implement; run full suite `python -m pytest tests/ -q`; `git status` shows no `podcasts/` leakage. Commit and push.
