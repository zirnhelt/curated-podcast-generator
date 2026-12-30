---
paths:
  - "podcast_generator.py"
  - "tests/test_podcast_generator.py"
  - "weekly_anchor.py"
  - "native_land.py"
  - "email_ingest.py"
  - "standing_notes.py"
  - "tests/test_ai_tells.py"
  - "tests/test_native_land.py"
  - "tests/test_email_ingest.py"
  - "tests/test_standing_notes.py"
  - "config/prompts.json"
  - "config/ai_tells.json"
  - "config/hosts.json"
  - "config/weekly_anchors.json"
  - "config/indigenous_nations.json"
  - "config/standing_notes.txt"
---
<!-- Moved verbatim from CLAUDE.md on 2026-11-02. Claude Code loads this file when a
     matching path is read or edited. Keep each rule to one or two lines; the story goes
     in docs/decisions/. -->

### Editorial voice — see [docs/decisions/editorial-voice.md](../../docs/decisions/editorial-voice.md)

**Weekly anchor** (`weekly_anchor.py`) — since 2026-W52, two parts. The **lens** (`config/weekly_anchors.json` → `lenses`) is a way of looking every deep dive applies to its own material; the **running case** is a dated status beat in the News Roundup. One thing doing both forced a pulp mill into a science deep dive (2026-12-20).
- The lens is a pure function of the ISO week (`lens_for_week`, from `LENS_EPOCH`): no state, no API call. Reordering `lenses` changes which week gets which. It goes to the storyboard and the script; a day whose material gives it nothing leaves it out, and it never pulls in another story.
- The case is pinned in `weekly_anchor_state.json` on the week's first run; every later run reads it back. It never frames the deep dive and never selects.
- **The producer can pick next week's case and lens** (`week_pin`, `config/weekly_anchors.json` → `pins`): the roadmap fixer floats `weekly_anchor.py --candidates 3` on the Proposals tab on Friday (Saturday as the backup) and commits the approved pin; an ineligible pin `degrade()`s and the automatic pick stands; no pin, no change (2026-12-20).
- The status beat airs only when the case has coverage not yet aired (`status_aired`, keyed by air date so a same-day re-run sees the same beat), at most `STATUS_MAX_SOURCES` (2), right after the CLOSE TO HOME stories, never after the kicker. `record_case_status` marks a beat the script named and any of today's stories on the case.
- Cases are built from the last `DIGEST_WEEKS` (8) weeks of citations (`citation_digest`, `top_up_pool`): the model names stories by index and the sources are copied from the digest, never model-written. Only an entry with sources is eligible.
- No repetition by `subject` or by a shared source URL; a case is stale 8 weeks after its newest source or 6 weeks in the pool.
- `_pick` ranks local cases (a source names a `local_places` entry) first, then the freshest; model order is not a ranking. Sources refresh from newer discussed citations on the subject (`_matches_case`) at pick time and on every later run that week: the case's own sources stay, at most `CASE_REFRESH_EXTRA` (2) join, never another case's URL, and the additions enter the no-repeat ledger.
- A source's `date` is the outlet's publication date or empty, never the episode date (that's `cited`); the beat credits `date` to the outlet. Never a present-tense "still open" from an aged source.

**Naming a nation.** The three house nations describe the Cariboo and nowhere else. Name a nation only for its own territory, and only when a source names it. **Naming the wrong people is worse than naming none.**
- `script/territory-check` (`native_land.py`) only ever disconfirms. A crowd-sourced map may remove a claim; it must never supply one.
- **Detection is whole words, places are whole phrases, and only an unambiguous BC place can disconfirm.** The geocoder is asked for Canada only (`countryCode`), an initialism is never a place, nor is a titled person or a name a title introduced elsewhere in the script (`_title_at`, `_territory_person_names`, unless it ends on a geographic word: "Chief Lake"; 2026-12-24), and a lookup that could not be asked is never cached (2026-12-10). A name in `place_aliases` (Chilcotin, Okanagan, Thompson…) names the people only with a suffix ("Nation", "people"); "Cariboo-Chilcotin" names no one. `podcasts/native_land_cache.json` rides the script commit.
- The land acknowledgment is exempt by construction (`local_places`).
- `NATIVE_LAND_API_KEY` is a secret; degradation rows record only the exception type.

**AI tells** (`config/ai_tells.json`, `podcasts/phrase_ledger.json`).
- A new pattern family goes in `soft_patterns` unless the extra Opus escalation is intended and costed.
- **Never use a burned phrase in prompt prose** (a test enforces it). The model copies its instructions' register.
- The phrase ledger burns spiking adverbs only; multi-word tics go in `hard_banned` by hand.
- The burned-phrases block goes into the dynamic user prompt, never the cached system prompt.
- `script/tell-scrub` runs after the cold open.
- **The cold open gets no example greeting or closer**; it gets only the past week's closing words (`COLD_OPEN_CLOSER_WORDS`) as ones not to reuse (`_format_recent_cold_opens`, each once), never a past sentence or opening: the model copied listed sentences (2026-12-06) and listed opening words (2026-12-09). The retry names only what the teaser itself said, including its taken first words ("start with other words", 2026-12-22), and steers to one detail from today's stories, not a list, in 45-70 words (2026-12-15). Its greeting is one short sentence with something real in it; a teaser that repeats a past-week greeting (whole, or its first `COLD_OPEN_GREETING_WORDS` words) gets one more try (`_repeated_greeting`), at any length (2026-12-18), and still repeating it `degrade()`s `script/cold-open-greeting` (2026-12-01). A first draft over `COLD_OPEN_RETRY_ABOVE_WORDS` (75) gets one shorter try, which airs only if it fits `COLD_OPEN_MAX_WORDS` and is no longer; else the first draft airs (2026-12-16).
- **Storyboard before script** (`storyboard_script`): one structured call plans the roundup's airing order and each story's point and bridge ("clean pivot" when nothing is shared) and the deep dive's question, stances and beats, each saying why the next follows. It moves same-subject and same-topic stories together (a topic is grouped, never folded) and folds same-story reports into one (`merge_with`, `_merged_into`); `_locals_first` moves a non-local story the plan put among the locals behind them (in the plan, so the prompt block agrees; changed bridges become clean pivots), `apply_storyboard_order` relabels a moved story to the block it lands in, and airs the draft order on an invalid plan. A kicker on an earlier story's subject is moved beside it in code (`kicker_repeats`, `_unbookend_kicker`): the prompt alone let it close the show. Any other story on an earlier story's subject (`_shares_subject`) is moved up beside it in code too (`_subjects_together`), never into the local block: a local twin's follows the local block (2026-12-11, the producer's call on 12-10's note). The flow line counts folded reports that aired with their lead (`folds kept`), shown on the review page. Local stories keep their listed order, the first one leading, except that a local story on the subject of the stories after the local block closes it so they follow directly. The Cariboo beat says its link plainly: sourced where the material allows, else a likely rural benefit or challenge, never an invented person, business or event. It rides in the dynamic prompt, never the cached one, with the deep dive's research block up to `STORYBOARD_RESEARCH_CHARS` (2026-12-30); a missing or partial plan `degrade()`s and the script runs unplanned. The polish gets the deep dive's question and beat chain only (`_storyboard_polish_addendum`), never the full plan.
- **A planned pushback rests on a fact in the material, never on what it leaves out** (the storyboard's pushback rule): on 2026-11-09 Casey's every pushback was a gap in a one-source notice, polish cut the lines, and he argued from nothing.
- **The hosts may agree.** Where the material doesn't divide them, a beat's pushback is `none` and the next beat builds on it; no prompt asks for a disagreement the material doesn't hold (the producer heard a forced debate, 2026-11-17/18). **A roundup reaction rests on something the story says**: no aside about costs or upkeep the story doesn't raise.
- **The storyboard sees the week so far** (`week_so_far_block`, `config/prompts.json` → `storyboard_week_so_far`): the last `WEEK_SO_FAR_DAYS` (6) days' deep-dive questions and landings, read from their citations JSON, today's lens marked THIS WEEK (days before 2026-W52 are keyed by their case). It moves the week's question on or picks up an open landing when today's material adds a fact; an earlier lens's days give open ends only, never this week's thread; it never re-asks one. A callback is allowed, never required. Dynamic prompt only.
- **The script is checked against its storyboard** (`storyboard_flow_line`): roundup pairs aired in the plan's order, named bridges, planned beats aired (`STORYBOARD_BEAT_AIRED_OVERLAP`). Drift is the `storyboard-drift` signal; a clean pivot is never a defect, so named bridges are shown, not flagged. The review page renders the plan (`render_plan`) and the producer's card carries a whole-episode "Flow" thumb. The review also has Haiku read the plan beside the aired script (`judge_storyboard_fidelity`, `storyboard_fidelity` prompt): question, stances, each beat aired/changed/dropped, landing, additions. Shown on the page and as one line in the article; it is judgement, so never a signal. The page also draws it: `storyboard_aired` (citations) feeds the plan-vs-aired diagram, and each night's graded cells (`adherence_cells`) ride in `reviews/index.json` for the 14-night heatmap; both page-only, never signals.
- **The deep dive stays concrete to its landing** (storyboard `landing`, both polishes' CONCRETE TO THE LANDING): the last third names people, places, figures or cases from the material, and the landing is something from the stories, never a hypothetical (2026-12-08, the producer's call on 12-05's note).
- **The two polish prompts share their rules line for line** (a test enforces it); change both or neither.
- **Already aired** (`config/prompts.json` → `aired_ledger`): the past week's Roundup and Deep Dive lines that today's material restates go into the dynamic prompt, and the draft's repeats go to polish. Python matching, never whole past scripts in the prompt. A candidate's name is never a repeat. The polish gets the research half of the ledger too: it is told to weave in findings the draft left out, and a polish that adds repeats `degrade()`s (`script/aired-check`).
- **A roundup story in the deep dive gets a callback, never a retelling.** `find_roundup_echoes` (same `_echoes` matcher) hands the draft's deep dive lines that restate the roundup to both polishes (`roundup_echo_template`); echoes left after polish get one sentence-only Haiku rewrite (`repair_roundup_echoes`, kept only when the count drops), and more than `ROUNDUP_ECHO_SLACK` after that `degrade()`s `script/roundup-echo` (2026-12-30). Rule (u) asks for "we mentioned up top", not "state the fact itself".
- **TIME OF DAY:** listeners hear the show in the morning. Never "tonight's episode".
- **A letter or opinion piece names its writer** (`_writer_tag`, a `[WRITER: …]` tag on the story in both script prompts): the page's byline from its meta tags, else its structured data (`_extract_author_from_html`; "none" is not a name), fetched free when the feed carried none, and never a title or role the source doesn't give (2026-12-08).
- **A roundup story gives its point before its hook** (storyboard `point`, both script prompts' POINT BEFORE HOOK): when a headline asks a question, the piece's answer comes before the event that prompted it, and the reaction rests on it (2026-12-08, the producer's call on 12-07's note).
- **A story's outlet is credited inside the telling** (both script prompts' CREDIT INSIDE THE TELLING): never a sign-off sentence; the fixed sign-off forms are `hard_banned` (scrubbed), and a bare "<outlet> reports." is counted as `outlet_signoff` (2026-12-09, the producer's call on 12-08's note).
- **Technical stories are told in plain language** (roundup and deep dive rules in the script prompt): what the thing does and what it changes for someone who fixes their own gear first, then the detail; a technical term gets a few plain words the first time (the producer, 2026-12-03).

**Host voice cards** (`hosts.json` → `voice_style`): style and perspective from a real writer's prose, rendered under each host's SPEECH rules. Never personal traits, civic positions, examples, or the source's own phrasing; a test runs every line through the tell lists. The rest of a card (bio, questions, debate style) uses no burned phrase either: the writer copied Casey's fixed upkeep question into 12 of 40 scripts (2026-12-11).

**Sunday Meta Moment.** One Haiku call turns the week's commit subjects into a segment.
- **NONE is a first-class answer.**
- Pull request numbers ("(#569)") are stripped from every subject and from the dialogue (`_strip_pr_numbers`): Riley read them aloud on 2026-11-22.
- The reply cites its commit lines (`COVERED:`) before it speaks, and unknown capitalised names drop the segment.
- A name from the week's subjects must be on the cited line the turn is about (`_meta_moment_misattributed`): 12-20 credited the cold open's retry to OpenAI, a name only the TTS line carried.
- The prompt carries the lines it sits between (`_meta_moment_seams`): it opens as a pause in the roundup's thread and hands to the next segment by name, naming nothing from either line (2026-12-23, the producer's call); a line with a name the guard would refuse is not quoted at all (2026-12-27).
- Every Sunday without the segment `degrade()`s, whatever the reason.
- Nothing listener-facing goes into that prompt unconditionally.
- A thin week (under `META_MOMENT_SPARSE_BELOW` show commits) folds in `super-rss-feed`'s human commits under `UPSTREAM_HEADER`; only `- ` lines are citable subjects.
- Every week also folds in `super-rss-feed`'s Saturday weekly run (`get_upstream_week_changes`: `weekly-state-article.json` → `_changes`), only while it is under 7 days old. **No example names in the prompt prose**: the hosts said "Google" because the prompt did.
- **Never `git fetch --depth` over the full checkout**: a shallow repo answers `git log --since` with one commit and no error.
- **Protect the segment; never force it.** A NONE or a guard drop gets one retry, with upstream changes and the refusal reason (`script/meta-moment/retry`); a failed call degrades; the splice falls back to the deep dive; and a Sunday that ships without it turns the run red (last step, after deploy), unless the model's final answer was NONE or a refusal: that is a quiet week, marked `# Meta Moment: quiet week` in the script header (2026-12-27, the producer's call).

**Inbound mail** (`email_ingest.py`). `podcasts/email_queue.json` lives in the private `zirnhelt/curator-data` repo (CI checks it out into `_data/`; reach it via `config_loader.private_path()`), because a masked sender plus a signed body still names the listener. Senders are masked and contact details redacted at ingest too. The producer's own address comes from the `PRODUCER_EMAILS` secret, never `blocklist.json`.
- "From the producer" is decided at ingest (`is_producer_sender`, stamped `from_producer`); never re-derive it from the masked address. It takes the exact parsed address **and** Gmail's DMARC pass for its domain (`_gmail_dmarc_pass`: every `dmarc=` result must pass); anything less is a listener.
- The block header stays `LISTENER CORRECTIONS`; attribution is per item.
- A correction airs as the final beat of the next roundup (`docs/corrections-policy.md`); a production correction with `air_date` waits for that day. **Every point of a production correction airs** (`_PRODUCTION_POINTS_RULE`, in the block and the polish's ground truth): condense, never drop a point.
- **A correction that should outlive its episode becomes a standing note.** Every Sunday `standing_notes.py` (in `periodic-review.yml`) reads the correction and feedback emails no run has seen, makes one Haiku call, and opens a PR adding proposed lines to `config/standing_notes.txt`. Merge adopts; close declines for good. Email text is untrusted, so it is quoted as data and nothing reaches a prompt without a merged PR. One proposal PR at a time.
