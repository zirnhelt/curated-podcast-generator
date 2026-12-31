---
paths:
  - "podcast_generator.py"
  - "tests/test_podcast_generator.py"
  - "dedup_articles.py"
  - "claim_check.py"
  - "tests/test_claim_check.py"
  - "cohere_enrichment.py"
  - "tests/test_dedup.py"
  - "tests/test_super_cycles.py"
  - "config/themes.json"
  - "config/super_cycles.json"
  - "config/podcast.json"
  - "config/disciplines.json"
  - "config/blocklist.json"
  - "config/interests.txt"
  - "docs/wl-2026-election-candidates.md"
---
<!-- Moved verbatim from CLAUDE.md on 2026-11-02. Claude Code loads this file when a
     matching path is read or edited. Keep each rule to one or two lines; the story goes
     in docs/decisions/. -->

### Curation — see [docs/decisions/curation.md](../../docs/decisions/curation.md)

**Themes** (weekday 0=Mon): Arts, Culture & Digital Storytelling · Working Lands & Industry · Repair Culture & Practical Tech · Indigenous Lands & Innovation · Wild Spaces & Outdoor Life · **Cariboo Local Affairs** (Sat, longer: 18 roundup stories + a 5-source deep dive; weekdays 18 + 4) · Science, Wonder & the Natural World.

**Saturday is geographic** (`geographic: true`): every candidate is local, so a place-name hit is a constant, not a signal.
- `_build_theme_subject_keywords` strips places and ranks on civic vocabulary.
- `home_places` (Williams Lake, the CRD and its electoral areas, SD27) outranks neighbour towns. It is an **ordering rule, not an exclusion**. The roundup's local block applies it every day (`_show_home_hits`): Williams Lake's news ranks ahead of Quesnel's (the producer, 2026-11-17).
- A geographic day is never a routing target for held articles.
- Its deep dive ranks only `_is_local_article` candidates when any exist: once the week's local news has aired, upstream's Saturday lane carries non-local strays.
- **Saturday reads the week** (`recall_week_local`): local feed stories a weekday roundup told come back tagged `_recalled_from` + `_week_recall`, at most `WEEK_RECALL_MAX` (6), behind the fresh local stories in the roundup and the deep dive. One a weekday listed but never told (`discussed` false) comes back fresh; a weekday's deep-dive sources stay out. The recap airs even when nothing has moved, unlike the election recall.
- The recall reads the feed's own copies, so `super-rss-feed`'s Saturday feed must keep carrying the week's local stories, aired or not.
- A non-local story under raw `HOLD_RANK_MIN_THEME_RAW` is never a theme story on the geographic day (`_charter_demotes`): the percentile there ranks it against a non-local pool.

