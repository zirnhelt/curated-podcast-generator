#!/usr/bin/env python3
"""
TTS Evaluation Script: OpenAI TTS vs Gemini multi-speaker

Reads the most recent podcast script from podcasts/, extracts sample sections,
generates audio from each provider, and prints a comparison report.

Usage:
    python evaluate_tts.py --section all --output-dir /tmp/tts-eval
    python evaluate_tts.py --section news --skip-openai
    python evaluate_tts.py --section deep_dive --skip-gemini
    python evaluate_tts.py --section deep_dive --skip-gemini --audition-chirp

Requirements:
    OPENAI_API_KEY                           — for OpenAI path
    GEMINI_API_KEY                           — for Gemini path (GEMINI_TTS_MODEL to override model)
    GOOGLE_APPLICATION_CREDENTIALS           — for Chirp 3 HD (Text-to-Speech API enabled)

Gemini backend (all Gemini paths, probes included) follows GEMINI_TTS_BACKEND:
    studio (default) — GEMINI_API_KEY, the generativelanguage preview surface
    cloud            — GOOGLE_APPLICATION_CREDENTIALS, the GA Cloud TTS surface.
                       Probe it before any nightly cutover, e.g.
                       GEMINI_TTS_BACKEND=cloud python evaluate_tts.py \
                           --probe-models --section deep_dive
"""

import argparse
import base64
import io
import json
import os
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

# ---------------------------------------------------------------------------
# Ensure project root is on the path
# ---------------------------------------------------------------------------
sys.path.insert(0, str(Path(__file__).parent))


def _find_latest_script(podcasts_dir: Path) -> dict | None:
    """Return {"script": ...} for the most recently saved podcast episode.

    Prefers podcast_data_*.json (local pipeline runs); falls back to the
    committed podcast_script_*.txt files so the eval works on a fresh clone.
    """
    candidates = sorted(podcasts_dir.glob("podcast_data_*.json"), reverse=True)
    if candidates:
        with open(candidates[0]) as f:
            return json.load(f)

    scripts = sorted(podcasts_dir.glob("podcast_script_*.txt"), reverse=True)
    if scripts:
        print(f"  Using committed script: {scripts[0].name}")
        return {"script": scripts[0].read_text()}

    return None


def _load_segments(script_text: str) -> dict:
    """Parse a raw podcast script string into section segments."""
    from podcast_generator import parse_script_into_segments
    return parse_script_into_segments(script_text)


def _spoken_text(text: str) -> str:
    """The text the render path would send: cues out, names respelled, numbers as words."""
    from config_loader import load_pronunciations, strip_stage_directions
    from podcast_generator import speak_numbers

    clean = strip_stage_directions(text)
    for word, alias in load_pronunciations().items():
        clean = clean.replace(word, alias)
    return speak_numbers(clean)


def _stitch_section(
    seg_list: list[dict],
    section_name: str,
    out_path: Path,
    synthesize: Callable[[str, str], bytes],
) -> tuple[Path, float, float]:
    """Render a section turn by turn the way the nightly does, and export it.

    `synthesize(text, speaker)` returns encoded audio for one chunk. Everything
    else (chunking, gaps, loudness, panning) is the pipeline's own, so two
    providers rendered through here differ only in the voice.

    Returns (output_path, duration_s, elapsed_s).
    """
    from pydub import AudioSegment
    from podcast_generator import (
        HOST_PAN,
        PANNED_SECTIONS,
        TARGET_SPEECH_DBFS,
        TTS_CHUNK_GAP_MS,
        _append_with_gap,
        _is_silent_take,
        _split_at_sentences,
        normalize_segment,
        trim_tts_silence,
        turn_gap_ms,
    )

    t0 = time.time()
    combined = AudioSegment.empty()
    prev_speaker = prev_text = None
    for seg in seg_list:
        speaker = seg["speaker"]
        speech = None
        for chunk in _split_at_sentences(seg["text"]):
            take = AudioSegment.from_file(io.BytesIO(synthesize(_spoken_text(chunk), speaker)))
            if _is_silent_take(take):
                raise RuntimeError(f"silent take for {speaker} ({len(chunk)} chars)")
            take = trim_tts_silence(normalize_segment(take, TARGET_SPEECH_DBFS))
            speech = take if speech is None else (
                speech + AudioSegment.silent(duration=TTS_CHUNK_GAP_MS) + take
            )
        if speech is None:
            continue
        if section_name in PANNED_SECTIONS and HOST_PAN.get(speaker) is not None:
            speech = speech.pan(HOST_PAN[speaker])
        gap = turn_gap_ms(seg, prev_speaker, prev_text, section_name)
        combined = _append_with_gap(combined, speech, gap)
        prev_speaker, prev_text = speaker, seg["text"]

    combined.export(str(out_path), format="mp3")
    return out_path, len(combined) / 1000, time.time() - t0


