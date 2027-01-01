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
- **No style direction.** `voice_instructions` is not sent; only `speakingRate` is, from the
  host's `speed` (Casey's 1.1x works).
- **After 2027-01-06 there is no fallback.** Until then a failed canary pins the episode to
  OpenAI, and a failed turn moves the rest of it there. Afterwards the episode is lost until the
  recover stage re-renders it.
- **"B.C.'s" came out as "B C ess"** (2026-12-31, the first Chirp episode, producer's ear). The
  period before the apostrophe appears to end the initialism, so the pronunciation table sends
  "BC's". Plain "B.C." is unchanged, and so are scripts and transcripts.

## Riley, one semitone down (2026-12-31)

The producer found the first Chirp episode a touch sing-song, kept the voices, and asked for Riley
lower. ffmpeg's `rubberband` at -1 semitone was the right pitch but had audible artifacts. Slowing
the clip like tape was clean, so `_chirp_synthesize` asks Chirp for speech 5.9% faster and plays it
5.9% slower: same pace, one semitone lower, slightly deeper tone. It lowers the melody without
flattening it. The approved sample was slowed finished audio; Chirp at 1.059x was not auditioned.
Chirp's own `pitch` field is untested. The OpenAI fallback voice is not shifted.

## How it is wired

- Auth is the service account the Gemini cloud trial left behind (`GEMINI_TTS_CLOUD_SA_KEY`),
  written to a file before the **script** stage so the preflight can use it. Until this change
  the script stage had no TTS credentials at all, so `_check_tts_budget` returned early every
  night in CI.
- The preflight stops the day before any spend only when **every** provider refuses outright
  (`_tts_refusal`: a money wall, or 400/401/403/404). A timeout or 5xx continues.
- Audio is requested as LINEAR16 and encoded to MP3 here, because the API's own MP3 is 32 kbps.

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
`chirp3-hd` row of `_SPEECH_RATE_FITS` uses it. Provisional: refit from the sidecars after about
ten episodes. Chirp ran about 4-5% longer than tts-1 on the news and the deep dive.