**`event_focus`** is a date-bounded civic event: the Williams Lake 2026 local election, window to Oct 24.
- **It is named on air.** No endorsements: report the races and the candidates' stated positions, never rank them.
- Name every race and name people, not roles. Report a previous run's outcome, **loss included**.
- Everything is bounded by **SOURCED OR UNSAID**: a claim comes from the day's articles or the research block, and an unestablished record is said to be unestablished.
- `event_focus.roster` settles **who is running**, plus `records`: dated lines from a named outlet, rendered as SOURCED BACKGROUND. A race with no names renders as `NO NAMES IN THE ROSTER`. **Never air a gap as "unfindable" or "not public"**: fill the race in the day its list is public.
- The research pass runs a **Python roll call first** (`_run_event_sweep`: one search per race and per running candidate), then the agent follows up with `fetch_page`. A page in the day's feed whose headline names a running candidate is read in full first (`_candidate_profiles`, no search); local names come before provincial follow-ups. More than a third of the ballot under `NO RECORD FOUND` `degrade()`s. Queries and the research block are saved in the citations JSON under `research`.
- **All-week events** (`podcast.json` → `all_week_events`: the 2026 B.C. provincial vote, Oct 24) are swept and lensed on any day an episode article carries their vocabulary (`_events_in_play`). They never steer selection.
- **An all-week event gets its own research pass** (`_research_event_ballot`: election meter, results-only search, `recent` for this campaign). It never takes the deep dive's pass; only the day's own event shares that one.
- **Once nominations close, the weekday ballot pass reuses its last complete research** (`podcasts/ballot_research_cache.json`) until it is `BALLOT_RESEARCH_MAX_AGE_DAYS` old, the roster or brief changes, or an election story reads like the field moved (`_ROSTER_CHANGE_RE`). Saturday's shared pass is never cached.
- **A fresh ballot pass is handed the last one** (PRIOR RESEARCH) and each election story's URL and first 1500 characters: never call unestablished what an earlier pass sourced. Article bodies are `<p>` prose (`_article_prose`), never the page's menus or its affiliate disclosure.
- `docs/wl-2026-election-candidates.md` and the JSON must carry the same names (a test enforces it).
- An election story airs the day it breaks and is also booked back (`status: 'recall'`) for the next civic episode, tagged `_recalled_from` so the hosts say they covered it.
- The event vocabulary is never folded into `_build_theme_subject_keywords`: "campaign" and "ballot" would admit US politics.
- **When a Saturday deep dive looks wrong, check the upstream theme score in `super-rss-feed` before touching the ranking.**

**A link that aired never airs again** (`load_aired_urls`, read by `deduplicate_articles`): every past episode's roundup and deep-dive links, at any age; past the 8-day window a row the script never told (`discussed` false) doesn't count (the producer, 2026-12-29).

**A same-story repeat that adds nothing new is dropped** (`drop_stale_repeats`, after every `deduplicate_articles`): an evolving-story match (Cohere, `EMBED_DEDUP_THRESHOLD` 0.88, 8 days, "title summary" on both sides) whose past story aired is dropped when every figure, date, name and quote in its headline, summary and excerpt is in that telling or the past story's own headline and summary; anything new, or nothing checkable, airs as an update. The night's closest pairs are logged (`_log_closest_past`): refit the cutoff and widen the window to 30 days from those lines, never by guess (the producer, 2026-12-30).

