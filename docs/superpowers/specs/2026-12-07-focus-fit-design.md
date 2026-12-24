# Focus fit: one score per story, from upstream and from Cohere (design)

**Status:** design for the producer's review. Nothing here is built yet.
**Decision:** 2026-12-05, proposal `note:2026-12-04:focus-matching-plan`, approved as options (a) and (c).
**Repos:** both. Phase 2 is a cross-repo change, so it is a proposal, never auto-merged.

## The problem

Every topical weekday rotates a multi-week focus (`config/super_cycles.json`, `get_focus_for_day`). Whether a story "is about the focus" now decides four things:

- whether the deep dive centres on the focus
- whether a short week borrows a sibling focus (`pick_focus_for_cluster`)
- whether a high-impact story moves the day (`pick_focus_for_pool`)
- whether the cold open names the focus

That one question is answered by a stack of patches:

| Layer | What it does | Where it fails |
|---|---|---|
| Keyword lists (`_build_focus_keywords`, `_focus_hit_count`) | Phrases, confirm-only words (`~`), name words | Misses a story told in other words; each miss became another keyword PR |
| Starved-week borrowing | Under `DEEP_DIVE_COUNT` (4) keyword matches, the sibling with the most matches takes the day | It counts the same keywords, so a sibling wins on stray hits |
| Cohere rerank (`_focus_by_rerank`) | Scores the on-charter pool against the focus lens; 4 stories at 0.30+ keep the focus | No logged night has reached 0.30. Best scores: 0.02 on 12-04, 0.00 on 12-07. Rerank scores a query's relevance, and a lens paragraph is not a query |
| Charter floor (`_clears_charter_floor`) | A focus match must also sit at p`DEEP_DIVE_PICK_MIN_PCT` on the day's charter | Sound; keep it |

Nights it got wrong:

- **Tourism week:** the pool had no stories at all, which is a supply problem. Addressed upstream in `super-rss-feed` #415 and #416.
- **Guardians week (12-03):** salmon and conservation stories with no matching keyword.
- **12-04:**
  - Conservation & the Environment matched 3 stories.
  - The day moved to Wildfire & Climate Resilience on 5 matches. Two of the 5 were stray: a digital-disaster essay at raw fit 10, and an El Niño hunger story.
  - Arctic drilling, a glacial-lake protest and a logging air-quality story sat in the pool with no keyword.
  - Wildfire or flood had already led 3 of the previous 7 deep dives.
- **12-07:** Books, Libraries & Podcasting matched 2 stories, so the day fell back to the plain theme.

The producer declined another keyword patch and asked for a broader plan (decision 2026-12-04). Whichever option was picked, it must also stop a borrowed focus from repeating a subject that led a deep dive in the past week (12-04).

## The design in one line

Every story gets a **focus fit** for each focus that could take the day:

- **(a)** where upstream's Haiku already reads the story against the day's charter
- **(c)** Cohere similarity everywhere else, with a cutoff fitted against (a)

One predicate built from those scores replaces keyword counting in every focus decision, and the same similarity enforces the no-repeat rule.

## (a) Upstream: the targeted rescore scores the focus too (`super-rss-feed`)

**Which call.** Ingest theme scores come from Cohere Rerank. Haiku then re-asks one charter at a time in `targeted_rescore`:
- all seven days
- up to `max_articles_per_run` (120)
- the contenders in `contender_band` (150) and keyword hits

That is "the same Haiku call that already scores theme fit". Its reply gains one number per story, `focus_fit` (0-100), for that day's **calendar** focus. The focus's name and lens join the prompt.

**The calendar.**
- Upstream reads the podcast's public `config/super_cycles.json` and applies the same rule, `(d.toordinal() // 7) % len(cycle)`, for the episode date.
- A parity test in both repos pins the rule against fixed dates, so the two calendars cannot drift.
- Every cycle advances together once a week. On that night, the contender band of each topical day is re-asked for the new focus once.

**Cache.** Stored beside the charter score, keyed `link:::focus:<slug>`, so a new week asks again and an old week's score is never read.