def _generate_openai_section(
    seg_list: list[dict],
    section_name: str,
    output_dir: Path,
) -> tuple[Path, float, float]:
    """Render the section on the pipeline's OpenAI model and voices."""
    from openai import OpenAI
    from podcast_generator import OPENAI_TTS_MODEL, _openai_speech_request, api_retry

    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
    print(f"    OpenAI model: {OPENAI_TTS_MODEL}")

    def synthesize(text: str, speaker: str) -> bytes:
        # Same request the render path builds: model, voice, and either `speed`
        # or `instructions`.
        request, _ = _openai_speech_request(speaker)
        return api_retry(lambda: client.audio.speech.create(input=text, **request)).content

    return _stitch_section(
        seg_list, section_name, output_dir / f"openai_{section_name}.mp3", synthesize
    )


# Google Chirp 3 HD: per-turn synthesis like tts-1, on the Cloud TTS surface the
# parked Gemini backend already authenticates to.
CHIRP_TTS_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
# Riley/Casey. Each candidate voice appears once, so two renders cover all four.
CHIRP_PAIR_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("Kore", "Charon"),
    ("Leda", "Iapetus"),
)


def _chirp_payload(text: str, voice: str, speed: float) -> dict:
    """text:synthesize body for one Chirp 3 HD chunk."""
    return {
        "input": {"text": text},
        "voice": {"languageCode": "en-US", "name": f"en-US-Chirp3-HD-{voice}"},
        "audioConfig": {"audioEncoding": "LINEAR16", "speakingRate": speed},
    }