**News roundup.** The story count comes from airtime (`NEWS_ROUNDUP_COUNT`, ~70 words each), not appetite. A story that can't get its floor is cut, never compressed.
- `NEWS_ROUNDUP_COUNT` bounds the **whole segment, bonus picks included**. `all_articles` is the curated pool; never concatenate the pre-curation `bonus_articles` back in.
- Blocks air in order: `local` → `theme` / `theme_adjacent` → discipline groups → `standalone` → `kicker`. No discipline cluster takes more than `ROUNDUP_CLUSTER_MAX` (3) slots outside the arc blocks.
- Those blocks are the storyboard's draft: under an applied plan everything after the local block airs by thread and the story that leads into the deep dive closes (`_air_block`, `_close_on_lead_in`; the week's niche closer keeps the last word). `_roundup_block` stays the curation block (2026-12-31).
- The kicker is the wildcard: from the better half of the standalones that share no subject with another roundup story (`_shares_subject`, a headline word pair or a federal bill number such as C-39), the lowest `_theme_score_raw`. None qualifies, no kicker.
- **Niche interests close the roundup about once a week** (`split_niche`, the feed's `_niche`, from `super-rss-feed`'s `source_types.niche`): the strongest one is the kicker (`_niche_closer`) when no niche story closed a roundup in the past 6 days (`niche_closer_due`, read from the citations' `niche` flag); every other niche story stays out of the deep dive and the roundup.
- `_sequence_roundup` is a chain, not a regroup (the block's lead never moves), and runs at both consumers.
- `_infer_discipline` counts word-boundary hits, never substrings.
- **The charter fit overrules a stray keyword** (`_charter_promotes` / `_charter_demotes`): a keyword hit under the p`THEME_BLOCK_MIN_PCT` percentile, or under raw `THEME_BLOCK_MIN_RAW` (25) on a topical day (a weak pool lifts percentiles, 2026-11-30; 55 on Repair day, `THEME_BLOCK_MIN_RAW_BY_THEME`, 2026-12-03), is not on-theme, and a story at p`THEME_BLOCK_PROMOTE_PCT` with raw ≥ `THEME_BLOCK_PROMOTE_RAW` is, keyword or not (never on the geographic day). The Cariboo bar's pool keeps non-local candidates at p`DEEP_DIVE_PICK_MIN_PCT`+, and a fresh local bonus story only at raw `DEEP_DIVE_PICK_LOCAL_MIN_RAW`+ (unscored still competes). Unscored articles keep the keyword test.
- **One outlet places at most `ROUNDUP_THEME_OUTLET_MAX` (2) stories in the theme blocks**; its weaker ones join the tail. Local outlets (the local block) are exempt.
- **On the geographic day a trimmed local story outlasts a lower theme-floor story** (`_local_before_theme_floor`): a local story at p`ROUNDUP_LOCAL_KEEP_MIN_PCT` (84)+ trimmed for the theme floor takes the slot of a kept theme story ranked below it, never an imported or unscored one (2026-12-20, the producer's call on 12-19's note).
- **A sole outlet named in a turn counts as one of a roundup story's words** (`_token_match_position`, `_sole_outlet_ids`), for "discussed" and the airing position alike; an outlet two stories share gets no credit (2026-12-20).
- **When the budget cuts, a Canadian story outlasts one from outside Canada** (`_bc_before_abroad`, B.C. ones first; Canada since 2026-12-29): a cut Canadian story at p`ROUNDUP_BC_KEEP_MIN_PCT`+ (a closer cut for room included, 2026-12-30) replaces the weakest kept story from outside Canada, never the local block, the kicker or an imported story. The theme floor holds, but a Canadian theme story may take a foreign theme story's place at it.
- **Then an on-theme story outlasts a tail story under the theme floor** (`_fit_before_filler`): a budget-cut story at p`ROUNDUP_FIT_KEEP_MIN_PCT` (85)+ replaces the weakest kept subject-area or standalone story under p`THEME_BLOCK_MIN_PCT`, never the arc blocks, the kicker or an unscored story (2026-12-20, the producer's call on 12-18's note).
- `script/curate` degrades when the theme block is thin. **Read that as a scoring problem, not a supply problem.**
- Hosts never announce blocks, counts, or the running order.
- **LOCAL ELECTION RACES** is a standing roundup rule: keep each town's race distinct, never borrow a name across races.
- NO HEADLINE CRAWL. DO NOT MANUFACTURE CONNECTIONS: if the shared thing can't be named plainly, move on.
- **Research before writing, never narrate the gap.** Every roundup story under `NEWS_BODY_RICH_CHARS` is researched in `_filter_sparse_news_articles`, a spare only once it takes a slot (`_research_roundup_cut`; the producer, 2026-12-31) (own page, excerpt (2000 chars when upstream ran Kagi Extract), the own page through Kagi Extract (`_extract_roundup_stories`, `KAGI_EXTRACT_CALL_LIMIT` pages, one a request, before any Brave spend; a second pass reads the rest of the final roundup, `every=True`, except a page whose free fetch kept `KAGI_SKIP_FREE_PROSE_CHARS` of prose as `_page_text`), one title search plus a read of the matching coverage, credited via `_body_via`). A **Kagi News** cluster (`_kite_sources` > 0) arrives researched: `_use_kite_body` makes its `_excerpt` (summary + talking points, each claim's outlet in parentheses) the `_body` at load, so nothing is spent on it and no single outlet's page replaces it; a day one airs credits Kagi News (CC BY-NC). The prompt sees `ROUNDUP_PROMPT_BODY_CHARS` of it. Its `_kite_context` (perspectives, quote, timeline, background, each line naming its outlet) follows as a Research line, whole lines only: `ROUNDUP_PROMPT_CONTEXT_CHARS` in the roundup, `DEEP_DIVE_PROMPT_CONTEXT_CHARS` in the deep dive (`_kite_context_line`). Hosts never say what an excerpt or report leaves out (only the ballot's "unestablished" survives); `source_gap_narration` counts it.
- **An outlet that always refuses Kagi Extract is not asked** (`_kagi_refusing_hosts`: `KAGI_REFUSED_MIN` refusals, no page read, 30 days of research logs, per host). Skips log no row, so it is retried about monthly; never add a permanent list (the producer, 2026-12-31).
- **Every on-air claim is matched to its source** (`script/claim-check`, `check_claims` + `claim_check.py`, 2026-12-24): figures, dates, names and quotes from the roundup and deep dive, in Python; one Haiku call judges only the misses (supported, fix, cut), and Python re-checks each fix. A roundup claim must be in its own story's sources. Never cut a story's lead sentence, and never apply more than `CLAIM_CUT_MAX` cuts (the sources are missing, not the facts). A roundup fix uses only its own story's sources; each left claim gets a reason code (`left_reasons`, counts only). The judge's background is research first, `CLAIM_EXTRA_CHARS` (24000).
- **A new text the writer or polish is handed goes in the claim check's `extra` too**, or its true claims read as invented. The fact-check's `_build_verified_sources` shows each body as far as the writer's prompt does.
- **The claim score is separate from the grade** (`claims` in the citations, `grades.jsonl` and the review page): never in `overall`, never an evolution signal. A cut or left claim's text is never written to the citations, the review or the log: they are public. A left claim's sentence, claims, story and reason go to curator-data's `podcasts/claims_left.json` instead (`record_left_claims`, only under `CURATOR_DATA_DIR`, 90 days; the producer, 2026-12-29).

**Super-cycles.** Each topical weekday rotates a multi-week focus, calendar-derived (`get_focus_for_day`). **Only the cold open names it**, and only when it centred the deep dive (`_focus_centred`) and the script reaches it (`_focus_hits` ≥ `FOCUS_COLD_OPEN_MIN_HITS` keyword mentions, counted in Python, never the model's judgement), else the weekday theme; the script body never announces it. Holding (`route_articles_for_focus`) parks off-theme articles for their day within 14 days, flagged `_held_from`.
- **Never hold a local story.**
- **A high-impact story moves the focus** (`pick_focus_for_pool`): `_kite_sources` ≥ `HIGH_IMPACT_MIN_SOURCES` **and** raw fit ≥ `HIGH_IMPACT_MIN_THEME_RAW` (wide coverage alone is world news). It moves only a short week (under `DEEP_DIVE_COUNT` theme and on-charter bonus matches, the starved test) to the sibling focus it hits; a week with its own stories keeps its focus, and a story that fits no focus never moves the day (2026-12-01). The calendar is untouched.
- **A starved week takes the cluster** (`pick_focus_for_cluster`, when no high-impact story moved the day): under `DEEP_DIVE_COUNT` theme matches, the sibling with the most matches across the pool (bonus stories only at raw ≥ `HOLD_MIN_THEME_RAW`) takes the day if it reaches the count and beats the week's own; its bonus matches join the theme pool. A week whose own theme and on-charter bonus matches reach the count is not starved: it keeps its focus and its bonus matches join the pool too (2026-11-24). The calendar is untouched.
- **A starved focus reads its own category feed first** (`supplement_feed`, `fetch_focus_supplement`: one free fetch of upstream's `feed-<name>.json`; Health, Wellness & Aging reads `wellness`): focus-keyword stories from the past week that never aired, opinion skipped as upstream's `excluded_content` does, keep the focus when they reach `DEEP_DIVE_COUNT`, and join the theme pool with their own links (2026-12-15).
- **A week still short asks Cohere** (`_focus_by_rerank`, one rerank of the on-charter pool against the focus's lens): `DEEP_DIVE_COUNT` stories at or over `FOCUS_RERANK_MIN_SCORE` keep the focus, tagged `_focus_semantic` (each counts as one match, ordered by score, with no second rerank); otherwise the sibling search runs. Every score is logged so the cutoff can be refit.
- **A focus centres the deep dive only on matches at the charter floor** (`_clears_charter_floor`, p`DEEP_DIVE_PICK_MIN_PCT`, the Cariboo bar's; local and unscored exempt). `FOCUS_MIN_MATCHES` (2) that clear it centre the deep dive, and the theme ranking fills it to `DEEP_DIVE_COUNT` (2026-12-08) with related or on-charter stories only (`_fills_deep_dive`, 2026-12-30); fewer: `focus_fallback`, and the plain theme ranking stands. The starved test and cluster borrowing (`pick_focus_for_cluster`) still use `DEEP_DIVE_COUNT`; a high-impact move needs no sibling count.
- **Focus fit, phase 1, is shadow first** (`focus_fit_shadow`, design `docs/superpowers/specs/2026-12-07-focus-fit-design.md`): one Embed call for the cycle's lenses and the past `FOCUS_FIT_REPEAT_DAYS` (14) of deep-dive questions; every on-charter story's cosine to every focus, logged and kept in `episode.focus.fit`. Since 2026-12-23 it decides one case (`_focus_fit_switch`): a focus short of `DEEP_DIVE_COUNT` own theme matches gives the day to a sibling whose top-4 mean cosine is `FOCUS_FIT_SWITCH_RATIO` (1.15) times its own, unless that sibling's lens is within `FOCUS_FIT_REPEAT_MAX` (0.5) of a past-14-day deep-dive question. A focus that would fall back to the plain theme asks too (the producer, 2026-12-23). A borrowed sibling within `FOCUS_FIT_REPEAT_MAX` of a past deep dive is vetoed in every borrowing path, the high-impact move and the keyword sibling search included (`_repeats_recent_deep_dive`, 2026-12-29); the calendar's own focus never is.
- **The citations record the focus the run used** (`focus_record` → `episode.focus`: `name`, `moved_from` when it left the calendar's, `centred`); the review summary carries it (`load_focus`) to review.html's Episode card, and the review article's header names it (`focus_meta`).
- Route both the theme and bonus buckets. A slot matches on its theme **or** focus keywords.
- Keyword sets that **gate** a decision are strict (`_build_strict_theme_keywords`); description prose is for ranking only.
- A focus keyword is a phrase when the bare word has another common sense (`park`, `trail`, `space`): one hit admits an article to the deep-dive pool, and rerank cannot drop it. A focus's name words count as keywords too, but a name word the focus doesn't list in `keywords` only confirms (`CONFIRMING_PREFIX`: it counts once a listed keyword hits, like the crime filter's ambiguous tier); `name_keywords` replaces the name words outright (`earth`, `science`, `world`). A listed keyword can confirm only too (`~satellite`, `~soil`, `~fossil`): Sunday's climate focus matched lunar soil and an ESA flood study joined a space deep dive on bare words (2026-11-29).
- `_no_deep_dive` is honoured by `select_deep_dive_from_feed`.
- A released article is re-labelled for its new day (`_relabel_for_day`), and its stale theme scores are dropped, not rewritten. A story imported for today must not be droppable by the run that imported it.
- The export decision reads the feed's **raw** charter score (`_theme_score_raw`), never the percentile.

**The title blocklist and the bad-news filter match whole words** (`_whole_word_matcher`, a plural ending allowed), never substrings. A title carries its outlet: "MAGA" blocked every "…Magazine" and "NFL" every "inflation".

**The bad-news filter runs before curation**, so the next story in line fills the slot. Its phrases are the headlines the writer's BAD NEWS POLICY kept leaving out: add one only with its hits over the stored citations. On the geographic day place names don't count towards the theme exemption (2026-12-31).

**Opinion and crime are filtered upstream** (`super-rss-feed` → `podcast_content_exclusion()`). When one reaches an episode, read that repo's `config/podcast_schedule.json` → `excluded_content` before touching anything here.
