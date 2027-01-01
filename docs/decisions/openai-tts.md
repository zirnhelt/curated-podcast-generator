# OpenAI TTS: the nightly provider until 2026-12-30

**Superseded by [chirp-tts.md](chirp-tts.md).** OpenAI shut these models down on 2027-01-06, and the code that called them is gone, `voice` and `voice_instructions` in `hosts.json` included (git history has both). The per-take checks, pacing and pronunciation sections below still apply to Chirp.

*Moved verbatim from CLAUDE.md on 2026-09-23. CLAUDE.md keeps the standing rules; this file keeps the incidents and the reasoning behind them. Read it before changing the code it describes.*

## TTS Providers

**OpenAI (default):** `nova` (Riley) + `echo` (Casey), per-segment synthesis, parallel rendering. Each segment is checked against `_expected_speech_ms` (`369 ms/word − 642 ms`, speed-normalised — fitted to the 688 segments of the ten episodes rendered 2026-08-13..22, whose transcript sidecars carry each segment's real duration) and re-synthesized once below 0.80 of it. **Refit those constants against the sidecars rather than assuming a rate:** the flat 400 ms/word they replace described nothing the show has produced and re-rendered ~14 complete segments a night, each retry landing within 2% of the take it was doubting.

`OPENAI_TTS_MODEL` selects the model, defaulting to **`tts-1`**. The legacy pair
(`tts-1`, `tts-1-hd`) honours the per-host `speed` multiplier from `hosts.json`;
the steerable models (`gpt-4o-mini-tts`) take an `instructions` string instead,
which is what `hosts.json`'s long-dormant `voice_instructions` was written for —
authored, wired through `get_voice_instructions_for_host`, imported, and never
called, because `tts-1` has no parameter to send it to. `_openai_speech_request`
owns that split so the render path and `evaluate_tts.py` build the same request.

### Why the default came back to tts-1

The steerable model was the default for three episodes (2026-08-23..25) and was
reverted. The direction it buys is real; what it costs is not recoverable by
better wording.

- **`speed` is not supported there** (accepted, ignored), so Casey lost his 1.1x.
  Paired against the script's turns, the sidecars put him at **369 ms/word
  against 320 on tts-1** — 15% slower than the show has been since launch, and
  for the first time slower than Riley, inverting the pace contrast the deadpan
  read depends on. Restoring it would need ffmpeg `atempo` after synthesis.
- **The acoustic scene is sampled per request** — mic distance, room tone,
  register. `TTS_SEGMENT_MAX_CHARS` is 500, so a 30-second turn is 2–4
  independent calls and the scene can change *inside one turn*: the "distant,
  disjointed" complaint that ended the trial. A per-call sample is not made
  deterministic by instructions text, which is why this is a revert and not a
  prompt fix.

**Before trying a steerable model again**, one of those has to be untrue: an
acoustic scene that holds across calls, or a turn that fits in one call. Audition
it with `python evaluate_tts.py --section deep_dive --skip-gemini`,
which renders the pipeline's real request — never a nightly run.

**`_SPEECH_RATE_FITS` is keyed by model**, because a speech rate is a property of
the model. `tts-1`'s row is the solid one (688 segments, ten episodes);
`gpt-4o-mini-tts` carries a provisional row measured off the three episodes of
the trial. A model with no row borrows tts-1's and `_speech_rate_fit` raises
`render/borrowed-speech-rate` once per run, so the report says the word-omission
check is uncalibrated rather than implying it passed. Fit a new row the same way
— pair `podcasts/video_timeline_*.json` turn durations against the script's turns
in order and refit `ms/word` and intercept. Until then expect the retry rate to be
wrong in one direction or the other; a mis-sized floor costs a re-render, which is
why borrowing beats skipping.

### Per-take checksums

Every take is checked twice before it joins the mix, because a bad take is not
distinguishable from a good one by the fact that the API returned 200.

- **Duration** (`generate_tts_for_segment`): a ratio under 0.80 against `_expected_speech_ms`
  means words were dropped. Retry once, keep the longer take.
- **Amplitude** (`_is_silent_take`): a take can come back well-formed, the right length for
  its text, and **completely silent** — 2026-08-16 shipped 27 s of digital silence in the
  middle of the deep dive. Nothing downstream caught it: `trim_tts_silence` returns an
  entirely silent clip untouched at full length *by design*, `normalize_segment` leaves zeros
  as zeros, and the duration ratio was ~1.0 because the length was right. Peak level is the
  only signal that separates the two. Retry once; two silent takes raise `SilentTakeError`.

**A turn that will not render is cut, never shipped as silence** — keeping it produces dead
air of exactly the same length, which is worse to listen to and invisible in every duration
the pipeline records. The caller drops the chunk and calls `degrade("render/silent-take")`,
so the words are missing from the audio but the run report names them. The music overlap is
tracked as a `pending_overlap_ms` rather than keyed on `i == 0`, so dropping the turn that
would have opened a section hands the overlap to whichever turn actually starts it instead
of leaving the music to fade out into a gap.

The same check runs on whole-section (Gemini) renders, where it raises into the
existing per-section OpenAI fallback — a silent section is this failure minutes wide.

### Pacing: roundup grouping, backchannels and chunk seams (2026-10-02)

The producer heard "topics bleeding together" on the 2026-10-02 roundup. The gaps were
measured off the shipped MP3 against the video timeline, and every one matched what the
code asked for. The code was asking for the wrong things.

- **A reaction sat closer to the next story than to its own.** Any news line over 80
  characters got the 1300 ms "story hand-off" heuristic, so Casey's 82-character reaction
  to the Askew story got 1475 ms before it. The script's `[pause:1200]` then set the story
  break after it to 1200 ms. The roundup's rhythm made it worse: whoever reacts reads the
  next story, so the voice change marks *story → reaction* and the real boundary has none.
  The quip played as the next story's opening line. The prompt's "every new story
  introduction is a strong candidate for [pause:1200]" also overrode the code's own
  1500/1800 ms story-break rule, so all fifteen breaks that night were exactly 1200 ms.
  `turn_gap_ms` now applies a grouping rule over tag and heuristic alike in the news
  section. A reaction (≤ `NEWS_REACTION_MAX_CHARS`) is capped at `NEWS_REACTION_GAP_MAX_MS`.
  A story intro gets a floor, `NEWS_STORY_GAP_MS`, or `NEWS_SAME_VOICE_STORY_GAP_MS` when the
  same voice continues, with upward-only jitter. A tag can only raise a story break. A story
  intro is a tag ≥ 1000, a transition phrase, a source attribution in the first 120
  characters, or a full-length turn straight after a reaction. The tag alone can't be
  trusted: 9 of the 22 nights to 10-02 tagged no story at all. The prompt now makes the
  tag a rule and tells reactions to carry none.
- **The parser deleted every turn of ten characters or fewer.** The system prompt asks for
  "Right." / "Mm-hm." / "Ha." backchannels, so 23 lines in 16 of ~60 episodes never
  reached the audio. Some were "How so?" and "Say more.", questions the next line answers.
  On 10-02, Casey's "Right." vanished and Riley's "…three people doing everything" ran into
  "Wildfire makes it sharper" 100 ms later, as one voice. The filter is now "has a word in it".
- **Chunk seams were bare joins.** A turn over `TTS_SEGMENT_MAX_CHARS` renders as several
  calls, each trimmed of its own head and tail. The seam measured 120-185 ms against a
  ~305 ms median pause between sentences inside one take. They now join with
  `TTS_CHUNK_GAP_MS`. The splitter also broke after "B.C." ("first elected as a B.C. |
  Liberal"); it now rejoins pieces that end on an initialism or a title.

- **The 10-02 floors overshot (2026-10-03).** The producer called the next night's roundup
  "better than before" but "a touch too much" at about 2 s. Floors were 1700 ms (voice change)
  and 2000 ms (same voice), plus up to 15% jitter, so same-voice breaks reached 2300 ms. Now
  1400 / 1600 ms (ceilings ~1610 / ~1840). Still above the 450 ms reaction cap and the 1000 ms
  tag minimum, so the grouping rule holds. Tune by ear from here: one step of ~300 ms at a time.

## Nation and community names (2026-11-08)

The producer heard "Kukpi7" and three Tŝilhqot'in communities (Tŝideldel, Tl'etinqox, Yunesit'in) read letter by letter in the 2026-11-08 roundup: the table held 14 names, three of them nations. The respellings added that day come from the BC government's *Guide to Indigenous Organizations and Services in British Columbia* pronunciation guide (September 2018, built with the nations and the First Peoples' Cultural Council; the copy read was CUPE BC's), syllables run together because a hyphen is an audible pause. Kúkpi7 is not in the guide and follows its IPA, /ˈkukpiʔ/. Names the guide does not cover (Tk'emlúps, St'át'imc, Tl'esqox, K'ómoks and others that aired) are left out rather than guessed: the guide itself says the final authority rests with each community.

`unaliased_indigenous_names` runs after the territory check and `degrade()`s `script/pronunciation` with any name the table leaves untouched, so the next one shows on the review the night it airs instead of in the producer's ears. Over the 284 committed scripts it would have fired on 21 (7 of the last 30 days), every hit a real Indigenous name once Irish O' surnames and model numbers (A7R, SD73) were excluded. A script-stage degrade never sets exit 78.

**Second pass, same day, for the names the guide lacked.**
- *St'át'imc* → "Statleeum". Four sources agree: the 2018 BC guide ("Southern Stl'atl'imx Health Society: stat-lee-um"), the BC Ministry of Education's First Nations Studies guide ("Stl'atl'imc: Stat-liem"), A Quilt of Belonging ("Stat-li-um") and AANDC as cited on Wikipedia. The variants St'at'imc, Stl'atl'imx and Stl'atl'imc map to the same respelling.
- *Tk'emlúps* → "Tehkumlups", after Secwépemc storyteller Kenthen Thomas, born there, in The Wren News ("teh-KUM-lups", the paper checking spellings against FirstVoices). Kamloops This Week gave "t-kem-loops" at the 2012 name change. TRU's Secwépemc pronunciation page has a recording that a person can check this against.
- *Tl'esqox* has no published respelling. The Tŝilhqot'in National Government gives its meaning ("muddy creek", Riske Creek) but no pronunciation, and both BC guides list only the English "Toosey". It was derived instead, and added at the producer's decision: Tŝilhqot'in spelling gives [tɬʼɛsqʰʊχ] (tl' an ejective lateral, e short "eh", q a back k, o short, x as in "loch"), and the BC guide's own Tl'etinqox entry ("kleh-deen-ko") writes both of its pieces, "Tl'e" as "kleh" and "-qox" as "ko", so "Klehsko". It is the one derived respelling in the table, the Thursday 2026-11-12 correction says so on air, and the community's own pronunciation replaces it when one arrives. Secwépemc guides were no help: Tŝilhqot'in is Dene (Athabaskan), unrelated to Secwépemc (Salishan).
- *Yuneŝit'in*, the Tŝilhqot'in National Government's spelling, joins *Yunesit'in*.
- Kwakwaka'wakw ("Kwak-wak-ya-wak") and Lhatŝ'aŝʔin ("Lah-tsas-in") come from the Education guide.
- *Esk'et* (2026-11-12, `script/pronunciation` on the Esk'etemc chief-election episode: "the Esk'et Gym") → "Esskeht", derived at the producer's decision. No source gives the short form; it is the root of Esk'etemc ("people of Esk'et"), which the 2018 BC guide gives as "ess-ke-tem", so the table's "Esskehtem" minus the "-emc" ending. The longer name stays first in the table.
- *Kw'alaams* (2026-12-06, `script/pronunciation`, approved 2026-12-08) → "Kwahlams", and *Lax Kw'alaams* → "Lacks Kwahlams", from the 2018 BC guide ("Lax Kw'alaams Band: lacks-qwah-lambs"; the guide's "lambs" has its silent b, so it is written "lams"). The longer name is listed first.
- *Mi'kmaw* (2026-12-08, `script/pronunciation`) → "Meegahmaw", and *Mi'kmaq* → "Meegahmah". A nation outside B.C., so not in the BC guide. Nova Scotia's Treaty Education brochure (the province's treaty program with the Mi'kmaq) gives "Mi'kmaw (meeg-gah-maw)" and "Mi'kmaq (meeg-gah-mah)"; the doubled g is written once. Using another province's guide for a nation outside B.C. was the producer's call.
- *T'enneh* (2026-12-29, `script/pronunciation`: a Lheidli T'enneh development corporation's name, approved 2026-12-29) → "Denay", derived at the producer's decision. No source gives the word alone; it is the second word of Lheidli T'enneh, which the table respells "Claytclay Denay", so its second half. The longer names stay first in the table.

**Ranks and web addresses (2026-12-10, the producer's episode note, approved 2026-12-11).** The 12-10 roundup read an RCMP corporal's rank as its letters: the script wrote "Cpl." and `tts-1` spelled it. The same night a Williams Lake Tribune story reached the feed under its web address, the script credited it that way, and the voice misread the address. The table held nation and place names only. It now spells out "Cpl.", "Cst." and "Sgt." and reads the Tribune's address the way the producer gave it, letter by letter, without hyphens (an audible pause). The three ranks also stop a TTS chunk from splitting after them (`_ABBREVIATION_END_RE`), as "St." and "Dr." already did.
