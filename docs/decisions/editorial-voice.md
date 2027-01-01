# Editorial voice: anchor questions, naming nations, AI tells, the Meta Moment and inbound mail

*Moved verbatim from CLAUDE.md on 2026-09-23. CLAUDE.md keeps the standing rules; this file keeps the incidents and the reasoning behind them. Read it before changing the code it describes.*

## Weekly Anchor Questions (`weekly_anchor.py`, `config/weekly_anchors.json`)

The third rotation layer, above the daily theme and the super-cycle focus. One open question
per ISO week — "Why is everyone in tech so sad?" — that all seven deep dives circle from their
own theme's angle. Selected by `select_anchor()` in the non-critical `script/anchor` segment,
rendered into the script prompt's `{anchor_block}` by `format_anchor_for_prompt()`.

Unlike the focus, the anchor **is named on air**: the focus is a curation device, the anchor is
an editorial idea and the reason to listen more than one day a week.

- **Idempotency is bought with state, not the calendar.** `get_focus_for_day` is stateless
  because the rotation is a pure function of the date; an anchor cannot be, because the pool is
  eventually LLM-generated. Instead the week's choice is **pinned** in
  `podcasts/weekly_anchor_state.json` on the first run of the ISO week, and every later run that
  week — including a re-render days later — reads that record back unchanged. A second question
  appearing mid-week is the failure this prevents.
- **No repetition works on `dimension`, not wording.** Each question is tagged with the
  dimension of experience it opens (`labour-meaning`, `scale`, `trust`, …). An `id` is spent
  forever; a `dimension` has a 26-week cooldown. Keying the guard on the dimension is what stops
  a generated question returning as a paraphrase. Both checks are local — no API call.
- **Pool with LLM top-up.** `config/weekly_anchors.json` ships 11 seeded questions in order.
  `top_up_pool()` fires when eligible entries drop below `MIN_POOL_REMAINING` — before the pool
  empties, so a failed top-up costs a warning rather than the week's anchor — conditioned on
  every question and dimension already used. Roughly one call every 11 weeks.
- **`pin_week`** forces a question onto a specific ISO week. A **future** pin is never taken
  early; an **overdue** pin still runs, so shipping late does not bury a question that was
  scheduled deliberately.
- **Framing, never selection.** Article selection is untouched — the anchor is a lens for
  reading whatever the theme and focus already chose. One Claude call per week generates the
  seven per-weekday angles; a failure degrades to an anchor with `framings: {}`, which still
  works.
- **The escape hatch is load-bearing.** The prompt block ends with an instruction to drop the
  anchor entirely when the day's material does not genuinely reach it. Seven days orbiting one
  question is a standing invitation to manufacture connections — the same failure the roundup's
  `_NEVER_ANNOUNCE` block headers exist to prevent, with a much stronger pull. There is a test
  asserting that instruction is present.
- `weekly_anchor` cannot import `degrade()` without a circular import, so it records
  degradations and `run_script_stage` drains them via `_report_anchor_degradations()`. **A new
  fallback here must append to `_degradations`** or it will not reach the run report.
- Preview the schedule without spending or writing state: `python weekly_anchor.py --preview 12`.

### From an open question to a running case (2026-W50, the producer's call on 11-27 and 12-01)

Sixteen weeks of questions (W33–W48) gave no week the editor could tell had a spine. The
`pool_top_up` prompt asked for questions tied to no event, company or date, which produced seminar
dichotomies the hosts grafted onto unrelated stories (Polish saffron farms → "is staying a choice"),
and the on-air block forbade labelling the question and let the hosts drop it, so most days it
vanished or was forced. The dimension guard failed too: W42 `mobility-belonging` came back as W48
`rootedness-mobility`.

Each week now follows one real case the show has already cited. The pool is built from the last
eight weeks of citations, so a case comes with 2–4 sources copied from the digest, never written by
the model, and those sources ride into every script prompt, so a day whose stories miss the case
can still give it one sourced line. The dimension cooldown is gone: a case never repeats its
`subject` or reuses a source URL. The seeded questions retire (only entries with sources are
eligible), and the RSS line reads THIS WEEK WE'RE FOLLOWING. A top-up costs about 7K input tokens
roughly every three weeks; the sources add about 200 input tokens a day. The design is in
`docs/superpowers/specs/2026-11-26-weekly-anchor-running-case-design.md`.

The branch was written on 11-26 by another session for a W49 start, deleted, and restored on 12-01.
It merged for W50 rather than mid-W49: W49's question was already pinned, and the case prompt would
have handled an abstract question with no sources for five episodes.

**First two weeks (W50 KSM mine, W51 Quesnel pulp mill), fixed 12-15.** The thread was audible: KSM
came up all seven W50 days, every time naming the Vancouver Sun. Four faults showed. (1) The hosts said
the consultation "is still open" six days running off one Nov 24 story, a present-tense claim an
aged source can't carry; the status line is now dated. (2) KSM, a northwest-BC mine with no new
coverage all week, aired ahead of the Quesnel mill because the top-up listed it first; `_pick` now
ranks local first, then freshest. (3) Sources froze at generation, so the Quesnel case kept its
November stories after the Dec 8 episode covered the $50K council vote; sources now refresh from
every discussed citation whose title and summary carry most of the subject slug's words (60%,
at least two, so "Williams Lake" alone never matches), at pick time and on each later run. (4) The
framing prompt's "or what ordinary news could plausibly add" let W50's Saturday angle invent
"Bella Coola" for a mine nowhere near it; it didn't air only by luck, and the clause is gone. The
on-air name is capped at five words: the nine-word "KSM mine decision sent back for
reconsideration" was recited verbatim like a segment title.

CodeRabbit's review of that fix (#662) found six gaps in the refresh's bookkeeping, fixed in a follow-up:
a refreshed case could take a story another case had used, and later-day additions never reached the
no-repeat ledger; deep-dive articles the script never discussed were admitted; a missing publication
date fell back to the episode date, which the new dated line would credit to the outlet; and the
framings were written against the pre-refresh sources, which the cap could then push out. Now the
case's own sources always stay and at most two newer stories join.

### A lens for the deep dives, a status beat for the case (2026-W52, the producer's call on 12-20)

The case made one thing do two jobs: be the week's spine and be a news item. On 2026-12-20 the Science &
Wonder deep dive opened on the Quesnel pulp mill ("That's all today's sources give on the Quesnel pulp mill
halt and community transition request. Now the telescope."), which is the "one sourced line" fallback
working as written. The producer wanted the framing abstract but grounded, and picked two options from a
list of five: a lens, and splitting the case out of the deep dive.

The week's spine is now a **lens**: a way of looking ("Who keeps it running?", "What breaks first?") that
every deep dive asks of its own sourced material. It is seeded and picked by date, so it costs nothing and
needs no state. Unlike the W33–W48 questions it is a method, not a dichotomy, so it doesn't need a bridge
to the day's stories. The **case** keeps its picking, refresh and no-repeat rules but airs only as a
dated two-or-three-sentence beat after the CLOSE TO HOME stories, and only when there is coverage not yet
aired (`status_aired`). The per-weekday framings call is gone: framings were written on Monday without the
day's articles. The design is in `docs/superpowers/specs/2026-12-20-weekly-lens-and-case-status-design.md`.

## Naming a nation on air (`native_land.py`, `config/indigenous_nations.json`)

On 2026-09-18 the Wild Spaces episode ran its deep dive on a BC Wildfire Service
prescribed burn near Deer Park Mountain **outside Castlegar** — West Kootenay, Sinixt
territory, about 600 km southeast of here — and asked four separate times, in the cold
open, the deep dive and the outro, whether "Sinixt or **Tŝilhqot'in** voices" had shaped
the burn plan. Sinixt is right. Tŝilhqot'in territory is the Chilcotin plateau and comes
nowhere near Castlegar.

**Nothing was wrong about a fact the pipeline had.** `INDIGENOUS CONTEXT` in
`prompts.json` hands the writer the show's three acknowledgment nations as standing
regional context, the writer reached for the vocabulary it was given, and no stage after
it could tell that a nation and a place had been put together that do not go together.
It is the same failure as the Sunday Meta Moment's fabricated Ktunaxa story and the
roundup's borrowed candidate name: the prompt supplies a roster, and a roster with no
scope attached gets used out of scope.

- **The prompt fix is the load-bearing half.** Those three names now say in the prompt
  that they describe the Cariboo and nowhere else, that a nation is named only for its
  own territory and only when a source names it, and that a story the show has no
  sourced nation for asks its question without naming anyone. **Naming the wrong people
  is worse than naming none** — the escape hatch is the point, exactly as it is for the
  weekly anchor and the Meta Moment's NONE.
- **The check is the backstop**, and it measures the output rather than lengthening the
  instruction — the phrase ledger's trade, and `_meta_moment_unknown_names`'.
  `script/territory-check` runs after `script/tell-scrub`, deliberately: that day's error
  was in the cold open, the deep dive *and* the outro, and a check placed before
  `generate_cold_open` would have cleared two of the three.
- **It only ever disconfirms.** A finding needs a nation, an out-of-region place, a
  territory lookup that answered, and that nation absent from what came back. A lookup
  that fails, is unsure, or returns an empty list changes nothing. Native Land Digital
  says plainly that its maps are crowd-sourced, are not authoritative, and must not be
  used to define boundaries — so it may take away a claim the show cannot source and
  **must never supply one**. The rewrite deletes the wrong name and is forbidden from
  substituting a right one; SOURCED OR UNSAID is not weakened by a crowd-sourced map and
  must not be strengthened by one either.
- **The standing land acknowledgment is exempt by construction, not by a special case.**
  A sentence whose place names are all on `podcast.json`'s `local_places` is never
  checked. The welcome line names the three nations and the Cariboo, is correct, and is
  spoken every single episode — a check that rewrote it nightly would be worse than no
  check. What is left is precisely the observed failure: a house nation attached to a
  place the show is not from.
- **Two keyless lookups, both cached forever, both bounded.** Place name → coordinates
  via Open-Meteo's geocoder (already the show's weather vendor, so no new dependency and
  no new key), coordinates → territories via `native-land.ca`.
  **`NATIVE_LAND_API_KEY` is a repository *secret*** — the opposite of the
  `GEMINI_TTS_MODEL` rule two sections down, because a model name is not a credential
  and this is. It is sent when set, the request is made without one when it is not, and
  a missing or expired key costs the confirmation rather than the episode. The
  degradation row records only the exception *type*: the message carries the request
  URL, and the URL carries the key. The geocoder is also the *gazetteer* — a capitalized word that does not
  resolve to a Canadian place is cached as unresolved and costs one lookup once, ever —
  and a Canadian result in BC outranks a same-named town elsewhere, because checking
  Deer Park, Texas against this map would be worse than not checking.
