# Curation: themes, the civic event, the roundup and the super-cycles

*Moved verbatim from CLAUDE.md on 2026-09-23. CLAUDE.md keeps the standing rules; this file keeps the incidents and the reasoning behind them. Read it before changing the code it describes.*

## Themes

Seven rotating daily themes indexed by weekday (0=Mon):
- 0 Mon: Arts, Culture & Digital Storytelling
- 1 Tue: Working Lands & Industry
- 2 Wed: Gear, Gadgets & Practical Tech
- 3 Thu: Indigenous Lands & Innovation
- 4 Fri: Wild Spaces & Outdoor Life
- 5 Sat: Cariboo Local Affairs (longer episode, 15 articles) — the one **geographic** theme (`geographic: true`), defined by where a story is rather than what it is about
- 6 Sun: Science, Wonder & the Natural World

**The geographic theme.** Saturday is the only theme defined by *where* a story is rather than
what it is about, flagged `geographic: true` with its place names listed in `place_keywords`.
Every other theme can let place names carry theme relevance; this one cannot, because every
candidate in its pool is local by construction — a place-name hit is a constant, not a
discriminator. `_build_theme_subject_keywords` strips the places (and the theme name, which
contributes a place and the bare word `local`) and leaves the civic vocabulary — `council`,
`bylaw`, `zoning`, `budget`, `referendum` — which is what ranks the deep dive and what gates the
roundup's `theme` block. Ranking on locality picked whichever local story named the most towns:
on 2026-08-22 that was a softwood-duty story, a ranching award and a Tyson beef-plant closure,
and the debate that came out of them was a Working Lands debate on a civic-affairs day.

**Locality is not centrality, and the flat place list could not tell them apart.**
`local_places` answers "is this story here?"; `home_places` (themes.json, geographic day only)
answers "is this story *ours*?". Williams Lake, the CRD and SD27 are the jurisdictions the show
is from; Quesnel, 100 Mile House, Bella Coola and Prince George are neighbours it covers. With
one flat list both questions had one answer, so the 2026-09-05 deep dive ran on Quesnel's
winter-shelter siting and a Quesnel council candidate — both civic, both local, and neither
Williams Lake. `_home_place_hits` ranks above the civic-keyword *count* in `_geographic_rank`
and leads the roundup's `local` block sort, so a denser Quesnel story no longer outranks a
thinner Williams Lake one. **It is an ordering rule, not an exclusion** — the neighbour story
still airs, and subject matter still gates entry, so this promotes a home *civic* story and
never a home speedway story. `home_places` is absent from the six topical themes, where the
term is a constant and changes no order.

**`event_focus` — a named civic event, bounded by dates rather than a rotation.** The fourth
selection layer (theme → super-cycle focus → weekly anchor → event), resolved by
`get_event_focus_for_day` from the theme's own `start`/`end`. Calendar-derived like
`get_focus_for_day`, so a re-render weeks later reproduces the same answer and the window needs
no cleanup commit when it closes. Currently the Williams Lake 2026 general local election
(nominations closed Sept 11, voting day Oct 17, window to Oct 24).

- **It is named on air, and that is the opposite of the focus rule.** A super-cycle focus is a
  curation device listeners have no reason to hear about; an election is the civic fact the
  coverage exists to serve. Its `lens` copy carries both the say-it-on-air instruction and the
  no-endorsement rule — report the race and the candidates' stated positions, never rank them.
- **An event match counts as civic subject matter on its own**, so a nomination story with no
  theme keyword still anchors the debate. The event vocabulary is deliberately **not** folded
  into `_build_theme_subject_keywords`, which also gates the roundup's `theme` block against the
  whole non-local pool: 'campaign', 'ballot' and 'candidate' would admit US politics to a
  Cariboo civic day exactly the way the bare word 'local' admitted "8 local AI models that run
  great on 8GB of VRAM" on 2026-08-22. Inside the geographic deep dive every candidate is
  already local by construction, which is what makes those words safe there and only there.
- **"Local by construction" stopped being true (2026-11-14).** Weekday episodes air every
  local story in their local block (local news is never held), so by Saturday the week's local
  news has aired and dedup removes it: of the Saturday feed's 23 theme articles, 18 had aired
  Monday to Friday. Upstream fills the lane with strays, and on 2026-11-14 a Home Assistant
  tool (raw 8) and a polar-vortex piece (raw 5) passed as civic on the word "community" and
  joined a Quesnel defamation case as its deep dive; neither aired, so 1 of 3 deep-dive
  citations matched. `select_deep_dive_from_feed` now ranks only `_is_local_article`
  candidates on the geographic day when any exist; the strays air in the roundup. Saturday's
  thin local supply itself is an editorial question, not fixed here.
- **Saturday reads the week (2026-11-14, the producer's call).** The cause above is structural:
  local news is never held, so each weekday's local block spends it, and the local day inherits
  what is left. Holding local stories for Saturday was rejected (local news goes stale fastest).
  Instead `recall_week_local` brings back, on the geographic day only, the local feed stories
  dedup has just dropped:
  - told in a Sunday-to-Friday roundup: recalled with `_recalled_from` (the weekday) and
    `_week_recall`, at most `WEEK_RECALL_MAX` (6) in feed order. The tag asks the hosts to say
    when it aired, give what happened in a sentence, then spend the time on what that mention
    left out and what comes next. Unlike the election recall it airs even when nothing has
    moved: it is a recap. The already-aired ledger still lists what was said, so the recap adds
    to the weekday mention and does not re-read it.
  - listed by a weekday but never told (`discussed` false): back as the fresh story it still is.
    On 2026-11-14 that was Quesnel's new council being sworn in and the Quesnel opioid numbers.
  - a weekday's deep-dive source: stays out, it had its airtime.
  Fresh local stories lead recalled ones in the roundup's local block (so recalls are trimmed
  first) and in the civic deep-dive ranking. A week recall in the deep dive counts as a source
  in `theme_fit_line`; the Cariboo bar's ride-along connection still does not. Replayed on the
  2026-11-14 feed: a five-source deep dive on the week's local government (two fresh, one
  never-told, two recalled) and four recalled stories opening the roundup, against a real
  episode with none. No API call; the bodies go through the existing capped research budgets.
  The recall reads the feed's copies, so upstream's Saturday feed has to keep carrying the
  week's local stories; `super-rss-feed` lifted its 3-an-outlet cap for local stories on
  Saturday the same day, which is where the unaired local stories come from.
- **A stray is not a theme story on the local day.** With the strays out of the deep dive, the
  Home Assistant add-on (raw 8) took the roundup's theme block on the word "community": its
  percentile was 65 because the Saturday pool is mostly non-local. `_charter_demotes` now also
  demotes under raw `HOLD_RANK_MIN_THEME_RAW` on the geographic day.
- **An election story airs twice, and the second airing says so.** Local news is never
  held — it is the most time-sensitive material in the pool — so a nomination story breaking
  on a Tuesday runs on Tuesday. It is *also* booked back for the next civic episode
  (`status: 'recall'` in `article_holding.json`, released by `route_articles_for_focus` with
  `_recalled_from`). Both dates are the point: it is news on the day it breaks and context on
  the day the show covers the race, so nothing is withheld from today to pay for Saturday.
  - **The recall is exempt from the citation prune, alone among the statuses.** Every other
    entry is dropped once its URL appears in recent citations; a recall exists *because* the
    story already aired, so that rule would delete the entry on the next run. Re-injection
    happens after `deduplicate_articles`, which is what lets a spent story return at all.
  - **`_recalled_from` is the inverse of `_held_from`.** A held story is one the listener has
    not heard, so explaining its timing would only expose the machinery; a recalled one they
    *have* heard, so pretending otherwise is the failure. The tag tells the hosts to say they
    covered it and lead with what has changed — a new name in the race, a deadline passed.
  - **It is booked before the on-theme early-exit**, which the router returns through for
    anything matching today's theme. An election story is usually on-theme wherever it lands
    (a mill-town candidate on Working Lands day), so a recall gated behind "off today's
    theme" would almost never fire.
  - **Two event lookups, two questions.** `get_event_focus_for_day` asks "is TODAY'S theme
    running an event" and steers the lens and the deep-dive ranking. `get_active_event_focus`
    asks "is one running at all" — the election is configured on the civic theme, so a
    Tuesday lookup by weekday returns None and nothing would ever be booked back.
  - Both `_is_local_article` and an event-keyword hit are required, so US midterm coverage
    (same vocabulary, not local) is never recalled.

- **Selecting the story was never the hard part — reporting it was.** The selection layers
  above put the right articles in the deep dive on 2026-09-12 and the segment still failed the
  listener: it reported a mayoral candidate's **2014** win (60.4%) as his standing today
  ("that's a mandate", "carrying a landslide from his previous term"), never mentioned that his
  actual last run ended in a third-place loss, and called the sitting mayor "the sitting
  incumbent" for the whole segment while its own source carried the name. Nothing was
  fabricated and nothing was selected wrong. The record simply was not asked for, and half the
  debate went to the week's anchor question instead of the race.
  - **The lens carries the reporting rules, not just the no-endorsement rule.** Name every race
    on the ballot (city mayor, council, the CRD electoral area director, the SD27 trustee — a
    race the episode never names is a race it did not cover); name people rather than roles;
    report a previous run's outcome, *loss included*, with the most recent result treated as
    the load-bearing one; treat a documented controversy, ethics finding, censure or
    resignation as part of the record rather than as an attack. **Omission is not neutrality**
    — reporting only the win is a thumb on the scale in the incumbent-challenger direction.
  - **Every one of those rules is bounded by SOURCED OR UNSAID**, which is what keeps them from
    becoming an invitation to characterize a real person. A claim comes from the day's articles
    or the research block and says where it was reported; an allegation is never rounded up
    into a finding; an unestablished record is said out loud to be unestablished. The failure
    mode of the old lens was omission; the failure mode of a record rule with no sourcing
    clause would be invention, which is worse.
  - **The anchor yields.** A named civic event is what the coverage exists to serve, so when
    the week's anchor question does not genuinely fit the race the lens tells the segment to
    drop it rather than bend around it — the same escape hatch `weekly_anchor` already carries,
    spent here deliberately.
  - **`event_focus.research` is the half that makes the rest reachable.** None of a candidate's
    record is in a nomination-day story, so a lens demanding it would otherwise produce nothing
    but "the show has not established that". The brief turns `research_deep_dive_with_agent`
    from a judgement call ("is research warranted?") into a standing roster sweep — prior
    offices, every previous result won *and* lost, the record in office, any documented
    controversy, and the incumbent looked up **by name in every race**, including the CRD
    directors and SD27 trustees the articles may only mention in passing. It ends by listing
    the candidates it could *not* source, which is what lets the hosts say so on air.
  - **The sweep costs one widened budget.** `EVENT_RESEARCH_SEARCH_LIMIT` (8) replaces the
    ordinary day's 4 only when a `research` brief is present, and
    `BRAVE_DEEP_DIVE_CALL_LIMIT` moved 10→16 so it does not starve
    `_resolve_script_questions_with_brave`, which runs after it on the same meter. It is a
    ceiling, not a floor — the other six days ask exactly what they asked before. At $5/1000
    Search requests over ~6 election Saturdays the whole widening is under a dime against the
    $10 monthly limit. There is a test asserting the headroom, because raising the sweep
    without raising the meter would silently spend the script-question pass instead.
  - **`home_places` carries the CRD electoral areas** (D, E, F and their communities) for the
    same reason it carries Williams Lake: those directors are on the listener's own ballot, so
    an area-director story must rank as *ours* rather than as neighbour coverage.
  - **An instruction to name people met a prompt with no names in it.** The lens has demanded
    every candidate by name since it was written, and on 2026-09-19 the deep dive still opened
    on "three regional director seats we straight up can't name a single candidate for" and
    could not say whether 100 Mile House's mayor had filed. Nothing selected wrong and nothing
    was fabricated — a nomination-day article reports a *count*, the research sweep can only
    look up names it was given, and the producer's filed list sat in
    `docs/wl-2026-election-candidates.md` marked "recognize, don't cite", read by nothing.
    `event_focus.roster` is that list as data, rendered by `_format_event_roster` into the
    deep-dive lens and into the research sweep's standing assignment.
    - **It settles who is running and nothing else**, and the block says so in the prompt.
      A record, a prior result, a platform or a controversy is still SOURCED OR UNSAID — a
      name on a nomination form is a source for the name and for nothing after it. That
      boundary is what makes the roster safe to inject at all: the failure it fixes is
      hedging, and the failure a wider roster would buy is invention, which is worse. The
      platform notes stay in the doc and are deliberately absent from the JSON.
    - **A race with no names renders as `NO FILED LIST`, not as nothing.** The ballot has four
      races on it whether or not the show has four filed lists, so the lens names the race,
      says in one plain sentence that the show does not have its candidates, and the sweep is
      told to spend a search there before a fourth search on a name the articles already
      cover. Said once inside the segment that is honest reporting; the 09-19 cold open turned
      it into the episode's hook, which is why `cold_open_generation` now forbids teasing an
      absence.
    - **Two copies drift**, so `tests/test_podcast_generator.py` asserts the doc and the JSON
      carry the same names — the lesson from this file's own claims about `super-rss-feed`.
      Nothing else needs cleanup: `event_focus` is date-bounded, so the roster stops being
      injected when the window shuts on Oct 24.