**Feed contract.** Two new keys, added to `PODCAST_FEED_CONTRACT` in both repos:
- `_focus_fit` (int, or absent when Haiku didn't read the story)
- `_focus_slug` (which focus it scored, so a calendar mismatch is visible instead of silent)

**Why only the calendar focus.** Sibling foci would multiply the output by the cycle length for a question (c) answers well enough: which sibling is the pool about?

**Cost.**
- Normal night: about 6 more output tokens per rescored story (≤120 a run), well under $0.001 a night.
- Rotation night: about 900 contender re-asks, roughly $0.02-0.03 on the Batch API.
- Total: a few cents a week.

## (c) Podcast: Cohere similarity from vectors the run already has

**Story vectors.** `cluster_and_rescore_corpus` already embeds the whole day's feed (`cohere_enrichment.cluster_articles`, `search_document`), and keeps the vectors in `_vectors`. No second Embed call is needed for the stories.

**Lens vectors.** One Embed call (`search_query`) carries:
- each focus in today's cycle (`name: lens`, up to 7 texts)
- the past week's deep-dive questions for the no-repeat check (up to 6 texts)

That is about 600 tokens, around $0.0001 a night.

**Score.** Each story's focus fit for a focus is its cosine similarity with that lens vector. An article the clustering pass didn't embed gets no (c) score.

**Cutoff.** Fitted, not guessed:
- Phase 1 logs every on-charter story's cosine for every focus, every night, beside its (a) score once phase 2 lands.
- The cutoff `FOCUS_SIMILARITY_MIN` is the cosine that best reproduces (a)'s `FOCUS_FIT_MIN`, over at least 7 nights with both scores.
- The fit and its agreement rate go in the decision record.
- Until then, (c) decides nothing.

## The predicate

A story **fits** a focus when it clears the charter floor (`_clears_charter_floor`, unchanged) and:

1. its (a) score for that focus is ≥ `FOCUS_FIT_MIN`, or
2. it has no (a) score and its (c) score is ≥ `FOCUS_SIMILARITY_MIN`, or
3. it has neither score (Cohere off, upstream silent) and it passes today's keyword test.

Notes:
- (a) wins a disagreement: Haiku read the story, Cohere compared vectors.
- Every focus decision counts matches with this predicate:
  - the starved test
  - the sibling search (siblings never have (a), so (c) decides)
  - the high-impact move
  - centring
- The bar is `DEEP_DIVE_COUNT` (4) today. The producer's 12-07 note favours a lower minimum for centring the focus. That is a separate, smaller change (a `FOCUS_MIN_MATCHES` constant, the deep dive still filled to 4 from the theme ranking) and can land before this design; the predicate uses whichever bar is current.
- The cold open's `_focus_hits` keeps counting keywords in the finished script. It reads the script, not the pool, and it works.
- `_focus_by_rerank` is removed at the switch; (c) takes its place.

## No repeat: a borrowed focus can't re-run the week's subject

**The rule.** Before a sibling focus can take the day, by either the starved-week search or the high-impact move, compare its lens vector with each of the past 14 days' deep-dive questions (the producer's window, 2026-12-08). These are already in each day's citations JSON and read by `week_so_far_block`. A sibling within `FOCUS_SIMILARITY_MIN` of any of them led a deep dive this week, so it is skipped and the next sibling is tried.

**When every sibling is out.** The week keeps its own focus if that focus has 4 matches. Otherwise `focus_fallback` runs, as today.

**Scope.** Only a borrowed focus, as asked. The calendar's own focus is the week's plan, so it is never vetoed.

**Logging.** Each veto is logged with the day it repeats, and recorded in `focus_record` as `vetoed`, so the review card shows it.

**12-04 replayed.** Wildfire & Climate Resilience would sit close to the three wildfire and flood deep-dive questions of the previous seven days. It is vetoed, so Conservation keeps the day if (a) or (c) finds the drilling, glacial-lake and air-quality stories, and falls back to the plain theme otherwise.

## Rollout

Each phase is its own PR. Phases 2 and 3 are proposals for the producer to merge.

1. **Phase 1, shadow (podcast).**
   - Lens Embed call, cosine per story per focus, a night log line, and `focus_fit` recorded per deep-dive candidate in the citations JSON.
   - No decision changes. Ships under the roadmap fixer's normal path.
2. **Phase 2, upstream (`super-rss-feed`, cross-repo proposal).**
   - `focus_fit` in the targeted rescore, the calendar parity test, and both contract lists.
   - The podcast logs `_focus_fit` beside (c) and still decides nothing.
3. **Phase 3, switch (podcast, proposal).**
   - Fit `FOCUS_SIMILARITY_MIN` from at least 7 nights of both scores.
   - Turn on the predicate and the no-repeat rule, and remove `_focus_by_rerank`.
   - This is a **grade-measured change** under the evolution policy. It waits until no other grade-measured change is live in either repo, then is measured per weekday against the 7-day baseline, and reverts on a grade drop.

## What would show it worked

- `focus_fallback` nights per week, and borrowed-focus nights per week, both logged, before and after.
- No borrowed focus whose subject led a deep dive in the past 14 days (the veto log). A miss is a bug.
- The review's `off-theme-deep-dive` and `thin-deep-dive` signals, per weekday.
- The producer's Flow and deep-dive thumbs on focus-moved nights.

## Cost and dependencies

- (a): a few cents a week. (c): about $0.0001 a night. Projected total under $0.25 a month.
- No new dependency or paid API: Cohere and Haiku are already in both pipelines.

## The producer's answers (2026-12-08)

1. **Window:** 14 days for the no-repeat rule (`FOCUS_FIT_REPEAT_DAYS`).
2. **Scope:** yes, the veto also covers a high-impact story's move.
3. **Order:** phase 1 now; the upstream half waits for phase 1's week of logs.

Phase 1 is built: `focus_fit_shadow` runs after the focus pickers and records `episode.focus.fit` in the citations (each story's url and scores in cycle order, and each focus's nearest past deep-dive question within 14 days).

The switch is built for one case first (2026-12-23, the producer's call on 12-21's note): a thin focus, short of 4 of its own theme matches (the plain-theme fallback included), gives the day to a clearly stronger sibling thread, with the no-repeat veto. `_focus_fit_switch`; the numbers and their replay are in `docs/decisions/curation.md`. Phase 2 and the rest of phase 3 are unchanged.
