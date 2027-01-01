---
paths:
  - "podcast_generator.py"
  - "gemini_tts.py"
  - "kokoro_tts.py"
  - "requirements-kokoro.txt"
  - "evaluate_tts.py"
  - "listening_check.py"
  - "tests/test_chirp_tts.py"
  - "tests/test_gemini_tts.py"
  - "tests/test_kokoro_tts.py"
  - "tests/test_audio_assembly.py"
  - "tests/test_listening_check.py"
  - "tests/test_tts_duration_retry.py"
  - "config/pronunciations.json"
  - ".github/workflows/tts-eval.yml"
  - ".github/workflows/kokoro-drill.yml"
---
<!-- Moved verbatim from CLAUDE.md on 2026-11-02. Claude Code loads this file when a
     matching path is read or edited. Keep each rule to one or two lines; the story goes
     in docs/decisions/. -->

### TTS — see [docs/decisions/chirp-tts.md](../../docs/decisions/chirp-tts.md), [docs/decisions/kokoro-tts.md](../../docs/decisions/kokoro-tts.md), [docs/decisions/openai-tts.md](../../docs/decisions/openai-tts.md)

**Google Chirp 3 HD is the nightly provider**: `Leda` (Riley) + `Iapetus` (Casey), `chirp_voice` in `hosts.json`, per turn. It takes the host's `speed` and no style direction.
- `pitch_semitones` in `hosts.json` (Riley -1) lowers a Chirp voice by asking for faster speech and slowing the clip to match. **Never use a pitch-shift filter**: rubberband left artifacts.
- **Exact sounds**: a name with an `ipa` entry in `pronunciations.json` goes to Chirp respelled, with its IPA beside it (`_ipa_in`). IPA Chirp refuses is dropped for the run and the line sent without it (`render/refused-ipa`), before the cut rule below applies. Every entry names a published source, and uses only Google's US English phonemes ([chirp-tts.md](../../docs/decisions/chirp-tts.md)).
**Kokoro is the backup** (`kokoro_tts.py`, `kokoro_voice` in `hosts.json`), for a Chirp failure only. A Chirp take gets `CHIRP_TAKE_RETRIES` tries after the first (30 s of waits); a turn that still fails raises `VoiceFailedError`, and `_switch_to_backup_voice` starts the **whole** episode again on Kokoro, so the hosts never change voices mid-show. Rows: `render/chirp-failed` or `render/chirp-canary`, and `script/budget-preflight` when the preflight found it first.
- If Kokoro can't be installed or fails: no mp3, `render/kokoro-failed`, exit 77 (79 when Chirp failed for billing), and the next ladder rung renders the saved script. Never route a voice failure to the TTS-only path.
- A text Chirp refuses (HTTP 400) is cut and the episode airs, `render/refused-line` (the producer's call, 2027-01-01); past `MAX_REFUSED_TAKES` it counts as a Chirp failure. Losing only the spoken credits still ships (`render/credits`).
- Kokoro is installed only when needed, into its own virtualenv, from hashed pins. `KOKORO_HOME` turns it on: set on the script and render steps, never on recover (15 minutes is too short). **Never add its packages to `requirements.txt`.** Change its pins, `REVISION` or voices only with a green Kokoro Drill and the producer's ear.
- `_SPEECH_RATE_FIT` is Chirp's. Refit it from the transcript sidecars, never by assumption.
- Every take is checked for duration (`_expected_speech_ms`, retry below 0.80) and amplitude (`_is_silent_take`). **A turn that comes back silent twice is cut, never shipped as silence**, and the cut is `degrade()`d.
- **Roundup grouping** (`turn_gap_ms`): a reaction sits closer to the story it answers than to the next one — reactions capped at `NEWS_REACTION_GAP_MAX_MS`, story intros floored at `NEWS_STORY_GAP_MS` (higher when the same voice continues). A tag only raises a story break.
- **Never filter turns by length**: the prompt asks for "Right." / "How so?" backchannels. Chunks of one turn join with `TTS_CHUNK_GAP_MS`, and never split inside an initialism.
- **Spoken numbers** (`speak_numbers`, the `spoken-numbers` package) rewrite digits as words in the per-turn TTS input only, after the pronunciation table. Scripts, transcripts and citations keep digits. A failure airs the digits and `degrade()`s `render/spoken-numbers`. Bumping the package means a new commit pin in both requirements files.
- **Listening check** (`--stage listen`, `listening_check.py`): `gpt-transcribe` hears the cold open and the weather in the finished mp3, compared with `_voice_text` (what the voice was sent, never the script). Report only: it runs after everything ships, never re-renders, never fails the run. Never give the transcriber a prompt or keywords; it would write the expected name however it was read ([chirp-tts.md](../../docs/decisions/chirp-tts.md)).
- Credits name every provider that actually rendered audio (`_compose_tts_credit`). `get_active_tts_provider()` is the routing answer and must not be used for a credit.

**Gemini multi-speaker TTS is parked** — [docs/decisions/gemini-tts.md](../../docs/decisions/gemini-tts.md) holds its exit criterion and 45 KB of history.
- The code, tests and TTS Eval workflow stay, and `tts_provider=gemini` still dispatches, falling back to Chirp.
- Don't tune, refit or extend it while parked.
- **Never put prior dialogue into a TTS prompt.**

**Nation and community names** (`config/pronunciations.json`): respellings follow the BC government's pronunciation guide (built with the nations), never a guess; for a nation outside B.C., its own province's published guide (Mi'kmaw, Nova Scotia's Treaty Education guide); the community is the final authority. A respelling derived from the guide's entries for the same language (Tl'esqox, from Tl'etinqox) is the producer's call and is recorded as derived. A name with Indigenous orthography (ŝ ś ʔ ū, a 7 after a letter, an apostrophe inside a capitalised word) left after the table is a `script/pronunciation` degrade (`unaliased_indigenous_names`). Police ranks (Cpl., Cst., Sgt.) and an outlet's web address the voice misreads get an entry too (2026-12-10).
