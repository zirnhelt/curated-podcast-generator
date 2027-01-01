#!/usr/bin/env python3
"""
Configuration loader — loads all show content from config/ directory.
Single-file swap point for a future DB-backed or per-tenant config layer.
"""

import json
import os
import sys
import re
import tempfile
from datetime import date, timedelta
from email.utils import parseaddr
from functools import lru_cache
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).parent
CONFIG_DIR = BASE_DIR / "config"

# Listener mail (podcasts/email_queue.json) lives in the private curator-data repo, shared
# with super-rss-feed. CI checks it out into _data/ and sets CURATOR_DATA_DIR; unset,
# paths resolve against this repo (git-ignored), so local runs and tests need no env.
DATA_DIR_ENV = "CURATOR_DATA_DIR"


def private_path(rel: str) -> Path:
    """`rel` under $CURATOR_DATA_DIR when set, else under this repo.

    A set but missing root raises: a failed checkout must not read as an empty queue.
    """
    root = os.environ.get(DATA_DIR_ENV)
    if not root:
        return BASE_DIR / rel
    root_path = Path(root)
    if not root_path.is_dir():
        raise FileNotFoundError(f"{DATA_DIR_ENV}={root} does not exist (private data checkout failed?)")
    return root_path / rel

# One switch for every Haiku call in the show. Haiku 5.5 replaced Haiku 4.5 on
# 2026-10-08 at a tenth of the price ($0.10/$0.50 per MTok). It thinks unless
# told not to, so its small calls pass thinking=thinking_off(model).
HAIKU_MODEL = os.getenv("CLAUDE_HAIKU_MODEL") or "claude-haiku-5-5"

# One switch for every Sonnet role in the show (script, polish, cold open,
# research, anchor, weekly review). The workflows pass the CLAUDE_SONNET_MODEL
# repository variable through, so moving the whole show to another model (or
# back) is a settings change, not a commit. An unset variable arrives as "",
# hence `or` rather than a getenv default. The roles keep the name but default
# to Haiku 5.5 since 2026-10-08, at a twentieth of Sonnet 5's price; the Opus
# polish escalation stays the quality backstop. Set the variable to
# claude-sonnet-5 to move them back.
SONNET_MODEL = os.getenv("CLAUDE_SONNET_MODEL") or HAIKU_MODEL


# Models that answer every "thinking off" setting with a 400.
_ALWAYS_THINKS = ("claude-opus-5-5", "claude-opus-5-6", "claude-sonnet-5-6")
# Extra max_tokens for a small call on one of them, since thinking shares the
# budget with the answer. Only what is used is billed.
THINKING_HEADROOM = 4000


def thinking_off(model: str) -> dict:
    """The lowest thinking setting `model` accepts, for small structured calls.

    Sonnet 5 and Haiku 5.5 take {"type": "disabled"} (Haiku 5.5 only at effort
    `high` or below; its default is `medium`). Sonnet 5.5 answers that with a
    400 and offers {"type": "between_tools"} instead: no extended thinking,
    effort `high` or below, and no other field inside `thinking`. Only Sonnet
    5.5 accepts between_tools, so the choice has to follow the model, never be
    hard-coded. Opus 5.5 and the 5.6 models can't turn thinking off at all:
    they get adaptive, and need the low effort and headroom `quick_call` adds.
    """
    if model.startswith(_ALWAYS_THINKS):
        return {"type": "adaptive"}
    if model.startswith("claude-sonnet-5-5"):
        return {"type": "between_tools"}
    return {"type": "disabled"}


def quick_call(model: str, max_tokens: int, output_config: dict | None = None) -> dict:
    """The thinking, budget and output kwargs of a small call that needs no reasoning.

    Where thinking can be turned off, exactly `max_tokens` with it off. Where it
    can't, the lowest effort plus room to think. Use it for any small call whose
    model a CLAUDE_*_MODEL variable can point at a Sonnet or an Opus.
    """
    kwargs = {"thinking": thinking_off(model), "max_tokens": max_tokens}
    if model.startswith(_ALWAYS_THINKS):
        kwargs["max_tokens"] += THINKING_HEADROOM
        output_config = {"effort": "low", **(output_config or {})}
    if output_config:
        kwargs["output_config"] = output_config
    return kwargs