def _chirp_synthesize(text: str, voice: str, speed: float) -> bytes:
    """One Chirp 3 HD call. Returns a WAV; raises with Google's own error text."""
    import requests
    from gemini_tts import _cloud_access_token

    resp = requests.post(
        CHIRP_TTS_URL,
        headers={"Authorization": f"Bearer {_cloud_access_token()}"},
        json=_chirp_payload(text, voice, speed),
        timeout=(10, 60),
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Chirp HTTP {resp.status_code}: {' '.join(resp.text.split())[:400]}")
    return base64.b64decode(resp.json()["audioContent"])


def _audition_chirp(
    seg_list: list[dict], section_name: str, pairs: list[tuple[str, str]], output_dir: Path
) -> bool:
    """Render the section once per Chirp voice pair. True when every pair rendered."""
    from podcast_generator import api_retry, get_speed_for_host

    ok = True
    for pair in pairs:
        voices = dict(zip(_host_keys(), pair))

        def synthesize(text: str, speaker: str) -> bytes:
            return api_retry(
                lambda: _chirp_synthesize(text, voices[speaker], get_speed_for_host(speaker))
            )

        label = "-".join(pair)
        out = output_dir / f"chirp_{label}_{section_name}.mp3"
        try:
            path, dur, elapsed = _stitch_section(seg_list, section_name, out, synthesize)
            print(f"  ✅ Chirp {label:<16} {dur:>6.1f}s  {elapsed:>5.1f}s to render  {path}")
        except Exception as e:
            ok = False
            print(f"  ❌ Chirp {label:<16} {type(e).__name__}: {e}")
    return ok


def _generate_gemini_section(
    seg_list: list[dict],
    section_name: str,
    output_dir: Path,
) -> tuple[Path, float, float]:
    """Generate one Gemini multi-speaker call for the section.

    Returns (output_path, duration_s, elapsed_s).
    """
    from pydub import AudioSegment
    from gemini_tts import generate_gemini_tts_for_section
    from podcast_generator import normalize_segment, trim_tts_silence, TARGET_SPEECH_DBFS

    t0 = time.time()
    out_wav = output_dir / f"gemini_{section_name}.wav"
    generate_gemini_tts_for_section(seg_list, out_wav)
    elapsed = time.time() - t0

    audio = normalize_segment(
        trim_tts_silence(AudioSegment.from_file(str(out_wav), format="wav")),
        TARGET_SPEECH_DBFS,
    )
    audio.export(str(out_wav), format="wav")
    return out_wav, len(audio) / 1000, elapsed


def _audio_stats(path: Path) -> dict:
    """Return basic audio stats for a file."""
    from pydub import AudioSegment
    ext = path.suffix.lstrip(".")
    audio = AudioSegment.from_file(str(path), format=ext)
    return {
        "duration_s": round(len(audio) / 1000, 1),
        "dbfs": round(audio.dBFS, 1),
    }


def _char_count(seg_list: list[dict]) -> int:
    return sum(len(s["text"]) for s in seg_list)


def _probe_request(seg_list: list[dict]) -> list[dict]:
    """The largest chunk the render would actually send for this section.

    Both probes used to hand `_attempt` the whole unchunked section, which is a
    request production never makes — every section goes through
    `_balanced_chunks` first. On the studio backend that only over-stated the
    size; on cloud it asks a question with a different answer, because a
    full-length section is past the 4 000-byte input limit and 400s before the
    model is ever reached. The 2026-09-12 `news` probe read 0/6 for both models
    on exactly that, which looks like a dead endpoint and is not one.

    The largest chunk is the one that decides whether a section can ride on this
    model, so that is what gets probed.
    """
    import gemini_tts
    chunks = gemini_tts._balanced_chunks(seg_list)
    return max(chunks, key=gemini_tts._chunk_cost)


def _probe_scope(seg_list: list[dict], chunk: list[dict]) -> str:
    """One line saying whether the probe is asking about a chunk or the whole
    section, so a 6/6 is never read as vouching for more than it covers."""
    import gemini_tts
    n = len(gemini_tts._balanced_chunks(seg_list))
    if n == 1:
        return f"{len(chunk)} turns, {_char_count(chunk)} chars (whole section)"
    return (f"{len(chunk)} turns, {_char_count(chunk)} chars "
            f"(largest of {n} chunks; the section is {_char_count(seg_list)})")


def _print_report(section: str, openai_result, gemini_result=None) -> None:
    header = f"=== TTS Evaluation: {section} ==="
    print("\n" + header)
    print("-" * len(header))

    rows = []
    if openai_result:
        path, dur, elapsed = openai_result
        rows.append(("OpenAI (tts-1)", dur, elapsed, path))
    if gemini_result:
        path, dur, elapsed = gemini_result
        model = os.getenv("GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts")
        rows.append((f"Gemini ({model.replace('gemini-', '')})", dur, elapsed, path))

    print(f"{'Provider':<22} {'Duration':>10} {'Latency':>10}")
    print("-" * 45)
    for name, dur, elapsed, path in rows:
        print(f"{name:<22} {dur:>9.1f}s {elapsed:>9.1f}s")

    print()
    for name, dur, elapsed, path in rows:
        print(f"  {name}: {path}")


def _probe_gemini_rungs(seg_list: list[dict], repeats: int) -> None:
    """Report which prompt shapes Gemini actually accepts, rung by rung.

    `finishReason: OTHER` comes back with promptTokenCount == totalTokenCount —
    the request was accepted and tokenized and the model produced nothing, which
    is a rejection of *what* was asked rather than of when. This isolates which
    part of the prompt is responsible by asking the same text with progressively
    less wrapped around it, several times each so a one-off 500 is not mistaken
    for a rejection. If a single rung turns out to be the culprit, fixing that is
    worth more than the whole retry ladder.

    Each row is one live synthesis call — this spends real API budget, which is
    why it is a flag rather than part of the default eval.
    """
    import gemini_tts

    chunk = _probe_request(seg_list)
    print(f"\n▶ Gemini prompt-shape probe [{gemini_tts.GEMINI_TTS_BACKEND} backend]: "
          f"{_probe_scope(seg_list, chunk)}, {repeats}x per rung")
    print(f"  {'rung':<34} {'ok':>5}  detail")

    for i, rung in enumerate(gemini_tts.RETRY_LADDER):
        ok = 0
        errors: list[str] = []
        for attempt in range(repeats):
            try:
                gemini_tts._attempt(
                    chunk, "", rung,
                    seed=gemini_tts.GEMINI_TTS_SEED + attempt,
                    read_timeout=gemini_tts._read_timeout_for(chunk),
                )
                ok += 1
            except Exception as e:
                errors.append(type(e).__name__ + ": " + str(e)[:80])
        label = f"{i} {gemini_tts._rung_label(rung)}"
        print(f"  {label:<34} {ok:>2}/{repeats}  {errors[0] if errors else ''}")

    print("\n  Read it like this: rung 0 failing while a later rung passes names the")
    print("  prompt element Gemini is rejecting. Every rung failing equally is an")
    print("  outage or a quota wall, not a prompt problem — check the error text.")


def _probe_gemini_models(seg_list: list[dict], models: list[str], repeats: int) -> None:
    """Answer rate and latency per candidate model, on the real render request.

    The rung probe asks *what shape* Gemini will accept. This asks the two
    questions that actually decide whether an episode can ride on Gemini:
    which model answers, and how long an answer takes when it comes.

    "Real" means the largest chunk of the section, not the section — see
    `_probe_request`. A section is never sent whole.

    Both were unanswerable from the nightly logs on 2026-08-28. The model was
    masked (sourced from a secret), and nothing recorded latency, so a flat
    120 s read timeout survived unexamined while three unanswered small
    requests spent a section budget between them. Run this before trusting a
    nightly run to a new model, and use the p95 to refit
    READ_TIMEOUT_MS_PER_CHAR.

    Each row is `repeats` live syntheses — this spends real API budget.
    """
    import gemini_tts

    chunk = _probe_request(seg_list)
    chars = _char_count(chunk)
    print(f"\n▶ Gemini model probe [{gemini_tts.GEMINI_TTS_BACKEND} backend]: "
          f"{_probe_scope(seg_list, chunk)}, {repeats}x per model")
    print(f"  read timeout in effect: {gemini_tts._read_timeout_for(chunk)}s")
    print(f"\n  {'model':<34} {'ok':>6}  {'median':>8} {'slowest':>8}  detail")

    for model in models:
        latencies: list[float] = []
        errors: list[str] = []
        gemini_tts.set_model_override(model)
        for attempt in range(repeats):
            started = time.monotonic()
            try:
                gemini_tts._attempt(
                    chunk, "", gemini_tts.RETRY_LADDER[0],
                    seed=gemini_tts.GEMINI_TTS_SEED + attempt,
                    read_timeout=gemini_tts._read_timeout_for(chunk),
                )
                latencies.append(time.monotonic() - started)
            except Exception as e:
                # Collapsed to one line and kept long enough to carry a
                # provider error *message*, not just its status. A 4xx body is
                # pretty-printed JSON, so at 70 chars the whole budget went on
                # "***\n  "error": ***\n    "code": 403,\n    "message": "A" —
                # the diagnosis truncated one character in. The table column is
                # wide and this is the last field on the row, so it wraps
                # harmlessly.
                detail = " ".join(str(e).split())
                errors.append(f"{type(e).__name__}: {detail[:400]}")
        gemini_tts.set_model_override(None)

        ok = f"{len(latencies)}/{repeats}"
        if latencies:
            ordered = sorted(latencies)
            median = f"{ordered[len(ordered) // 2]:.1f}s"
            slowest = f"{ordered[-1]:.1f}s"
        else:
            median = slowest = "—"
        print(f"  {model:<34} {ok:>6}  {median:>8} {slowest:>8}  "
              f"{errors[0] if errors else ''}")

    print("\n  Pin GEMINI_TTS_MODEL to whichever model answers most often — a model")
    print("  that cannot answer a real section is not made usable by the ladder.")
    print(f"  For the timeout: ms/char = slowest / {chars} chars * 1000, times a")
    print("  safety factor. A slowest well under the leash means the leash is loose.")


# Candidate voice pairs for --probe-voices, in hosts.json order (Riley, Casey).
# The parenthesised words are Google's own one-word labels for each prebuilt
# voice; they are the reason a pair is on this list and not evidence about it.
# Naming a voice "Even" does not make it even against a sing-song prior, which
# is exactly what the probe is for.
VOICE_PAIR_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("Kore", "Iapetus"),        # Firm / Clear — what the show ships today
    ("Schedar", "Charon"),      # Even / Informative
    ("Alnilam", "Gacrux"),      # Firm / Mature
    ("Rasalgethi", "Algenib"),  # Informative / Gravelly
)