- **Orthography is the whole difficulty.** Tŝilhqot'in, Tsilhqot'in and Chilcotin are one
  nation; "Secwépemc" in the script is "Secwepemc (Shuswap)" on the map. `_normalize`
  folds diacritics and punctuation away and matching is substring in both directions —
  a false *match* only means the line ships as written, which is the safe direction for
  this check to fail in.
- `native_land` cannot import `degrade()` without a circular import, so it records
  degradations and the script stage drains them via `_report_native_land_degradations()`.
  **A new fallback there must append to `_degradations`** or it will not reach the run
  report.
- **The lookup shape is not verified against the live API from this sandbox** — the
  network policy denies both hosts. The parser accepts a bare GeoJSON feature list *and*
  a FeatureCollection, and any other shape reads as "no answer", which produces no
  finding. Confirm it against a real response before trusting the row it writes.

**The check accused the election coverage four times (2026-09-22 to 2026-10-09).** Every
review in that stretch carried "Tŝilhqot'in named in connection with Lorne, which the map
covers as Mi'kma'ki, Wabanaki", from sentences like "Cariboo-Chilcotin, with Lorne Doerkson
for the Conservatives". No nation was named. Four faults stacked:

- **Detection was substring on letters only**, so "Cariboo-Chilcotin" (the riding) contained
  "Chilcotin" (an alias), "Randy Thompson" named the Nlaka'pamux, and "in the Okanagan" named
  the Syilx in a sentence that said it would not guess at the nation. Matching is now whole
  words on `_fold` (diacritics and apostrophes off, hyphens kept as part of a word), and the
  names in `place_aliases` (Chilcotin, Okanagan, Thompson, Carrier, Squamish, Haida Gwaii…)
  name the people only when a `name_suffixes` word or "people" follows; otherwise they are
  blanked out first. The scrub's "still there" test is whole words too, so a rewrite may keep
  "Cariboo-Chilcotin", but it skips the place masking: a rewrite that swaps Tŝilhqot'in for a
  bare "Chilcotin" is still refused.
- **Places were single words.** "Lorne" was geocoded on its own. Candidates are now runs of
  capitalized words ("Lorne Doerkson", "Deer Park Mountain"), split only at stop words, and a
  run holding a nation name is dropped whole so no first name is left behind.
- **The geocoder fell back to other provinces**: "Lorne" went to the Maritimes and other names
  to Alberta and the Prairies. It now takes only an exact-name BC match, and a name that is
  several BC places more than `AMBIGUOUS_SPREAD_DEG` apart ("Stump Lake") is no answer.
- **`native_land_cache.json` was never committed**, so "one lookup ever" was one lookup per
  night, and names spent the 8-lookup ceiling before real places were reached. It rides the
  script commit now.
- **People and generic heads spent the ceiling** (2026-12-24). The Indigenous Lands episode
  reached the 8-lookup ceiling and degraded `script/territory-check`. Five of its eight lookups
  went to non-places:
  - "Grand Chief Trevor Mercredi";
  - "Four Food Chiefs", a creation story;
  - the show's own "Community Spotlight";
  - "McIntosh" and "Lenardon", surnames of a principal and a superintendent the script had
    introduced by title.

  "School" (of "School District 27") and "Section" (of "Section 35") were left unchecked. A
  title now opens a person's name (`_TERRITORY_TITLES`, `_title_at`): the title and the name
  after it are dropped, unless the phrase ends on a geographic word ("Chief Lake"). Names a
  title introduced anywhere in the script are dropped when they later stand alone
  (`_territory_person_names`). "school" and "section" joined `_TERRITORY_NON_PLACES`, and
  "Community Spotlight" is a non-place phrase. A stop word for "community" was tried and
  dropped: it split "Achievement Community Award" into two junk candidates. Replayed over
  330 scripts, it drops 17 candidates, all people or those generic heads. It adds two, which
  it freed from a dropped phrase: "Gitanyow" and "Kamloops Indian Residential". 12-24 would
  have had 6 candidates instead of 12 (Treaty and Supreme Court already cached), so 4
  lookups, under the ceiling.
