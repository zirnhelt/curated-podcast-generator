# Evolution policy: why the thresholds, the caps and the shadow week

*Written 2026-12-05 with the first `evolve.yml`. The standing rules are in CLAUDE.md
("Evolution policy") and `.claude/rules/evolution.md`; the design is
[`docs/superpowers/specs/2026-12-04-evolution-policy-design.md`](../superpowers/specs/2026-12-04-evolution-policy-design.md).
Read this before changing a threshold, the envelope or the workflow.*

## What it is

Small numeric tuning changes inside `evolution/tunables.yaml` merge on their own, one at a
time across this repo and `super-rss-feed`, are measured against the 7 nights before they
took effect, and revert themselves if they hurt. Everything else stays a proposal for the
producer. The producer's five hard stops (quoted in CLAUDE.md) are enforced by
`evolve.py check`: the allowlist is exact files and JSON paths, so prompts, personas,
attribution, permissions, secrets, dependencies and the machinery itself are unreachable.

## Why each threshold

- **One live change across both repos.** A feed change reaches the podcast a day later
  through the themed pool, so two changes in flight anywhere leave a moving grade with two
  candidate causes. Attribution beats speed: about one change a week, combined.
- **7-night baseline, frozen at merge.** A week covers every theme day once, so the
  baseline is not one theme's grade. Frozen so a later bad night can't move the bar the
  change is judged against.
- **Grade revert: 3 consecutive episodes below mean − max(σ, 0.3).** One bad night is
  noise (a thin news day, a weak source). Three in a row is about half the window. The 0.3
  floor stops a very steady baseline (σ ≈ 0.1) from reverting on a rounding wobble of a
  1-5 grade.
- **Run health over 7 days: an extra failed night, cost ≥ 1.15×, median repair ≥ +60 min.**
  Reliability is the producer's first priority, so any extra failed night is enough.
  15% clears normal night-to-night cost variation (theme, research calls) while catching a
  real regression inside a $25 target. An hour of extra repair is a run that slid a ladder
  rung.
- **Keep after 7 graded episodes; inconclusive (revert) under 5 graded after 10 days.**
  A missing night (exit 75/76) neither counts nor resets the streak, so the window can
  stretch; a change that can't be measured is reverted, because failing safe is the point.
  A hard stop at day 14 also reverts a change stuck at 5-6 graded nights.
- **14-day retry block** after a revert, per tunable, so the proposer can't flip a knob
  back and forth faster than the evidence arrives.

## Why drift caps, not only step sizes

Each tunable has `max_step` and `max_drift` around an `anchor`. Steps alone allow death by
small steps: a run of individually-fine changes that walks a knob to the edge of its range.
The drift cap bounds the cumulative distance from the human-approved anchor; moving an
anchor is a human PR (hard stop 4). A value already outside new bounds may only move back
toward the anchor.

## Why shadow mode cannot measure effect

In shadow nothing merges, so the proposed change never airs and its effect is unmeasurable
by construction. The shadow week measures the machinery instead: proposing, the envelope
check, the lock and the in-job tests work end to end (the workflow writes "would merge:
<branch>, tests pass/fail, check pass/fail" to the job summary and never pushes or opens
even a draft PR), and the nightly `noise-<date>` rows judge the last 7 real nights as if a
change had gone live, which is the false-revert rate of the grade. Those noise rows are
how the thresholds above get revisited before `EVOLUTION_MODE=live`.

## Where the weekly summary goes (corrects the spec)

On Sundays `episode_review.py` appends `evolve.py summary` to the night's review, so it
rides `episode-reviews.xml`. `super-rss-feed` subscribes to that feed as "Cariboo Signals
Reviews", so the summary reaches **`feed-local`**. It does **not** reach the podcast's pool:
the feed repo's `config/podcast_schedule.json` lists "Cariboo Signals Reviews" under
`excluded_sources`. The spec's remark that the summary "can reach the show's Sunday Meta
Moment" through the curator is therefore wrong as things stand. (`podcast_schedule.json`
lives only in `super-rss-feed`; this repo has no copy.) Getting it on air would need a
deliberate change there, which is an editorial call for the producer, not this machinery.

## Things only a real Actions run will show

- Merging with `GITHUB_TOKEN` needs "Allow GitHub Actions to create and approve pull
  requests" and the `auto-tune` label to exist; branch protection that requires checks
  would block `gh pr merge` (the token's PRs trigger no checks).
- The evaluate job commits the `reverted` row before the revert PR merges. If the revert
  then fails (conflict, check-revert, tests, merge), the job is red, the ledger already says
  reverted and the next night won't retry: a human finishes the revert by hand.
- The open-PR count uses the search API across both repos; a failed call passes 1 and
  holds the lock.