def _probe_gemini_voices(
    seg_list: list[dict], pairs: list[tuple[str, str]], output_dir: Path
) -> None:
    """Render one real chunk per candidate voice pair, for listening.

    The other two probes ask whether Gemini will *answer*. This one asks what it
    sounds like when it does, because that is the question the prompt could not
    settle. The direction rewritten on 2026-09-14 — level intonation, falling
    terminals, nothing naming a bright register — went out at rung 0, unshed and
    byte-identical, on every chunk of the two episodes after it, and both still
    came back sing-song and uptalked against a script whose turns end in a period
    96% of the time. A style prompt is a nudge on this surface; the prebuilt
    voice is the lever.

    One chunk, not the section: the first one, because a section's opening is
    what a register is judged on, and one chunk is one request per pair.

    Each pair is a live synthesis — this spends real API budget.
    """
    import gemini_tts

    chunk = gemini_tts._balanced_chunks(seg_list)[0]
    print(f"\n▶ Gemini voice probe [{gemini_tts.GEMINI_TTS_BACKEND} backend]: "
          f"{len(chunk)} turns, {_char_count(chunk)} chars, "
          f"{len(pairs)} pair(s) on {gemini_tts._model_for(gemini_tts.RETRY_LADDER[0])}")

    hosts = list(_host_keys())
    written: list[tuple[str, Path]] = []
    for pair in pairs:
        label = "-".join(pair)
        out_wav = output_dir / f"voices_{label}.wav"
        gemini_tts.set_voice_override(dict(zip(hosts, pair)))
        try:
            t0 = time.time()
            gemini_tts.generate_gemini_tts_for_section(chunk, out_wav)
            stats = _audio_stats(out_wav)
            print(f"  ✅ {label:<24} {stats['duration_s']:>6}s  "
                  f"{time.time() - t0:>5.1f}s to render  {out_wav}")
            written.append((label, out_wav))
        except Exception as e:
            print(f"  ⚠️  {label:<24} {type(e).__name__}: {' '.join(str(e).split())[:200]}")
        finally:
            gemini_tts.set_voice_override(None)

    for note in gemini_tts.drain_degradations():
        print(f"  ::warning:: {note}")

    if written:
        print("\n  Listen to them back to back on the same passage. What to listen"
              "\n  for is the terminal of a declarative sentence: it should fall and"
              "\n  stay fallen. Pin the winner in hosts.json `gemini_voice` — that is"
              "\n  the one change to this that does not depend on the model reading"
              "\n  the direction.")