# Lives here for the same reason atomic_write_text does: weekly_anchor parses
# JSON out of Claude and may not import the pipeline.
def json_output_config(schema: dict) -> dict:
    """An `output_config` that constrains the reply to `schema`.

    Replaces the strip-the-fences-and-hope pattern these calls used to carry:
    each one asked in prose for "ONLY JSON", then hand-peeled ``` fences before
    json.loads and kept a fallback for the days the model added a preamble
    anyway. Constraining the format server-side removes that failure mode. The
    fallbacks stay — a constrained response is still a response that can fail
    to arrive.

    Deliberately carries no `effort` key: most callers are small Haiku calls
    made through client.messages.create with thinking off, where the default
    effort is right. A caller that wants both passes one merged dict.

    Every object node is stamped `additionalProperties: false` on the way
    through, because the API rejects the schema outright without it and the
    rejection is invisible until it fires in production: `_FINDING_SCHEMA`
    shipped one level short on 2026-08-24 and the roadmap distiller 400'd
    every night from then, returning zero findings while the run stayed green.
    The nine schemas that already say so are unchanged by this — it is a floor,
    not an override — and this is the one choke point every caller passes.
    """
    return {"format": {"type": "json_schema", "schema": _closed(schema)}}


def _closed(node: Any) -> Any:
    """Copy `node`, setting `additionalProperties: false` on every object."""
    if isinstance(node, list):
        return [_closed(v) for v in node]
    if not isinstance(node, dict):
        return node
    out = {k: _closed(v) for k, v in node.items()}
    if out.get("type") == "object":
        out["additionalProperties"] = False
    return out