- **2026-09-26: the facts were public and the pipeline did not go and get them.** The episode
  told listeners the CRD Area D/E/F candidate list "isn't findable anywhere we looked". The
  Tribune had printed it on Sept 15, and Area F (Horsefly) was acclaimed. It also aired eleven
  council candidates as "no biography beyond a name on a nomination form". Several things
  went wrong together:
  - **The roster said the race was empty**, and "NO FILED LIST — the show does not have the
    candidates" became "not findable anywhere" on air. The race is now filled in. An empty
    race renders as `NO NAMES IN THE ROSTER`, which points at the research block. The ballot
    block now forbids calling a list or record unfindable or not public: the show searched a
    few sources, not the world.
  - **Eight agent searches met a 21-name ballot.** The agent spent three rounds on the mayoral
    race and stopped. The roll call now runs in Python first (`_run_event_sweep`): one search
    per race (`race.search`) and one per running candidate or `seat_holder`, on its own meter
    (`BRAVE_EVENT_CALL_LIMIT`, 40). The results go into the agent's user message. The agent
    keeps `EVENT_RESEARCH_SEARCH_LIMIT` (8→12) for follow-ups and gets `fetch_page`
    (`EVENT_PAGE_FETCH_LIMIT`, 6), because a candidate list is a page and a snippet is 200
    characters.
  - **The profiles were in the feed; the research read directory sites.** The week of
    2026-10-05 the Tribune ran a Meet the Candidates profile for most of the council field.
    None reached the 2026-10-10 deep dive: upstream story dedup read the templated headlines
    as one story (fixed in `super-rss-feed`), and the roll call only knows what search
    returns, so Whitney Spearing's record came from ZoomInfo. `_candidate_profiles` now
    looks through everything the feed sent that day (not just what curation kept) for a
    headline naming a running candidate and reads the page directly, no search, ahead of
    the agent. The same run spent most of its follow-ups on Sheldon Clare's provincial file
    while eight local names stayed under NO RECORD FOUND; the sweep instructions now put
    local names first.
  - **Names-only was too strict.** `roster.records` carries short lines a named outlet
    published on a date (an occupation, a prior office, an acclamation, a withdrawal). They
    render as SOURCED BACKGROUND with that attribution. The candidates' own platform notes
    still stay in the doc.
  - **Nothing said the sweep came back thin.** The brief now ends with a `NO RECORD FOUND:`
    line. More than a third of the ballot on it (`EVENT_UNFOUND_DEGRADE_SHARE`), or an empty
    result on a ballot day, `degrade()`s `script/research`. Every query and page read goes
    into the episode's citations JSON under `research`, with the block the script was given.
- **All-week events** (`podcast.json` → `all_week_events`, read by `get_research_events`). The
  2026 B.C. provincial snap vote (Oct 24) belongs to no one theme. It is swept on any day an
  episode article (deep dive or roundup) carries its word-boundary vocabulary
  (`_events_in_play`), and its lens and riding ballot ride along with the day's theme lens
  (`extra_events`) without changing selection. Its nominations close Oct 3. Until then the
  renderer says the list is open, and each riding names its `seat_holder` without claiming
  they are running. Fill `candidates` in from Elections BC once the list closes.
  - **It took the deep dive's research for a week** (2026-09-28 to 10-02). One roundup story
    carrying the vocabulary (a candidate profile) put the event in play, and the event's
    standing assignment then ran the whole research pass. On 09-28, 29, 30 and 10-02 every
    research question was the ballot and none was the debate's. On 10-02 the deep dive on
    volunteer search and rescue had no research at all, and Casey said twice on air that
    there was no number to give. On 09-29 the pass made 24 searches against an allowance of
    12 and emptied the Answers credit before fact resolution ran. An all-week event now gets
    its own pass (`_research_event_ballot`). It runs on the election meter, reads the
    articles that brought it in (`_event_articles`) and searches results-only, since an
    Answers reply carries no URL and the ballot is SOURCED OR UNSAID. `recent` limits a
    search to this campaign (Brave `freshness`), so a 2024 race page stops reading as this
    year's field. The deep dive keeps the ordinary day's pass. Only the day's own event
    (Saturday) still shares that pass, because there the ballot is the deep dive.
  - **Then it researched the same ballot every weekday** (to 2026-10-06). Nominations closed
    Oct 3 with `candidates` still empty in config, so each weekday the pass rediscovered the
    whole field from scratch (four roll-call searches, the agent's follow-ups, up to six page
    reads, a Sonnet loop) and handed the writer the same vote counts and biographies as new.
    Doerkson's 13,714 aired on four of five days. Once nominations close, the last
    **complete** pass (its `NO RECORD FOUND` line says none) is reused from
    `podcasts/ballot_research_cache.json`, headed with the day it was researched
    (`_ballot_cache_reusable`). It is researched again when it is
    `BALLOT_RESEARCH_MAX_AGE_DAYS` (7) old, when the event's roster or brief in config
    changes, or when an election story that brought the event in reads like the field moved
    (`_ROSTER_CHANGE_RE`: withdraws, resigns, steps down, acclaimed, nominated, replaced).
    That regex is broad on purpose: a false hit costs one day's research, a miss airs
    someone who is no longer running. Over 2026-09-22 to 10-06 it fired once (09-23, the
    interim-leader story). A failed or empty pass never overwrites the cache. Saturday's
    shared pass is not cached: there the ballot is the deep dive and the field is the news.

- **The downstream ranking cannot select what the feed never sent.** On 2026-09-05 the pool held
  "Three Williams Lake city councillors not seeking re-election this fall" (Williams Lake
  Tribune) and "Municipal elections nominations now open across the Cariboo" (My Cariboo Now)
  — and the first scored **11** on the Saturday theme charter against Saturday's `min_score` of
  18, so it never reached the feed at all. That is `super-rss-feed`'s gotcha 14 (joint-scoring
  collapse) landing on the day it matters most; the upstream half of this change adds Saturday
  to `targeted_rescore` with the Cariboo outlets as its `rescore_sources`. **When a Saturday
  deep dive looks wrong, check the upstream theme score before touching the ranking.**
  — **and that upstream half was never applied.** It is described above as though it shipped;
  `targeted_rescore.days` in `super-rss-feed` read `["tuesday", "wednesday"]` until 2026-09-17,
  with no `rescore_sources` on Saturday at all. A note in this file is not a change in the
  other repo, and nothing checks that the two agree — when a claim here is about
  `super-rss-feed`, read `config/podcast_schedule.json` there before trusting it.

## Cohere (`cohere_enrichment.py`, `USE_COHERE`)

**Switched on 2026-10-03, after the code turned out never to have worked.** The workflow
passed `COHERE_API_KEY` to the script step from the start, but nothing set `USE_COHERE`,
so every function returned at its first line. Turning it on as written would still have
done nothing:
- `_embed` read `resp.embeddings.float`. The SDK field is `float_` (alias `"float"`), so
  that was an `AttributeError` on every version the requirements allow.
- It also sent the evolving-story check's ~230 texts (today's pool plus 8 days of
  citations) in one request, where Cohere takes 96.
- Both failures were caught and printed, then fell back silently, so evolving-story
  detection and clustering would have run on their old paths every night under a credit
  claiming Cohere.
- The deep-dive rerank existed only in `categorize_articles_for_deep_dive`, the
  category-feed fallback. `select_deep_dive_from_feed`, which picks every normal day's
  deep dive, never called it.

**What it does now**
- **Live deep-dive rerank.** `select_deep_dive_from_feed` ranks by keyword count, which is
  where coincidences live. On 10-02 "Harassment and Hate on the Municipal *Campaign Trail*"
  (The Tyee) reached the Wild Spaces deep dive on the focus keyword "trail". Rerank now
  reorders the head (`DEEP_DIVE_RERANK_POOL`, 12) of whichever list the rules produced
  (focus, feed keyword matches, or local scoring), against the theme description and the
  focus lens.
  - It **reorders, never admits**: deferred (`_no_deep_dive`) and zero-keyword articles
    stay out.
  - It never runs on the geographic day, whose home-jurisdiction and event ordering is
    deliberate.
  - It never sees the weekly anchor, which frames and must not select.
- **Evolving-story detection** uses embeddings against 8 days of citations. A scan of the 31
  episodes to 10-02 found one cross-day repeat the title matcher let through, a genuine
  follow-up, so expect little change; `super-rss-feed` already removes most repeats.
- **Same-story clustering** uses cosine ≥ `COHERE_CLUSTER_THRESHOLD` (0.85) in place of the
  Haiku call. Embeddings rate "same topic" as close as "same story", and a clustered
  non-canonical article drops to 30% of its score. If two distinct stories start
  suppressing each other, raise the threshold before reverting.

**Failures are rows, not stdout.** The module can't import `degrade()` (`dedup_articles`
imports it), so it appends to `_degradations`. The script path drains those after curation
as `script/cohere`. The "Content Enrichment" credit follows `was_used()`, which only a
successful call sets, never the switch.

**Cost and limits.** One rerank (~$0.002) and about four small embed requests a day:
roughly $0.12 a month, offset by the Haiku clustering call it replaces. `super-rss-feed`
makes ~16 Cohere calls a night. If the two repos share a trial key, its monthly call cap is
the limit to watch (~500 upstream plus ~150 here). Setting the repository variable
`USE_COHERE=0` turns all of this off without a commit.

## News Roundup Curation (`_annotate_roundup_blocks`, `_curate_roundup_pool`, `_sequence_roundup`)

The roundup's story count is derived from **airtime, not appetite**. The segment gets
~1,100–1,300 words of a 3,400-word script, and every story owes the listener what happened,
why it matters and the rural angle — `ROUNDUP_MIN_STORY_WORDS` (70) is the floor that takes.
`NEWS_ROUNDUP_COUNT` (18) is that budget divided by that floor. **A story that cannot be given
its floor is cut, never compressed**, and the prompt states the segment's word target so a
shorter list produces deeper stories rather than a shorter segment.

**The model writes to the list, not to the target** (2026-10-14). At 15 stories it drafted
~55–65 words a story, 760–950 words of roundup against the 1,200 floor, while the cap cut
44–64 stories a day; the expand passes recovered most of it and the polish trimmed it back.
So the count went to 18 (18 × 70 = 1,260, still inside the budget) and the weekday deep dive
from 3 sources to 4 (`DEEP_DIVE_COUNT`; Saturday stays 5): more material yields length the
model keeps, where "write longer" yields length the polish removes. No extra call; a few
hundred input tokens. The holding guard reserves `NEWS_ROUNDUP_COUNT + DEEP_DIVE_COUNT`
(it had a literal 3). Saturday's roundup went to 18 as well; its cap was cutting 59 stories.