def _host_keys() -> list[str]:
    """Host keys in hosts.json order — the order VOICE_PAIR_CANDIDATES uses."""
    from config_loader import load_hosts_config
    return list(load_hosts_config())


def _parse_voice_pairs(
    raw: str | None, default: tuple[tuple[str, str], ...] = VOICE_PAIR_CANDIDATES
) -> list[tuple[str, str]]:
    """`--voice-pairs "Kore/Iapetus,Schedar/Charon"` → [(Kore, Iapetus), ...]."""
    if not raw:
        return list(default)
    pairs = []
    for item in raw.split(","):
        names = [n.strip() for n in item.split("/") if n.strip()]
        if len(names) != 2:
            raise SystemExit(f"--voice-pairs wants Riley/Casey per entry, got {item!r}")
        pairs.append((names[0], names[1]))
    return pairs


def main():
    parser = argparse.ArgumentParser(description="Compare OpenAI vs Gemini TTS for Cariboo Signals")
    parser.add_argument(
        "--section",
        choices=["welcome", "news", "community_spotlight", "deep_dive", "all"],
        default="all",
    )
    parser.add_argument("--output-dir", default=os.path.join(tempfile.gettempdir(), "tts-eval"))
    parser.add_argument("--skip-openai", action="store_true")
    parser.add_argument("--skip-gemini", action="store_true")
    parser.add_argument("--podcasts-dir", default="podcasts")
    parser.add_argument(
        "--probe-gemini", action="store_true",
        help="Instead of comparing providers, ask Gemini the same text with "
             "progressively less prompt around it, to find which element it rejects",
    )
    parser.add_argument(
        "--probe-models", action="store_true",
        help="Instead of comparing providers, measure answer rate and latency "
             "for each candidate Gemini model on a real section request",
    )
    parser.add_argument(
        "--probe-voices", action="store_true",
        help="Instead of comparing providers, render one real chunk with each "
             "candidate Gemini voice pair, so the register can be picked by ear",
    )
    parser.add_argument(
        "--voice-pairs",
        help="Voice pairs for --probe-voices or --audition-chirp as Riley/Casey, "
             "comma-separated (default: that mode's candidate list)",
    )
    parser.add_argument(
        "--audition-chirp", action="store_true",
        help="Also render the section on Google Chirp 3 HD, once per voice pair",
    )
    parser.add_argument(
        "--probe-repeats", type=int, default=3,
        help="Calls per rung/model in probe modes (each one spends budget)",
    )
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    podcasts_dir = Path(args.podcasts_dir)

    print(f"Loading latest podcast script from {podcasts_dir}/...")
    data = _find_latest_script(podcasts_dir)
    if not data:
        print(f"❌ No podcast_data_*.json or podcast_script_*.txt found in {podcasts_dir}/")
        sys.exit(1)

    script_text = data.get("script") or data.get("raw_script") or ""
    if not script_text:
        print("❌ Script field not found in podcast data JSON")
        sys.exit(1)

    print("Parsing script into sections...")
    all_segments = _load_segments(script_text)

    sections_to_eval = (
        ["welcome", "news", "community_spotlight", "deep_dive"]
        if args.section == "all"
        else [args.section]
    )

    if args.probe_gemini or args.probe_models or args.probe_voices:
        import gemini_tts
        # Backend-aware: the cloud backend authenticates with a service account,
        # not GEMINI_API_KEY, and the probe routes through the same backend the
        # nightly would. Set GEMINI_TTS_BACKEND=cloud to measure the Cloud TTS
        # surface before trusting a nightly to it.
        if not gemini_tts.gemini_available():
            need = (
                "GOOGLE_APPLICATION_CREDENTIALS"
                if gemini_tts.GEMINI_TTS_BACKEND == "cloud"
                else "GEMINI_API_KEY"
            )
            print(f"❌ Gemini probes need {need} ({gemini_tts.GEMINI_TTS_BACKEND} backend)")
            sys.exit(1)
        # dict.fromkeys dedupes while keeping order, for when both env vars name
        # the same model and there is no second thing to try.
        models = list(dict.fromkeys(
            (gemini_tts.GEMINI_TTS_MODEL, gemini_tts.GEMINI_TTS_FALLBACK_MODEL)
        ))
        for section in sections_to_eval:
            seg_list = all_segments.get(section, [])
            if not seg_list:
                print(f"  Skipping {section}: no segments found")
                continue
            if args.probe_models:
                _probe_gemini_models(seg_list, models, args.probe_repeats)
            if args.probe_gemini:
                _probe_gemini_rungs(seg_list, args.probe_repeats)
            if args.probe_voices:
                _probe_gemini_voices(
                    seg_list, _parse_voice_pairs(args.voice_pairs), output_dir
                )
        return

    chirp_ok = True
    for section in sections_to_eval:
        seg_list = all_segments.get(section, [])
        if not seg_list:
            print(f"  Skipping {section}: no segments found")
            continue

        chars = _char_count(seg_list)
        estimated_gemini_cost = chars / 1_000 * 0.04  # Flash TTS ≈ $0.04/1k chars
        print(f"\n▶ {section}: {len(seg_list)} turns, {chars} chars "
              f"(~${estimated_gemini_cost:.4f} Gemini Flash)")

        openai_result = None
        gemini_result = None

        if not args.skip_openai and os.getenv("OPENAI_API_KEY"):
            print(f"  Generating OpenAI TTS for {section}...")
            try:
                openai_result = _generate_openai_section(seg_list, section, output_dir)
            except Exception as e:
                print(f"  ⚠️  OpenAI failed: {e}")
        elif not args.skip_openai:
            print("  Skipping OpenAI: OPENAI_API_KEY not set")

        if not args.skip_gemini:
            import gemini_tts
            if gemini_tts.gemini_available():
                print(f"  Generating Gemini multi-speaker TTS for {section} "
                      f"[{gemini_tts.GEMINI_TTS_BACKEND} backend]...")
                try:
                    gemini_result = _generate_gemini_section(seg_list, section, output_dir)
                except Exception as e:
                    print(f"  ⚠️  Gemini failed: {e}")
            else:
                print(f"  Skipping Gemini: not configured for the "
                      f"{gemini_tts.GEMINI_TTS_BACKEND} backend")

        _print_report(section, openai_result, gemini_result)

        if args.audition_chirp:
            pairs = _parse_voice_pairs(args.voice_pairs, CHIRP_PAIR_CANDIDATES)
            chirp_ok = _audition_chirp(seg_list, section, pairs, output_dir) and chirp_ok

    if not chirp_ok:
        print("\n❌ At least one Chirp pair did not render")
        sys.exit(1)

    print(f"\n✅ Evaluation complete. Files in: {output_dir}")
    print("Listen to the output files and compare naturalness at speaker transitions.")


if __name__ == "__main__":
    main()