# Lives here rather than in podcast_generator so psa_selector can use it too
# without a circular import — this is the module every other one already loads.
def atomic_write_text(path, text: str, encoding: str = "utf-8") -> None:
    """Write text to path via a sibling temp file + os.replace.

    Every state file in this project was previously opened 'w' and truncated in
    place. A crash or OOM mid-write left truncated JSON, which the loaders
    swallow as {} — silently discarding a 35- or 90-day history. os.replace is
    atomic within a filesystem, so a reader sees either the old file or the new.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        # Leaving .tmp files behind would accumulate in podcasts/ over months.
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_json(path, data, **dump_kwargs) -> None:
    """json.dump to path atomically. Defaults match the call sites it replaces."""
    dump_kwargs.setdefault("indent", 2)
    atomic_write_text(path, json.dumps(data, **dump_kwargs))

@lru_cache(maxsize=1)
def load_podcast_config():
    """Load main podcast configuration (cached)."""
    with open(CONFIG_DIR / "podcast.json", 'r') as f:
        return json.load(f)

def load_runtime() -> dict:
    """Reliability knobs (`config/podcast.json` -> `runtime`): the evolution policy's
    podcast-side envelope (evolution/tunables.yaml). Empty when the block is absent."""
    try:
        with open(CONFIG_DIR / "podcast.json", 'r') as f:
            runtime = json.load(f).get("runtime")
    except (OSError, json.JSONDecodeError):
        return {}
    return runtime if isinstance(runtime, dict) else {}


def runtime_int(key: str, env_var: str, default: int) -> int:
    """Environment variable > `runtime` block > code default."""
    if os.getenv(env_var):
        return int(os.environ[env_var])
    value = load_runtime().get(key)
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


@lru_cache(maxsize=1)
def load_hosts_config():
    """Load host personalities and settings (cached)."""
    with open(CONFIG_DIR / "hosts.json", 'r') as f:
        return json.load(f)

@lru_cache(maxsize=1)
def load_pronunciations() -> dict:
    """Name -> spoken alias, applied in order before OpenAI and Gemini synthesis (cached).

    A missing file costs pronunciation, never the episode, so it reads as empty.
    """
    try:
        with open(CONFIG_DIR / "pronunciations.json", 'r', encoding='utf-8') as f:
            return json.load(f).get("aliases", {})
    except (OSError, ValueError) as e:
        print(f"⚠️  config/pronunciations.json unreadable ({e}) — names spoken as written")
        return {}

@lru_cache(maxsize=1)
def load_ipa() -> dict[str, str]:
    """Respelling -> IPA for the names Chirp is given exact sounds for (cached).

    Keyed by the respelling because that is what the voice is sent, so a name Chirp won't
    take in IPA is still read the way the table spells it.
    """
    aliases = load_pronunciations()
    try:
        with open(CONFIG_DIR / "pronunciations.json", 'r', encoding='utf-8') as f:
            table = json.load(f).get("ipa", {})
        return {aliases[name]: entry["ipa"] for name, entry in table.items()}
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"⚠️  IPA in config/pronunciations.json unusable ({type(e).__name__}: {e}) — respellings only")
        return {}

@lru_cache(maxsize=1)
def load_indigenous_nations():
    """Nation names and aliases the territory check recognises (cached).

    A style file must never be able to fail a run — the same rule
    `score_script` follows with `_FALLBACK_TELL_PATTERNS`. A missing or
    unreadable file here means the territory check finds no nation to look up
    and stands down, which is the behaviour before the check existed.
    """
    try:
        with open(CONFIG_DIR / "indigenous_nations.json", 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


@lru_cache(maxsize=1)
def load_themes_config():
    """Load daily themes (cached)."""
    with open(CONFIG_DIR / "themes.json", 'r') as f:
        return json.load(f)

@lru_cache(maxsize=1)
def load_credits_config():
    """Load credits information (cached)."""
    with open(CONFIG_DIR / "credits.json", 'r') as f:
        return json.load(f)

@lru_cache(maxsize=1)
def load_interests():
    """Load Claude scoring interests as plain text (cached)."""
    with open(CONFIG_DIR / "interests.txt", 'r') as f:
        return f.read()

@lru_cache(maxsize=1)
def load_prompts_config():
    """Load Claude API prompts (cached)."""
    with open(CONFIG_DIR / "prompts.json", 'r') as f:
        return json.load(f)

@lru_cache(maxsize=1)
def load_psa_organizations():
    """Load PSA organizations roster (cached)."""
    with open(CONFIG_DIR / "psa_organizations.json", 'r') as f:
        return json.load(f)["organizations"]

@lru_cache(maxsize=1)
def load_psa_events():
    """Load PSA events calendar (cached)."""
    with open(CONFIG_DIR / "psa_events.json", 'r') as f:
        return json.load(f)["events"]

@lru_cache(maxsize=1)
def load_blocklist():
    """Load content blocklist (cached)."""
    blocklist_path = CONFIG_DIR / "blocklist.json"
    if blocklist_path.exists():
        with open(blocklist_path, 'r') as f:
            return json.load(f)
    return {"title_keywords": []}

def _gmail_dmarc_pass(auth_results: str, domain: str) -> bool:
    """True if Gmail's Authentication-Results says DMARC passed for ``domain``.

    The header must be Gmail's own (authserv-id ``mx.google.com``; a receiving
    server prepends its header, so the first one is the one read). Every
    ``dmarc=`` result in it must be ``pass`` for ``header.from=<domain>``: the
    envelope sender is printed in the same header and is the sender's to choose
    (``smtp.mailfrom=dmarc=pass@evil.test``), so a forger can add text that looks
    like a pass but can never remove Gmail's genuine ``dmarc=fail``.
    """
    authserv, _, results = (auth_results or "").partition(";")
    if authserv.strip().lower() != "mx.google.com":
        return False
    dmarc = [part.split() for part in results.lower().split(";")
             if part.split() and part.split()[0].startswith("dmarc=")]
    return bool(dmarc) and all(
        tokens[0] == "dmarc=pass" and f"header.from={domain}" in tokens for tokens in dmarc)


_warned_producer = False


def is_producer_sender(from_address: str, auth_results: str = "") -> bool:
    """True if an email came from the show's own production side, not a listener.

    Lives here rather than in email_ingest for the same reason atomic_write_text
    does: the ingest script stamps the flag onto the queued item and the pipeline
    reads it back, and neither may import the other. Matched on the raw From
    header before it is masked for storage — a masked address ("z***@gmail.com")
    is not identity, it matches every gmail sender whose name starts with z.

    The match is the parsed address, exactly: a display name or a look-alike
    domain can contain the producer's address without being it. From is also
    forgeable, so Gmail must report a DMARC pass for that address's domain
    (``_gmail_dmarc_pass``). Without it the sender is a listener: the failure
    costs one misattributed thank-you, not a stranger's text aired as the show's
    own catch.
    """
    global _warned_producer
    if not os.environ.get("PRODUCER_EMAILS", "").strip() and not _warned_producer:
        _warned_producer = True
        print("⚠️  PRODUCER_EMAILS is unset: the producer's own mail will read as a listener's",
              file=sys.stderr)
    addr = parseaddr(from_address or "")[1].lower()
    if "@" not in addr or not _gmail_dmarc_pass(auth_results, addr.rsplit("@", 1)[1]):
        return False
    cfg = load_blocklist().get("email_producer_senders", {})
    # The producer's own addresses come from the PRODUCER_EMAILS secret (comma-separated),
    # so the public repo never carries them; the config list stays for non-personal ones.
    addresses = list(cfg.get("addresses", [])) + os.environ.get("PRODUCER_EMAILS", "").split(",")
    if addr in {a.strip().lower() for a in addresses if a.strip()}:
        return True
    return any(p.lower() in addr for p in cfg.get("patterns", []) if p)


@lru_cache(maxsize=1)
def load_disciplines_config():
    """Load science/topic discipline hierarchy for news roundup grouping (cached)."""
    disciplines_path = CONFIG_DIR / "disciplines.json"
    if disciplines_path.exists():
        with open(disciplines_path, 'r') as f:
            return json.load(f)
    return {"groups": {}}

@lru_cache(maxsize=1)
def load_bespoke_hosts():
    """The fuller host personalities written for the retired long-form show (cached).
    The daily show's host memory is still seeded from them (`_build_bespoke_anchors`)."""
    with open(CONFIG_DIR / "bespoke_hosts.json", 'r') as f:
        return json.load(f)["default_bespoke"]