- **The geocoder was asked worldwide** (2026-12-10). With `count=10` and no country, the ten
  Vernons that came back were in Texas, Alabama, France and New York, so Vernon, B.C. was
  cached as no place. Of 45 B.C. towns tried that night, 8 never resolved: Vernon, Nelson,
  Houston, Hope, Princeton, Clinton, Creston and Sidney, all with the B.C. filter applied to
  results that held no B.C. town. The query now carries `countryCode=CA` (the B.C. and
  exact-name checks stay). Of the 97 names then cached as unresolved, only `vernon` resolved
  under the new query; that entry was dropped so the next mention looks it up again. A
  geocoder request that fails raises `GeocoderUnavailable` and caches nothing, as a failed
  Native Land request already did. The same night spent a lookup on "RCMP" and reached the
  ceiling on "WLFN" (Williams Lake First Nation's initials): an all-capitals candidate is
  never a place.

The responses were also mojibake ("Miâkmaâki", "KâÃ³moks"): Native Land sends no charset and
`r.json()` decoded Latin-1, which would make a correct `Tŝilhqot’in` territory unmatchable.
`_get_json` parses the bytes.

**Opinion columns and crime incidents are filtered upstream, not here** —
`super-rss-feed`'s `podcast_content_exclusion()`, whose scope is the podcast pool alone
(the reader still gets the local RCMP story in `feed-local.json`). Articles already sitting
in `article_holding.json` when that shipped were admitted under the old rule and age out
on the 14-day hold window; nothing downstream re-checks them. **When a crime story or an
op-ed reaches an episode, read `config/podcast_schedule.json` → `excluded_content` in the
sibling repo before touching anything here.**

## Voice and AI Tells (`config/ai_tells.json`, `podcasts/phrase_ledger.json`)

Two mechanisms, because the obvious one had already failed. `script_generation_system`
banned `"[X] is carrying a lot of weight in that sentence"` verbatim for a long time and the
phrase still shipped; `genuinely` reached 146 uses across 30 episodes (~5/episode) without any
single script looking unusual. A longer prose ban list is not the fix, and `score_script`
counting hits into a JSON nobody reads is not enforcement.

**The corpus is one file.** `config/ai_tells.json` holds `hard_banned`, the regex `patterns`
and `soft_patterns` that `score_script` scans, the `ledger` tuning and the `rhythm` budget.
`score_script` falls back to `_FALLBACK_TELL_PATTERNS` when the file is missing — a style file
must never be able to fail a run. **A new pattern family goes in `soft_patterns` unless the
extra Opus escalation is intended and costed:** `soft_patterns` are reported but excluded from
`total_hits`, which gates `OPUS_QUALITY_HIT_THRESHOLD`. Adding two families to `patterns` took
Opus escalation from 2/30 episodes to 5/30 before they were moved.

**A vocabulary tic is the jargon use, not the word.** `ai_vocabulary_tics` matched *leverage*
and *ecosystem* in any form, and every hit that shipped from 2026-09-16 to 10-20 was the plain
noun ("Next season, that's leverage", "a town living within its own ecosystem"). Each was
`total_hits` (the `ai-tells-shipped` roadmap signal, the Opus gate) and a line the polish was
told to rewrite. *Leverage* now counts as the verb (*leverages*, *leveraging*, *leveraged*, or
*leverage* before a determiner or possessive) and *ecosystem* only as "ecosystem of". Across
the archive that drops 199 matches, a sample of which were all legitimate nouns; *robust*,
*streamline* and *tapestry* still count.

### The prompt was teaching the tic

`genuinely` appeared **44 times in `prompts.json` prose** and 146 times in the scripts;
`directly` 31 and 94; `actually` 26 and 405. The model copies its instructions' register, so
the ban and the example sat in the same file. All 44 are gone (deleting the adverb never
changed an instruction's meaning) and `tests/test_ai_tells.py` fails if a hard-banned phrase
reappears in prompt prose outside a quoted ban example. **Check the burned list before writing
prompt copy** — the fastest way to install a new tic is to use it in the instructions.

**The host card teaches it too (2026-12-11, the producer's call on 12-09's note).** Casey's bio and one recurring question carried a fixed wording for the upkeep question, a set number of years out, and the scripts asked it in those words in 12 of 40 episodes (2026-11-06 to 12-07). The bio is in the cached system prompt, so the writer read it every night. Both lines now keep the concern and drop the wording, the wording is `hard_banned` (scrubbed when it airs anyway), and `test_host_cards_use_no_burned_phrase` checks every card's bio, short bio, debate style and questions, bespoke cards included. It found Riley's card using a burned adverb in her bio and debate style. A host's persona is the producer's call, so it waited as pending in the test until the producer approved dropping the adverb (2026-12-11); the sentences kept their meaning and nothing is pending now.

### The ledger — the back catalogue as the ban list

`update_phrase_ledger` folds each finished script into a 21-episode window and promotes
anything spiking. Nobody predicted `genuinely`, and nobody should have to predict its
successor: `quietly` (31x/16 episodes) surfaced on its own.

Three filters decide what may be burned, and each exists because the unfiltered version
produced garbage on a backfill of the real 30-episode catalogue:

- **Adverbs only** (`unigram_mode`). Content words are subject matter — a news show says
  "story", "region" and "question" constantly and must keep doing so. Raw frequency burned all
  three. The generated register lives in stance adverbs.
- **Proper nouns never counted.** An n-gram containing a capitalized non-sentence-initial token
  is skipped, so "Williams Lake" and "Cariboo Regional District" can never be burned.
- **`min_repetition_ratio`** (count/episodes ≥ 2). Boilerplate is said once per episode, every
  episode; a tic recurs inside one. This is what keeps the show's own welcome copy
  ("impact our rural communities", 21x/21 episodes) off the list without parsing sections.

**`ngram_sizes` is `[1]` deliberately.** On the backfill, every multi-word phrase clearing the
thresholds was either basic English ("it's a", "rather than") or subject matter ("fire season"),
and banning those in the prompt would damage the script. Division of labour: the ledger
machine-detects the adverb register; multi-word tics are what a human notices, and
`hard_banned` is the channel for naming them.

**The tail of `hard_banned` is not a style tic.** The show renders overnight and listeners have
it before breakfast, and nothing in the prompt said so — 2026-09-21 aired "here's a concrete
version of tonight's argument" and "argue with either of us about tonight's conclusion". The
prompt fix is the load-bearing half (`CRITICAL REQUIREMENTS` → **TIME OF DAY**), and the
phrases placing the episode at night ride in `hard_banned` because that one list already buys
all three enforcement paths with no code: the BURNED PHRASES block, the post-cold-open scrub,
and the test that stops prompt prose teaching the phrase it bans.

**It is a rule about when the SHOW is, not about when the world is.** Across 237 scripts every
other "tonight" was correct — an overnight low, a meteor shower, a clear sky worth going
outside for — so only literal, always-wrong forms belong there: `tonight's <episode noun>`, an
evening greeting, a farewell to the night. A broader ban would delete the weather check. The
scrub's rewrite rule is split for the same reason: an intensifier is deleted, a night phrase
takes the daytime substitution.

Promotion requires `phrase in counts` — the window aggregate still holds a phrase for weeks
after the show stops saying it, so promoting off the aggregate alone re-fired daily, reset
`clean_streak`, and nothing could ever retire. A phrase retires after
`retire_after_clean_episodes` clean episodes, which frees the slot for whatever replaced it.
Idempotent on date, so a re-render never double-counts its own episode.

### Enforcement

`format_burned_phrases_for_prompt()` renders the block into the **dynamic** user prompt
(never the cached system prompt — it changes daily and would defeat the cache), the expand
retry, the cold open and both polish paths. `config_loader.format_static_tell_block()` carries
the config-only half so `generate_bespoke.py` can use it without importing the pipeline — the
same reason `atomic_write_text` lives there. Bespoke built its own prompt and inherited none of
this until then.

`script/tell-scrub` runs **after** `script/cold-open`, deliberately: `generate_cold_open` runs
after every polish pass, so the teaser is the one part of the episode nothing else cleans, and
it is the first thing a listener hears. It sends only the offending sentences to `SCRUB_MODEL`
(Haiku) — a few hundred tokens, against 3,400 words for a re-polish. A rewrite is spliced only
if it is clean and the original still matches verbatim; anything else keeps the original and
`degrade()`s, so a bad rewrite can never be worse than the tic.

### The rhythm budget

The vocabulary is half of it. 47 words per turn, 53 em-dashes an episode and every turn a
finished paragraph is a fingerprint on its own. The system prompt's `**RHYTHM**` section asks
for what the show should sound like — short turns, one flat unhedged statement, a disagreement
allowed to not resolve — and `score_rhythm` measures exactly those, reporting `over_budget`
into `episode.quality`. It is advisory: nothing blocks on it.

### Already aired: the week's own lines (`format_aired_ledger_for_prompt`, `find_aired_repeats`)

On 2026-10-06 the roundup gave Lorne Doerkson's 2024 result (13,714 votes), Kathryn Askew's
32 years in education and her volunteer list, and Sheldon Clare's 2024 win. Each had aired on
two to four of the five days before, close to word for word. The cause was upstream of the
writer: the all-week election pass (`_research_event_ballot`) researches the whole ballot again
every day an article carries the election's vocabulary, and hands the writer the same records
as fresh background. The topic guard (`format_prior_coverage_for_prompt`) compares titles, so
it could not see a repeat that came in through the research block.

The ask was to put the past week's scripts in the prompt cache. Two reasons it went the other way:

- **The cache does not carry from one day to the next.** A 5-minute (or 1-hour) TTL only pays
  off inside a run, for the expand retry. Seven scripts are about 28k tokens, about $0.07 a run
  on the generation call alone (roughly 10% more on the show's monthly spend), sent fresh every day.
- **The model copies what it is shown.** Twenty thousand words of the show's own dialogue in the
  prompt is the strongest register cue it could get (see *The prompt was teaching the tic*).

What runs instead, with no API call: the News Roundup and Deep Dive sentences of the last
`lookback_days` scripts are matched against everything the writer is handed (articles plus
research, read in three-sentence windows because the research block splits one fact across
sentences). Matches go into the dynamic prompt as `ALREADY ON AIR THIS WEEK`, dated and listed
once, at most `max_lines`. Two sentences state the same thing when they share a specific figure
(three or more digits, not round, not a year; "108 Mile" and "Highway 97" are places) plus one
more word, or half the shorter one's content words (at least five). Over September and October
2026 the ledger stayed under about 500 tokens a day.

The draft is then checked against the same week, and its repeats go to both polish paths as
`REPEATS FROM EARLIER EPISODES`; `script/aired-check` logs how many survive. Both templates say
a candidate's name is never a repeat, because the roster rule (name everyone running) wins over
brevity. The welcome, weather, land acknowledgment and spotlight are left out: they repeat by design.

On 2026-10-10 the draft carried 2 repeated lines and the polished script 18. The polish prompt
tells the model to weave in any research finding the draft left out, and the draft had left
last Saturday's candidate records out because the ledger said they had aired. The polish only
saw the draft's own two repeats. Both polish paths now get the research half of the ledger as
well (`_aired_repeats_addendum(script, research)`), the weave-in line excepts it, and
`script/aired-check` degrades when the polish adds more than `AIRED_POLISH_SLACK` repeats.

## The Sunday Meta Moment (`get_weekly_changelog`, `generate_meta_moment_text`)

One Haiku call turns the week's commit subjects into a short Riley/Casey segment about
changes to the show itself. The input is `git log --since=7d` over `GENERATION_PATHS`
(`review_scripts.py`) — subject lines only, minus merge commits and minus the embargoed
delivery surfaces in `podcast.json`.

**The failure mode is invention, and the old prompt demanded it.** A week's commits are
usually plumbing — "Split the Brave meters: Answers is its own plan now" has no
listener-facing form at all — while the prompt asked for the 3-4 most listener-noticeable
changes and 320-400 words regardless. A model asked for four good answers where none exist
supplies four: three of the four Sundays to 2026-08-30 aired a "weekly inspiration harvest"
that was never committed, and 08-30 backed it with a Ktunaxa Nation story that did not
exist. The instruction against it ("never fabricate names or details not in the commit
list") had been in the prompt the whole time.

- **NONE is a first-class answer**, with the segment lengths tiered by how many entries
  genuinely reach a listener. Same shape as the roadmap distiller's empty list, and as the
  weekly anchor's escape hatch: a segment that must find something finds something.
- **The escape hatch had three thumbs on it and no definition of what qualifies** — "most
  weeks the honest count is zero", "NONE is always a safe answer", "a week of internal
  plumbing is a NONE, not a challenge" — against one unglossed phrase, "a consequence a
  listener could notice". On 2026-09-06 a week carrying *Rank the Cariboo civic day on home
  jurisdiction, and center the WL election* and *Recall election stories for the civic day*
  came back NONE. The over-correction from the fabrication problem is its own failure: the
  prompt now says what counts (what the show picks, what order it airs things in, what the
  hosts say, how it sounds) and what does not (logging, retries, budgets, file layout), and
  asks for an honest count **in both directions** — never pad the list, and never drop a
  qualifying change because the segment would be short.
- **The reply cites before it speaks.** `COVERED: <commit line>` above the dialogue,
  matched back against the real subjects at `difflib` ratio ≥ 0.9 (`_meta_moment_covered`).
  A change the model made up has no line to copy.
- **Names are checked, not requested** (`_meta_moment_unknown_names`). Any capitalized word
  the dialogue can't source from the commit list, the host roster, the show title, the
  territory acknowledgment or the show's own place names (`local_places` / `home_places`)
  drops the segment. The place list is load-bearing and was missing: a commit writes "the WL
  election", a host reading it aloud says "the Williams Lake election", and the guard called
  Williams Lake an invention. Naming a place the show is *about* is never the fabrication
  this is looking for. Sentence-initial words, possessives and
  quoted asides are excluded — verified against the four aired segments, which flag only
  the fabrications. This is the phrase-ledger trade: measure the output instead of
  lengthening the ban. The segment's own name, which the prompt hands the model, is not a
  name either: on 2026-12-13 the retry said "Meta Moment" in a week no commit named it, the
  guard dropped the segment and the Sunday run went red. The phrase only; "Meta" alone is
  still a company. That retry also said "Norwegian" for the week's MET Norway commit, which
  the guard still refuses: a demonym is not the word the list holds, and widening the match
  to stems is a looser guard, the producer's call.
- **Every Sunday without the segment `degrade()`s under `script/meta-moment`** — a guard
  drop *and* a NONE. A quiet week is a legitimate answer and not an error, but it is still a
  Sunday that aired without its Sunday segment, and until 2026-09-06 the only trace of that
  decision was one line in the job log. "Was that by design?" is a question the run report
  should answer without anyone reading the log.
  - **That promise had three holes and 2026-09-13 fell through one.** The segment vanished
    with no API call, no print and no row: `script/day-specific-inserts` opened and closed
    empty. The paths that skip *before* the model — an empty changelog, a missing client —
    and the caller's drop when the script carries no `**COMMUNITY SPOTLIGHT**` to splice
    ahead of all returned `""` in silence, so only the model's own NONE was ever reported.
    All three degrade now.
  - **An empty changelog is not evidence of a quiet week.** `_git` returned `""` for a
    *failed* command as readily as for no commits, which made the two indistinguishable —
    the same silence, from the same helper, that left every `reviews/review_*.md` a bare
    header since launch (`periodic-review.yml` checked out at depth 1, so `git log --since`
    had no week to read; it now checks out `fetch-depth: 0`). `_git` prints the exit code
    and stderr now, and the degradation says the row cannot tell which of the two it was.
  - **The actual cause, found 2026-09-27: the repo was shallow.** 09-13, 09-20 and 09-27
    all aired without the segment; 09-27's job log says "no generator-shaping commits" in a
    week carrying eight, and the other two fit the same silent path. The script step's idempotency check ran `git fetch --depth=1 origin
    main` over the `fetch-depth: 0` checkout; when origin/main *is* HEAD — every first run
    of the day — that marks HEAD as the shallow boundary, and `git log --since=7d` reads
    one merge commit, filtered out, with exit 0. `_git` could not warn because nothing
    failed. The fetch is full now, and `get_weekly_changelog` deepens a shallow clone to the
    week before reading it rather than reporting a quiet one.
- **A thin week borrows from upstream.** `super-rss-feed` finds and scores every story the
  show picks from, so a change there ("keep Canadian politics out of the US-politics
  reject") is a change a listener hears. Under `META_MOMENT_SPARSE_BELOW` (3) show-side
  subjects, `get_upstream_changelog` reads that repo's human commits over its pool-shaping
  paths from the GitHub API (public repo; bot commits name a job, not a change) and appends
  them under `UPSTREAM_HEADER`. The header is framing: only `- ` lines are subjects, so it
  can never be cited. The sentence explaining upstream lines to the model appears only
  when they do, per the rule below. The gate is a count, not a verdict — a week of three
  plumbing commits can still come back NONE without asking upstream.
- **Protected, not forced (2026-09-27).** The producer's favourite segment had gone
  missing four Sundays running, each time for a reason the run report named and nobody
  read. Forcing it back is not the fix: a segment that must exist is how the "inspiration
  harvest" got invented. So every path that dropped it now gets one honest second chance
  or a fallback:
  - The show's list is `META_MOMENT_PATHS`, not the reviewer's `GENERATION_PATHS`: all of
    `config/` and the modules that change what the hosts say. A pronunciation fix ("Update
    reference to Williams Lake First Nation abbreviation") could never reach the segment
    before. Bot-authored commits are dropped on both sides.
  - A NONE or a guard drop gets **one** retry, and only with something the first call
    lacked: the upstream changes if they weren't in the list, and the refusal reason for a
    guard drop. The guards run on the retry exactly as on the first draft. A retry that
    airs still `degrade()`s under `script/meta-moment/retry`, so how often the second
    chance is carrying the segment stays visible.
  - The failed-call path printed and returned — the last silent drop. It degrades now.
  - `_splice_meta_moment` falls back to ahead of the deep dive when a day has no
    community spotlight, rather than binning a written segment.
  - **A Sunday without the segment goes red.** The last step of the generate job, after
    the deploy, greps the day's script for `**META MOMENT**`. A warning on a green run
    reaches nobody (the exit-79 lesson); a failed run emails the producer that morning.
    NONE counted as missing here until 2026-12-27, when the producer chose to accept a
    quiet week. If the model's final answer, after the retry, is NONE or an outright
    refusal to write, the script header carries `# Meta Moment: quiet week` and the run
    stays green. The `script/meta-moment` row is still written, so the review still shows
    it. An empty commit list, a failed call, a cut reply or a guard drop stays red: none of
    those is a verdict on the week.
  - The deepen fetch names `origin main` and carries a timeout: fetching every branch
    through a proxy stalled for over a minute, and the script stage has a 35-minute cap.
- **Every week hears from the feed's weekly run (2026-10-05).** `super-rss-feed`'s weekly
  agents add, heal and retire sources and move its tuning knobs, and their commits name a
  job ("Weekly calibration agent run"), so the thin-week path never carried them. That run
  moved from Sunday 13:00 UTC to Saturday so it lands before the Sunday script, and its
  report job writes the applied changes to `weekly-state-article.json` → `_changes`, one
  plain line each, built from the agents' records rather than the report's model-written
  narrative. `get_upstream_week_changes` reads that file from the GitHub API every Sunday
  and appends the lines under `UPSTREAM_HEADER` (after the thin-week commits, when there
  are any). Only a file under 7 days old counts: older means last Sunday already had it,
  or the run failed, and either way it `degrade()`s under `script/meta-moment/upstream`
  rather than airing a week twice. Feed titles in those lines are chosen by publishers, so
  each is collapsed to one line and capped. The retry no longer assumes a header means the
  upstream commits are already in: it adds any that are missing beneath the block.
- **A truncated reply is not a NONE (2026-10-11).** The first Sunday on Haiku 5.5 went red
  with "model judged none of the week's 27 commit(s) listener-noticeable", but both calls
  had stopped at exactly `max_tokens=1000` — a real NONE costs two tokens. Haiku 5.5 spends
  ~30% more tokens on the same text, and with thinking off it most likely answered "go
  through the list and count" in the reply itself before reaching any dialogue (the reply
  was not logged, so that half is inference). Any reply without `**RILEY:**` was read as
  NONE. Now: the cap is 2500 (~$0.001 a Sunday); `stop_reason == "max_tokens"` is its own
  error and never airs, even with dialogue started; only a reply ending in NONE is a NONE,
  and anything else is a format failure that gets the guard retry; both print the reply's
  head to the job log. The prompt says the decision is made silently.
- **Nothing listener-facing goes in the prompt unconditionally.** The sentence telling the
  hosts to say "transcripts in your podcast app" handed them a topic, and they used it in a
  week with no transcript commit; it now appears only when a commit earns it. The prompt
  teaching the tic is the same failure `genuinely` documented above.
  - **Example names count too.** "Name the actual technology … (e.g. Gemini, Google Cloud,
    OpenAI)" sat in the prompt until 2026-10-04, when the retry draft named Google in a
    week whose commits never did and the guard dropped the segment (the run went
    red). The examples are gone. The same draft was also dropped for "API", which is an
    acronym, not a name, and is now in `_META_MOMENT_KNOWN_WORDS` with "AI" and "BC".
- **No pull request numbers on air** (2026-11-22). A merged pull request's subject ends
  "(#569)"; the model kept two and Riley said "Right, #569." and "Yes, #580." aloud.
  `_changelog_subjects` strips them from every subject, the show's and upstream's, and
  `_strip_pr_numbers` drops any the dialogue writes anyway.
- **It is told the lines it sits between** (`_meta_moment_seams`, 2026-12-23). Until then
  the last turn handed off in general terms, because the segment is spliced in after the
  script is written and was told nothing about either side. On 2026-12-20 that left three
  rough edges: the roundup's last line pointed at the deep dive's subject, the Meta Moment
  opened cold over it, and it closed on "the rest of the show" into a spotlight that picked
  the roundup's thread back up. The producer kept the segment where it is and asked for
  smoother transitions (approved 2026-12-23). Now the prompt carries the roundup's last two
  sentences and the next segment's first sentence and name: the opening label is a pause in
  the roundup's thread, and the last turn hands to the spotlight (or the deep dive) by name.
  The fix is on the Meta Moment's side, not the roundup's: the roundup is written before
  the segment exists, and if the segment fails the script still reads as an ordinary day.
  The lines are context, not material: the prompt still says never to preview what comes
  next, and the name guard is not widened to their words, so a handoff that names the
  spotlight's group is refused (on 2026-08-30 it previewed a deep-dive story two segments
  away, and invented that too).
- **A seam line is quoted only when it names nothing the guard would refuse** (2026-12-27).
  The first Sunday after the seams landed shipped without the segment, and the run went red.
  The spotlight opened on a joint venture working across three Nations' territories, and the
  roundup closed on a photographer's surname. The prompt handed over names it forbade: the
  first draft named one and was refused, and the retry declined to write at all, saying the
  list named none of the people or Nations it would need. A line `_meta_moment_unknown_names`
  would flag is now left out, and the segment is told only the next segment's name. Replayed
  over past scripts, 239 of 632 seam lines are still quoted. When the retry also fails, the
  run report now carries the first draft's reason as well, which was lost that night.
- **A name belongs to its own line** (`_meta_moment_misattributed`, 2026-12-23). The name
  guard reads the whole week's list, which a name copied from the wrong line passes: on
  2026-12-20 Riley said the cold open's shorter second try "uses the same OpenAI model we
  already use for the script". OpenAI was in that week's text-to-speech line, and the cold
  open is written by Claude. Each turn is now read as being about the cited line it shares
  the most words with (on no overlap or a tie, the line the turn before was about), and a
  name from the week's subjects passes only if that line carries it; a turn it cannot place
  may use only names some cited line carries. A refusal takes the existing retry with its
  reason. Replayed over the 17 aired Meta Moments, it flags only 12-20.
- **One Sunday can air a brief the producer approved** (`config/meta_moment_briefs.json`,
  `meta_moment_from_brief`, 2027-01-01). The producer asked for the January 3 segment to explain the
  week's new voices, "the why and the hoped-for benefits". The generated segment can't: it
  reads commit subjects, and its prompt says a reason that isn't in the list did not happen.
  - **Word for word, not a prompt.** Handing the facts to the model and keeping the guards was
    the other choice. The guards check names, not reasons, so a made-up reason or a hope told
    as a result would pass, at 1 AM, with nobody reading. The dialogue sent to the producer
    is the dialogue that airs. What can differ: the name of the next segment, and whether the names part is in.
  - **The names part waits on the change it describes.** Its turns carry `if_ipa_names: 9` and
    air only when `pronunciations.json` gives exactly nine names their exact sounds. Ten, or
    none, and the segment closes up without them.
  - **The name guard still runs**, with the brief's `facts` as its list. The list's own rule
    holds (a possessive is a different word, so a fact writes the bare name).
    `_meta_moment_misattributed` does not run: it catches a model borrowing a name from the
    wrong commit line, and here there are no commit lines.
  - **The text checks that run before the splice never see this segment**, so the tests run them
    on every brief in the file: no AI tell, no name the voices can't read, no digits, turns that
    alternate with and without the names part, a date that is a Sunday.
  - **It can't cost the Sunday its segment.** A broken file or brief files
    `script/meta-moment/brief` and the generated segment runs as always. A date that has passed
    is never read again, so an old brief can stay.
  - **Written to be true on a Kokoro night.** The script is finished before the voices are
    chosen, so no line says "the voice you're hearing now is Chirp".
  - **Approved, not proofread.** The producer was sent the January 3 dialogue and chose to air it
    without reading it, so its facts were checked against this repo and OpenAI's deprecations page.
  - **It replaces the week's recap.** Nothing else that changed that week is mentioned.

## Inbound mail, and who caught it (`email_ingest.py`, `config/blocklist.json`)

Gmail items land in `podcasts/email_queue.json` as `newsletter`, `feedback` or `correction`.
Feedback and newsletters wait for their theme day; a correction is never theme-gated and airs
as the final beat of the next roundup (`docs/corrections-policy.md`). A production correction
may carry `air_date` and waits for it (2026-11-08: the producer booked the First Nations
pronunciation correction for the next Indigenous Lands & Innovation day, Thursday 2026-11-12,
rather than Monday's arts episode). A listener's correction never gets one.

**Every point of a production correction airs** (2026-11-19). The Nov 12 correction aired
its core (what was said, when, what's right, who caught it) and dropped three points the
producer wrote: that the voices are English-trained and the show keeps learning, the
Tl'esqox reading and the invitation to write in, and that each community has the final
say. The corrections block asks for exactly that core, and the polish sees only a
correction's subject, so either pass could have cut them. `_PRODUCTION_POINTS_RULE`
("condense its wording, never drop one of its points") now rides in the block and in
`_corrections_ground_truth`, which both polishes get, and only on a day with a production
correction. The producer declined a follow-up correction to air the missing points.

**The queue is committed to a public repo.** Senders are masked, and `_sanitize` redacts
email addresses and phone numbers from bodies (`_redact_contact_details`), because a
signature carries both. Before the recipient allowlist (2026-07-25) the ingest also queued
personal mail as "feedback"; those items were removed on 2026-09-23 but remain in git history.

**The producer is not a listener.** On 2026-09-02 a correction Erich sent himself aired as
"A listener named Erich wrote in… Thanks, Erich" — the writer had only the body's signature to
go on, and a signature is not provenance. `config_loader.is_producer_sender()` answers it from
`config/blocklist.json` → `email_producer_senders`, and `email_ingest` stamps `from_producer`
onto the queued item.

- **It is decided at ingest because that is the last point identity exists.** The stored
  address is masked (`z***@gmail.com`) so the queue can be committed; a masked address matches
  every gmail sender whose name starts with the same letter, so the pipeline reads the flag and
  never re-derives it.
- **Only the attribution changes.** Production mail is queued, theme-gated and aired exactly
  like listener mail; the prompt block labels each item `[Listener correction]` or
  `[Production correction]` and says the show owns the in-house ones ("we caught this on our
  end"), never names the producer on air, and thanks a listener only for a listener's catch.
- **The block header stays `LISTENER CORRECTIONS`** even when every item is in-house — the
  placement and fabrication rules in `prompts.json` key on that exact name. Who caught it is
  per item, because that is what varies.
- **The fabrication guard covers both shapes.** `_corrections_ground_truth` and
  `strip_unsourced_correction` now treat an uncited "our production team caught…" the way they
  always treated an uncited "a listener flagged…" — the new wording is as inventable as the old.

## The cold open's greeting (2026-10-14)

The cold-open prompt offered example greetings ("Hey there", "Welcome in") and an example closer
("That and more, coming right up"). The model aired exactly those, five mornings running. The
examples are gone; `_format_recent_cold_opens()` hands the prompt the past week's greeting and
closer as RECENT COLD OPENS, never to be reused, and "welcome in" is `hard_banned` so the tell
scrub catches it if it comes back. Same lesson as the burned-phrase rule: the model copies its
instructions' register, and an example is an instruction.

## Host voice cards (`hosts.json` → `voice_style`, 2026-10-18)

The hand-written SPEECH rules say *how a host argues*; they never gave either host a writer's
register, so both drifted toward the same well-mannered explainer. Each host can now carry a
`voice_style` list: style-and-perspective lines distilled from a real writer's long-form prose,
rendered as extra bullets under that host's SPEECH block in the cached system prompt
(`_format_voice_style`). Unset renders nothing.

- **Riley** is drawn from the producer's own posts on *Words of the Wise Acres* (52 posts,
  2008–2012, filtered by Blogger author): a tinkerer who reads the spec first, translates one
  number into everyday terms, explains the mechanism, drops a wry aside and settles a trade-off
  as good enough to act on. Tech optimism was already there (rural ISPs, a weather station to
  decide on a windmill, a school PC club).
- **Casey** is drawn from Thomas Schoen's *Trailblazer Chronicles* columns in the Williams Lake
  Tribune (14 verified bylines, 2024–2026; letters read for rhythm only). He agreed to be a
  model per the producer. The card holds his lens: the honest cost ledger, costs moved
  downstream, maintenance as the real test, fit before funding, First Nations as decision-makers
  from the first meeting.

The rules the cards follow:

- **Style and perspective, never personal traits.** No biography, employer, family, home, or
  first-hand anecdote: these are AI hosts.
- **No civic positions.** Schoen's letters argue live local issues and he manages a council
  campaign; none of that enters the card. A lens applies to any story; a stance on a race breaks
  the no-endorsement rule.
- **No examples in a card.** The first draft said a flow rate "becomes how many showers can run
  at once"; the cold-open history says the model would have aired showers nightly. An example is
  an instruction.
- **No source phrasing.** Schoen's earlier columns lean on "testament", "beacon", "fostering",
  "not just X but Y" and "delve": the tell families this show filters. The card takes his moves,
  not his vocabulary, and quotes none of his text. `test_host_voice_cards_carry_no_tells` runs
  every card line through `hard_banned` and the hard pattern families.

The weekly script review (`review_scripts.py`) reads the cards from `hosts.json` and scores
each host against theirs under Host Voice Differentiation. It flags a card move worn into a tic,
any personal anecdote, and any lens that turns into a stance on local politics.

Three of its dimensions were brought in line with the manifesto on 2026-10-27. Mission
Alignment and Rural Cariboo Lens used to require a local tie in every segment and capped a
deep dive with no Cariboo name in its last third at 3. That graded the manufactured connection
the script prompts ban, so a forced local tie now scores below none. Humour lost its "at least
3 light moments" quota. Dimension 13, Show Values, scores the manifesto's show values and
whether the wildcard kicker earned its place.

**Generational outlook (2026-12-30, the producer's call).** Auditioning new voices, the producer
heard "millennial podcast voices" and chose Gen Z for Riley and Gen X for Casey. Each card gained
five lines and the system prompt a GENERATIONS paragraph. The hosts are AI, so a generation is a way
of seeing and never a biography: Riley takes connected tech as plumbing and asks about the exit;
Casey is unsurprised and compares the new thing to what it replaced. The paragraph keeps ages,
labels, remembered decades and slang off the air, because those are the easy version and would
invent a past. The polish and the weekly review hold the same line. Not yet heard on air: watch for
Riley's exit question or Casey's comparison turning into a nightly tic.

Both cards shipped together on 2026-10-18. Holding Casey's until after the 2026-10-24 vote was
considered and declined by the producer: the card carries no civic positions, so the timing
does not matter.

## The storyboard (`storyboard_script`, `config/prompts.json` → `script_storyboard`, 2026-10-27)

The script call used to pick the deep dive's question, order its evidence and write 3,400 words
in one pass. The system prompt already said "commit to ONE central question before writing a
single line of dialogue", but nothing held the model to it, and the segment wandered. 2026-10-19's
deep dive went from State Department jazz tours to Cariboo music halls to a Berlin techno archive
to Indian voter rolls, each stop reached by a bare pivot. The producer read the episodes as bumpy
and circuitous.

One structured call now plans both main segments before the script is written:

- **Roundup:** an opening frame, then per story the one point it lands and the bridge to the
  next. A bridge names the shared thing, or says "clean pivot". (The order was fixed until
  2026-10-28; see "The storyboard regroups the roundup" below.)
- **Deep dive:** one central question, each host's starting stance, 4–7 beats (claim, evidence
  with its outlet, pushback with new information, and why the next beat follows), what is set
  aside, the Cariboo beat and the landing. `leads_to_next` is the piece aimed at the wander: a
  jump with no stated reason is a beat that does not belong.

The plan rides at the end of the dynamic user prompt as a `STORYBOARD` block (never the cached
system prompt; it changes daily). The script still writes every line.

- **Fails soft.** `script/storyboard` is `critical=False`; no plan, a truncated plan, a roundup
  plan that misses or reorders a story, or fewer than two beats all `degrade()`. A billing wall
  still aborts (`_abort_if_billing_wall`). `PODCAST_STORYBOARD=0` turns it off.
- **Model:** `CLAUDE_STORYBOARD_MODEL`, else the script model. The workflow sets it to
  `claude-sonnet-5-5` since 2026-10-31 (see below); the plan and the words no longer share a model. Adaptive thinking at `THINKING_EFFORT`, `max_tokens` 32000 (16000 until 2026-10-31, see below).
- **Cost:** about 12–19K input and 3–16K output tokens on Haiku 5.5 (most of it thinking), about a cent a run. The
  script prompt grows by the plan, about 1.5K tokens.
- **Review:** the plan is saved in the citations JSON under `storyboard`, to read against what
  aired.

### The polish sees the chain (2026-10-27)

The polish is told to weave in research findings the draft left out and to add a counterpoint
wherever a claim goes unchallenged. Either can open a stop the plan set aside, which is the wander
the storyboard exists to stop. Both polish paths now get `_storyboard_polish_addendum`
(`config/prompts.json` → `storyboard_polish`): the central question, each beat's claim and
`leads_to_next`, the set-aside list and the landing. A weave-in or a counterpoint must serve the
question and sit inside a beat. Where the draft departed from the plan and the departure holds
together, the draft wins.

Evidence, pushback and the roundup's bridges are left out on purpose. The full plan would make the
polish a second writer, rewriting the draft back toward the plan. The roundup gets one rule
instead: when the rhythm check cuts reactions, a line that bridges into the next story stays.

The same pass brought the polish prompts in line with `docs/MANIFESTO.md`:

- **No quotas that make theatre.** "At least 2 moments of levity" became humour that is dry and
  earned, one light moment where there is none, never a joke for its own sake. "At least 3-4
  point/counterpoint exchanges" is gone: a counterpoint carries new information, and a
  disagreement airs when it shows the listener something. "Sharpen the contrast" became restoring
  how each host argues (Riley from what has worked, Casey from what has failed), not how much
  they disagree.
- **No stock phrasing to copy.** The personal-thinking-history rule offered three replacement
  openers, one of them a `worth_gerund` tell the same prompt bans two lines later. The fact-check
  suggested "studies suggest" and "as publicly reported" as hedges: a vague attribution for a
  source the show doesn't have misleads the listener. Both are gone.
- **No promises the feed can't keep.** The leadership-race example said the result would follow
  in the episode notes; episode notes don't change after publication.
- **One length rule.** "Maintain or slightly expand" and a second "don't cut substantially" are
  replaced by a pointer to the LENGTH FLOOR addendum, which carries the numbers.
- **The local-election rule is the rule, not the incident.** The 2026-09-15 story with its names
  lives in `curation.md`; the prompt keeps the race-pairing rule and gains "name a winner only
  when the sources state the result", which matters now the vote is in.

The batch and agentic copies had drifted (the agentic one had lost the echoed-farewell check).
`test_the_two_polish_prompts_share_their_rules` now holds them line for line, apart from the
path-specific lines: the air date, unanswered-question research and where the sources sit.

### The storyboard regroups the roundup (2026-10-28)

Told the order was fixed, the plan bridged around a split instead of fixing it. On 2026-10-28
six iPhone Duo stories (iFixit, WIRED, The Verge, MacRumors, TechRadar, Mac Observer) aired as
six slots, three opening the roundup and three closing it: every story landed in one `theme`
block, no discipline matched a phone, and Cohere's 0.85 same-story bar separates six angles on
one product. The plan's bridges read "clean pivot" across the gap.

The plan now sets the airing order. It may move a same-subject story up beside the first, fold
same-story reports into one with `merge_with`, and must keep every close-to-home story first and
the kicker off any subject an earlier story covered; at most 3 stories on one subject air in a
row. `apply_storyboard_order` applies it after checking that every story appears exactly once
and no local story follows a non-local one; otherwise the draft order airs and
`script/storyboard` degrades. A moved story takes the block of the lowest-ranked story after it,
so the rank-based order check measures the order the script was told to follow and never
"repairs" it back. A folded story carries `_merged_into` and renders under its lead as the same
story from another outlet.

The producer chose the storyboard over a deterministic Python grouping. Planning a roundup is a
judgement call; the cost is that a degraded storyboard airs the draft order, split subjects
included. The review's `split-topic` signal (`roundup_shape_line`) catches that day.

Folding shortens the roundup: six iPhone slots become one story, about 350 words less on a day
like 10-28. The expand pass and `MIN_SCRIPT_WORDS` already govern a short draft.

### The kicker is moved off a repeated subject in code (2026-10-29)

The roundup closed on the Vancouver Sun's B.C. election result (Eby resigns, Doerkson takes a
supermajority) after My Cariboo Now's Declaration Act story and The Tyee's piece on Doerkson's
minister pick had already aired. The prompt already said the kicker never repeats a covered
subject; the plan left it last anyway, with "clean pivot" bridges. `_shares_subject` missed it in
the draft too: the three headlines share no word pair, only a name in a summary.

The plan now has to name the story the kicker repeats (`kicker_repeats`, required, 0 for none),
judged by who and what a story is about rather than its wording. `_unbookend_kicker` acts on it
right after the plan is parsed, so the prompt block, `apply_storyboard_order` and the citations
all carry the corrected order: the kicker moves up behind that story (after the last local story
when the twin is local), the old second-last story takes the handoff, and the kicker relabels to
the block it lands in. A kicker already beside its twin, or folded in, is left alone. When the
plan names no repeat, nothing moves: the model's judgement is still the detector; the code only
stops it being ignored.

### A theme story planned among the locals moves behind them (2026-11-24)

Tuesday's plan moved The Tyee's Logan Lake feature (theme block) up beside the Williams Lake
Tribune's story on the Highland Valley strike ruling, ahead of the rest of the local block.
`apply_storyboard_order` rejected the whole order (`script/storyboard` degraded) and the draft's
story list went to the script, but the prompt block still carried the plan's order: two orders
in one prompt. Haiku followed the plan and moved the Tyee piece behind the locals itself, so the
flow check, measuring against the draft, read 9/15 pairs in order.

`_locals_first` now repairs the plan right after it is parsed, before `_unbookend_kicker`: local
groups first and the rest after them, each half in the plan's order, so the prompt block, the
applied order and the flow check all carry the same order. Every story whose next story changed
gets a clean pivot (a bridge written for a different neighbour would be a manufactured link), and
a story pushed to the end takes the handoff. The rejection in `apply_storyboard_order` stays as
the guard for a plan the repair can't read (a dropped or repeated story number).


### The storyboard ran out of room on a Saturday (2026-10-31)

Haiku 5.5 thought 15.4K tokens on Saturday's plan (18 roundup stories, five deep-dive sources,
19K input) and the 16000 cap cut the JSON off: `script/storyboard` degraded and the script ran
unplanned. The weekday before had thought 10.9K of a 13.6K reply, so the cap had about 15%
headroom on an ordinary day. It is now 32000. The cap only bills what is used: on Haiku 5.5 the
extra room costs about $0.003 on a day that needs it, against a wasted $0.01 call and an unplanned
script on a day that doesn't get it. With `CLAUDE_STORYBOARD_MODEL` or the script model on Sonnet,
the same headroom is up to $0.16. The truncation check (`_truncated`) and its degrade stay.

### The storyboard moves to Sonnet 5.5 (2026-10-31)

The producer moved the storyboard to Sonnet 5.5 while the script and polish stay on Haiku 5.5. The
storyboard is the one call that does the editorial reasoning (the deep dive's question, the beat
chain, the roundup's bridges), and it is small: about 19K tokens in and a 3K plan out, against the
script's ~53K out. Sonnet there costs about $0.10–0.15 a run with adaptive thinking (~$3–4.50 a
month, 15–20% on the podcast key), where moving the script would cost several times that. The
earlier reason for one model ("the plan and the words come from the same model") does not hold:
the script follows the plan, it does not have to have reasoned it.

`daily-podcast.yml` defaults `CLAUDE_STORYBOARD_MODEL` to `claude-sonnet-5-5`; the repository
variable overrides it, and `claude-haiku-5-5` rolls back. A Sonnet 5.5 decline retries on Sonnet 5
(`_REFUSAL_FALLBACK`). Read the plans in the citations JSON (`storyboard`) for a week against the
Haiku ones from 2026-10-27 to 2026-10-31 before keeping it.

**The storyboard is batched (2026-11-11).** Measured on 11-10 and 11-11 it was $0.099 and $0.090
a night (about 19K tokens in, 5–6K out of which ~3K thinking), a third of the show's Anthropic
spend, and nothing needs it within the second. `_storyboard_via_batch` sends the same request as
a one-request Message Batch at half price, about $1.40 a month. The polish batch finishes in
100–130 s; the storyboard waits `STORYBOARD_BATCH_TIMEOUT` (300 s, well inside the script step's
45 minutes), then cancels and plans in real time. A batch that finished just before the cancel
is still billed, so a timeout night can cost 1.5x: every fallback is a `script/storyboard-batch`
degrade row, and if that row shows up more than a night or two a month, set
`PODCAST_STORYBOARD_BATCH=0`. A truncated batch plan is not retried (the real-time call would
truncate the same way) and a declined one falls to the real-time call, which has the refusal retry.

**A pushback is a fact, never a gap (2026-11-09).** The producer heard Casey arguing for argument's sake about Remembrance Day. The storyboard had planned every one of his pushbacks on what a one-source services notice did not say ("says nothing about who decided", "the excerpt does not show"). The script and polish prompts ban narrating a source's gaps, the storyboard prompt did not, so polish cut the lines (`source_gap_narration` 0) and left him insinuating with no fact under him. The pushback rule now says it rests on a fact in the material, and that a question the material gives the other host nothing to push on is the wrong question. The same day's standing note keeps Remembrance Day and memorial services out of debate altogether.

### One subject's stories are moved together in code (2026-12-11, the producer's call on 12-10's note)

On 2026-12-10 the storyboard planned the two Bill C-39 stories at positions 1 and 9, though its prompt asks for one subject's stories to air side by side. Python could not have caught it: `_title_subject_keys` split "Bill C-39" into "c" and "39" and dropped both as too short, so the two headlines shared no subject. A federal bill number (`_BILL_NUMBER_RE`: C- or S- and digits) is now a subject key of its own; a provincial "Bill 15" is not, because each province numbers its own. `_subjects_together` then runs on the plan after `_locals_first`: a story whose subject an earlier story shares moves up beside it, as `_unbookend_kicker` already did for the kicker. It never enters the local block (the first local story still leads), so a local story's twin airs directly after the locals, and it never moves the kicker. Bridges follow `_locals_first`: a story whose next story changed gets a clean pivot, and a twin now followed by its subject says so. The split-subject count in the shape line reads the same keys, so a split bill now shows there too.

The same night the script aired two reports the plan had folded into earlier stories (both APTN's) as stories of their own, 10 and 15 turns after their leads. The flow line now ends with `folds kept K/N`: a folded report kept its fold when no turn of its own mentions it, or its first mention is its lead's turn or the next. The review reads it as `storyboard_folds` and the plan section shows it. It is a count on the page, not a signal: the producer asked for the count.

## The hosts' stances cover land and resource stories (2026-11-03)

The producer heard the deep-dive hosts swap their usual positions on the
northern B.C. tanker ban. The storyboard had assigned the usual stances; the stances themselves were
the problem. Both `debate_style` lines in `config/hosts.json` were written about technology: Riley's
"let's figure out how to make it work" landed on repealing a protective rule for a private crude
terminal, and Casey's skepticism on defending it. On local and community stories the hosts sound the
other way round. The script also pushed Riley past the plan (from "the ban and exports can coexist"
to "replace the ban").

Each style now carries one sentence for land and resource stories (forestry, mining, energy,
ranching). Riley backs projects that the communities and First Nations they cross help design, share
in, or can say no to, and does not argue a company's plan on the company's terms. Casey asks who
carries the risk, who keeps the margin and who was left off the table, and holds a protective rule
to its record before trading it for a promise. `debate_style` reaches only the storyboard, which sets `riley_holds` and `casey_holds`; the same
rule is one line in the cached script prompt's IN DEBATE list, because the script drifted past the
plan. About 80 tokens on the storyboard prompt and 70 on the cached prompt (written once a day).

## The storyboard sees the week so far (2026-11-03)

The weekly anchor is circled by all seven deep dives, but each storyboard planned in isolation. It saw
past debate questions only so it would not repeat them, never where the week's conversation had got
to, and a landing written to stay open ("who in the Cariboo gets to be at the table when the cargo
changes?") was never picked up. Each day's plan was already saved in its citations JSON under
`storyboard`.

`week_so_far_block` reads the last six days' plans and hands the storyboard each day's central
question and landing, the days on today's anchor marked THIS WEEK. It is rolling, not the ISO week,
so Monday is not blank (the producer's call): last week's days come marked as an earlier question,
their open landings usable, never as this week's thread (`config/prompts.json` → `storyboard_week_so_far`). The storyboard takes the
week's question somewhere new, or picks up what a landing left open when today's material adds a new
fact; it never re-asks one of those questions. A callback is permission, not an obligation, the same
escape hatch the anchor has: the risk is hosts saying "as we said Tuesday" every morning. About 150 tokens per earlier day on the Sonnet storyboard, under $0.001 a night. Dynamic
prompt only.

## Judging the storyboard's flow (2026-11-03)

The producer asked to judge continuity and flow within a single storyboard, by the system and by ear.

**The system.** `storyboard_flow_line` checks the script against the plan it was written to, in Python:
roundup stories aired in the applied plan's order (adjacent pairs, by first mention), bridges that name
a shared thing, and planned deep-dive beats that aired. A beat counts as aired when 0.42 of its claim
and evidence words reach the deep dive: across 2026-10-30, 11-02 and 11-03 every planned beat scored
0.46-0.79 against its own episode and at most 0.39 against another day's. `storyboard-drift` fires
under 60% of beats aired, or under 75% of at least 6 placed roundup pairs in order (11-03: 9/12, 5/5
beats, no drift; its trouble was selection, not drift). Named bridges are shown and never flagged: the
roundup rule is that a clean pivot beats a manufactured connection, so a choppy-but-honest day is not
a defect.

**By ear.** The nightly review page shows "The plan": the roundup frame, the named bridges, the
handoff, the question, both hosts' starting positions, the beat chain with each "then, because", and
the landing. The episode card in `super-rss-feed`'s `review.html` gains a whole-episode "Flow" thumb
beside the segment thumbs; `review_scripts.py` tallies it with them in the weekly script review.

## The producer is identified by address and by DMARC (2026-11-11)

`is_producer_sender` matched the configured address as a substring of the raw From header, so a
display name containing it, or a look-alike domain, was the producer; and From itself is forgeable.
Producer mail airs as the show's own catch ("our production team spotted"), so a forged header put a
stranger's claim in the show's voice. The match is now the parsed address, exactly, and Gmail's
`Authentication-Results` must report a DMARC pass for that address's domain.

The first version searched the header for `dmarc=pass`. The envelope sender is printed in the same
header and is the sender's to choose, so `smtp.mailfrom=dmarc=pass@evil.test` passed it. The check
now reads the header's results one by one and requires every `dmarc=` result to be a pass for the
From domain: a forger can add text, but cannot remove Gmail's own `dmarc=fail`.

Fails safe: mail with no such header is listener mail. If the producer's own mail ever arrives
without it (a message that never crossed Gmail's inbound servers), it will be thanked as a listener
again; widen the check then, with the header in hand.

## The hosts may agree; a reaction rests on the story (2026-11-18)

**Forced debate.** The producer's notes on 2026-11-17 and 11-18 heard the deep-dive debate as
forced, twice, and asked to relax the sides on a subject both hosts would usually back. Every layer
asked for a fight:
- the storyboard required a pushback on every beat and, when the material gave the other
  host nothing to push on, told it to "choose a question it does";
- the script prompt said "Casey naturally pushes back with concerns and counter-examples";
- the system prompt said the hosts "disagree on substance";
- the polish's counterpoint check added a counterpoint wherever a point went unchallenged.

Only the polish's own format line ("contested ground gets a real argument… material that
invites shared exploration gets that instead") allowed otherwise, and it came last. Now the
storyboard may plan agreement ("agree and differ only in emphasis"), a beat's pushback may be
`none` (rendered to the script as "the hosts agree here; build on it"), the script and system
prompts ask for disagreement only where the material divides the hosts, and the counterpoint
check adds one only where the material holds one. The 2026-11-09 rule stands: a pushback that
does air rests on a fact in the material.

**Improvised asides.** On 2026-11-18, after Ocean Networks Canada's record deep-water
temperatures, Casey said "Somebody has to keep sensors running four hundred metres down.
That's a maintenance bill nobody reads in the headline." The story said nothing about
upkeep, and the storyboard had the story as a clean pivot. The system prompt let hosts "weigh
stakes and costs", and on a Repair day Casey's voice card reached for one. Now the hosts weigh
the stakes and costs the material shows, and the script prompt and both polish prompts hold
a roundup reaction to something the story says.

## The storyboard groups a topic, not only a subject (2026-11-23)

**Producer's note on 2026-11-22:** the roundup jumped from fossils to a fungus to a cactus
and back to fossils. The storyboard planned the Taung Child fossil, a giant fungus, a cactus drought
study, then the Homo erectus fossils and a 13-million-year-old camel fossil, every link a
"clean pivot". The prompt asked for stories on one *subject* (the same product, event,
organisation or decision) to air together, and three different fossil finds are three
subjects, so it obeyed. The review's split check caught it on the words "million year".

**The fix is one sentence in the storyboard prompt** (the producer chose the prompt over a
code regroup): stories on one *topic* air together too, with the topic named in the bridge,
and a topic is grouped, never folded (`merge_with` stays for reports of the same thing).
About 45 more tokens on the batched Sonnet 5.5 storyboard call, under $0.0001 a run. If a
night still splits a topic, the split check will say so, and a code regroup after
`apply_storyboard_order` is the next step.

## Storyboard and theme adherence, drawn rather than stated (2026-11-27)

The review page already said how well the script kept to its storyboard (the flow line,
the fidelity judgement) and how on-theme it ran (`theme_fit`), as numbers and a table. The
producer wanted to see it at a glance, tonight and across the week. Two page-only visuals:

- **Plan vs. aired** (`render_plan_diagram`): the planned roundup order beside the order
  stories first aired, a line per story. The script stage saves where each story first aired
  and which beats made it (`storyboard_flow` → citations `storyboard_aired`); the review no
  longer has its own copy of the first-mention matcher. Columns, not rows: Saturday's 18
  stories don't fit a row at phone width. A story "moved" when it sits outside the longest
  run that aired in plan order, so one story pulled to the end is one move, not every
  story it jumped.
- **Night by night** (`render_adherence_heatmap`): 14 nights × frame, order, bridges,
  question, stances, beats, landing, theme fit, each kept / loose / drift. The grades
  (`adherence_cells`) ride in each night's `reviews/index.json` entry, the review's only
  history. Two weeks so each theme appears twice.

No new API call: both reuse the storyboard, the flow numbers and the existing Haiku
fidelity call. Neither is a signal: six of the eight columns are that model's judgement.

**Theme fit reads like the signals (2026-11-28).** The column read drift on 13 of the first 14
nights. The log line was parsed right; the grade was wrong. It counted "unused on-theme" (every
on-charter story the four-source deep dive left to the 18-story roundup, 7-18 a night) as drift
whenever it reached 2, while the theme block had no off-charter story and the deep dive led at
p78-p99 on every night checked (11-24..11-27). `_theme_cell` now grades it the way `run_signals`
does: drift on two or more off-charter theme stories, a lead under p70 or a one-source deep dive
beside unused on-theme candidates; loose on one off-charter story or an unscored lead. The two
counted columns (`COUNTED_COLUMNS`: beats, theme) are recounted from each night's job log on
every `--backfill-adherence`, with no model call, so a fix to a count reaches the past nights.
The line still doesn't carry the deep dive's other sources' scores, so a p65 second source
(2026-11-27's COP31 draft) grades nothing.

**The greeting says something, and never the same thing (2026-12-01, the producer's call on 11-30's
note).** The greeting had grown short and empty. From 11-24 to 11-28 every
cold open began "Hey there, good to have you", then "Hey there, morning" on 11-29 and 11-30. The
prompt asked for "a brief, casual greeting — a couple words only" and listed the past week's cold
opens as ones not to reuse, but with six identical lines the list read as an example to copy (the
model copies its instructions' register). The prompt now asks for one short greeting sentence that
carries something real (the season, the week's thread, a line from today's stories), never a stock
opener; the list shows each line once; and Python checks the greeting: one that repeats a past-week
greeting whole or on its first two words (`COLD_OPEN_GREETING_WORDS`, so "Hey there, morning" repeats
"Hey there, good to have you") gets one more try naming both, about $0.0009 on Haiku 5.5. A second
repeat airs and `degrade()`s `script/cold-open-greeting`, so the review sees it.

**The list names words, not sentences (2026-12-06).** Listing the past week's whole first and last
sentences was copied in turn. On 2026-12-06 the teaser opened with Friday's listed greeting word for
word; the retry, told which greeting it had repeated, opened with Saturday's, also listed whole, and
aired with `script/cold-open-greeting` degraded. "Stay with us." had closed seven cold opens running,
each listed as a line not to reuse. RECENT COLD OPENS now lists each greeting's first two words (the
`_repeated_greeting` check) and each closer's last three (`COLD_OPEN_CLOSER_WORDS`), each fragment
once: enough to avoid, no sentence to copy. The Python check is unchanged, and the prompt is a few
dozen tokens shorter. A repeated closer is still not checked in Python.

**Openings are checked, never shown (2026-12-09).** The 12-06 change listed only fragments: each
past greeting's first two words and each closer's last three. The closers worked; the first night
ended without the seven-night "Stay with us.". The openings did not: on 2026-12-09 the teaser
opened on one listed opening ("Snow's on…") and the retry, told which greeting it had repeated, on
another ("Morning from…"), and `script/cold-open-greeting` degraded again. A listed opening reads
as a menu, whole or in part. RECENT COLD OPENS now carries the closings only. The Python check
(`_repeated_greeting`, first two words) is unchanged, and its retry names only the words this
teaser opened with, never a past greeting, and asks for a greeting built on a detail from today's
stories rather than the weather or the region's name.

**The greeting retry keeps the length and one detail (2026-12-15, the producer's call on 12-12's
note).** On 2026-12-12 the first teaser reopened 12-07's greeting, and the retry, asked for "a
detail from today's stories" with no length, came back at 84 words (from about 60) that walked
through three stories' details before the deep-dive question; it aired, under the 90-word cap.
The same retry fired on 12-14. The retry note (`COLD_OPEN_FRESH_GREETING`) now restates 45-70
words and asks for one detail as the greeting, not a list, with the story or two named as briefly
as before. No new call; the cap is unchanged.

**A long first draft gets the shorter try (2026-12-16, the producer's call on 12-15's note).**
The 12-15 cold open ran 83 words on its first draft, with no greeting retry: the prompt asks for
45-70, but the code asked again only above `COLD_OPEN_MAX_WORDS` (90), so 81, 84 and 83 words
aired on 12-09, 12-12 and 12-15 (3 mornings in 8). A first draft over
`COLD_OPEN_RETRY_ABOVE_WORDS` (75) now gets the existing `COLD_OPEN_SHORTER` note once and is kept
as the fallback: the retry airs when it fits the cap and is no longer than the first draft,
otherwise the first draft airs as it would have before; a retry that comes back unusable or
fails airs the first draft too and `degrade()`s `script/cold-open` (CodeRabbit on #667). A
repeated greeting still takes the one retry first. The 90-word drop is unchanged. Cost: one Haiku call (~$0.001) on about 3 mornings in
8, about $0.01 a month.

**A repeated greeting takes the retry at any length (2026-12-18).** "Takes the one retry first"
held only up to the 90-word cap: a draft over it went straight to the length branch. On 12-18 the
first draft ran 98 words, so the retry was the plain `COLD_OPEN_SHORTER` note, which says nothing
about the greeting, and the 81-word answer opened "Good to have you on a crisp Friday morning",
the 12-14 greeting's first words: it aired and `script/cold-open-greeting` degraded. The greeting
note (`COLD_OPEN_FRESH_GREETING`) already restates 45-70 words, so one retry now asks for both. A
retry still over the cap drops the cold open and `degrade()`s `script/cold-open`, as before. No new
call.

**The retry names the taken first words (2026-12-22, draft).** On 12-22 the first draft
opened "Good to have you on a crisp Tuesday", repeating the first `COLD_OPEN_GREETING_WORDS` (2)
words of 12-18's greeting. The greeting retry quoted that whole first sentence, and the model
dropped "a crisp Tuesday" and kept "Good to have you on this Tuesday": the two words the check
counts, so it aired and `script/cold-open-greeting` degraded. `COLD_OPEN_FRESH_GREETING` now also
quotes those first words ("good to", are taken: start with other words). They are the teaser's
own words, not a past greeting, so the 12-09 rule holds. No new call.

## Next week's topic is floated on Friday (2026-12-20, the producer's call on 12-18's note)

On 12-18 the week's running case (the Quesnel pulp mill) got its required status line in a
wildfire and water deep dive and sounded forced; #676 has since moved the case into its own beat.
The producer also asked to choose next week's topic, the way PRs are approved: floated on Friday,
with Saturday as the backup. `weekly_anchor.py --candidates N` lists next week's lens and its top
N eligible cases in pick order, writing nothing; the roadmap fixer posts them as a Proposals item.
An approval (or a comment naming another candidate) becomes a pin in `config/weekly_anchors.json`
→ `pins` (`{"<ISO week>": {"case": <id>, "lens": <id>}}`), committed by the fixer. On the week's
first run `_pick` takes the pinned case when it is eligible and `lens_for_week` the pinned lens;
a pinned case that is no longer eligible `degrade()`s and the automatic pick stands. No pin, no
change. No API call.

## Technical stories in plain language (2026-12-03, the producer's call)

With the Repair-day floor the producer asked for the deeply technical stories to be told in more
accessible language. The script prompt's roundup and deep-dive rules now say: a handy rural household
follows every story; tell what a technical thing does and what it means for someone who fixes their
own gear before any model number, spec or part name, and give a technical term a few plain words the
first time. Every fact stays. Both the cached system prompt and the legacy single prompt carry it; the
polish prompts are unchanged. About 120 tokens in the cached system prompt.

## A letter names its writer (2026-12-08, the producer's call on 12-05's note)

On 2026-12-05 the roundup cited a Williams Lake Tribune letter about a youth mountain-bike
program as "the writer". The Tribune is scraped, so the item carried no byline, and the page's
own meta author tag holds the word "none"; its structured data (JSON-LD) names the writer.
`_extract_author_from_html` now skips an unusable meta value and reads the JSON-LD `author.name`
next, and `_usable_author` is the one test of a byline (the episode description used the same rule
inline). A story whose headline marks it a letter, opinion piece, column, commentary or op-ed gets a
`[WRITER: …]` tag in the roundup and deep-dive listings (`_writer_tag`), with the byline fetched
from its page when the feed had none: one plain HTTP fetch, no API spend. The tag tells the hosts to
name the writer and to give no title or role the source doesn't: the page names the writer and
no role.

## The deep dive stays concrete to its landing (2026-12-08, the producer's call on 12-05's note)

The 12-05 Saturday deep dive opened on concrete stories (the Williams Lake poverty-reduction forum,
Quesnel's mill transition table) and spent its last ten or so turns on seats, a named party in an
approval and who checks a file in year five, none of which the sources raised; it landed on a
hypothetical, and the producer found the end hard to stay with. The storyboard's `landing` now comes
back to something concrete from the stories, never a hypothetical the material doesn't contain, and
both polish prompts carry the same new line (CONCRETE TO THE LANDING): every turn in the last third
names a person, place, figure or case from the material, and a turn arguing a design or principle with
none is tied back to the stories or cut. About 60 tokens across the storyboard and polish prompts.

## A roundup story gives its point before its hook (2026-12-08, the producer's call on 12-07's note)

On 2026-12-07 the roundup told a Vox piece on why daughters become the default caregivers for
ageing parents entirely through the comedy sketch that prompted it, and never said why; the reaction
that followed rested on nothing the story says. The storyboard's per-story `point` is now the piece's
answer whenever the headline asks a question, and both script prompts (cached system and single)
carry POINT BEFORE HOOK: the answer comes before the event or anecdote that prompted it, and the
reaction rests on that answer. About 50 more tokens in the cached system prompt.

## A story's outlet is credited inside the telling (2026-12-09, the producer's call on 12-08's note)

On 2026-12-08 five roundup stories ended on a credit sentence of their own (the outlet "has the
story", "carried it", "the report is from" it) where the week before named the outlet once, inside
the telling; the producer heard the citing grow less subtle. No prompt had changed since 12-04, so
it was the model's habit. Both script prompts now carry CREDIT INSIDE THE TELLING: name the outlet
once, where its reporting comes in, inside a sentence that tells the story, never as a closing
credit. The fixed sign-off forms joined `hard_banned`, so they are listed as burned phrases and any
that survive are rewritten by the sentence-level scrub (a few hundred Haiku tokens, only on a hit);
a bare "<outlet> reports." at the end of a turn can't be matched as a phrase, so it is counted as the
soft pattern `outlet_signoff` (allowance 0) for the review to see.


## The storyboard sees the research, and echoes get one repair (2026-12-30, proposal)

The storyboard prompt let a beat's evidence and the Cariboo beat rest on "the research", but the
call never carried it: only the script writer got the deep dive's research block. It now gets the
same block, whole lines up to `STORYBOARD_RESEARCH_CHARS` (4000), in both the batch request and
its real-time fallback (`storyboard_research` in `prompts.json`).

`find_roundup_echoes` used to only `degrade()` the echoes that survived polish. Now one Haiku call
(`repair_roundup_echoes`, `aired_ledger.repair_template`) rewrites just those sentences as short
callbacks, swapped in place inside the Deep Dive, and the result is kept only when the echo count
drops. A failed or truncated call degrades `script/roundup-echo` and keeps the polished script.

## The roundup runs by thread, and the deep dive opens at home (2026-12-31, the producer's call)

The producer heard 12-31's roundup as a list: 14 of its 16 planned bridges were "clean pivot". Four
B.C. government stories (the court directives, the loan freeze, the BC Housing tower, the premier)
aired apart. The hand-off named the Yirralka Rangers story, which aired eight stories before the
end, and the roundup closed on a hacked appliance app. The flow line scored it 9/9, because it
measures whether the script followed the plan, not whether the plan flowed. The deep dive then opened
in Maine, with APTN's story on wildfire and First Nations in the same material.

- **Threads.** The storyboard was told to keep the draft order except for one subject or topic. Behind
  the local block it now orders the stories by thread: two or more that share something concrete it can
  name. Local stories still lead, in their listed order. A story that shares nothing still gets a
  clean pivot; DO NOT MANUFACTURE CONNECTIONS stands.
- **The closer.** The plan names the story that leads into the deep dive (`closes_on`) and
  `_close_on_lead_in` moves it, with its same-subject neighbours, to the end. This reverses the older
  rule that a story never goes last to set up the deep dive, for the planner only: the writer and the
  reorder pass still may not move one. The week's niche closer keeps the last word (the producer's
  rule), with the lead-in right before it. The ordinary kicker airs last only when no story leads in.
- **Airing block and curation block are two fields.** `apply_storyboard_order` used to overwrite
  `_roundup_block` with the block a story landed in. With free ordering, a theme story at the end would
  have relabelled the whole roundup "theme", for the writer and for `theme_fit_line`. The airing block
  is now `_air_block`. The order check holds the local block first and the closer last, and a repair
  uses the planned order; it was handed the draft order before.
- **The opener.** `_deep_dive_places` tells the planner which sources are close to home, Canadian or
  from abroad, with the roundup's own tests (`_is_local_article`, `_outside_canada`). Beat 1 rests on
  one from here when it can carry the question. It is a preference: on a technology day the strongest
  story may be foreign. `opens_on` is logged and never flagged.

About 600 more prompt tokens on the storyboard call, under a cent a night. The planner's own choices
can't be tested without a paid call: watch the "bridges named" count, the "Deep dive opens on" line and
the plan on the review page for the first week.

## One storyboard summary leads the review (2026-12-31, the producer's ask)

The producer read 12-31's review and could not tell how the storyboard had done. The page spread it
over four sections (the heatmap, plan vs. aired, the plan, the fidelity table), and every number in
them measured whether the script followed the plan: 9/9 adjacent stories in order, "loosely kept".
Nothing said that 14 of 16 links were clean pivots or that three planned stories never aired. The
9/9 counted only neighbours that both aired, so each missing story also hid the pairs around it.

- **`render_storyboard_summary`** sits under the headline numbers and in the RSS article. It says, in
  order: the plan's shape, what aired and what was left out by name, whether the story the plan chose
  (`closes_on`) closed the roundup, and the deep dive's opener and beats. A missing or rejected plan
  says that first, with the reason it fell back.
- **Counted, not judged.** It reads `storyboard`, `storyboard_aired` and the job log. A plan is
  "linked most", "linked some" or "mostly a list" by the share of named links (`PLAN_LINKED_RATIO`,
  `PLAN_PARTLY_LINKED_RATIO`). That describes a shape; a clean pivot is still not a defect, and none
  of it is a signal.
- **The judge's grades, not its prose.** On 12-31 Haiku called the plan's second story (the dog
  seizure) an addition. The summary takes only its fixed grades, the RSS copy no longer carries its
  sentence, and its prompt now leaves the roundup's story list to the code.
- **The detail is one section** (`#storyboard`): the diagram, the plan, the fidelity table and the
  heatmap, together, below the narrative.

No new model call; the judge's prompt grew by about 40 tokens. Citations from before 12-31's rules
have no `closes_on`, so those nights name the story the roundup closed on and fault nothing.
