# Kokoro: the backup voice

Kokoro-82M (Apache 2.0) voices the whole episode on the GitHub runner on a night Google Chirp fails.

## Why it exists (2027-01-01)

OpenAI's speech models shut down on 2027-01-06, which left Chirp with nothing behind it. The producer
asked for a backup that is "close to free".

| Option | Cost | Outcome |
|---|---|---|
| **Kokoro-82M on the runner** | $0, no account or key | chosen |
| Azure Speech free tier | $0 up to 500K characters a month | needs an account and a secret; Azure was only ever an unused option here |
| Google's older voices | $0 | share Chirp's key, billing and outages |

**Voices:** `af_heart` (Riley) and `am_michael` (Casey), `kokoro_voice` in `hosts.json`. The producer
compared two pairs with the same minute as it aired, liked this Riley, and asked for "just the backup
for now": Chirp stays the nightly voice.

## What happens when Chirp fails

1. **Before the script is paid for.** If Chirp refuses outright (key, API, billing), the preflight
   installs Kokoro there. Installed: the day goes on, with a `script/budget-preflight` row. Not
   installed: the run stops with nothing spent, as before.
2. **At the render.** Chirp is tried again, with its usual 30 s of retries. If the check fails, or a turn
   fails partway, the episode starts again from the top on Kokoro. The hosts never change voices
   mid-show, and whatever Chirp had already rendered is thrown away.
3. **If Kokoro fails too,** or can't be installed: no audio, a red run, and the next ladder rung an hour
   later renders the saved script, asking Chirp first.

It takes over at once, without waiting for a later rung to find Chirp healthy. That is how the OpenAI
backup worked, and it keeps the episode on time. The price is that a short Google outage at 1:05 costs
that day its usual voices.

A single refused line is still cut, as [chirp-tts.md](chirp-tts.md) says. The third refusal counts as a
Chirp failure, and Kokoro then reads every line, the refused ones included.

**Where it shows.** A `render/chirp-failed` or `render/chirp-canary` row in the nightly review, "Kokoro TTS
(backup, free)" among its services, and "Kokoro TTS" in the show notes and the spoken credits.

## How it is wired

- **Installed only when needed.** A normal night downloads nothing and spends no time on it. No cache:
  restoring one every night would cost more than the rare install. If PyPI, PyTorch's site, GitHub or
  Hugging Face is down at that moment, three tries 20 s apart, then step 3 above.
- **Its own virtualenv, its own process.** torch, spaCy and 80 other packages never meet
  `requirements-lock.txt`, and the worker is given none of the pipeline's API keys.
- **Everything is pinned.** `requirements-kokoro.txt` is exact versions with hashes, and the model is a
  commit (`REVISION`). torch stays at 2.15: 2.16 dropped `torch.jit.script`, which the text step needs.
- **`KOKORO_HOME` turns it on,** on the script and render steps. Recover doesn't get it: 15 minutes is too
  short for an episode at this speed.
- **Same input as Chirp:** the pronunciation table, numbers as words and each host's pace. Riley's
  one-semitone drop is Chirp's alone.
- **Takes are 300 characters, not 500.** Kokoro's authors warn that it rushes past about 400 phonemes
  (roughly one a character) and is weaker under 10 to 20.

## Measured

The 2027-01-01 script through the real render stage on a GitHub runner, with no Google key:

- 12 min 51 s for a 23.2-minute episode: 52 s to install, the rest voicing and assembly. The step allows 40.
- 115 takes, none silent or cut. The worker peaked near 3.4 GB in an earlier run of the same script.
- Every turn was transcribed (faster-whisper, `small.en`) and compared with what the voice was sent: no
  words missing. One real misreading: the outlet "My Cariboo Now", whose Chirp respelling Kokoro could not
  read, now has its own (`_KOKORO_RESPELL`).
- Twelve one-to-three-word lines ("Right.", "How so?") came back as words, not noise. How natural they
  sound is a question for an ear.
- A transcriber can't judge the nation names. Kokoro is sent the same respellings as Chirp, and nobody has
  listened to them on this voice beyond Secwépemc, Tŝilhqot'in and Dakelh in the sample.

## Keeping it working

**Kokoro Drill** renders the newest script with no Google key, through the real render stage, once a month
and on any pull request that touches the backup. It publishes nothing. A backup nobody has run is a guess.