@lru_cache(maxsize=1)
def load_super_cycles_config():
    """Load multi-week focus cycles within daily themes (cached). Returns {} if file absent."""
    path = CONFIG_DIR / "super_cycles.json"
    if not path.exists():
        return {}
    with open(path, 'r') as f:
        return json.load(f)

@lru_cache(maxsize=1)
def load_weekly_anchors_config():
    """Load the weekly anchor-question pool (cached). Returns {} if file absent."""
    path = CONFIG_DIR / "weekly_anchors.json"
    if not path.exists():
        return {}
    with open(path, 'r') as f:
        return json.load(f)

def load_meta_moment_briefs() -> dict:
    """Air date -> a Meta Moment the producer approved for air (config/meta_moment_briefs.json).
    {} if the file is absent; an unreadable one raises, and the caller falls back."""
    path = CONFIG_DIR / "meta_moment_briefs.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))["briefs"]


def ipa_name_count() -> int:
    """How many names pronunciations.json gives exact sounds (its `ipa` table, 0 without one)."""
    path = CONFIG_DIR / "pronunciations.json"
    return len(json.loads(path.read_text(encoding="utf-8")).get("ipa") or {})


@lru_cache(maxsize=1)
def load_ai_tells_config():
    """Load the AI speech-tell corpus (cached). Returns {} if file absent.

    Optional by design: score_script falls back to its built-in pattern dict and
    the ledger no-ops, so a missing or malformed file costs style enforcement,
    never a run.
    """
    path = CONFIG_DIR / "ai_tells.json"
    if not path.exists():
        return {}
    with open(path, 'r') as f:
        return json.load(f)

@lru_cache(maxsize=1)
def load_standing_notes() -> tuple:
    """The producer's standing notes, one per non-comment line (cached).

    A missing file means no notes, never a failed run.
    """
    path = CONFIG_DIR / "standing_notes.txt"
    if not path.exists():
        return ()
    return tuple(line.strip() for line in path.read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.lstrip().startswith("#"))


