# Weekly anchor: from abstract question to running case

**Status:** proposed, 2026-11-26.

## Why

Sixteen weeks of anchors (W33–W48) produced no week the editor could tell had a spine. Two causes:

- **Too abstract by design.** The `pool_top_up` prompt demands questions "not tied to a news event, a named
  company, a technology, or a date" that "work through all seven themes". That spec produces seminar
  dichotomies ("Is staying put a virtue or a failure of nerve?"), which the hosts then graft onto unrelated
  articles (Polish saffron farms → "is staying a choice").
- **Invisible by design.** `on_air_block` forbids labelling it and forbids repeating its wording, and lets the
  hosts drop it whenever the day's material misses. Most days it either vanished or was forced.

The dimension guard also failed: W42 `mobility-belonging` came back as W48 `rootedness-mobility`.

## Goal

Each week follows **one real running case** — a project, place, decision or document the show has already
cited — touched every day from that day's theme. A listener notices the week has a thread without being told.

- **Non-goals:** no Monday setup or Sunday wrap-up (light touch); no change to article selection or deep-dive
  picking (the anchor stays a framing layer, per the manifesto's separation).
- **Anti-goals:** an unsourced claim about the case on air; a case that's gone cold; another abstract question
  wearing a place name.

## Approaches considered

1. **Swap the pool contents only** — cases instead of questions. Cheapest, but on a day whose articles miss the
   case the hosts have nothing sourced to say, so it disappears again.
2. **Pool of cases + the case carries its own sources into every script prompt.** *(chosen)* The hosts can
   always make one sourced mention. ~200 cached input tokens/day.
3. **2 + bias deep-dive selection toward the case.** Strongest thread, but couples framing to curation. Rejected.

## Design

**Case record** (generated into `weekly_anchor_state.json → generated`):
`id`, `subject` (kebab slug of the real-world thing, e.g. `miracle-copper-gold-project`), `question` (the
on-air name, ≤10 words, e.g. "The Miracle copper-gold project east of Williams Lake" — kept under the
`question` key so the `# Anchor:` header, RSS description and episode review keep working unchanged),
`premise` (2–3 sentences: what's live and unresolved), `sources` (2–4 `{title, source, url, date, summary}`
copied verbatim from citations, never model-written), `generated_at`.

**Top-up from citations.** `top_up_pool` builds a local digest of deep-dive and discussed roundup articles from
the last 8 weeks of `podcasts/citations_*.json`: every deep-dive article plus the first two discussed roundup
stories per day (title, source, date, 110-char summary; entities decoded; deduped by URL; newest first, capped at
120 items, which is about five weeks of a full show). One Sonnet call (thinking off, schema-constrained) proposes cases by **index into that digest**;
sources are filled from the digest locally, so a URL can't be invented. Prompt rules: a named, concrete,
real-world subject; Cariboo/BC first; still unresolved (something pending — a vote, a ruling, a build, a
consultation); reachable by at least four of the seven themes; no either/or questions, no abstractions.

**Eligibility.**
- Only entries with `sources` are eligible; the 11 seeded questions and the 6 unused generated questions retire
  (left in place, ignored).
- No-repeat keys on `subject` (never reused) and on source-URL overlap with any used case; the dimension
  cooldown is dropped.
- Freshness: a case is ineligible once its newest source is older than 8 weeks or it's been in the pool over
  6 weeks. Smaller, more frequent top-ups (`TOP_UP_COUNT` 3, refill below 2) keep cases current.

**Framings.** `generate_framings` receives the case (name, premise, source summaries). A theme with no honest
angle returns an empty string; that day gets the callback only.

**On air (`on_air_block`).**
- Name the case by the same short name every day, once, near the top of the Deep Dive. A plain reference
  ("the Miracle project east of Williams Lake") is fine; still no segment labels ("this week's theme").
- At least one sourced line about it every day, drawn from the case's sources or today's articles.
- When today's material genuinely reaches the case, let it steer the debate; when it doesn't, one line and
  move on — never a manufactured bridge.
- The case's sources are rendered into the block (title, outlet, date, summary) so every mention is sourced.

**RSS.** The episode description label changes from "THIS WEEK WE'RE ASKING:" to "THIS WEEK WE'RE FOLLOWING:".

**Failure path.** No eligible case and a failed top-up → no anchor that week and `degrade()`, as today.

## Cost

- Top-up: ~7K input / ~800 output tokens (measured against real citations), roughly every 3 weeks
  (was ~1K/2.5K every ~6 weeks). About 3¢ per top-up at Sonnet list price.
- Daily: +~200 input tokens in the script and polish prompts (sources block).
- Net: a few cents a month.

## Cut-over

W49 (Mon 2026-11-30). W48's pinned assignment is left alone. The first W49 run finds no eligible case and tops
up from citations.

## Left to the builder

Digest wording, exact prompt text, test layout (extend `tests/test_weekly_anchor.py`, with state and citations
redirected into `tmp_path`).
