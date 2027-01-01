# Google Chirp 3 HD: the nightly provider

## Why it replaced OpenAI (2026-12-30)

OpenAI shuts down `tts-1`, `tts-1-hd` and `gpt-4o-mini-tts` on **2027-01-06**. Its named
replacement, `gpt-realtime-2.1-mini`, is a Realtime API model, not a `/v1/audio/speech` one, and
users report it changes the words, which a fact-checked script cannot risk.

| Option | Monthly, at ~640K characters | Why not |
|---|---|---|
| **Chirp 3 HD** | $0 (1M characters free, then $30/M) | chosen |
| Azure Speech Nova/Echo Turbo | ~$10 (rate unconfirmed) | needs a new account; nearest to the old voices |
| Cartesia | ~$40-49 | breaks the $35/month ceiling on its own |
| Gemini 3.8 Flash TTS | ~$16 from 2027-01-01 | two-host dialogue with per-turn style, never tried here |

**Voices:** `Leda` (Riley) and `Iapetus` (Casey), `chirp_voice` in `hosts.json`, picked by the
producer over Kore/Charon from a full deep dive: "not a perfect replacement but not too jarring".

## Known limits

- **Each turn is synthesized alone.** Chirp has no dialogue mode, so a turn cannot hear the one
  before it. The producer heard inconsistency between segments and tone that does not match the
  text, and accepted both. The 2026-12-30 deep dive was 54 turns in 54 calls, so chunking is not
  the cause and a larger `TTS_SEGMENT_MAX_CHARS` would not help. The structural fix is a
  dialogue model.
- **No style direction.** Chirp takes none; only `speakingRate` is sent, from the
  host's `speed` (Casey's 1.1x works).