def format_standing_notes_block(for_factcheck: bool = False) -> str:
    """Render the standing notes for a prompt, or '' when there are none.

    The script writer is told to follow them; the fact-check passes are told a
    script that breaks one is wrong and to correct it. Either way they are rules
    for the hosts, never a list to read on air.
    """
    notes = load_standing_notes()
    if not notes:
        return ""
    if for_factcheck:
        lead = ("STANDING PRODUCER NOTES — the script must respect every one of these. "
                "Where it breaks one, correct the line; never read the notes on air:")
    else:
        lead = ("STANDING PRODUCER NOTES — these apply to every episode. Follow them; "
                "never read them on air:")
    return "\n\n" + lead + "\n" + "\n".join(f"- {n}" for n in notes) + "\n"


def format_static_tell_block():
    """The config-only half of the burned-phrase block: hard bans plus the rhythm
    budget. Lives here so episode_review.py can use it without importing the
    whole pipeline — same reason atomic_write_text does.

    podcast_generator composes this with the dynamic ledger half.
    """
    tells = load_ai_tells_config()
    hard = [p for p in tells.get('hard_banned', []) if p.strip()]
    rhythm = tells.get('rhythm', {})
    if not hard and not rhythm:
        return ""

    lines = []
    if hard:
        lines.append("BURNED PHRASES — do not use any of these, in any form:")
        lines.append("  " + ", ".join(f'"{p}"' for p in hard))
        lines.append(
            "  For an intensifier, do not substitute a synonym either — swapping one "
            "for another is the same tic wearing a hat. Delete it, or replace it with "
            "the specific detail that made you want to emphasise. The phrases placing "
            "the episode at night are a different case and DO take a substitution: "
            "this show is heard in the morning, so the day is the right word."
        )
    if rhythm:
        lines.append(
            f"RHYTHM BUDGET: at least {rhythm.get('min_short_turns', 8)} turns under "
            f"{rhythm.get('short_turn_max_words', 15)} words; fewer than "
            f"{rhythm.get('max_em_dashes_per_1k_words', 8)} em dashes per thousand words; "
            f"the \"not X, it's Y\" flip at most "
            f"{rhythm.get('max_antithesis_per_script', 2)} times. Uniform turn length and "
            "a dash before every elaboration is what machine prose sounds like."
        )
    return "\n".join(lines)


@lru_cache(maxsize=1)
def load_notable_dates():
    """Load notable dates calendar for theme-aligned secondary mentions (cached)."""
    path = CONFIG_DIR / "notable_dates.json"
    if path.exists():
        with open(path, 'r') as f:
            return json.load(f)["dates"]
    return []

def get_chirp_voice_for_host(host_key: str) -> str:
    """Get Google Chirp 3 HD voice name for a host."""
    return load_hosts_config()[host_key]["chirp_voice"]


def get_kokoro_voice_for_host(host_key: str) -> str:
    """Get the backup voice's (Kokoro) voice name for a host."""
    return load_hosts_config()[host_key]["kokoro_voice"]


def get_pitch_for_host(host_key: str) -> float:
    """Semitones to shift a host's Chirp voice (negative is lower, defaults to 0)."""
    return load_hosts_config()[host_key].get("pitch_semitones", 0)


def get_gemini_voice_for_host(host_key):
    """Get Gemini TTS prebuilt voice name for a host."""
    return load_hosts_config()[host_key]["gemini_voice"]

def get_gemini_audio_profile_for_host(host_key):
    """One-line vocal profile for the Gemini prompt's AUDIO PROFILE section.

    Short by design: it names who the voice is, not how the show sounds. The
    show-level direction is prompts.json's gemini_tts.style_prompt.
    """
    return load_hosts_config()[host_key].get("gemini_audio_profile", "")

def get_speed_for_host(host_key):
    """Get the speaking-rate multiplier for a host (defaults to 1.0)."""
    return load_hosts_config()[host_key].get("speed", 1.0)

def _stage_direction_cues():
    directions = (load_prompts_config().get("gemini_tts", {})
                  .get("stage_directions", {}))
    return (list(directions.get("whitelist", [])),
            list(directions.get("legacy_whitelist", [])))


