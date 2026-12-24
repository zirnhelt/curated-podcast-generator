# Claim Check Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Check every roundup and deep-dive claim against its source before it airs, and score it nightly.

**Architecture:** `claim_check.py` is pure Python (extraction, matching, applying verdicts; no API).
`podcast_generator.py` gathers evidence, makes the one Haiku call and records the result in the
citations JSON. `episode_review.py` renders it and copies the counts beside the grade.

**Tech Stack:** Python 3.11 stdlib, `requests`, existing Anthropic helpers.

**Spec:** `docs/superpowers/specs/2026-12-24-claim-check-design.md`

## Global Constraints
- No new dependency. Every fallback calls `degrade()`; the segment is `critical=False`.
- `GRADER_MODEL`, the rubric and `overall` are untouched.
- Removed claim text is never written to a public file or the log.

## Review Focus
- An abbreviation ("Dr. Milos", "B.C.") must not split a sentence: a cut would leave half of one.
- A source that says "Tuesday" while the script says "December 22nd" goes to Haiku, never straight to a cut.
- A two-outlet story matches either outlet's text.
- A dead evidence night (no bodies) must not gut the script.
- A fix that brings in a new unsupported name is refused.

### Task 1: Evidence (`podcast_generator.py`, `tests/test_claim_check.py`)
- [ ] Tests: `_extract_roundup_stories(articles, every=True)` reads rich stories too, never the same story twice; a Kite body survives with `_page_text` set; the first page goes alone and a failure there stops the rest; `_build_verified_sources` carries body text past the 300-character summary.
- [ ] Implement; `KAGI_EXTRACT_CALL_LIMIT` 24; second pass runs after the final roundup cut. Commit.

### Task 2: `claim_check.py`
**Produces:** `split_sentences(text) -> list[str]`, `extract_claims(sentence, exempt=frozenset()) -> list[Claim]`, `Evidence(text)`, `Evidence.supports(claim) -> bool`, `Story(title, outlet, text)`, `find_mismatches(script, roundup, deep_dive, extra, exempt) -> CheckResult`, `apply_verdicts(script, result, verdicts, cut_max) -> tuple[str, dict]`.
- [ ] Tests for each claim kind, story assignment, the Review Focus lines, fix/cut/left. Implement. Commit.

### Task 3: The pass (`podcast_generator.py`)
**Produces:** `check_claims(script, news, deep, extra, theme) -> tuple[str, dict]`; citations key `claims`.
- [ ] Tests with a stubbed client: verdicts applied; a failed call ships the script unchanged and degrades. Segment `script/claim-check` runs after roundup-order, before roundup-shape. Commit.

### Task 4: The score (`episode_review.py`)
- [ ] Tests: `load_claims`, `render_claims`, and a grade row that carries `claims` while `overall` is unchanged. Commit.

### Task 5: Rules and decision record
- [ ] `.claude/rules/`, `docs/decisions/curation.md`; full suite; push.
