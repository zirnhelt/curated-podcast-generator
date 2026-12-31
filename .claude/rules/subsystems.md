---
paths:
  - "podcast_generator.py"
  - "tests/test_podcast_generator.py"
  - "cohere_enrichment.py"
  - "seed.py"
  - "psa_selector.py"
  - "tests/test_psa_selector.py"
  - "SIBLING_REPOS.md"
---
<!-- Moved verbatim from CLAUDE.md on 2026-11-02. Claude Code loads this file when a
     matching path is read or edited. Keep each rule to one or two lines; the story goes
     in docs/decisions/. -->

### Smaller subsystems

- **Cohere** (`cohere_enrichment.py`, `USE_COHERE`, on in the script step; the repo variable set to `0` turns it off): evolving-story detection, intra-batch clustering, and the live deep-dive rerank. Every public function returns `None` when disabled or failed; callers fall back, and a failure is a `script/cohere` row (`drain_degradations`).
  - **Rerank reorders, never admits**: it picks from the head (`DEEP_DIVE_RERANK_POOL`) of the rule-ranked list, never on the geographic day, and its query is the theme and focus, never the weekly anchor.
- **The Cariboo bar** (`pick_cariboo_deep_dive`, one Haiku call, topical days only): from the rule-ranked head plus fresh local bonus stories, the first story a Cariboo household could act on (never an event notice of times, places and participants: that airs in the roundup), then other outlets' reports of the same story, never a neighbouring one: a report must share a headline word with the lead (`_headline_words`) or sit within `SAME_STORY_MIN_SIMILARITY` (0.70) of it by the clustering vectors, checked in Python; a candidate or offered report that close is added even when the pick missed it (2026-12-23). The anchor only breaks a tie. An aired local story from the past week (`recent_local_roundup`) may ride along as its Cariboo connection, tagged `_recalled_from`. Nothing passes: `script/deep-dive-local` degrades and the rule pick airs. Its pick replaces the ranked deep dive only with a second report of its story, focus or not (`_cariboo_pick_holds`); otherwise the ranked one stands and the local story airs in the roundup. A second report may come from the bonus stories (`_second_report_candidates`: within `SAME_STORY_MIN_SIMILARITY` of a local candidate first, then a headline word shared with one, at most `DEEP_DIVE_PICK_REPORTS_MAX`), as a report only, never the lead; it carries `_same_story_as`, and the script is told to tell both as one story and to state the Cariboo connection outright.
  - **Same-story similarity** (`_log_same_story_pairs`, `_same_story_by_meaning`): the clustering pass keeps its vectors (`similar_pairs`, no second Embed call) and the Cariboo bar prints its candidates' closest pairs. The cutoff, 0.70, was fitted from three weeks of those lines ([curation.md](../../docs/decisions/curation.md)); refit it from the same lines, never guess.
  - The credit follows `was_used()`, not the switch. Embed is batched at 96 texts and read from `embeddings.float_`.
- **The bespoke show is retired** (2026-12-31, [operations.md](../../docs/decisions/operations.md)): no generator. Its one episode, `bespoke-feed.xml` and `bespoke.html` stay up as they are, and `config/bespoke_hosts.json` stays because the daily show's host memory is seeded from it. A seed's `tag` is only a label; keep the workflow's `tag` input, or the producer's Shortcut fails.
- **Producer-pinned deep dive** (`seed.py url … --deep-dive --date YYYY-MM-DD`, `--title` for a link whose page names no article): every pinned seed due that day is the deep dive, past focus, rerank, the Cariboo bar and the substance swap. A seed already in the feed pins the feed's copy (`_merge_seed_articles`), so its body survives.
- **PSA selection** (`psa_selector.py`): 7-day lookahead for awareness dates; otherwise round-robin, 28 days between repeats per org.

### Sibling repository

`super-rss-feed` scores the articles and publishes `feed-podcast-{dayname}.json`; it must deploy before this pipeline runs. This repo reads its underscore fields (`_is_bonus`, `_keyword_matches`, `_theme_score`, `_theme_score_raw`, `_excerpt`, …) — see `SIBLING_REPOS.md`. **A claim in this file about `super-rss-feed` is not a change in that repo**: read its config before trusting one.