@lru_cache(maxsize=2)
def _stage_direction_pattern(retired_only=False):
    """Compiled pattern matching whitelisted [tag] / (cue) directions, or None.

    Both delimiters, and both whitelists. Cues are written `[thoughtfully]` now
    that the Gemini prompt is scaffolded the way the model documents, but every
    script already on disk carries the older `(wry)` parentheticals and a
    re-render of one still has to strip them for the Chirp path.

    retired_only=True narrows it to the cues the whitelist no longer offers —
    what a *Gemini* re-render of an old script has to drop even on the rung that
    keeps cues, since nothing in the prompt tells the model what a retired cue
    means. That is how `[short pause]` reached air on 2026-09-13: a duration
    cue is an instruction with no performance attached, so the model read it.
    """
    whitelist, legacy = _stage_direction_cues()
    cues = [c for c in legacy if c.lower() not in {w.lower() for w in whitelist}] \
        if retired_only else whitelist + legacy
    if not cues:
        return None
    alternatives = "|".join(re.escape(c) for c in dict.fromkeys(cues))
    return re.compile(
        r"\s*(?:\((?:" + alternatives + r")\)|\[(?:" + alternatives + r")\])",
        re.IGNORECASE,
    )

def strip_stage_directions(text):
    """Remove whitelisted delivery cues from *text*.

    Gemini TTS performs these cues; every other provider would read them
    aloud, so their synthesis paths strip them first. Whitelist-driven so
    genuine parenthetical dialog is never touched.
    """
    pattern = _stage_direction_pattern()
    return pattern.sub("", text) if pattern else text


def strip_retired_stage_directions(text):
    """Remove only the cues the whitelist has retired, keeping the live ones.

    The Gemini path hands cues through verbatim on the rungs that keep them, so
    a script written under an older whitelist would still ship a cue the prompt
    no longer explains. This is the one filter that runs on that path.
    """
    pattern = _stage_direction_pattern(retired_only=True)
    return pattern.sub("", text) if pattern else text

def render_credits_text(tts_credit):
    """Plain-text credits block with the TTS provider line filled in."""
    return load_credits_config()["text"].replace("{tts_credit}", tts_credit)

def get_theme_for_day(weekday):
    """Get theme for specific day of week (0=Monday, 6=Sunday)."""
    return load_themes_config()[str(weekday)]["name"]