- **The backup is Kokoro**, on the runner. See "When Chirp fails" below and [kokoro-tts.md](kokoro-tts.md).
- **"B.C.'s" came out as "B C ess"** (2026-12-31, the first Chirp episode, producer's ear). The
  period before the apostrophe appears to end the initialism, so the pronunciation table sends
  "BC's". Plain "B.C." is unchanged, and so are scripts and transcripts.

## Riley, one semitone down (2026-12-31)

The producer found the first Chirp episode a touch sing-song, kept the voices, and asked for Riley
lower. ffmpeg's `rubberband` at -1 semitone was the right pitch but had audible artifacts. Slowing
the clip like tape was clean, so `_chirp_synthesize` asks Chirp for speech 5.9% faster and plays it
5.9% slower: same pace, one semitone lower, slightly deeper tone. It lowers the melody without
flattening it. The approved sample was slowed finished audio; Chirp at 1.059x was not auditioned.
Chirp's own `pitch` field is untested.

## Exact sounds for nine names (2027-01-01)

A respelling is a hint the voice reads its own way: one clip of "Tsilkohtin" came back to a
transcriber as "Kilcotton". Chirp takes IPA per phrase (`customPronunciations`), so nine names now
carry it in `pronunciations.json`, beside their respelling.

- **The respelling stays the text.** The IPA is attached to the respelled word, so the listening
  check, transcripts, duration check and Kokoro see what they always did, and losing the IPA
  leaves the line read from the table.
- **Refused IPA is not a refused line.** Google answers 400 for a sound it doesn't know. The line is
  sent again without IPA; if that works, those names go without it for the run and
  `render/refused-ipa` is filed. If it doesn't, the words were at fault and the cut rule applies.
- **Measured on GitHub, 2027-01-01.** A phrase matches before 's, ’s and a hyphen, and as two words
  ("Honay Gwiteen"). It is **case-sensitive**. ɬ, q and ʔ are refused, and x is accepted though
  it is not on Google's US English list. IPA with no stress mark is accepted.
- **So no IPA here is the community's own pronunciation.** The sounds English lacks can't be sent.
- **Why markup or SSML was not used.** A request takes one of text, markup or SSML. The IPA list works
  with the first two and is refused with SSML.

| Name | IPA | Where it comes from |
|---|---|---|
| Quesnel | kwəˈnɛl | Wikipedia, citing CBC Daybreak North; 2018 BC guide: qwi-nel |
| Chilcotin | ʧɪlˈkoʊtɪn | Wikipedia, citing the BC Ministry of Education; 2018 BC guide: chill-ko-tin |
| Tŝilhqot'in | sɪlkoʊtiːn | derived, 2018 BC guide: sill-ko-teen |
| Secwépemc | ʃəˈwɛpəm | derived, BC Ministry of Education guide: She-whep-m; stress from the accent |
| Dakelh | dɑːkɛl | derived, BC Ministry of Education guide: Da-kelh |
| Nazko | næzkoʊ | derived, 2018 BC guide: nazz-co |
| Tŝideldel | tsaɪdɛldɛl | derived, 2018 BC guide: tsigh-dell-dell |
| Xeni Gwet'in | hɑːneɪ ɡwɪtiːn | derived, 2018 BC guide: hon-ay gwi-teen |
| Lhtako | lɑːtɑːkoʊ | derived, 2018 BC guide: lah-ta-ko |

**Left out:** Anahim Lake. No published pronunciation was found, so it keeps its respelling.

**Two respellings changed the same day**, at the producer's word. Both air every night.

- *Tŝilhqot'in*: "Tsilkohtin" to "Sillkohteen", from the 2018 BC guide.
- *Secwépemc*: "Sekwepem" to "Shuhweppum". The guides disagree: "sec-wep-emc" in the 2018 BC guide,
  "She-whep-m" in the Ministry of Education's. The producer chose the second, which is closer to the
  nation's own form, [ʃəˈxʷɛpməx] on Wikipedia. The respelling was picked from three by
  transcription, in both voices: "Shehwhepm" came back as "She Wefum" and "Cher weapon".

TRU has recordings of Secwépemc names. The community is the final authority.

## How it is wired

- Auth is the service account the Gemini cloud trial left behind (`GEMINI_TTS_CLOUD_SA_KEY`),
  written to a file before the **script** stage so the preflight can use it. Until this change
  the script stage had no TTS credentials at all, so `_check_tts_budget` returned early every
  night in CI.
- The preflight stops the day before any spend only when Chirp refuses outright
  (`_tts_refusal`: a money wall, or 400/401/403/404) and Kokoro can't be installed. A timeout or 5xx continues.
- Audio is requested as LINEAR16 and encoded to MP3 here, because the API's own MP3 is 32 kbps.

## When Chirp fails (the OpenAI backup removed, 2027-01)

Until 2027-01-06 a failed canary or turn moved the episode to OpenAI's `tts-1`. That model is gone,
and so is the code. OpenAI itself stays, for the listening check and the outside grader.

**Since Kokoro became the backup (2027-01), a failure starts the whole episode again on it**
([kokoro-tts.md](kokoro-tts.md)). What follows is what happens when Kokoro can't take over either,
and the rules for retries, refused lines and credits, which are unchanged.

**No audio, a red run, and the same script again an hour later.** The script is committed before the
render, so a failed render costs only the render: the 2:05, 3:05 and 4:05 AM runs reuse it, and the
recover stage tries again for three days. An episode an hour late beats one with a hole in it.

- **Retries.** Four, waiting 2, 4, 8 and 16 s, on 429, 5xx, timeouts and dropped connections (it was
  two, over 3 s, with 500 and 504 not retried, when OpenAI stood behind it).
- **Not the TTS-only path.** That path exists for bugs in the music assembly. On a voice failure it
  would re-voice the whole script on the provider that just failed, and if Chirp had recovered it
  would ship an episode with no music and no spoken credits.
- **A refused line is cut (the producer's call, 2027-01-01).** A 400 is Chirp's verdict on that text, so
  every retry and every later run would fail the same way. The choice was to hold the episode until
  someone edits the script, or to cut the line and air the rest at the risk of losing the half of an
  exchange that made it fair. He chose the cut. It is filed as `render/refused-line`. A long turn is
  voiced in pieces of up to 500 characters, and only the refused piece goes. The published transcript
  keeps the words, as it does for a silent take. After two refusals in one episode the third stops the
  render, because by then the fault is not the text. No refusal has been seen yet.
- **The credits line.** If only the spoken credits fail, the episode ships without them and says so
  (`render/credits`), as it always has.
- **No key.** An empty `GEMINI_TTS_CLOUD_SA_KEY` warns and carries on: the preflight installs Kokoro, or
  stops the run before anything is spent.
- **Billing.** Google's "requires billing to be enabled" counts as a money wall, so it exits 79.

Measured before the change: the 2027-01-01 episode was Chirp throughout, 89 Chirp calls, no error
retried, and no OpenAI voice call.

## Listening check (2026-12-31)

The duration and silence checks can't tell a right word from a wrong one, and "B C ess" was only
found by the producer's ear. The producer asked for the finished audio to be transcribed and
compared with the script, on two parts only: the cold open and the weather.

- **Finished mp3, not the raw take.** The timeline sidecar gives each turn's position, so the
  check hears what a listener does, needs no change to the render, and runs on any past episode
  whose audio is on disk. The cost: the theme comes up under the cold open's last two seconds
  and could cost the transcriber a closing word.
- **Compared with what the voice was sent** (`_voice_text`), because `speak_numbers` rounds:
  "$26.6 billion" airs as "about twenty-seven billion dollars" and is right.
- **No name hints to the transcriber.** They would turn a misread "Quesnel" into a correct one.
- **Three grades.** Words missing, extra, repeated or changed are differences; pairs that sound
  alike are listed as spelling; a number is always a difference. Only a number, or three words
  in all, reaches "What to do", and never above a minor note.
- **What it misses.** A mispronunciation the model still recognises, a stutter it tidies away,
  tone, pacing. `gpt-transcribe` returns no word times or confidence to help with either.
- **Model.** `whisper-1` and the `gpt-4o` transcribers shut down on 2027-02-26. `gpt-transcribe`
  is $0.0045 a minute: about $0.004 a night, $0.13 a month.
- **Not chosen:** re-rendering a turn that fails. Decide after a couple of weeks of results show
  how often the transcriber, not the voice, is the one that is wrong.

## Speaking rate

Measured 2026-12-30 with TTS Eval on one episode: 337 ms/word − 57 ms (deep dive, 52 takes) and
410 ms/word − 1748 ms (news, 25 takes). tts-1's `369 / 642` falls between the two, so the
`_SPEECH_RATE_FIT` uses it. Provisional: refit from the sidecars after about
ten episodes. Chirp ran about 4-5% longer than tts-1 on the news and the deep dive.