`NEWS_ROUNDUP_COUNT` bounds the **whole segment, bonus picks included**. It used to bound the
theme pool alone: `_curate_roundup_pool` returned `protected + kept_fill + bonus` and
`generate_podcast_script` then concatenated the full pre-curation bonus list back in. On
2026-08-13 that put 52 stories in a 1,237-word roundup — 24 words each, a headline crawl
("Archaeologists in Sweden uncovered a 9,000-year-old burial. A pistachio butter was recalled.
Ransomware operators are targeting managers."). Every coherence mechanism — blocks, cluster
adjacency, the no-forced-segue rules — ran on the 15 and was bypassed by the 37.

**`all_articles` is the curated pool and is authoritative.** The `bonus_articles` parameter to
`generate_podcast_script` is the *pre-curation* list; concatenating it back in re-admits
everything the cap just dropped.

Blocks, in airing order — curation metadata the hosts never name on air:

| Block | Contents |
|-------|----------|
| `local` | Cariboo/BC place name or regional outlet. Opens the show. Bonus picks are eligible — geography is orthogonal to the feed's theme judgment |
| `theme` / `theme_adjacent` | Net-positive theme relevance; `_adjacent` matches in the body only. Never bonus picks — the feed already made that call |
| discipline groups | Off-theme stories with ≥2 same-field siblings, kept adjacent so the back half plays as mini-arcs |
| `standalone` | Connects to nothing; the weakest material in the segment |
| `kicker` | One standalone, aired last, told properly — the roundup's deliberate closer |

**A themed episode whose roundup carries nothing on its theme now says so.** That is the
failure this whole selection stack exists to prevent, and until 2026-09-17 it was not an
error, a warning or a row: that day's blocks were `local:5, community_life:3,
life_sciences:3, physical_sciences:3, kicker:1` on Indigenous Lands day — fifteen stories,
empty theme block — and the run went green. `script/curate` `degrade()`s below
`ROUNDUP_THEME_FLOOR` on-theme stories, and again when the feed itself hands over
`THEME_POOL_FLOOR` (6 = the deep dive's 3 plus the roundup's 3, which do not share) or fewer
theme articles. The geographic day is exempt from both: it has no theme block by
construction, which is the whole point of `_geographic_rank`.
**Read the degradation as a scoring problem, not a supply problem** — on the day it fired,
the feed held 65 bonus articles against 4 theme ones and APTN was publishing daily. See
`super-rss-feed` gotcha 14, and check the theme's argmax share before touching `feeds.opml`.
Note `ROUNDUP_THEME_FLOOR` already existed but could only reserve theme slots *within*
`protected` when the arc overflowed the cap — it had nothing to floor when the theme block
was empty, which is the commoner failure and the one that was silent.

The **kicker** is why cutting the tail is an edit rather than a shortfall. Standalones used to
be read out at a sentence apiece; one of them given real airtime is worth more than ten
mentioned. It reserves its slot before the tail spends the budget, and yields it when the
protected arc alone fills the segment.

**The kicker is also the show's wildcard (2026-10-27).** The manifesto asks for a
deliberate surprise slot. Standalones already have no theme hits, so the kicker was
off-theme by construction, but "strongest standalone" picked whatever the feed scored
highest, and that score leans toward the day. It now comes from the better half of the
standalones, choosing the one with the lowest `_theme_score_raw` (the strongest on a
tie). The upper half keeps a weak story from winning on distance alone.

**No single discipline cluster may take more than `ROUNDUP_CLUSTER_MAX` (3) slots**, and that
holds whether or not the pool is over the cap. On 2026-08-22 the Cariboo Local Affairs roundup
sat exactly at its cap of 15 and still ran a seven-story US pharma and health-policy cluster
against two local stories and one theme story — which had qualified on the word "local"
("Scientists Saw Strange Spots on Local Fish"). Nothing bounded one field's share of a segment,
so the cap alone let the day's identity be decided by whatever the feed happened to be heavy in.
A cluster is kept adjacent so the back half plays as a mini-arc; past three it stops being an arc
and becomes what the episode is about. The overflow is dropped, never compressed — dropped
articles never reach citations, so dedup lets them resurface on a better-matched day.

**A roundup the model mis-orders gets two repair passes** (`repair_roundup_until_ordered`,
`ROUNDUP_REPAIR_PASSES`). On 2026-10-12 two `civic_affairs` stories on Doerkson aired between
theme stories, and the single reorder call (Haiku 5.5 since 2026-10-08) returned the same
order: 2 violations before, 2 after. The second pass appends `roundup_reorder.retry_note`,
naming each story `check_roundup_order` still finds out of place with its required position.
About $0.002 on the days it fires; the miss had been seen three times in six weeks.

**An outlet name places a story only when no other story in the pool shares the outlet**
(`_article_first_mention`, `match_source`). On 2026-10-21 the Hackaday kicker aired last
("Last one, from Hackaday…"), but the order check placed it at the earlier Hackaday solar-cell
turn, so the on-theme Nokia story behind it read as aired after the kicker. Two Sonnet reorder
passes (~$0.07) returned the roundup unchanged, because it was already in order, and
`script/roundup-order` degraded. A shared outlet now places by headline words alone.

**Headline words place a story at its best turn, and "First Nation(s)" is one word**
(`_roundup_match_words`). On 2026-10-22 (an Indigenous-lands day) the Esler Road burn turn named
Williams Lake First Nation, so the first turn sharing two headline words was that one for the
pumpkin-patch story and for an APTN story that never aired: six phantom misorders, two Sonnet
passes (~$0.07), a degrade. Across October's scripts the change moved 28 placements, each
from a wrong turn (often the roundup's opening preview line) to the story's own.

**"Today" places nothing** (`_ROUNDUP_FRAME_WORDS`). The roundup's opening frame says "today's
news" every night. On 2026-12-14 the frame said "news today" and "culture", the Hyperallergic
headline "In Today's Culture Wars, Battle Lines Run Through Graz" shared both, and its own turn
shared only "Graz": the four local stories that opened the show read as aired behind it, two
Sonnet passes (~$0.07) changed nothing, and `script/roundup-order` degraded. Over 300 stored
episodes (6,579 stories) dropping the word moved 3 placements, all three false matches. Skipping
the frame's first sentence instead moved 65 and lost first stories told in it, so the frame
stays matchable; a frame that previews a later story in two real words (2026-12-11, "the
biggest climate story") can still place it early.

**The theme's own name places nothing either** (`theme=` on `_article_first_mention` and its
three callers). On a themed day the frame and every theme story say the theme's words. On
2026-12-17 (Indigenous Lands & Innovation) a Toronto Star headline on Paul Martin's Indigenous
legacy, which never aired, shared "Paul" (the judge in the first local story) and "Indigenous"
with that turn. The local stories after it read as aired behind a theme story: eight phantom
misorders, one Sonnet pass that rewrote the roundup's bridges, a second truncated, and a
degrade. Over 303 stored episodes (6,633 stories) dropping the theme's words moved 9
placements: 7 off a wrong turn (one onto the story's own) and 2 off the story's own turn, where
the headline shared one theme word and one rare word ("outages" + "tech", "advocates" +
"indigenous"). The alternatives measured worse: discounting any word in a quarter of the turns
lost 3 real placements to fix 10, a proximity window or whole-name matching moved 60+, and
dropping a two-word match whose turn another story already claims moved 169. A false placement
rewrites the roundup; a lost one only goes unchecked, so the trade stands.

**Saturday keeps its higher-ranked local stories, and a named outlet counts as aired (2026-12-20,
the producer's call on 12-19's note).** On 2026-12-19 the local block ran past the segment, so the
trim kept `ROUNDUP_THEME_FLOOR` (3) slots for theme stories at p81-86, one of them from the East
Kootenay, and cut local-outlet stories at p84-95: the provincial deficit and jobs numbers, the Clean
Energy Act change, a Supreme Court ruling, Barkerville. The floor guards a topical day's theme from
a heavy local week; on the geographic day the theme is local affairs. `_local_before_theme_floor`
runs there only: a trimmed local story at p`ROUNDUP_LOCAL_KEEP_MIN_PCT` (84) or above takes the
slot of a kept theme story ranked below it, best for weakest, never a story imported for today or
an unscored one. Topical days are unchanged.

The same cut list held the 100 Mile ice story, which had aired on 12-17. Its citation said "not
discussed": the turn said "100 Mile Free Press reports that South Cariboo Search and Rescue is
warning people about the ice this winter", 3 of the 4 headline words the matcher needs, so Saturday's
recall took it for a story never told. Since 12-09 the hosts credit the outlet inside the telling,
so a named outlet now counts as one of the words, as it has in the deep-dive matcher since 12-02,
but only for a story no other one in the roundup shares an outlet with. Over 325 stored episodes
(6,930 roundup stories) it credits 98 more, 8 of them since 12-09; a sample of 30 were all
airings.

**A paraphrased story counts as told by its summary's words (2027-01-01, the producer's report).** The
reader marked Outside Online's Oregon trash story "Not aired" on the day it aired. The turn said "Outside
Online profiles Sean Thomas... cleaning up dumped garbage"; the headline says trash, backcountry and
off-trail, so it gave the matcher too few words, and the citations said `discussed: false`. It was the
pattern, not one story: read against the scripts, 104 of the 115 roundup stories marked untold from
2026-12-01 to 2027-01-01 had aired. A wrong "untold" also costs the story its video slide and its place in
the description, and lets the link air again: WIRED's rare-earth startup aired on 12-09 and on 12-23.
`_summary_match_position` is the last resort after the headline tests: headline plus summary words, in one
roundup turn, 5 of them, or 3 when the turn names the outlet (2 when no other story shares it). It finds 92
of the 104 and none of the 11 that did not air. Counting 4 words, or a word said in up to two turns, found
one to five more and matched stories to unrelated nights' scripts about twice as often, and a false "told"
bars the story for good. The news section now keeps a blank line between turns, so a slide is timed from the
story's own turn: adjacent stories out of air order fell from 141 to 18 of 498. Not fixed: deep-dive sources,
where the same test credited a second story from a named outlet (at least 5 of 28 "untold" ones had aired).

**An on-theme story outlasts a tail story under the theme floor (2026-12-20, the producer's call on
12-18's note).** The Friday 12-18 roundup filled its tail in pool order: the community-life cluster
took the last three slots, and the climate cluster after it was cut whole "over the airtime budget",
the NYT's hottest-November story (p88) with it, while a school-curriculum story at p3 and a care-home
report at p35 aired. `_fit_before_filler` runs after the B.C. swap: each budget-cut story at
p`ROUNDUP_FIT_KEEP_MIN_PCT` (85) or above replaces the weakest kept tail story under
p`THEME_BLOCK_MIN_PCT` (50), and airs beside its subject-area mates or as a standalone. The local
and theme blocks, the kicker and a story imported for today are never in the tail list; an
unscored story keeps its place, as the keyword test keeps it elsewhere. The count is unchanged.

**Blocks decide what airs together; `_sequence_roundup` decides the order inside one.** The
discipline clustering above ran on the tail alone — `local` and `theme` were sorted by
place-name density and keyword density respectively, neither of which says anything about what
a story is *about*. On 2026-09-06 the pool was 8 local + 7 theme, the tail was empty, and so no
coherence mechanism ran at all: the roundup aired a power outage, a charity ride, a library
opening, a cancer ride and a wildfire crew story in that order. `check_roundup_order` passed —
it compares block ranks, and there were two.

- **The pass is a chain, not a regroup.** Each story pulls its same-discipline siblings up
  behind it; nothing is promoted ahead of a story it did not already sit behind. So the lead
  never moves, which is the point: the first article of `local` is the show's front door and
  the first of `theme` is the day's strongest on-theme story, and a wholesale regroup would let
  a two-story cluster take either slot.
- **`ROUNDUP_CLUSTER_MAX` deliberately does not apply inside an arc block.** The cap exists to
  stop off-theme filler deciding what the episode is about; a fire week's local block *is* the
  episode.
- **It runs at both consumers** — `_curate_roundup_pool`'s return and the re-annotation in
  `generate_podcast_script`. The second is the prompt's only view of the order, so sequencing
  only the first would change the citations and leave the air order untouched.
- **`disciplines.json` had no civic vocabulary and needed one.** The taxonomy was written for
  the off-theme tail, which is science and tech feed material; the local block is outages,
  wildfire, council, fundraisers, schools, health and highways, and none of it could group.
  `public_safety`, `civic_affairs` and `community_life` are that vocabulary.
- **`_infer_discipline` counts word-boundary hits** (`_keyword_hit_count`), not substrings.
  Plain `in` matching filed "Traffic-pattern changes coming for Highway 1 at Mount Lehman"
  under astrophysics, because 'star' is inside "starting" — harmless while this only sorted the
  tail, and not harmless once it decides which stories air next to each other.

**A local election story can break on any day, and until 2026-09-15 it carried none of the
election-accuracy rules.** `event_focus`'s "NAME PEOPLE, NOT ROLES" and record-sourcing
instructions (see the `event_focus` section below) are built into `_build_theme_lens` and
injected only into the Deep Dive prompt, only on the weekday the event is configured for —
Saturday. A nomination story is local news and is never held (see Article holding above), so it
airs in the roundup the day it breaks, which for a multi-town nomination sweep is whatever
weekday the wire ran it — with zero of those rules in scope. On 2026-09-15 (a Tuesday) the
roundup covered both the Williams Lake and South Cariboo mayoral nominations back to back and
merged them: it reported Walt Cobb's Williams Lake opponent as "a South Cariboo realtor" — that
candidate (David Jurek) runs in the separate 100 Mile House race — and never named Surinderpal
Rathor, the actual Williams Lake incumbent the source article named. The fact-check pass could
not have caught it either: `TASK 2` in `polish_and_factcheck` explicitly scopes itself to the
Deep Dive and carves the News Roundup out of scope but for two named exceptions (bill substance,
leadership-race winners) — candidate-to-race attribution wasn't one of them.
**LOCAL ELECTION RACES** is now a standing roundup rule in `script_generation_system`
(unconditional, not gated behind `event_focus`'s weekday): keep each town's race distinct, name
a sourced incumbent or opponent instead of leaving them as "the sitting incumbent," and never
borrow a name from a different town's race. A third fact-check exception,
**LOCAL ELECTION CANDIDATE ATTRIBUTION**, backs it up in both `polish_and_factcheck` and
`agentic_polish_and_factcheck` — the roundup is otherwise off-limits to the fact-check pass, but
a candidate pairing gets checked against the verified sources like a bill's substance or a
leadership race's winner do.

**The segment used to read out its own filing system.** `_NEVER_ANNOUNCE` has kept block
*names* off the air since 2026-08-11, but the COVERAGE CUE rule opposite it asked the opening
line to reflect "how much ground there is", explicitly "(count and depth of sourcing)" — and
the ◆ headers hand the model the counts. So the rule and the ban were pulling opposite ways,
and the rule won: "Six stories close to home to start, one that ties straight into today's
theme, and a longer tail after that", "Fifteen stories in the queue today", "a full docket
today". That is the running order narrated. The cue is editorial framing now — what kind of
day it is out there — with counts, container nouns ("docket", "queue", "batch", "lineup") and
the running order named as things never to say, and `_NEVER_ANNOUNCE` says the header count is
a pacing budget. **Where the stories sit is still fair game**: "a lot of it close to home
today" is a fact about the news, not about how the file was sorted, and cutting it would cost
the roundup its one honest opening move.

Two prompt rules carry the rest: **NO HEADLINE CRAWL** (never stack unrelated stories into one
host turn as one-sentence mentions) and **DO NOT MANUFACTURE CONNECTIONS** — an abstract bridge
that could join *any* two stories ("from one contested piece of land to another", "whoever
controls the categories controls what counts") sounds like insight and carries none. The escape
hatch matters more than the prohibition: if the shared thing can't be named in plain words,
there is no thread, and the hosts just move on.

## Super Cycles (`config/super_cycles.json`)

Each daily theme (except Saturday, deliberately uncycled) rotates through a multi-week **focus** — e.g. Tuesday cycles agriculture → forestry → mining → tourism, one focus per week. Monday, Wednesday and Sunday run 5-week cycles, Tuesday, Thursday and Friday 4-week. **Added 2026-11-10** at the producer's request: Small-Town Journalism (Mon), Remote Work & Broadband (Wed), Conservation & the Environment (Fri), Health, Wellness & Aging (Sun). Monday's `words-journalism` gave its journalism keywords to the new focus and became Books, Libraries & Podcasting; its slug stayed, because `debate_memory.json` keys past debates by slug. New foci are appended, so adding one shifts that weekday's calendar position. The cycle position is calendar-derived (`(date.toordinal() // 7) % cycle_length` per weekday via `get_focus_for_day`) — stateless, idempotent on re-runs, predictable ahead of time.

- **Selection:** the deep dive prefers focus-matching articles; a thin focus week (<3 matches) degrades to plain theme selection (logged `focus_fallback`). The focus lens is appended to the theme lens in the script prompt.
- **A focus keyword is a phrase when the bare word has another common sense** (2026-10-24).
  One focus hit admits an article to the focus pool, and rerank only reorders that pool, so a
  coincidental word is a deep-dive slot. On 2026-10-23 "amusement **park**" and "campaign
  **trail**" put a Six Flags death and a provincial poll story into the Recreation &
  Backcountry Access deep dive; the script used neither. (Rerank was the fix for the same
  "campaign trail" collision on 10-02; it cannot drop what the gate admitted.) The sweep
  replaced the bare words that real feed and citation text showed misfiring: `park`,
  `trail`, `stage` and `band` ("Coldwater Indian Band"), `guardian` (every "originally
  published by the Guardian" footer), `space` ("interior spaces"), `planet` ("people and the
  planet"), `carbon`, `greenhouse` ("greenhouse-gas"), `radio`, `truck`, `generator`,
  `power station`, and others. Words that misfired once but caught more real stories than
  wrong ones (`library`, `reporter`, `workshop`, `restoration`, `fossil`) stayed: check a
  swap against the stories it loses, not only the ones it drops.
  Requiring two focus hits was tried and rejected: on the live feeds almost no focus reached
  `DEEP_DIVE_COUNT` articles at 2, so the focus would have stopped steering anything.
- **Subtlety:** the focus shapes selection and emphasis; the script body never announces it, and every focus-derived prompt block carries a do-not-announce instruction. **Exception since 2026-11-04: the cold open names it in passing** (`generate_cold_open`, `day_focus`), at the producer's request, so the rotation is audible. It is gated on the finalized script actually reaching the focus — the cycle is calendar-picked and a thin focus week airs on the base theme — and falls back to naming the weekday theme. **The gate is counted in Python since 2026-11-05** (`_focus_hits`, `FOCUS_COLD_OPEN_MIN_HITS` = 2): the first version left the call to the model, which named the theme on a Guardians & Land Stewardship day whose script said "stewardship" three times and "cultural burning" once. The producer wants the focus, not the theme, so when the gate passes the prompt names the focus alone. Two hits passed 11 of the 13 focus days from Oct 21 to Nov 5.
- **Article holding (`route_articles_for_focus`):** off-theme, non-urgent articles matching an upcoming day within 14 days are held in `podcasts/article_holding.json` and released (flagged `_held_from`, framed as "earlier this week") on that day. Urgent ones (`_boosted_score ≥ 85`) air same-day in the bonus bucket (never deep-dive) and are remembered in the aired-early ledger for an on-air callback when their day arrives. Holding never shrinks the pool below the roundup + deep-dive budget, and **never holds a local story** — local news is the most time-sensitive material in the pool and geography is orthogonal to the rotation (`_is_local_article`, shared with the roundup's `local` block).
  - **Both buckets are routed.** The hold loop used to iterate `theme_articles` alone — the one bucket that by definition holds nothing off-theme. Off-theme material arrives in `bonus_articles`: 72 of it against 8 theme articles on 2026-08-17, so nothing was ever eligible and Monday's roundup aired a PLA-brittleness piece that scored two hits on Wednesday's Maker & Repair focus keywords — enough for the old focus-only matcher, which never saw it.
  - **A slot matches on its theme keywords OR its focus keywords**, and `get_upcoming_day_slots` emits a slot for every upcoming day. Focus-only matching missed whole categories: forestry is a Tuesday theme keyword every week but only reaches a Tuesday slot on the weeks the rotation sits on Forestry, so the 2026-08-17 lumber-tariffs opinion piece scored 0 focus hits on all 14 upcoming days (3 against Tuesday's theme) and had nowhere to go. The theme is the day's standing identity; the focus only narrows it.
  - **Keyword sets that gate a decision are strict** (`_build_strict_theme_keywords`): theme-name words plus the explicit config keywords, never the description prose. `_build_theme_keywords` folds every word of the description in, which is fine for *ranking* — an extra fuzzy hit only moves an article up a list — and wrong for a gate. Saturday's description contributed `that`, `shape`, `everyday` and `life`, so nothing in the pool could read as weak on today's theme and the router had 42 keywords to match a slot on.
  - **A geographic day is never a routing target** (`_is_geographic_theme`, themes.json `geographic: true`). Cariboo Local Affairs is defined by *where* a story is; every other theme is defined by what it is about. Geography is decided by `_is_local_article`, which also exempts local stories from holding, so the day has no import channel to fill and every match it wins is a false one. Its keyword list took the bare word `local` literally: five articles were waiting for 2026-08-22 — New York's housing shortage, a Brooklyn ADU that "follows local and zoning laws", two US drug-pricing pieces, and "8 local AI models that run great on 8GB of VRAM". Two of them aired.
  - **A local story that belongs to another day airs today and defers its deep dive.** It is never held — local news stays the most time-sensitive material in the pool — but when it carries none of today's *subject* keywords and answers an upcoming day's theme, it gets `_no_deep_dive` and an aired-early ledger entry so the callback lands on the day whose question it actually answers. On 2026-08-22 the Cariboo Local Affairs deep dive ran on softwood duties, a ranching award and a Tyson beef-plant closure — Tuesday's episode, aired on Saturday and spent for the week by dedup, because every one of them is local and locality was the whole score.
  - **`_no_deep_dive` is now read.** It was written by the router and read by nothing: `_ensure_deep_dive_substance` was free to swap back into the deep dive exactly what the router kept out of it. `select_deep_dive_from_feed` holds flagged articles back, and restores them only below `DEEP_DIVE_ELIGIBLE_FLOOR` (2) — a debate with no sources is a worse failure than a debate one day early.
  - **A released article carried the labels of the day it was held on, and both consumers
    read them** (`_relabel_for_day`). `_keyword_matches`, `_is_bonus`, `_theme_score` and
    `_theme_score_raw` are computed by the feed *relative to whichever day the article
    arrived on*, and the holding pen stores that snapshot verbatim. So a story held on
    Wednesday *because it is Thursday material* was released on Thursday still stamped with
    Wednesday's verdict that it is off-theme. `_annotate_roundup_blocks` tests `_is_bonus`
    before it tests theme relevance, and `select_deep_dive_from_feed` split on
    `_keyword_matches > 0` — and upstream defines `_is_bonus` as *exactly* `kw_matches == 0`,
    so those were one gate applied twice rather than two opinions.
    On 2026-09-17 all three articles held for Indigenous Lands day were released into the
    pool and cut by the same run as "over budget/unconnected": two APTN pieces on First
    Nations wildfire impacts and Indigenous land guardians, and a modern-treaties story.
    They classified `standalone`, `standalone` and `kicker` — the weakest material in the
    segment. The roundup aired fifteen stories with an **empty theme block** and the run
    went green. Re-labelled against the target day, two land in `theme` and one in
    `theme_adjacent`.
    **A label that describes another day is worse than no label**, so `_relabel_for_day`
    drops the two stale scores rather than rewriting them: there is no charter judgment for
    today's theme to substitute, and a wrong number that looks authoritative is the failure
    mode this exists to prevent. `_held_from` and `_recalled_from` now carry standing in
    both consumers — arc-protected in `_curate_roundup_pool`, reachable by `strong_match` in
    the deep dive, sorted last so nothing is promoted over a genuine keyword match.
    **A story the router imported for today must not be droppable by the run that imported
    it.**
  - **The feed's charter score gets a vote in the export decision** (`_theme_fit_raw`,
    `HOLD_MIN_THEME_RAW`, `HOLD_PROTECT_TOP_FRAC`). Literal substring hits on title+summary
    were the only voice, and on 2026-09-17 that exported the day's single best-fitting
    Indigenous story *off* Indigenous Lands day: an IndigiNews feature on an Nlaka'pamux
    community's wildfire-mitigation programme, 98th percentile on Thursday's own feed,
    scoring **zero** strict Thursday keywords — the nation's name is not in the list and
    `[IndigiNews]` is stripped as a source tag — which matched Friday's wildfire slot twice
    and left.
    Neither `_theme_score` nor `_theme_score_raw` was read anywhere in `podcast_generator.py`
    before this. **Use the raw score, never the percentile**: `_theme_score` is a rank within
    that day's feed, so the top of a collapsed distribution reads 90-100 however poor the fit
    (`super-rss-feed` gotcha 13) — on the day in question a paleo-wildfire story and a
    consumer-electronics piece sat at 95 and 89 on Indigenous Lands day.
    Two bars, because neither works alone. The absolute floor (`HOLD_MIN_THEME_RAW`, 25,
    anchored to the thinnest upstream `min_score`) is the honest one and is what the upstream
    targeted rescore makes reachable — Thursday's whole pool topped out at 58 before it. The
    pool-relative bar (`HOLD_PROTECT_TOP_FRAC`) is what fires meanwhile, on a collapsed
    charter where nothing reaches the floor; it carries `HOLD_RANK_MIN_THEME_RAW` and a
    `HOLD_RANK_MIN_COVERAGE` requirement, because **rank without a floor is not evidence** —
    on a pool where nothing is scored, a raw of 2 is top of the heap and means nothing.
    Both log every time they fire, so they can be refitted off a measured month.
    The cost is asymmetric on purpose: a genuinely off-theme story at the top of a bad
    distribution stays home, which is one story in the roundup tail; the day's best on-theme
    story cannot leave, which is the episode.

- **A high-impact story moves the focus (2026-11-10, `pick_focus_for_pool`).** The calendar
  pick is blind to the news: on a Forestry week, the day's biggest agriculture story had to beat
  a focus gate built to keep it out. Now, before routing, an on-theme story with broad coverage
  and strong fit takes the day to the sibling focus in its cycle that it hits hardest, or to the
  plain theme when none does. **Coverage alone is not impact**: on that day's feeds the widest
  stories were US strikes on Iran (53 Kagi outlets) and a Ukraine ceasefire (47), raw charter fit
  2-10 everywhere. The stories that clear both bars (`HIGH_IMPACT_MIN_SOURCES` 10,
  `HIGH_IMPACT_MIN_THEME_RAW` 40) were each day's own story: H5N1 in dairy herds, an olive-oil
  storage order, El Niño floods. The cost: a widely shared, on-charter curiosity can also pre-empt
  a week (a 14-outlet animal-behaviour study would have moved Sky & Cosmos to Discovery). Raise
  the bars if that happens more than the producer wants. Only `_kite_sources` counts, since our own
  same-story clusters rarely reach 3 outlets. The override changes only today: the rotation stays
  calendar-derived, and the cold open and episode memory record the focus that actually aired.

  **2026-11-15: a space story moved the day off space.** The calendar focus was Sky & Cosmos.
  A 31-outlet Euclid data release qualified as high-impact, matched no Sky & Cosmos keyword
  (the list had `telescope` and `spacecraft`, nothing for the universe, galaxies or cosmology),
  and Earth Systems & Climate Science won on bare words its name adds as keywords: `earth`,
  `systems`, `climate`, `science`. The producer's note (2026-11-15) said the deep dive
  belonged on the cosmos, with five astronomy stories marked as the deep dive they wanted. Sky & Cosmos gains
  cosmology words (`universe`, `cosmic`, `galaxies`, `astronomer`, `white dwarf`, `asteroid`,
  `orbiter`…; not bare `galaxy`, which is also a phone and a soccer team). The Living World,
  Earth Systems and Discovery set `name_keywords` to their name as a phrase. On that night's
  Sunday feed the name words alone matched a synthetic cell, "ponies… for a living" and
  "floppy-based air traffic systems". Other days carry the same pattern (`life`, `field`,
  `land`, `live`, `development`); they wait for the producer's call.

  **2026-11-19: the other days' name words confirm, never admit.** The producer approved the
  fix with a note: "Similar to the crime logic, we should also check the content for matches
  to raise the confidence" (super-rss-feed's crime filter takes an ambiguous term only beside
  a justice word). So, rather than a phrase per focus, a name word the focus doesn't list as
  a keyword is confirming only (`CONFIRMING_PREFIX`): `_keyword_hit_count` counts it once a
  listed keyword has hit the title and summary, and then it adds weight. "Retirement life in a
  small town" no longer reaches Digital Life & Security; "seniors lose life savings to a
  phone scam" counts twice. Five name words that are the focus's subject (`cosmos`,
  `libraries`, `podcasting`, `homestead`, `guardians`) and `governance`, which a trailing
  comma had kept from ever matching, became listed keywords so they still admit alone. The
  fallback `categorize_articles_for_deep_dive` counts focus words by substring, so there a
  confirming word simply doesn't count.

- **A starved week takes the cluster (2026-11-16, `pick_focus_for_cluster`).** Film & Screen
  matched 1 story, the deep dive needs 4, so the day fell back to the plain theme. The Cariboo
  bar then aired one Tribune story. Small-Town Journalism, a later week's focus, matched 7
  on-charter stories in the same feed: 3 in the theme bucket, the rest in the bonus bucket,
  where the deep dive never looks. The producer (2026-11-16) asked that a pool clustered
  around another week's focus take that focus; that week's stories were about journalism.
  So when no high-impact story moved the day and the week's focus has fewer than
  `DEEP_DIVE_COUNT` theme matches, the sibling with the most matches across the pool takes the
  day, provided it reaches the count and beats the week's own. A bonus story counts only at raw
  fit ≥ `HOLD_MIN_THEME_RAW`, and the sibling's bonus matches join the theme pool so the deep dive
  can use them. On that night's live feeds it would fire on Monday (journalism 7 v 2), Friday
  (Wildfire & Climate Resilience 12 v 2) and Sunday (Discovery 6 v 2). The last two are swollen
  by broad keywords (`climate`, `study`, `research`): fix the keyword, not the rule. The
  calendar is untouched; the cold open and memory record the focus that aired.

- **The week's own focus keeps its bonus matches (2026-11-26, the producer's call on 11-24's
  note, which wanted the deep dive kept on mining).** Tuesday's Mining & Energy had under four
  theme matches but nine with its on-charter bonus stories (no theme keyword, raw ≥
  `HOLD_MIN_THEME_RAW`). The cluster rule counted those for the week's own focus but only ever
  promoted a sibling's, so Agriculture & Ranching (11 theme matches) took the day and the deep
  dive went to Poland, Sweden and Australia. A week whose theme plus on-charter bonus matches
  reach `DEEP_DIVE_COUNT` is no longer starved: it keeps its focus and those bonus stories join
  the theme pool, the way a sibling's do. The p70 floor (below) still decides whether they
  centre the deep dive.

- **A keyword-starved focus can still be the day's subject (2026-11-26, the producer's call on
  11-25's note, which saw many stories that fit).** Wednesday's Homestead & Off-Grid Tech
  matched 0 by keyword while a home NAS build, a garage-door opener that keeps working offline
  and "Which solar panel type is best for your home?" sat in the bonus stories (p87-98), and the
  keyword list missed solar alone, batteries and home networks. A week still short after its own
  bonus matches now asks Cohere: one rerank of the on-charter pool (theme stories plus bonus
  stories at raw ≥ `HOLD_MIN_THEME_RAW`, all at the p70 floor, at most 100, one search unit)
  against "News about <focus>: <lens>". `DEEP_DIVE_COUNT` stories at or over
  `FOCUS_RERANK_MIN_SCORE` keep the focus; they are tagged `_focus_semantic` with their score,
  count as one focus match each, and the deep dive takes them in score order without a second
  rerank. Otherwise the sibling search and the plain theme run as before. The 0.3 cutoff is a
  first guess: every score is logged (`🎯 Focus rerank for …`) to refit it. Cost: the call
  replaces the deep-dive rerank on a day it centres the focus, and adds one ($0.002) on a
  keyword-starved day it doesn't, about $0.03 a month.

- **A starved focus reads its own category feed first (2026-12-15, the producer's call on
  12-13's note).** Sunday 12-13's scheduled focus, Health, Wellness & Aging (one week in five),
  matched 0 stories in the science pool, Cohere scored every candidate under 0.04 against the
  0.30 cutoff, and the day moved to Discovery, Health & How Science Works. Upstream's
  `feed-wellness.json` carried that week's dementia, Alzheimer's and caregiving stories, but
  Sunday's pool ranks on the science charter, so none reached it. A focus may now name the
  category feed its stories live in (`supplement_feed`); a week still short after its own bonus
  matches reads that feed once (`fetch_focus_supplement`, a static page, no API) before the
  Cohere rerank. Up to `DEEP_DIVE_COUNT` focus-keyword stories from the past
  `FOCUS_SUPPLEMENT_DAYS` (7), never aired in the past week or already in the pool, best
  upstream `_score` first, carry the article's own link (the category feed's `url` is the
  click Worker's redirect). If they bring the week to `DEEP_DIVE_COUNT` it keeps its focus and
  they join the theme pool, unscored for the day's charter like any unscored story; otherwise
  the rerank and sibling search run as before. An unreadable feed `degrade()`s
  `script/focus-supplement`. A category feed carries opinion pieces (`_content_type`), which the
  day feed never does (super-rss-feed's `excluded_content.content_types`), so they are skipped
  (`FOCUS_SUPPLEMENT_EXCLUDED_TYPES`); a story without authors gets its title's outlet, because
  citations read `authors[0]` (CodeRabbit on #664). Replayed against the live wellness feed on 12-15: 4 stories
  (Being Patient twice, imt.ie, NYT Top Stories). Only Health, Wellness & Aging names a feed. The
  high-impact move (`pick_focus_for_pool`) still uses the day pool's starved test.

- **A weak focus doesn't centre the deep dive (2026-11-24, the producer's call on 11-23's
  note).** Monday's week focus (Music & Live Performance) matched one story, so the cluster
  pick moved the day to Visual Arts & Heritage, which matched five, each on a single keyword.
  Four of them became the deep dive (a cruise ship crash, a Van Gogh restitution claim, an
  architecture roundup, the Internet Archive union), led at the 51st charter percentile while
  11 stronger on-theme stories went unused. The script, written around them, used the focus's
  words 26 times, so the cold open named it. A focus now centres the deep dive only on matches
  that clear the Cariboo bar's floor (`_clears_charter_floor`: p`DEEP_DIVE_PICK_MIN_PCT`, local
  and unscored stories exempt, the same predicate the bar uses), and rerank draws only from
  those. Fewer than the count clear it: `focus_fallback`, and the plain theme ranking stands.
  The cold open names the focus only when it centred the deep dive (`_focus_centred` on the
  final deep-dive articles; a Cariboo pick that replaces the deep dive clears it). The focus
  still routes and holds articles and still writes the theme lens.

- **The review card shows the focus the run used (2026-11-24, the producer's call on 11-22's
  note).** The producer judged Sunday's cuts against The Living World, the calendar's focus,
  while the run had moved to Sky & Cosmos (10 matches) and built the deep dive and cold open on
  it; Monday moved too. The move was in the job log only. `focus_record` writes
  `episode.focus` into the citations (`name`, empty for the plain theme; `moved_from` when it
  left the calendar's; `centred`), `episode_review.load_focus` carries it into the review
  summary, and review.html's Episode card shows it beside the calendar's super-cycle line.

- **Repeat-topic guard (`format_prior_coverage_for_prompt`):** local word-overlap check of deep-dive titles against recent episode topics and debate questions; on a match, hosts are instructed to acknowledge the earlier discussion and center what's new. Evolving-story context carries the same instruction.

## Niche interests close the roundup once a week (2026-11-14)

The producer's ratings split on a handful of outlets: Dezeen 6 bad and 5 interesting ("Niche
but fun", then "No local hook" three days running), Architizer "Too niche", a PyTorch TPU post
and a Dark Reading patch story "Too niche". A demotion like ArchDaily's was declined: "a
miscellany bucket of infrequent but niche interests" instead. In `super-rss-feed` those outlets
are typed `niche`, their stories go to a Miscellany reader feed, and every podcast-feed item
carries `_niche` (a contract key, `FEED_CONTRACT_ITEM_FIELDS`).

Here, after routing and before deep-dive selection, `split_niche` takes them out of the pool.
When `niche_closer_due` finds no roundup row flagged `niche` and not undiscussed in the six
days before today, the strongest one by feed score returns as a bonus article tagged
`_niche_closer`, and `_annotate_roundup_blocks` makes it the kicker over the usual wildcard
pick. A closer the pool cap drops, or the script never discusses, is not in the citations as
aired, so the next day tries again. A niche story never anchors the deep dive. "About once a
week" was the producer's choice over "never" and "a few times a week". No API call: the
citations are read locally.

## The blocklist matched inside other words (2026-11-14)

`apply_blocklist` tested `keyword in title.lower()`, and a title carries its outlet
(`[Pique Newsmagazine] …`). "MAGA" is inside "magazine", so every story from Quanta Magazine,
Pique Newsmagazine, Noema, Reactor and Discover was removed before curation, and "NFL" is
inside "inflation", "conflict" and "influence". Measured on `super-rss-feed`'s pool for the
week to 2026-11-14 (1,474 articles): 48 blocklist hits, 31 of them inside another word (23
"MAGA", 8 "NFL"). It surfaced when the Saturday replay lost a fresh Quesnel pulp-mill story
from Pique. The bad-news filter had the same test ("killed" inside "skilled"), with no false
hit that week.

Both now use `_whole_word_matcher`: one case-insensitive pattern, whole words and phrases, a
plural ending allowed ("playoff" still catches "playoffs", "Trump" still catches "Trump's").
The 17 true hits that week are unchanged. No keyword was added or removed: what the list
blocks is the producer's.

## Reading what we already had (2026-10-14)

The roundup said "the excerpt we have doesn't establish the challenger's name" about a Tyee
story on the Quesnel mayor's race (its image file alone is `RonPaullCoraleeOakes.jpg`), and that
a My Cariboo Now story on a Conservative candidate "doesn't name that candidate". Three causes:

- **The body was the menus.** `_fetch_page_text` returns a page's whole visible text and the
  roundup prompt reads its first 500 characters, which on a news site is navigation.
  `_fetch_article_body` now reads `_article_prose()`, the `<p>` paragraphs of eight words or
  more, and falls back to the whole text only when a page has too little of it.
  `fetch_page` (the agents' tool) and the candidate-profile reads keep the whole text: a
  candidate list is not paragraphs.
- **The election pass never had the URL.** `_research_articles_text` gave title, summary and
  excerpt only, so the agent searched the headline and read a syndicated copy on another
  station's site. It now carries each story's URL, the election pass reads
  `EVENT_ARTICLE_BODY_CHARS` (1500) of each body, and the prompt sends it to the outlet's own
  page before any copy.
- **Each pass forgot the last.** A fresh ballot pass started from nothing, so a record sourced on
  Friday could come back as unestablished on Wednesday. The cached block now rides into the next
  pass as PRIOR RESEARCH (`PRIOR_BALLOT_RESEARCH_CHARS`, ~1.5K tokens on the Haiku default):
  carry its findings forward unless superseded, never list someone it sourced as NO RECORD
  FOUND, and take who is running from the roster, never from it.
- **An affiliate disclosure is not prose (2026-11-11).** Android Authority's "Affiliate links on
  Android Authority may earn us a commission" is a `<p>` of eight words or more, so it opened the
  body; the storyboard planned a pushback on it and the hosts read it out ("funny and
  unnecessary", the producer's note). `_article_prose` drops a paragraph of
  `AFFILIATE_DISCLOSURE_MAX_WORDS` (30) or fewer that says the outlet earns from its links. The
  cap keeps a story about affiliate marketing whole. Kagi Extract text and the whole-page
  fallback are not filtered: neither carried one.

## Research before the roundup is written (2026-10-15)

The script model has no tools, so a roundup story knows only what the pipeline hands it. Three
things left it short, and the hosts filled the gap on air: "the excerpt we have doesn't name
the Nation" (2026-10-03), "the report doesn't say who is running" (2026-10-07), four such lines
on 2026-10-15.

- **The free page fetch stopped at the first 40 of the ~80-article pool.** A curated story past
  #40 reached the script on its feed excerpt. `_filter_sparse_news_articles` now fetches every
  curated story's own page first (free; `_fetched` stops a second try on a page that already
  failed).
- **Research only fired under 150 characters.** A 200-character excerpt passed as a body. The
  title search now runs on anything under `NEWS_BODY_RICH_CHARS` (400), still from the SEARCH
  budget and only on the curated cut plus spares. The search snippet is itself a teaser, so the
  result that shares at least half the title's content words is read in full (`_get_public`,
  free). Text from another outlet is marked `_body_via` and the prompt names that outlet, so the
  hosts don't credit the Tribune's reporting to My Cariboo Now. Only a story still under 150 is cut.
- **The prompt saw 500 characters of each body**, about the lede: the 2026-10-12 candidate
  profile arrived as its four questions and none of the answers. `ROUNDUP_PROMPT_BODY_CHARS` is
  1200, ~3.5K more prompt tokens per script call (under $0.001 on Haiku 5.5, ~$0.007 on Sonnet).

Then the rule: the roundup tells what the Content establishes and never narrates what a source
leaves out; the polish cuts such lines (rule (y)), and rule 3e no longer teaches "the report
doesn't give a specific number". The ballot's SOURCED OR UNSAID "unestablished" line is the one
exception. `soft_patterns.source_gap_narration` counts what still airs (1–4 a day in the
2026-10-10..15 scripts) without moving Opus escalation.

**A page Kagi Extract can't read is the designed Brave path, not a degradation** (2026-10-21).
In its first five nights `_extract_roundup_stories` read 2/5, 3/4, 0/4, 6/8 and 0/4 pages (NYT,
The Atlantic and Civil Eats are among the misses), and Brave researched every miss. The old
`read == 0` row fired on two of those nights and reached the roadmap as a fault. Per-page error
reasons are now logged; `script/kagi-extract` degrades on a failed request or on a reply that
matches none of the URLs sent, which would mean the API contract moved.

**One page a request** (2026-11-19). That night all six pages came back unmatched and the row
fired as a contract change; 11-17 and 11-18 had read 6/6 with the same code. Kagi's spec says a
request's URLs are fetched concurrently under one time budget (`timeout`, at most 10 s), and a
reported bug shows the reply when it runs out: `"data": []` after ~10 s, the pages that rendered
dropped with the slow one. The 2026-10-19 "no page for 4" sighting fits the same shape. Brave
then researched all six (13 Search calls against 4-8 on the nights before). Kagi bills pages, not
requests, so each page now goes alone (`KAGI_EXTRACT_BATCH = 1`): a slow site loses only itself,
logs `timed out` and takes the Brave path. A one-page reply is that page whatever URL it names.
`script/kagi-extract` degrades on a failed request, a reply naming none of the pages sent, or no
page back at all. Cost unchanged; worst case adds ~10 s per slow page to the script stage.

## Local leads, one subject in one place, a Cariboo deep dive (2026-10-28)

The 2026-10-28 Practical Tech episode broke three standing commitments at once and the
review called it clean:

- **No local news.** Every local story in the Wednesday feed had aired that week, and the
  feed's theme-fit floor kept eight fresh Cariboo stories out. The fix is upstream
  (`super-rss-feed` → `select_local_lane`); this side already leads with the `local` block
  and protects it from the pool cap.
- **One subject opened and closed the roundup.** See editorial-voice.md, "The storyboard
  regroups the roundup". The kicker is now chosen only among standalones that share no
  headline word pair with another roundup story (`_title_subject_keys`: adjacent content
  words, place names and generic pairs such as "climate change" excluded). When the better
  half of the remaining standalones is empty, there is no kicker.
- **An event notice is not a deep dive (2026-11-09).** The Cariboo bar took the 100 Mile Free Press's Remembrance Day services notice (times, parade order, who marches; raw 38 on Arts day, so it cleared the local floor) as a one-source lead over four Cohere-picked arts stories, and the weekly question turned a commemoration into a debate about who organizes it. The pick prompt now says a notice of an event's times, places and participants does not pass; it airs in the roundup.
- **A deep dive no one in the Cariboo needed.** The rules ranked theme and focus fit only, and
  the stitched sources (an FCC chip ban, Lego ad scams, a crypto sanction, an NYT essay) became
  a "trust" debate. 2026-10-27's (Chile, Sudan, Argentina mining) was as far away, but sounded
  closer on Working Lands day. `pick_cariboo_deep_dive` now takes the rule-ranked head
  (`DEEP_DIVE_PICK_POOL`, 15) plus fresh local bonus stories and makes one Haiku call: which
  candidates a Cariboo household could act on, the first of those as lead (the weekly anchor
  only breaks a tie), and other outlets' reports of the same story, never a neighbouring one.
  An aired local story from the past week (`recent_local_roundup`) may ride along as the
  Cariboo connection, tagged `_recalled_from` so the hosts say they covered it. The Rogers
  outage (aired 10-22) is the case: one severed cable, Northern BC offline, the obvious
  Practical Tech deep dive a week later. Skipped on the geographic day. Nothing passes, or the
  call fails: `script/deep-dive-local` degrades and the rule pick airs.

**Cost.** The pick is one Haiku 5.5 call of about 3K input and 300 output tokens, under
$0.001 a run. A one-story deep dive can carry fewer than `OPUS_REVIEW_ARTICLE_THRESHOLD` (3)
articles, which escalates the polish to Opus 5.5 (about 2x the Sonnet 5.5 polish). Watch the
escalation rate for a week before deciding whether a researched single-story deep dive should
still count as thin.

**Thin means unsourced, not one row (2026-11-11).** The rate was 8 of 13 polishes on Opus from
2026-10-30 to 2026-11-11, against 0 of the 17 before, every one on the article count (1 or 2
rows) and none on tell hits. Measured from the job logs, the Opus batch polish was $0.137 and
$0.147 a night (about 21.5K tokens in, 9.4K out), over half the show's Anthropic spend; the same
tokens on Sonnet 5.5 are half that. It also starved the polish trial: Opus overrides
`CLAUDE_POLISH_MODEL`, so the Sonnet 5.5 arm got 5 of those 13 nights. `select_review_model`
now counts sources (`_deep_dive_source_count`): an article row is one, a Kagi News cluster is
its `_kite_sources`, and each answered question in the research block (`Findings:` with text)
is one. The threshold stays 3. Replayed over those 8 nights, 4 keep Opus (three with no research
at all, among them the 11-09 Remembrance notice, and one with a single finding) and 4 go to the
polish model (1 or 2 articles with 2 or 3 findings). That is about 9 nights a month at $0.07,
roughly $0.65. The tell-hit trigger and `PODCAST_FORCE_OPUS_REVIEW` are unchanged.

**Review signals.** `roundup_shape_line` prints, from the script as aired, how many local
stories the pool offered and aired, whether the roundup opened local, which subjects aired in
separate places, and whether the deep dive reached the Cariboo. `episode_review.run_signals`
turns those into `no-local-roundup`, `split-topic` and `deep-dive-non-local`.

**A stock phrase is not a subject (2026-12-28, the weekly triage's diagnosis).** `split-topic`
had three sightings, and none was one subject aired twice. Each time, separate stories shared an
adjacent headline word pair (`_title_subject_keys`):
- "health minister" (Kamloops involuntary care, a visit to 100 Mile's hospital; 12-26);
- "farmers weigh" (AI cattle monitors, Swedish grain storage, winter grazing; 11-17);
- "million year" / "year old" (11-22, already generic).

"health minister", "farmers weigh" and "elected mayor" joined `_GENERIC_SUBJECT_PAIRS`. The last
had joined three towns' results on 10-19 and 10-24, where one subject also cuts against LOCAL
ELECTION RACES. The same test feeds `_subjects_together`, the kicker choice and `episode_cuts`.
Replayed over every stored episode, 10 story pairs on four nights stop sharing a subject, all of
them separate stories, and none of the pairs that remain changes. A named office alone stays a
subject: "forests minister" once joined two reports of one grant.

**The deep dive reaches the Cariboo on air too (2026-11-25).** `deep-dive-non-local` read
only the deep dive's sources (a local story, a Cariboo pick's angle, an aired local story
riding along). After #568 set aside one-source local picks, it fired on five of six themed
nights, 11-20 to 11-25, although the storyboard's Cariboo beat brought each of those deep
dives home on air (Horsefly, Clinton, Williams Lake, Quesnel). The weekly triage (#560)
proposed firing only when a local story also went unaired; that would silence the check on
every themed day, since the roundup airs every local story, and the producer's 11-24 note
asks that every deep dive reach the Cariboo. So `_deep_dive_names_cariboo` reads the aired
deep dive: it reaches the Cariboo when it names a `local_places` community, nation or
organisation, the region words `cariboo` and `chilcotin` alone excepted. Replayed over 11-12 to
11-25 it fires on 2 of 14 nights (11-13, and 11-20, which named only Clinton).


## The charter fit overrules a stray keyword (2026-11-03)

The producer heard a Working Lands roundup that seemed random and a deep dive that used little of
the material on hand. Both came from keyword-only gates that ignore the theme-fit score the
feed already sends.

- **Roundup.** `_annotate_roundup_blocks` filed a story as `theme` (protected from cuts) on one
  keyword hit. Reddit's login wall matched "resource", an air-gap RAM paper and a Chinese GPU teardown
  "industrial", Pomeranian history "livestock": charter 2–4 of 100. Upstream, the feed marks any story
  with no keyword `_is_bonus`, so Glencore, Codelco, Oyu Tolgoi and a Bourgault seeder (58–74) arrived
  as bonus picks and were cut "over budget/unconnected".
- **Deep dive.** The Cariboo bar chose a tanker-ban story at the 58th percentile (8 of 100), found no
  other report of it, and the deep dive ran on one source over three candidates at 85–98. The thin
  sourcing also escalated the polish to Opus.

The gates now read the charter: a keyword hit below p50 is not on-theme; a story at p85+ with a raw
score of 40+ is, keyword or not. The raw floor matters: on a collapsed day (Monday, Thursday) the 85th
percentile can be a raw 12, and percentile alone would have promoted NYT essays on Arts day. Saturday
is exempt from promotion (locality decides the opening blocks). The Cariboo bar's pool drops non-local
candidates under p70; local extras compete on their Cariboo tie. **Not on no charter fit at all** (2026-11-08): Operation Red Nose, a safe-rides story at raw 2 (p100 on a collapsed Sunday), led a Science deep dive over four Sky & Cosmos candidates; the script, given nothing scientific to argue, built the deep dive from two roundup stories, and the citations credited a story that never aired. A local extra now needs raw `DEEP_DIVE_PICK_LOCAL_MIN_RAW` (`HOLD_RANK_MIN_THEME_RAW`, 12) on today's charter; an unscored one still competes. On that day's seven live feeds 34 local bonus stories were in play; 14 clear raw 12 and 1 is unscored (Wednesday: none clear it). Thresholds were checked against all
seven live feeds: the demotions on every day were stray-keyword stories. An unscored article (a
released held story) keeps the keyword test.

The bare keywords themselves ("resource", "industrial", "mill", "forest", "commodity") are fixed in
`super-rss-feed`'s `podcast_schedule.json`, which also decides `_is_bonus`.

## One outlet doesn't carry the theme; a report shares the lead's headline (2026-11-04)

The producer rated Wednesday's Repair Culture & Practical Tech episode "meh" (roundup, deep dive and
flow all down): the gear coverage went too deep for most DIYers to follow. Every mechanical
check passed: no off-charter theme stories, a p100 deep-dive lead with four sources, the plan kept.
Three causes, two fixed here:

- **The roundup.** Hackaday and Adafruit placed three theme stories each (Intel 8087 internals, a 486
  emulator, ESP32 memory, rooting an Echo Dot). Wednesday's charter rewards maker electronics, and the
  charter promotion (2026-11-03, above) admitted them into the protected theme block. Now
  `ROUNDUP_THEME_OUTLET_MAX` (2) caps any one outlet there; its weaker stories join the tail. Local
  outlets are exempt.
- **The deep dive.** The Cariboo bar took two Anduril-laptop stories and an FCC-ban roundup as "reports
  of the same story" as an EU-repairability piece, and the deep dive became a trade-policy debate. The
  prompt already said never a neighbouring story; now a report must share a significant headline word
  with the lead (`_headline_words`), or it is left out. Real pairs share at least one ("iphone",
  "tanker", "repairability"); Wednesday's neighbours shared none.
- **The charter** (the root) is rewritten around repairs a household can do, in `super-rss-feed`.

## The reader grades the cuts (2026-11-06)

The nightly review counted what the run passed over ("Cut for airtime 35", "unused on-theme 3") but
never named it, so the producer could see the deep dive went thin without being able to say which
story should have carried it. `episode_cuts` writes the list (on-charter candidates the deep dive
didn't use first, then roundup cuts, by charter score, capped at 15) into the citations JSON as a
top-level `cuts` key: not under `segments`, which dedup reads, so a cut stays free to resurface. The
review's `index.json` carries it; `review.html`'s Episode tab shows a 👍 right-to-cut / 👎
should-have-aired per article, saved in the verdict row as `episode_cuts`. `review_scripts.py`
tallies the calls and hands every 👎 to the weekly reviewer as a selection miss. No spend.

## The Cariboo bar needs a second report (2026-11-16)

Two nights running the bar swapped a ranked four-story deep dive for one local story
with no other report and no hit on the week's focus: on 2026-11-15, Quesnel's
Remembrance Day temperature records on a Science day whose rerank had picked four
Earth Systems stories; on 2026-11-16, a $10,000 public-art grant over the rerank's
four. The producer marked both deep dives down, and `thin-deep-dive` reached the
roadmap. The bar was built for 2026-10-28, when the rules stitched four unrelated
stories into a "trust" debate. It was never meant to trade a cluster for one notice.

`_cariboo_pick_holds()`: the bar's deep dive replaces the ranked one only when it has a
second report of its story. An aired local story riding along as context is not a
report. Otherwise the ranked deep dive stands and the local story airs in the roundup
(`🏡 Cariboo pick set aside …` in the log); no `degrade()`, because it is a rule, not a
failure. The first draft also let a one-source lead on the week's focus through; the
producer tightened it ("Tighten", 2026-11-16): a focus hit is no substitute for a
second outlet.

### A second report can come from the bonus stories (2026-11-25, the producer's call)

On 2026-11-24 the bar picked the Williams Lake Tribune's story on the Labour Relations Board
ruling against replacement workers at Highland Valley Copper, then set it aside for want of a
second report. The Tyee had one ("Teck Used Illegal Replacement Workers, Labour Board Finds",
raw 72), but with no theme keyword it sat in the bonus stories, which the bar never saw; the
deep dive aired four overseas farm stories. `_second_report_candidates` now offers the bar up to
`DEEP_DIVE_PICK_REPORTS_MAX` (6) non-local bonus stories whose headline shares a word with a
local candidate, in their own prompt block: a same-story report only, never `passes` or `lead`
(a lead outside the candidates is rejected), and the pick's headline-word check against the
lead still applies. A report carries `_same_story_as`; the deep-dive prompt tells the hosts to
tell both reports as one story, credit both outlets and say what the second adds. The producer's
comment on approving it, "Connect the dots more obviously rather than imply them": the pick's
`cariboo_angle` must name the place and the people and say how, and the deep-dive prompt asks
for it on air in plain words. About 400 more input tokens on the Haiku pick on a day with
offered reports, under $0.0001.

## Williams Lake leads the local block every day (2026-11-18)

The producer's note of 2026-11-17 found Quesnel over-represented for weeks and Williams Lake
the more important news. By headline count it was not:
since 10-21 the aired local stories named Williams Lake 30 times and Quesnel 15. Order was
the problem. Quesnel opened the roundup on 11-16 (its new mayor) and 11-17 (a court case),
and led that day's cold open and deep dive too (the pulp-mill curtailment). `home_places`
(Williams Lake, the CRD, SD27, Horsefly…) ranked the local block on the geographic day
only; on weekdays the sort fell to place-name counts and score, so a Quesnel story naming
two places beat a Williams Lake story naming one.

`_show_home_hits()` reads the geographic theme's `home_places` on every day, and the
local block sorts on it first, after the week-recall tag. It is an ordering rule, not an
exclusion: every local story still airs. The storyboard keeps the local stories in their
draft order ("Every close-to-home story stays first, in its listed order"), so the draft
order is the aired order. The deep dive and the Cariboo bar are unchanged.

Since 2026-11-26 one local story may move: the first listed still leads, and a local story on
the subject or topic of the stories after the local block goes last among the locals, so those
stories follow it directly (the producer's call on 11-24's note). Tuesday's roundup opened on
two mining stories, ran through the Clinton fire, pile burning and Remembrance Day, and only
then reached the theme block's mining stories; with the strike ruling last among the locals,
The Tyee, Brazil and Pakistan follow it. The same change makes the storyboard's Cariboo beat say
its link plainly, rest on a roundup story, an aired local story or the research where one bears
on it, and otherwise reason from how the story plays out in rural places to a likely benefit or
challenge here, never inventing a named person, business or event (the producer's comment: "it's
okay to infer a connection about rural use cases and hypothesize Cariboo benefits or
challenges"). About 120 more tokens on the batched Sonnet 5.5 storyboard, under $0.0001 a run.

## A B.C. story outlasts one from abroad when the budget cuts (2026-11-28)

The producer's note on 2026-11-26's episode, approved on 11-27: the budget cut the
Vancouver Sun's B.C. doctors pressing the Conservatives on rural health (p87) and The Tyee's
"Building Canada Strong Act Will Hit BC's Environment Hardest" (p93) as over the airtime
budget, while two Denmark stories, Brazil, Myanmar and California aired. The script told 13
of the 18: both Denmark stories and a Guardian tribute were listed and never told. The
overseas stories were in the theme block, which `_curate_roundup_pool` protects, and the B.C.
ones were tail stories, so the tail was cut first whatever its geography.

`_bc_before_abroad()` runs after the budget cut: each B.C. story the budget cut at
p`ROUNDUP_BC_KEEP_MIN_PCT` (80) or better takes the place of the weakest kept story from
outside Canada, strongest B.C. story first. The cut story's reason is "made room for a B.C.
story". A B.C. story is one whose headline says B.C., BC or British Columbia, or a local one.
A story is from outside Canada when it is not local, names no Canadian place, people or
province in its headline or summary (`_CANADA_RE`), and its host is not `.ca`. The local block
and the kicker are never cut, nor a story the router imported for today, and the theme blocks
keep `ROUNDUP_THEME_FLOOR`. A kept B.C. story sits after its subject-area mates, or airs as a
standalone when they were cut. Python only, no spend.

On 11-26 it would have kept both B.C. stories in place of the two weakest overseas ones; on
11-27 nothing qualified. Names, not a gazetteer: a story from abroad that names Ottawa or a
province reads as Canadian and is never cut, which is the safe side. Inuit is left off the
list because Greenland's news names them too. The headline test skips a B.C. outlet's story
that never says B.C. (a Fernie council story from My East Kootenay Now); a list of B.C.
outlets would catch it, and is the next step if one goes missing.


**Canada, not only B.C. (2026-12-29, the producer's call on that day's note).** A Working Lands
roundup aired 11 stories from foreign farm and trade outlets. Meanwhile the budget cut Canadian ones,
among them a Canadian Forest Industries story on a forestry court ruling (p92) and an NWT rare
earths valuation (p97). The swap covered only B.C. stories, and the theme floor held the foreign
theme stories. The swap now:
- keeps any cut Canadian story at p`ROUNDUP_BC_KEEP_MIN_PCT`+, B.C. ones first;
- lets a Canadian theme story take a foreign theme story's place (and slot) at the floor, which
  leaves the floor where it was. A non-theme Canadian story still cannot take the theme block
  under it.

The cut reason says "made room for a Canadian story" when the kept story isn't B.C. The limit is
the Canadian test (`_outside_canada`): it reads headline and summary names and `.ca` hosts, so a
Canadian outlet on a `.com` host whose headline names no place (RealAgriculture, The Northern
Miner) still reads as outside Canada. It wasn't replayed: the citations keep what aired, not the
night's whole pool.

**The closer's cut counts (2026-12-30, the first night on the swap).** A Straits Times story on a
Canadian Space Agency astronaut's spacewalk (p86) was kept by the swap in the first curation pass,
the one with spares. Then it became the second pass's only standalone, so it was its kicker. The
15 theme and 3 local stories filled the 18 slots, and it was cut as "no room left for the closing
story". That reason wasn't in `_BUDGET_CUT_REASONS`, so the swap skipped it. The roundup aired 15
theme stories from outside Canada, and the first pass's swap had cut a TechRadar story for nothing.
The closer's cut is now a budget cut. It happens only when the arc fills the segment, so the fit
swap, which only replaces tail stories, is unchanged.

## Sunday's focuses match their subject (2026-12-01, the producer's call on 11-29's note)

On 2026-11-29 Earth Systems & Climate Science matched two fossil stories, potatoes grown in lunar
soil and a story about resilient dirt, and nothing about climate, while eight climate stories sat in
the pool at p81-p92 (record ocean temperatures off B.C., El Niño's marine heat wave, 2 degrees for a
week, peatlands). The focus listed geology words and almost no climate ones. The same night Sky &
Cosmos counted phys.org's study of sinking African cities on the bare words "satellite" and "space
agency" (the data was ESA's), and the deep dive put a coastal-flood story beside two Euclid quasar
reports and BepiColombo.

The climate focus gains climate phrases (climate change, global warming, ocean temperature, ocean
heat, marine heat wave, heat wave, El Niño, sea level, sea ice, ice sheet, peatland, drought); "soil"
and "fossil" become confirming words (`~`, counted only beside a real keyword), and so do Sky &
Cosmos's "satellite" and "space agency". Measured on the 11-22 and 11-29 Sunday pools: the climate
focus went from 5 and 4 matches at the charter floor to 8 and 9, all climate or earth stories but
one weak farm-tech story (p74, raw 18) on "drought"; Sky & Cosmos lost the flood study and one
other story and kept 12 and 8 real space stories. `_focus_hits` (the cold open's naming count) reads
a confirming word as the word.

## A wide story moves only a short week (2026-12-01, the producer's call on 11-27 and 11-29)

Twice in three days a story many outlets carried took the day's focus. On 2026-11-27 the
Guardian's California king tides (12 outlets, raw 55) fit no Wild Spaces focus, so
`pick_focus_for_pool` dropped Recreation & Backcountry Access for the plain theme, which also
skipped the starved-week search; the king tides story then had one keyword hit and never reached
the deep dive, and the producer rated its Pacifica telling "no local hook". On 11-29 ESA's
BepiColombo at Mercury (14 outlets) fit Sky & Cosmos and took Sunday off Earth Systems & Climate
Science while eight climate stories sat in the pool, which the producer's note pointed out (the week's
own focus was climate).

A high-impact story now moves the day only when the week is short of its own stories, by
`pick_focus_for_cluster`'s starved test (`_focus_matches`: theme matches plus on-charter bonus
matches under `DEEP_DIVE_COUNT`), and only to a sibling it fits. A story that fits no focus never
moves the day: the week keeps its focus and the starved-week search (Cohere, then the sibling
cluster) runs as on any day. The story still competes in the roundup and the deep dive like any
other. On 11-29 this needs the climate keyword fix of the same day: before it, the climate focus's
four matches were fossils and soil.

## A theme story needs raw fit too (2026-12-01, the producer's call on 11-30's note)

On 2026-11-30 MacRumors' tool that makes a MacBook trackpad produce speech aired in the arts theme
block on one keyword hit ("an odd inclusion"). Its percentile on the arts charter was p86, its raw
fit 16 of 100: Monday's pool scored low on that charter, so a weak story ranked high, and
`_charter_demotes` read only the percentile on a topical day. A keyword hit now also needs raw
`THEME_BLOCK_MIN_RAW` (25, `HOLD_MIN_THEME_RAW`, the bar the focus code uses for bonus stories) to
count as on-theme on a topical day; the geographic day keeps its raw 12. Over the 11-23..11-30
feeds it would have moved 0 to 8 keyword stories a day out of the theme block, nearly all stray
matches (Denmark's Greenland pact at raw 12, a California pier at 4, a COP31 draft at 8). They
still compete in the tail. Unscored stories keep the keyword test.

## Log same-story similarity before trusting it (2026-12-01, the producer's call on 11-26's note)

On 2026-11-26 the Globe and Mail and Pique both reported the premier's order reversing the
province's Indigenous and climate commitments (p94, p97), yet the deep dive aired four unrelated
stories and the two reports went to the roundup. One headline named Doerkson, the other "the
premier", so no headline-word test pairs them, and every looser Python test measured over six days
of feeds paired unrelated stories most days. A false pair tells the hosts to tell two stories as
one, which is worse than missing a pair.

The clustering pass already embeds every feed article with Cohere for same-story suppression
(`cluster_articles`, merging at `EMBED_CLUSTER_THRESHOLD` 0.85), so it now keeps those vectors
(`cohere_enrichment._vectors`, `similar_pairs`). The Cariboo bar logs the closest
`SAME_STORY_LOG_PAIRS` (5) pairs among its candidates and second-report offers
(`_log_same_story_pairs`, "🔗 Same-story similarity" in the job log). It changes nothing that airs
and makes no new Cohere call. After a week of logs, the cutoff that separates real second reports
from neighbouring stories gets set from them; until then nothing reads the score.

**The cutoff, 0.70 (2026-12-23, the producer's call: option (c) on 12-18's note).** Over the
lines logged 2026-12-01 to 12-23, every pair at 0.70 or over was one story told by two outlets:
- the federal-provincial inquiry, 0.87;
- the attorney general's directives, 0.86, 0.75 and 0.74;
- Indigenous youth at COP31, 0.76;
- the senators protest, 0.71.

The closest pair that was not one story was 0.68 (two stories on one bill), then 0.60 (one outlet's series on trust) and 0.57 (two posts on one blog). Precision is what counts here: a false pair is worse than a missed one, so 0.70 sits above every logged neighbour, and it misses one likely pair at 0.54 (two reports of one metal 3D printer).

`SAME_STORY_MIN_SIMILARITY` is now read in three places:
- **The Cariboo bar's check** (`pick_cariboo_deep_dive`): a report the pick names passes on a shared headline word **or** on its vectors.
- **Reports the pick missed:** a candidate or offered report that close to the lead is added, closest first.
- **Bonus offers** (`_second_report_candidates`): a bonus story that close to a local candidate is offered before the headline-word ones.

What it cannot do: on the focus-moved days that 12-18's note was about, no lead had a report even by meaning (closest logged pairs 0.57 on 12-09, 0.54 on 12-16, 0.44 on 12-18). A deep dive still takes four separate matches when the pool holds no second report. No new API call.

## The review header names the focus the run used (2026-12-02, the producer's call on 12-01's note)

The producer's 2026-12-01 note asked how the deep dive covered the Tourism focus. It didn't: the
pool had one tourism story, Cohere scored every candidate under 0.02 against the focus, and the run
moved to Agriculture & Ranching (9 matches). #591 had put the focus the run used on review.html's
Episode card, but the review article's header, the line the producer reads in the feed, still
printed the calendar's "Focus: Tourism & the Outdoor Economy (week 4 of 4)". `focus_meta` now
reads the citations' `episode.focus` for that line: "Focus: Agriculture & Ranching (moved from
Tourism & the Outdoor Economy, week 4 of 4)", "Focus: none, the plain theme ran (... was due)"
when the run used no focus, and the calendar's line on nights recorded before the citations
carried a focus.

## Repair day's theme stories need the DIYer band (2026-12-03, the producer's call on 12-02's note)

The producer's 2026-12-02 note found the roundup pitched over a home DIYer's head. The theme block carried
amateur-radio firmware for a pocket computer (raw 52), an EEVblog oscilloscope teardown (45), laser
repair of aircraft landing gear (48) and an OctoPrint plugin (58). Upstream's Wednesday charter puts
specialist hardware in its 30-54 band and "a capable DIYer can follow it" at 55-79, but the pool had
2 stories at 80+ and 14 at 55-79, so raw 45 sat at p92. `THEME_BLOCK_MIN_RAW_BY_THEME` gives Repair
day a theme-block floor of raw 55; the specialists join the tail and compete there. On 12-02 that
left about 16 stories for 13 theme slots, so a weak night's theme block is thinner. It is keyed by
the feed's theme name: the feed's "Repair Culture & Practical Tech" replaces themes.json's
"Gear, Gadgets & Practical Tech" on Wednesdays, so `_theme_info` finds no entry there. The other half
of the call went upstream (feed discovery looks for household and small-engine repair feeds,
super-rss-feed), and the script prompt now asks for technical stories in plain language
(editorial-voice).

## Wednesday's own theme entry carries the feed's name (2026-12-04, the producer's call)

Since upstream renamed Wednesday to Repair Culture & Practical Tech, the feed's name replaced the
show's on that day, and themes.json's "Gear, Gadgets & Practical Tech" entry matched nothing:
`_theme_info` found no keywords, source boosts or lens, so Wednesday ran on its name words alone
("repair", "culture", "practical", "tech"), and the weekly script review judged it against the old
gadget theme. The entry now carries the feed's name, repair vocabulary in place of the gadget list
(right to repair, teardown, spare parts, small engine, chainsaw, appliance repair, woodworking...),
repair outlets as source boosts, and a lens for a handy rural household. On 12-02's pool it adds a
keyword hit to Popular Woodworking (raw 58) and to two specialist stories the Repair-day raw floor
(55) keeps out of the theme block anyway. config/ambient.json's key moved too; its
`ambient-gadgets.mp3` was never in `ambient/`, so Wednesday still uses the interval music.

## Two focus stories centre the deep dive (2026-12-08, the producer's call on 12-07's note)

A focus centred the deep dive only with `DEEP_DIVE_COUNT` (4) matching stories at the charter
floor. On 2026-12-07 Books, Libraries & Podcasting matched 2, the run logged `focus_fallback`, and
the plain theme ranking picked the deep dive. The producer agreed the minimum could come down and
chose 2. `FOCUS_MIN_MATCHES` (2) matching stories at the charter floor now centre it, and the theme
ranking (keyword matches first, then the rest, in feed order) fills the deep dive to
`DEEP_DIVE_COUNT`. The starved test (fewer than `DEEP_DIVE_COUNT` of
the week's own matches, in both pickers) is unchanged, and so is cluster borrowing
(`pick_focus_for_cluster`: a sibling needs `DEEP_DIVE_COUNT` matches and must beat the week's own). A
week with two or three matches of its own now keeps its focus instead of falling back, unless a
sibling reaches four and beats it, or a high-impact story moves it (`pick_focus_for_pool`, which
needs no sibling count). No API change.

## A thin focus gives the deep dive to a clearly stronger thread (2026-12-23, the producer's call on 12-21's note)

On 2026-12-21 Film & Screen had 2 theme matches and 2 on-charter bonus ones, so it kept the
day, and the deep dive took four separate film stories. An archiving thread at the 92nd-98th
percentile aired in the roundup instead: a looted photo archive, the Mosul cultural museum, a
repatriation story. No Visual Arts & Heritage keyword named any of them, so the keyword sibling
search never saw it. Focus fit (`focus_fit_shadow`, shadow-only until now) did: that thread's
top four averaged 0.339 under Visual Arts & Heritage, against Film's 0.288. The producer approved
the switch phase, built for this case first.

`_focus_fit_switch` now runs inside `pick_focus_for_cluster` when the week's focus is short of
`DEEP_DIVE_COUNT` of its own theme matches: keeping the day on its bonus stories, or, with no
keyword sibling, on whatever it has left, including a focus that would fall back to the plain
theme (the producer extended it to the fallback the same day). Over the on-charter pool,
each focus's strength is the mean of its top `DEEP_DIVE_COUNT` cosines. A sibling at or over
`FOCUS_FIT_SWITCH_RATIO` (1.15) times the week's own takes the day, unless its lens sits within
`FOCUS_FIT_REPEAT_MAX` (0.5) of a deep-dive question from the past 14 days (the design's no-repeat
veto). Its top stories are tagged `_focus_semantic`, which deep-dive selection already counts and
ranks as focus matches, with no second rerank. The fit now runs before the pickers.

Both numbers are first guesses from the 13 logged nights (12-09 to 12-23), to be refit once phase
2's upstream scores exist:
- **The ratio** fires on 12-21 (1.18) and, on the fallback, 12-17: Language & Culture matched 1, and Guardians & Stewardship's thread is 1.39 times its own. 12-20's Sky & Cosmos against Living World is 1.14.
- **The veto, 0.5,** catches 11 of the 16 nights where a focus's lens met its own past deep dive (0.41-0.65), and 2 of the others (0.53, 0.54).
- **On 12-14** it vetoes Visual Arts & Heritage, which led 11-30, and Small-Town Journalism keeps the day.

What is untouched:
- A focus with its own four theme matches.
- A focus moved by keywords or by a high-impact story.
- A week its own category feed fills.
- A fallback with no clearly stronger sibling, which keeps the plain theme. On 12-10 Economic Development was vetoed and Guardians & Stewardship was 1.11 times its own, so Governance kept the plain ranking.

No new API call: the vectors and the one Embed call were already paid for.

## Every on-air claim is checked against its source (2026-12-24, the producer's request)

Source fidelity was the weakest grade: 3 on 13 of the first 20 graded nights, 4 on the other 7. Three
things came out of looking at why:

- **The grader can't see sources.** `grade_episode` gets the script alone, so the dimension scores how
  attributed a claim sounds. Better sourcing may never move it.
- **The fact-check left the roundup out.** Its prompt covers the deep dive plus three roundup exceptions.
- **It saw less than the writer.** Titles and 300-character summaries, against up to 1,200 characters of
  each story in the script prompt, so a true claim from the body could be softened as invented.

What changed: Kagi Extract reads every final roundup story's page, in parallel after the first
(`KAGI_EXTRACT_CALL_LIMIT` 10 to 24); the fact-check gets the writer's text; and `script/claim-check` runs
after the roundup-order repair and before the cold open. `claim_check.py` matches in Python and one Haiku
call judges the misses.

The matcher was tried on 12-24's aired script with only the upstream excerpts as sources (about 1,400
characters a story): 236 claims, 190 matched, 31 sentences left for the model, a 35K-character prompt. It
showed two false alarms now handled: a place against its adjective ("Western Australia" / "Western
Australian"), and callbacks ("we had the $6.5 billion figure on the 15th"), whose source is a past script.
A callback sentence may match the past week's scripts; no other sentence may, or an old error would vouch
for itself.

**The score is separate.** The producer chose a claim score beside the grade over giving the grader the
sources, which would have restarted the 20-night series. Score = claims matched or cleared, over claims
checked, as written (before any repair).

**What it can't catch:** a wrong paraphrase whose names and numbers are right ("dismissed" for "adjourned").

**Still to learn from live nights:** how often Haiku cuts something true, and whether `CLAIM_CUT_MAX` (8)
is right; it is a first guess. Don't overlap this with the Sonnet 5.6 polish trial (operations.md), which
is judged on source fidelity too.

## The every-story Extract pass skips pages the free fetch read (2026-12-30)

Since 12-24 the second Kagi Extract pass read every final roundup story's page for the claim check: 18-20 pages a night where 5 had been usual. About 14 a night came back "read" but not "used": no longer than the body the story already held, because the free fetch had read the same page. That fetch kept only 2,000 characters as the body and threw the rest away. It now keeps the page's prose to `CLAIM_SOURCE_CHARS` as `_page_text`, and the every-story pass skips a story whose free prose reaches `KAGI_SKIP_FREE_PROSE_CHARS` (1,500): the claim check reads the same page either way. The thin-story pass and Kagi News clusters (never free-fetched) are unchanged. A claim fix credits Kagi only when Kagi's own page was there (`_page_via_kagi`), not any `_page_text`. Pages whose upstream excerpt came from super-rss-feed's own Extract are not skipped: the feed doesn't mark them, and the excerpt is cut at 2,000 characters.

## Spares wait for a slot, and an outlet that always refuses Kagi is not asked (2026-12-31)

On 2026-12-31 two New York Times stories were refused by Kagi Extract, searched on Brave, then cut for airtime. The producer asked for both kinds of waste to stop.

**Spares.** The roundup was curated to the cut plus `ROUNDUP_BACKFILL_SPARES` (5), every thin story in it was researched, and only then was it cut to size. In December 2026 that spent 39 of 255 Extract pages and 11 of 41 title searches on stories no episode carried. `_research_roundup_cut` now cuts first and researches only the stories holding a slot. One with no retrievable detail leaves the pool and the cut is made again, so the spare that takes its slot is researched before it airs. It stops when every story in the cut has been researched, so an aired story is never thinner than before. The free page fetch and the feed's excerpt still cover the spares, because the cut reads bodies for theme words; what a spare loses is the chance to climb into the cut on text that was bought for it.

**Refusing outlets.** From 11-18 to 12-31, nytimes.com refused Kagi 24 times and theatlantic.com 11, and neither was ever read. aptnnews.ca was refused about as often as it was read. `_kagi_refusing_hosts` counts per host (the NYT arrives as several feeds) over the stored research logs: `KAGI_REFUSED_MIN` (3) refusals and no page read in `KAGI_REFUSED_WINDOW_DAYS` (30) means the outlet isn't asked. No state file, and the way back is built in: a skipped page logs no row, so the old refusals leave the window and the outlet gets a few pages to prove itself about once a month. Replayed over December this skips 20 pages, none of which had been read; a 14-day window skips 12. Extract rows now carry `host`; for older rows it comes from the story's link in the same file, and a story with no link there is not counted.

A skipped story goes where a refusal already sent it, the Brave title search, so this adds no searches. Kagi's price page ($4/1000 pages) and docs don't say whether a refused page is billed, so the second change may save only the wait. The run log counts both (`_LOOKUPS_SKIPPED`, "Lookups skipped").

## A borrowed focus never repeats the fortnight's deep dive (2026-12-29, the producer's call on that day's note)

On 2026-12-29 a 30-outlet story on Chile's Mapocho pollution moved a Tourism & the Outdoor
Economy week to Mining & Energy (`pick_focus_for_pool`). The deep dive aired Chile, Brazil and US
rare earths stories, and Mining & Energy had led the deep dive a week earlier, on 12-22: its lens
sat 0.58 from that question. The producer had approved on 12-08 that the no-repeat veto covers a
high-impact move, but #688 built it only inside the thin-focus switch.

`_repeats_recent_deep_dive` now vetoes a borrowed sibling in both other borrowing paths:
- **The high-impact move** skips to the next sibling the story hits, and with none left the week
  keeps its focus.
- **`pick_focus_for_cluster`'s keyword sibling search** never borrows such a sibling, so the starved
  search that follows a vetoed move cannot hand the day to it either.

The calendar's own focus is never vetoed, and with no fit record (Cohere off) nothing changes.
`FOCUS_FIT_REPEAT_MAX` stays 0.5. Replayed over the 8 nights since 12-09 the focus moved, it
vetoes 3: Maker & Repair on 12-09 and 12-16 (borrowed on consecutive Wednesdays, 0.52 and 0.59)
and Mining & Energy on 12-29. On each, the thin-focus switch finds a clearly stronger,
non-repeating thread: Homestead & Off-Grid (1.27 and 1.16 times the week's own), and Agriculture
& Ranching (1.46). Not built: requiring a high-impact story to be Canadian before it moves the
day, offered as an option in the same proposal.

## The deep dive's fill is related or on-charter (2026-12-30, proposal)

Once the focus (or the strong keyword matches) had placed its stories, the rest of the deep
dive was padded to `DEEP_DIVE_COUNT` straight from the theme ranking, zero-keyword stories and
stories under the charter floor included. `_fills_deep_dive` now admits a fill story only when it
is the same story or subject as one already in (`_same_story_by_meaning`, `_shares_subject`) or a
keyword match at the charter floor (`_clears_charter_floor`); the rest stay in the roundup pool.
The focus head and the Cariboo bar are unchanged. 2026-12-30 itself (a Pentagon printer ban beside
three hobby builds the script never used) was all focus matches, so this rule alone would not have
changed it: requiring every row to share the lead's subject would have dropped 147 of the 149
non-lead rows of 2026-11-01..12-30, 112 of which aired. Fewer rows lean on the research findings
for `select_review_model`'s <3-source test: since 11-18 a deep dive cut by two rows never fell
under 3, one cut to a single row would have on 3 of 43 nights.

## The claim check reads the research first and says why a claim was left (2026-12-30, proposal)

The judge's background was cut at 8000 characters with the fact-resolution answers ahead of the
deep dive's research; it is now research first, cut at 24000 (`CLAIM_EXTRA_CHARS`). Each claim
left unsupported carries a reason code (`claim_check.LEFT_REASONS`: no verdict, rejected fix, lead
sentence, cut limit, sentence already changed), counted in `claims.left_reasons` and in
`grades.jsonl`, never with its text. A roundup fix may use only its own story's sources: the
neighbours the judge is shown to spot a misplaced turn no longer support a rewrite.

## A link that aired never airs again (2026-12-29, the producer's call on 12-28's note)

On 2026-12-28 the roundup aired a Quesnel gas station's fine for a fuel leak from the same Pique link it had aired on 12-12. The story had also aired on 12-12 from a second outlet and on 12-17 from a third. The exact-link check in `deduplicate_articles` read only `load_recent_citations`' 8 days, and the upstream pool was still carrying the article 17 days after it was published. On the morning of 12-30, Sunday's live feed still carried that link and a 12-04 one.

- `load_aired_urls` reads every past citations file, and `deduplicate_articles` skips any link the roundup or the deep dive aired, at any age. It is local reads only, with no API call. Over the 336 stored episodes, 33 links had aired twice more than 8 days apart, 9 of them in December.
- Inside the 8-day window, every cited link is still covered, as before. Past it, a row the script never told (`discussed` false) did not air, so its link may return. Older rows without the flag count as aired.
- Saturday's week recall reads the feed's copies from before dedup, so it is unchanged.
- Story-level repeats past 8 days (the same story from another outlet's link) are a separate question for the producer.

## A left claim's text is kept, privately (2026-12-29, the producer's call on merge #691)

The claim check leaves a claim on air when it can neither cut nor rewrite it: 1 on 12-25, 1 on 12-27 and 3 on 12-28. Its text is never written down, because the citations, the review and the run log are public, and an unsupported claim about a person must not outlive its removal there. That left no way to tell a real error from a source the check never saw.

- `check_claims` keeps each left claim's sentence, its unsupported claims (kind and text), its story and its `left_reasons` code (`_left_claim_rows`, from `apply_verdicts`' rows). These go into `_CLAIMS_LEFT_STATE`, never into the public counts.
- `record_left_claims` writes them to curator-data's `podcasts/claims_left.json`, keyed by episode date. A re-run replaces its own date, and nights older than 90 days drop off. It writes only under `CURATOR_DATA_DIR`: when that is unset, the private path resolves into this public repo.
- The run log prints the count only.
- The nightly's curator-data commit (the email queue's step) stages the file. The file is git-ignored here, and a test holds both.
- A night whose verdicts never came back records nothing: unjudged, every text miss reads as left, and most of those are fine.

## A same-story repeat that adds nothing is dropped (2026-12-30, the producer's call on 12-28's note)

The producer counted the Lhtako Gas fine on air at least five times, and the scripts agree:
- the 12-12 roundup told it from Pique and My Cariboo Now;
- on 12-17 the Williams Lake Tribune's report opened the cold open, the roundup and a deep-dive callback;
- on 12-28 Pique's link aired again.

#710 stops the 12-28 repeat (same link). The 12-17 one came under a new link, and the check meant to frame it as an update ("we covered this on the 12th") found nothing: `🔄 Evolving stories: 0`, as it had on every night read.

That check (`detect_evolving_stories`) compares Cohere embeddings at `EMBED_DEDUP_THRESHOLD` (0.88), a number never fitted, and it embedded the past side as a bare title, because `load_recent_citations` dropped the summary. The Cariboo bar's same-story cutoff, fitted from three weeks of logs, is 0.70.

- **Both sides now embed "title summary"**, the way the producer's reader app clusters stories. Past rows carry `summary` and `discussed`, and a match carries `original_url`, `original_summary` and `original_discussed`.
- **The night's 8 closest new-to-past pairs are logged**, matched or not (`_log_closest_past`). The cutoff gets refit from those lines, the way `SAME_STORY_MIN_SIMILARITY` was, and the window widens from 8 days to 30 then. Both wait on about a week of lines.
- **`drop_stale_repeats` runs after every `deduplicate_articles`.** For a match whose past story aired, it reads that episode's telling: the turn the title matches, up to the next story or section. It drops the new report when every figure, date, name and quote in its headline, summary and excerpt is in that telling or the past story's headline and summary. With anything new, or nothing checkable, the report stays and airs as an update.
- **Replayed on the case:** 12-17's Tribune report stays, since it adds that the station is First Nation-owned and the order date. 12-28's Pique copy, arriving under another link, is dropped. It is local reads only, with no API call. Saturday's week recall reads the feed's copies from before dedup, so it is unchanged.

**The reader's clusters were looked at and not used live.** The reader app (`cariboo-signals-reader`) clusters the same super-rss-feed items, by URL, with local MiniLM embeddings at 0.70, but only inside a 48-hour window. 12-12's and 12-17's reports were three days apart, so it would not have joined them. It also runs on the homelab behind Tailscale, and it pushes to curator-data at 3 AM, after the 1:05 run. What was borrowed is its method: symmetric "title summary" texts and a cutoff fitted from evidence.

## Grim headlines go before the plan (2026-12-31, the producer's call)

On 2026-12-31 the storyboard planned a Quesnel jailing, the Jared Lowndes inquest and an avalanche
death, and the script told none of them. The likeliest cause is the writer's BAD NEWS POLICY, which
the storyboard never saw; no log line confirms it. The bridges around them led nowhere.

`apply_bad_news_filter` already runs before curation, where a dropped story's slot goes to the next in
line, but its phrases missed all three headlines. 25 were added, chosen from what the writer left out. Over the
year's stored citations (8,204 listed stories) the new phrases catch 27 more: the script had told 3 of
them, all by June, and none of the 19 since July. "Died after" and "dead after" were left out: they caught a GPS-jamming story
the show told and "Indian Democracy Isn't Dead After All".

- **Saturday's exemption no longer counts place names.** A story scoring 3 theme points is kept, and on
  the local day "Williams Lake" and "Prince George" alone made 4.
- **The storyboard carries the policy too**, for a headline the list misses: it still lists the story,
  but rests no thread, closer or hand-off on it.
- An inquest whose headline scores as the day's own theme is still kept, as before.
- Crime is filtered upstream first (`super-rss-feed` → `excluded_content`). "Behind bars" is missing
  there; here it is only the last gate.

## An outlet credited by name matches its domain (2026-12-31)

The night's one left claim (`script/claim-check`, the roadmap item seen on 3 nights) was read in the new private log (`claims_left.json`). It was a roundup sentence crediting the Lethbridge Herald with two other outlets for the story. The story's outlet arrived as `lethbridgeherald.com`, so the story's evidence held the single word `lethbridgeherald` and no `lethbridge` or `herald`. The two other outlets matched through the Kagi cluster's text, the judge's rewrite was refused (`fix_rejected`), and a correct credit aired counted as unsupported.

`Evidence.supports` now accepts a name whose words, run together with or without a leading "the", are one word of the source: `lethbridgeherald.com`, `straitstimes.com`, `thetyee.ca`. A single word needs more than three letters. A different outlet ("Calgary Herald") still misses.

Across November and December the hosts credited a domain-only outlet by name on 15 nights (The Guardian, Dagens Lantbruk, Global News, Farm Progress and others). Each credit went to the judge as unsupported, where it could be cleared, cut or left. It is local Python only, with fewer claims sent to the judge.

## A rank said in full matches its abbreviation (2027-01-01)

The first night on #721 still left one claim. The private log showed it was a deep-dive sentence quoting a Canadian Forces general by his full rank ("Major General …") about the Wainwright training-range fire. The Wildfire Today source writes "Maj. Gen. …". The evidence held `maj` and `gen`, so the words `major` and `general` never matched, the judge's rewrite was refused (`fix_rejected`), and a correct name aired counted as unsupported. This is the same family as the domain credit the night before: a name the source writes another way.

Police ranks were already dropped from a name's words (`_NOT_A_NAME`). Military and civil ranks and titles are kept instead, so a wrong rank still fails. `Evidence._has_word` now accepts the source's abbreviation of a word the hosts said in full (`_ABBREVIATED`: major/maj, general/gen, lieutenant/lt, colonel/col, captain/capt and others). "Colonel" with the same name still misses.

Over November, December and January 1, 10 scripts said a full rank or title before a name (Senator, Governor, Superintendent, Professor, Lieutenant, Major). It is local Python only, with fewer claims sent to the judge.

## A story that fits another day far better waits for it (2027-01-01)

The 12-31 Indigenous Lands episode felt thin, and the week's best Indigenous stories had aired on other days: a First Nation's court challenge over a mine decision in the outdoor roundup on 12-25, an Indigenous health-access story as the science deep dive on 12-27. The holding router moved a story only on keyword hits, and kept anything scoring raw 25 on today's charter, so neither could move. The feed now carries each story's raw fit for every day (`_theme_scores_raw`, super-rss-feed's `theme_raw_by_day`), and the producer approved the rule on 2027-01-01: a non-local story that scores 60 or more on an upcoming topical day's charter, and at least twice today's fit, is held for that day (`_better_day`), within `HOLD_MAX_DAYS` and the pool-size guard. An urgent one still airs today with a callback, and the geographic day keeps the keyword rule.

The replay read upstream's theme-score cache, which keeps about a week of complete scores (69 of December's 614 aired rows). In that week 4 stories would have moved: those two to Thursday (84 and 72 there against 38 and 12), a wildfire feature from Thursday's deep dive to Friday's (60 against 22), and a small-farm crop story from the outdoor day to Working Lands (70 against 35). The Indigenous Lands day's aired stories had a median raw fit of 10 on its own charter that week.

A held story lands on its day with no charter score, so it reaches the theme blocks only by keyword. A story held for its charter fit (`charter_fit` on the holding entry) now lands with the feed's raw fit for that day and a percentile ranked against that day's pool, so the charter rules apply to it like any other story. A story held on keywords still lands unscored: giving it the same score would let the charter demote it, which the approval did not cover.