def get_focus_for_day(weekday: int, d: date):
    """Return the super-cycle focus dict for *weekday* on date *d*, or None.

    Cycle position is calendar-derived — (toordinal // 7) % cycle length — so it
    is stateless, idempotent across re-runs, and predictable weeks ahead. Days
    without a configured cycle (e.g. Saturday) return None and run the plain
    daily theme.
    """
    cycle = load_super_cycles_config().get(str(weekday), {}).get("cycle", [])
    if not cycle:
        return None
    index = (d.toordinal() // 7) % len(cycle)
    focus = dict(cycle[index])
    focus["index"] = index
    focus["cycle_length"] = len(cycle)
    return focus

def get_event_focus_for_day(weekday: int, d: date) -> dict | None:
    """Return the theme's `event_focus` dict if *d* falls inside its window.

    The fourth selection layer — theme, then super-cycle focus, then weekly
    anchor, then this — and the only temporary one: a named civic event the show
    should center for as long as it is live, then stop. Like `get_focus_for_day` it is calendar-derived rather than stateful,
    so a re-render weeks later reproduces the same answer — but unlike the
    focus it is bounded by explicit `start`/`end` dates rather than a rotation,
    because an election has a date and a rotation does not.

    Unlike the super-cycle focus, an event focus IS named on air: the focus is a
    curation device, an election is an editorial fact listeners need.
    """
    event = load_themes_config().get(str(weekday), {}).get("event_focus")
    if not event:
        return None
    try:
        start = date.fromisoformat(event["start"])
        end = date.fromisoformat(event["end"])
    except (KeyError, ValueError):
        return None
    return dict(event) if start <= d <= end else None

def get_active_event_focus(d: date) -> dict | None:
    """The in-window `event_focus` of ANY theme on date *d*, or None.

    `get_event_focus_for_day` answers "is TODAY'S theme running an event", which
    is the question the deep-dive lens asks. This answers "is an event running
    at all", which is the question every other day of the week has to ask: the
    Williams Lake election is configured on the civic theme, so a Tuesday
    lookup by weekday returns None and a nomination story breaking on Tuesday
    would never be booked back for it.

    Carries `weekday` so the caller knows which day the event belongs to.
    """
    for weekday, info in load_themes_config().items():
        event = info.get("event_focus")
        if not event:
            continue
        try:
            start = date.fromisoformat(event["start"])
            end = date.fromisoformat(event["end"])
        except (KeyError, ValueError):
            continue
        if start <= d <= end:
            return {**event, "weekday": int(weekday)}
    return None

def _in_window(event: dict, d: date) -> bool:
    try:
        return date.fromisoformat(event["start"]) <= d <= date.fromisoformat(event["end"])
    except (KeyError, ValueError):
        return False

def get_research_events(weekday: int, d: date) -> list:
    """Every in-window event whose ballot the research pass may sweep on *d*.

    The day's own theme `event_focus` (flagged `_own_day`) comes first: it is a
    standing assignment. `podcast.json` → `all_week_events` follow: an election
    that is not any one theme's (the 2026 provincial snap vote) and is swept on
    whichever day the episode carries its material, which the caller decides.
    """
    events = []
    own = get_event_focus_for_day(weekday, d)
    if own:
        events.append({**own, "_own_day": True})
    for event in load_podcast_config().get("all_week_events", []):
        if _in_window(event, d):
            events.append({**event, "_own_day": False})
    return events

def get_upcoming_day_slots(d: date, horizon_days: int = 14) -> list:
    """Enumerate (date, weekday, theme_name, focus|None) for each day after *d*.

    Used by the article-holding router to find the soonest day an off-theme
    article belongs to. Excludes *d* itself.

    Every day in the horizon gets a slot, including days with no super-cycle
    (Saturday). This used to emit focus-bearing days only, and match on focus
    keywords alone: a forestry story on a Monday found no home because Tuesday's
    focus was Agriculture & Ranching that week, even though forestry is a
    Tuesday *theme* keyword outright. The theme is the day's standing identity
    and the focus only narrows it, so the router needs both.
    """
    slots = []
    for offset in range(1, horizon_days + 1):
        day = d + timedelta(days=offset)
        slots.append((
            day,
            day.weekday(),
            get_theme_for_day(day.weekday()),
            get_focus_for_day(day.weekday(), day),
        ))
    return slots

def message_text(response) -> str:
    """Concatenate all text blocks from an Anthropic message response.

    Reasoning-capable models (e.g. claude-sonnet-5) may lead with a
    ThinkingBlock, so response.content[0] is not guaranteed to be a text block.
    Join every text block instead of indexing, which crashes on non-text leads.
    """
    return "".join(block.text for block in response.content if block.type == "text")

def get_all_config():
    """Load all configuration at once."""
    return {
        'podcast': load_podcast_config(),
        'hosts': load_hosts_config(),
        'themes': load_themes_config(),
        'credits': load_credits_config(),
        'interests': load_interests(),
        'prompts': load_prompts_config(),
        'psa_organizations': load_psa_organizations(),
        'psa_events': load_psa_events(),
        'blocklist': load_blocklist(),
        'super_cycles': load_super_cycles_config(),
        'weekly_anchors': load_weekly_anchors_config(),
        'ai_tells': load_ai_tells_config()
    }

if __name__ == "__main__":
    # Test the config loader
    print("Testing configuration loader...")
    
    config = get_all_config()
    
    print(f"\n📻 Podcast: {config['podcast']['title']}")
    print(f"🎙️  Hosts: {', '.join(config['hosts'].keys())}")
    print(f"📅 Themes: {len(config['themes'])} daily themes")
    print(f"✅ Credits loaded: {len(config['credits']['structured'])} items")
    print(f"📝 Interests: {len(config['interests'])} characters")
    print(f"🤖 Prompts: {len(config['prompts'])} prompt templates")
    
    print("\n✅ All configs loaded successfully!")
