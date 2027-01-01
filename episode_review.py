#!/usr/bin/env python3
"""Daily editorial review of the episode-generation run, published to the site.

Runs at the end of the day's last scheduled trigger (see the `review` job in
daily-podcast.yml). The concurrency group serializes the three crons, so by then
the earlier triggers have exited — which matters, because a run that never
started is often the day's story. On 2026-08-19 two of the three triggers were
cancelled while pending and the survivor waited 2h12m for a runner; none of that
is visible from inside the run that made the episode.

So the facts come from two places: the Actions API for what happened *to* the
runs, and the generating run's job log for what happened *inside* one. Claude
turns the merged facts into prose; the numbers table is templated here, because
a model that can restate a number can also restate it wrong.

Then the day's findings are folded into ROADMAP.md, because a review nobody
distils is a review nobody acts on — see the roadmap section below.

    python episode_review.py                          # today, Pacific
    python episode_review.py --date 2026-08-19
    python episode_review.py --log run.log --no-llm   # parse a saved log, no spend
    python episode_review.py --no-roadmap             # publish only, leave the roadmap
    python episode_review.py --backfill-adherence     # fill the heatmap's past nights

Writes podcasts/reviews/episode-review-YYYY-MM-DD.html, regenerates
episode-reviews.xml — which the site deploys and super-rss-feed subscribes to
like any other source — and updates ROADMAP.md plus podcasts/roadmap_ledger.json.
"""

from __future__ import annotations

import argparse
import ast
import glob
import json
import math
import os
import re
import sys
import textwrap
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import requests

import outside_grader
from config_loader import (
    HAIKU_MODEL,
    atomic_write_json,
    atomic_write_text,
    format_static_tell_block,
    get_event_focus_for_day,
    get_focus_for_day,
    get_theme_for_day,
    json_output_config,
    load_prompts_config,
    message_text,
    quick_call,
    thinking_off,
)

API_ROOT = "https://api.github.com"
REPO = os.getenv("GITHUB_REPOSITORY", "zirnhelt/curated-podcast-generator")
WORKFLOW_FILE = "daily-podcast.yml"
GENERATING_JOB = "generate-podcast"

SITE_URL = os.getenv("SITE_BASE_URL", "https://zirnhelt.github.io/curated-podcast-generator")
REVIEWS_DIR = Path("podcasts/reviews")
INDEX_FILE = REVIEWS_DIR / "index.json"
FEED_FILE = Path("episode-reviews.xml")
FEED_LIMIT = 30

REVIEW_MODEL = os.getenv("CLAUDE_REVIEW_MODEL") or HAIKU_MODEL
REVIEW_MAX_TOKENS = 2200

# Where the day's runs come from, by UTC hour (BC is permanent UTC-7). The
# ladder arrives as workflow_dispatch from the Cloudflare Worker, which fires on
# the minute; the one GitHub cron left is the 4:05 AM backstop, and GitHub fires
# that late — so its drift is kept as a fact rather than smoothed away. Until
# 2026-09-23 this still mapped the retired three-cron ladder: the backstop read
# as "Fallback 2, 291 minutes late" and the Worker's rungs as manual runs, and
# the roadmap carried both as a problem for three weeks.
LADDER_HOURS = {8: "Primary (1:05 AM Pacific)",
                9: "Fallback 1 (2:05 AM Pacific)",
                10: "Fallback 2 (3:05 AM Pacific)"}
BACKSTOP_HOUR, BACKSTOP_LABEL = 11, "Backstop (4:05 AM Pacific) — GitHub cron"
# A dispatch this soon after a rung is the Worker's; later is a person.
DISPATCH_WINDOW_MINUTES = 10
# Every clock time the review shows, to the reader or the model, is Pacific.
# The API's raw "...T10:05:35Z" went to the model as-is, and it read 10:05 UTC
# as "10:05 AM Pacific, 34 minutes after its scheduled window" (2026-09-28).
PACIFIC = timezone(timedelta(hours=-7), "PT")


# ---------------------------------------------------------------------------
# GitHub API
# ---------------------------------------------------------------------------

def _session() -> requests.Session:
    s = requests.Session()
    token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    if token:
        s.headers["Authorization"] = f"Bearer {token}"
    s.headers["Accept"] = "application/vnd.github+json"
    return s


def fetch_runs(session: requests.Session, date: str) -> list[dict]:
    """Every Daily Podcast Generation run created on `date`, cancelled ones included."""
    url = f"{API_ROOT}/repos/{REPO}/actions/workflows/{WORKFLOW_FILE}/runs"
    # A bare date is a UTC day for GitHub; `date` is a Pacific one. The two
    # differ by seven hours, so the review of the 8th listed the 7th's evening run.
    start = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=PACIFIC).astimezone(timezone.utc)
    end = start + timedelta(days=1, seconds=-1)
    created = f"{start:%Y-%m-%dT%H:%M:%SZ}..{end:%Y-%m-%dT%H:%M:%SZ}"
    resp = session.get(url, params={"created": created, "per_page": 50}, timeout=30)
    resp.raise_for_status()
    runs = resp.json().get("workflow_runs", [])
    return sorted(runs, key=lambda r: r.get("created_at", ""))


def fetch_job_log(session: requests.Session, run_id: int) -> tuple[str, list[dict]]:
    """Return (log text, step records) for a run's generate-podcast job.

    Empty log rather than an exception when the job is missing: a cancelled run
    has no jobs at all, and a review that crashes on the expected case is worse
    than one with a gap in it.
    """
    jobs_url = f"{API_ROOT}/repos/{REPO}/actions/runs/{run_id}/jobs"
    resp = session.get(jobs_url, params={"per_page": 50}, timeout=30)
    resp.raise_for_status()
    jobs = [j for j in resp.json().get("jobs", []) if j.get("name") == GENERATING_JOB]
    if not jobs:
        return "", []

    job = jobs[0]
    steps = [{"name": s.get("name"),
              "conclusion": s.get("conclusion"),
              "seconds": _duration(s.get("started_at"), s.get("completed_at"))}
             for s in job.get("steps", [])]

    log = ""
    try:
        log_resp = session.get(f"{API_ROOT}/repos/{REPO}/actions/jobs/{job['id']}/logs",
                               timeout=60)
        log_resp.raise_for_status()
        # The log is UTF-8 served as text/plain with no charset, which requests
        # reads as ISO-8859-1: "Pâtur'ajuste" reached the 2026-11-13 review as
        # "PÃ¢tur'ajuste", and every nation name in a finding would too.
        log = log_resp.content.decode("utf-8", errors="replace")
    except requests.RequestException as exc:
        print(f"  ⚠️  Could not read job log ({exc}) — reviewing from run metadata alone")
    return log, steps


def _duration(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    return (_parse(end) - _parse(start)).total_seconds()


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _pacific(ts: str | None) -> str | None:
    """An API timestamp as a Pacific clock time, e.g. "1:05 AM Pacific"."""
    if not ts:
        return None
    return _parse(ts).astimezone(PACIFIC).strftime("%-I:%M %p Pacific")


# ---------------------------------------------------------------------------
# Run metadata → facts
# ---------------------------------------------------------------------------

def _trigger_label(created: datetime, event: str) -> tuple[str, int | None]:
    """Which trigger a run came from, and how many minutes late it fired.

    A cron fires at or after its scheduled minute and never before it, so the
    backstop's drift is measured from 11:05 and floored at zero. A dispatch is
    a ladder rung only inside DISPATCH_WINDOW_MINUTES of one; anything else is
    someone running it by hand, and has no schedule to be late for.
    """
    minutes = created.hour * 60 + created.minute
    if event == "schedule":
        # The tick it answers is the latest 11:05Z at or before it, which is the
        # previous day's when it fires before 11:05Z. Time of day alone floored
        # a 13-hour-late tick (00:25Z) to "0 minutes late".
        tick = created.replace(hour=BACKSTOP_HOUR, minute=5, second=0, microsecond=0)
        if tick > created:
            tick -= timedelta(days=1)
        return BACKSTOP_LABEL, int((created - tick).total_seconds() // 60)
    for hour, label in LADDER_HOURS.items():
        late = minutes - (hour * 60 + 5)
        if 0 <= late <= DISPATCH_WINDOW_MINUTES:
            return f"{label} — Cloudflare scheduler", late
    return "Manual (workflow_dispatch)", None


RUNNING_STATUS = "running this review"


def published_runs(runs: list[dict]) -> list[dict]:
    """Drop the review's own in-progress run: it is only ever "running this
    review" and never finished, so the published item must not carry it."""
    return [r for r in runs if r.get("status") != RUNNING_STATUS]


def summarize_runs(runs: list[dict]) -> list[dict]:
    """One row per run. The run this review is executing inside is marked as
    such: it is always still going when the review reads it, and unmarked it
    was published every night as a trigger that never finished."""
    own_run = os.getenv("GITHUB_RUN_ID", "")
    out = []
    for r in runs:
        created = _parse(r["created_at"])
        label, late = _trigger_label(created, r.get("event", ""))
        is_own = str(r["id"]) == own_run
        out.append({
            "run_id": r["id"],
            "trigger": f"{label} — this review's own run" if is_own else label,
            "minutes_late": late,
            "created": _pacific(r["created_at"]),
            "finished": None if is_own else _pacific(r.get("updated_at")),
            "status": RUNNING_STATUS if is_own else r.get("status"),
            "conclusion": r.get("conclusion"),
            "url": r.get("html_url"),
        })
    return out


# ---------------------------------------------------------------------------
# Log → facts
# ---------------------------------------------------------------------------

# Single-value extractions: key → (pattern, [casts per group]).
_SINGLE: dict[str, tuple[str, list[type]]] = {
    "theme_configured": (r"📅 \w+, [^-]+ - Theme: (.+)", [str]),
    "focus": (r"🎯 Focus \(week (\d+)/(\d+)\): (.+)", [int, int, str]),
    "theme_feed": (r"📌 Feed theme: (.+)", [str]),
    "articles_loaded": (r"✅ Loaded (\d+) articles from podcast feed", [int]),
    "articles_theme": (r"✓ Theme articles: (\d+)", [int]),
    "articles_bonus": (r"✓ Bonus articles: (\d+)", [int]),
    "blocklist_removed": (r"🚫 Blocklist removed (\d+)", [int]),
    "bad_news_removed": (r"🚫 Bad news filter removed (\d+)", [int]),
    "dedup_filtered": (r"✅ Filtered: (\d+) articles", [int]),
    "focus_routing": (r"🔀 Focus routing: released (\d+), held (\d+)", [int, int]),
    "focus_fallback": (r"🎯 focus_fallback: (.+)", [str]),
    "roundup_pool": (r"🧵 Roundup pool: (\d+) stories [^—]*— (.+)", [int, str]),
    "roundup_dropped": (r"dropped (\d+) over budget", [int]),
    "deep_dive_count": (r"Deep dive: selected (\d+) articles", [int]),
    "short_script": (r"Script complete but short \((\d+) words < (\d+) target\)", [int, int]),
    "quality": (r"Total pattern hits: (\d+)\s+\|\s+Voice ratio Casey/Riley: ([\d.]+)\s+\|\s+Words: (\d+)",
                [int, float, int]),
    "casey_deep_dive_word_pct": (r"Deep dive words Casey: (\d+)%", [int]),
    "citation_alignment": (r"Citation alignment: (\d+)/(\d+) news, (\d+)/(\d+) deep-dive", [int, int, int, int]),
    "roundup_shape": (r"🧭 Roundup shape: local available (\d+), aired (\d+), opened local (yes|no); "
                      r"split subjects: (.+?); deep dive Cariboo: (yes|no)", [int, int, str, str, str]),
    "theme_fit": (r"🎯 Theme fit: theme block off-charter (\d+) \((.*?)\); deep dive lead "
                  r"(local|p\d+|\?), sources (\d+), unused on-theme (\d+)", [int, str, str, int, int]),
    "storyboard_flow": (r"🧩 Storyboard flow: roundup in plan order (\d+)/(\d+), bridges named (\d+)/(\d+); "
                        r"deep dive beats aired (\d+)/(\d+)", [int, int, int, int, int, int]),
    "storyboard_folds": (r"🧩 Storyboard flow: .*?; folds kept (\d+)/(\d+)", [int, int]),
    "deep_dive_opener": (r"🍁 Deep dive opens on: (.+) \((close to home|Canada|outside Canada)\); "
                         r"(\d+) Canadian or local source", [str, str, int]),
    "lookups_reused": (r"💰 Lookups reused, not paid for: (.+)", [str]),
    "anchor": (r"❓ This week's question: (.+)", [str]),
    "debate_question": (r"Debate question: (.+)", [str]),
    "psa": (r"🏘️  Community Spotlight: (.+)", [str]),
    "audio_minutes": (r"Duration: ([\d.]+) minutes", [float]),
    "audio_mb": (r"File size: ([\d.]+) MB", [float]),
    "rss_episodes": (r"Generated RSS feed with (\d+) episodes", [int]),
    "spend": (r"Anthropic input tokens: ([\d,]+) \| API call counts: (.+)", [str, str]),
    # Why a failed job stopped: its exit status, and the pipeline's own line when
    # a provider's credits ran out (2026-12-11: OpenAI hit zero mid-render on all
    # three rungs, and the review said the facts recorded no reason).
    "exit_code": (r"##\[error\]Process completed with exit code (\d+)", [int]),
    "credit_wall": (r"💳 (.+?) — skipping", [str]),
    # The script stage's own money-wall stop. The workflow turns its exit 79 into
    # 1, so this line, not the code, is what says why.
    "budget_abort": (r"(?m)^🛑 ([^:\n]+: .+?)\.?$", [str]),
    "spend_usd": (r"💰 Anthropic est\. \$([\d.]+) at list price", [str]),
    "video": (r"Video rendered: \S+ \(([\d.]+) MB, ([\d.]+) min\)", [float, float]),
    # What the upload step recorded. The ID is the key to asking YouTube how the
    # video turned out; see check_youtube.
    "youtube_video_id": (r"✅ Uploaded: https://www\.youtube\.com/watch\?v=([\w-]+)", [str]),
    "youtube_privacy_requested": (r"⬆️  Uploading to YouTube \((\w+)\)", [str]),
}

# Repeating extractions: key → pattern. Every match is kept, in order.
_MULTI: dict[str, str] = {
    "clusters": r'🔗 Cluster "([^"]+)": canonical="([^"]*)", suppressed (\d+)',
    "held": r"📥 Held for (\S+) \(([^)]+)\): (.+)",
    "released": r"📤 Released from holding \(held ([^)]+)\): (.+)",
    "deep_dive": r"- \[kw=\d+[^\]]*\] (.+)",
    "degradations": r"##\[warning\]Degraded '([^']+)': (.+)",
    "canary_failures": r"Gemini TTS canary failed on (.+?): (.+)",
    # The print carries the payload's keys between the query and the error since
    # 2026-09; without the optional bracket this matched nothing.
    "brave_failures": r"Brave Answers API failed for '([^']+)'(?: \[[^\]]*\])?: (.+)",
}

# One JSON line per pipeline process (`podcast_generator._format_spend_line`).
# Stages are separate processes, so the night's spend is the sum of every line.
_SPEND_LINE = r"💰 Spend by service: (\{.*\})"

_SERVICE_LABELS = {"anthropic": "Anthropic", "brave-search": "Brave Search",
                   "brave-answers": "Brave Answers", "openai-tts": "OpenAI TTS",
                   "openai-stt": "OpenAI transcription", "chirp-tts": "Google Chirp TTS",
                   "kokoro-tts": "Kokoro TTS (backup, free)",
                   "kagi-extract": "Kagi Extract", "cohere": "Cohere", "openai-grader": "OpenAI grader"}

# Things worth counting rather than listing — nine near-identical warnings are
# one fact, not nine.
_COUNTS: dict[str, str] = {
    "tts_short_segments": r"TTS duration check: expected",
    "tts_retry_failed": r"Retry didn't recover the missing words",
    "brave_enriched": r"🔎 Brave-enriched sparse article",
}


_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_ECHO_COLOR = "\x1b[36;1m"


def _strip_command_echo(text: str) -> str:
    """Drop the runner's echo of each step's own source, then ANSI and timestamps.

    Actions prints every step's script back before running it, in cyan. That
    source contains the *unfired* warning strings — `echo "::warning::Anthropic
    usage limit reached"` sits in the workflow whether or not the budget was
    ever hit. Scanning it hands the model failures that did not happen, so the
    echo is removed before anything else looks at the log.
    """
    kept = [line for line in text.splitlines()
            if _ECHO_COLOR not in line and "##[group]Run " not in line]
    return re.sub(r"^\S*Z ", "", _ANSI.sub("", "\n".join(kept)), flags=re.MULTILINE)


# The runner masks every line of every secret, and the Gemini service-account
# key is multi-line JSON whose first and last lines are a bare `{` and `}`. So
# every brace in the log reads `***`, the spend line never parsed, and the cost
# row went missing from every review from 1835b6f on.
_MASK = re.compile(r"\*\*\*")
_SPEND_LINES = re.compile(r"^.*(?:Spend by service|API call counts).*$", re.MULTILINE)


def _unmask_braces(line: str) -> str:
    """Put a masked `{`/`}` back: an opening one is followed by a key's quote.

    The masker folds a run of closing braces into one `***` (2026-10-21's line
    ended `0.003***` for `0.003}}`), so the line is closed up to balance.
    """
    line = line.replace("******", "{}")
    line = _MASK.sub(lambda m: "{" if line[m.end():m.end() + 1] in ("\"", "'") else "}", line)
    return line + "}" * max(0, line.count("{") - line.count("}"))


def _sum_spend(clean: str, facts: dict[str, Any]) -> None:
    """Add up every stage's spend line; overrides the single-snapshot `spend` facts."""
    tokens, calls, usd = 0, {}, {}
    seen = False
    for raw in re.findall(_SPEND_LINE, clean):
        try:
            line = json.loads(raw)
        except ValueError:
            continue
        seen = True
        tokens += int(line.get("input_tokens", 0))
        for key, n in (line.get("calls") or {}).items():
            calls[key] = calls.get(key, 0) + n
        for key, v in (line.get("usd") or {}).items():
            usd[key] = usd.get(key, 0.0) + v
    if not seen:
        return
    facts["spend"] = [f"{tokens:,}", str(calls)]
    facts["spend_usd"] = f"{usd.get('anthropic', 0.0):.2f}"
    facts["spend_by_service"] = {k: round(v, 4) for k, v in usd.items()}
    facts["calls_by_service"] = calls


def scan_log(text: str) -> dict[str, Any]:
    """Pull structured facts out of the job log.

    Every extraction is optional. The log is the pipeline's own stdout, which
    moves whenever a print statement does; a missing fact is a gap in one
    paragraph, an exception is no review at all.
    """
    facts: dict[str, Any] = {}
    clean = _SPEND_LINES.sub(lambda m: _unmask_braces(m.group()), _strip_command_echo(text))

    for key, (pattern, casts) in _SINGLE.items():
        m = re.search(pattern, clean)
        if not m:
            continue
        values = [cast(g.strip().replace(",", "") if cast in (int, float) else g.strip())
                  for cast, g in zip(casts, m.groups())]
        facts[key] = values[0] if len(values) == 1 else values

    for key, pattern in _MULTI.items():
        matches = [[g.strip() for g in m.groups()] for m in re.finditer(pattern, clean)]
        if matches:
            facts[key] = [m[0] if len(m) == 1 else m for m in matches]

    for key, pattern in _COUNTS.items():
        count = len(re.findall(pattern, clean))
        if count:
            facts[key] = count

    _sum_spend(clean, facts)

    # Warnings the pipeline emitted that no extractor above claimed. These are
    # the unknown unknowns — a new failure mode has no regex until it has
    # happened once, and the model can still write about it.
    known = re.compile("|".join(list(_COUNTS.values()) + [
        r"Gemini TTS canary failed", r"Brave Answers API failed",
        r"Script complete but short"]))
    facts["other_warnings"] = sorted({
        line.strip() for line in clean.splitlines()
        if ("⚠️" in line or "::warning::" in line) and not known.search(line)
    })[:12]

    return facts


def check_youtube(facts: dict[str, Any]) -> list[str] | None:
    """[state, detail] for the video the run uploaded, or None when it uploaded none.

    The upload step records success the moment YouTube hands back an ID, before
    processing. The review runs hours later, so this is the first look at
    whether the video is watchable. It never raises: an unreachable API is a
    row saying so, not a lost review. Without YT_* credentials in this job the
    row says that too, rather than staying silent.
    """
    video_id = facts.get("youtube_video_id")
    if not video_id:
        return None
    import youtube_upload

    if not youtube_upload.have_credentials():
        return ["unchecked", "no YT_* credentials in the review job"]
    try:
        state, detail = youtube_upload.video_status(
            youtube_upload.get_service(), video_id, facts.get("youtube_privacy_requested"))
    except Exception as exc:
        return ["unchecked", f"{type(exc).__name__}: {exc}"[:200]]
    return [state, detail]


# ---------------------------------------------------------------------------
# Facts → labelled facts
# ---------------------------------------------------------------------------

# The extractors keep their groups positional. The numbers table can read that
# — it owns the format strings — and the model cannot: it sees a key and a bare
# list, and guesses. `citation_alignment: [5, 15, 1, 3]` was published as "four
# citation checks returned scores of 5, 15, 1 and 3 out of an apparent ceiling
# of 10 or 100" (2026-08-21); `video: [55.4, 19.5]` (MB, minutes) became a
# 55-minute video against a 19.5-minute audio mix, reported in the review's own
# voice as a discrepancy worth investigating (2026-08-20). Every group gets a
# name and the name carries the unit.
_FIELDS: dict[str, list[str]] = {
    "focus": ["cycle_week", "cycle_length", "focus_name"],
    "focus_routing": ["articles_released", "articles_held"],
    "roundup_pool": ["stories_kept", "composition"],
    "short_script": ["first_draft_words", "target_words"],
    "quality": ["ai_tell_pattern_hits", "voice_ratio_casey_over_riley", "script_words"],
    "citation_alignment": ["roundup_citations_matched", "roundup_citations_total",
                           "deep_dive_citations_matched", "deep_dive_citations_total"],
    "roundup_shape": ["local_stories_available", "local_stories_aired", "roundup_opened_local",
                      "split_subjects", "deep_dive_cariboo"],
    "storyboard_flow": ["roundup_pairs_in_plan_order", "roundup_pairs_placed", "bridges_named",
                        "bridges_total", "deep_dive_beats_aired", "deep_dive_beats_planned"],
    "storyboard_folds": ["folded_reports_kept_with_their_story", "folded_reports"],
    "deep_dive_opener": ["planned_opening_story", "where_it_is_from", "canadian_or_local_sources"],
    "theme_fit": ["theme_block_off_charter", "off_charter_titles", "deep_dive_lead_charter",
                  "deep_dive_sources", "unused_on_theme_candidates"],
    "spend": ["anthropic_input_tokens", "api_calls_by_service"],
    "video": ["video_size_mb", "video_minutes"],
    "youtube_status": ["state", "detail"],
    "clusters": ["cluster_key", "canonical_title", "duplicates_suppressed"],
    "held": ["release_date", "target_focus", "article_title"],
    "released": ["held_since", "article_title"],
    "degradations": ["segment", "reason"],
    "canary_failures": ["model", "error"],
    "brave_failures": ["query", "error"],
}

# What a count means when the number alone does not say it. The review invented
# the consequence three days running — eight retries that stayed short were
# published as "eight TTS segments failed retry and were skipped … these
# segments do not appear in the final audio", which is the opposite of what the
# code does. The behaviour ships with the count.
# `podcast_generator`'s EXIT_* codes (a test keeps the two in step).
EXIT_MEANINGS: dict[int, str] = {
    75: "the Anthropic usage limit was reached; it lifts itself",
    76: "the upstream feed had no usable articles",
    77: "no text-to-speech provider could render, so there is no audio",
    78: "the audio is safe but a publish surface failed",
    79: "a provider is out of credits; only a top-up restores service",
}

_MEANS: dict[str, str] = {
    "exit_code": ("the exit status of the failed run whose log was read (log_trigger). "
                  + "; ".join(f"{k}: {v}" for k, v in EXIT_MEANINGS.items())
                  + ". The script step reports a money wall as 1, so a 1 with budget_abort "
                  "set is a money wall; for any other code, the log's error lines say why."),
    "tts_short_segments": ("TTS takes that came back shorter than their word count predicts. "
                           "Each is retried once."),
    "tts_retry_failed": ("of those retries, the ones still short. The longer of the two takes is "
                         "kept, so nothing is dropped from the episode."),
    "brave_enriched": ("articles whose body was too thin to script from, topped up from Brave "
                       "search results."),
    "listening": ("where a transcript of the finished cold open and weather differs from what the "
                  "voice was sent. The transcriber can be the one that is wrong."),
    "lookups_reused": "paid lookups the run skipped, by service, because it already had the answer.",
    "short_script": ("the first draft came in under target and was sent back for one expand "
                     "pass. quality.script_words is what shipped. A thin day shipping under "
                     "target is intended; it is a problem only under SHORT_EPISODE_WORDS."),
    "youtube_status": ("YouTube's own report on the video this run uploaded, asked after the "
                       "upload. ok = processed and watchable; processing = not finished, not a "
                       "fault; failed or missing = nobody can watch it."),
    "runs": ("every workflow run that started today, one per ladder rung. The Worker "
             "dispatches every rung and the cron backstop runs regardless, so later rungs "
             "always start and exit green. generated = true marks the one run that made the "
             "episode; stood_down = true means that run's generate job was skipped because "
             "the episode already existed, which is by design, not a second build. Only a "
             "run with generated = false and stood_down = false that is not a failure ran "
             "the generate job a second time."),
    # Raised as a lost-articles problem on five nights before this was here.
    "roundup_dropped": ("stories cut from the roundup pool by the airtime budget "
                        "(NEWS_ROUNDUP_COUNT). By design: the pool is larger than one segment "
                        "can air, and a cut story can resurface on a better-matched day."),
}


def label_facts(facts: dict[str, Any]) -> dict[str, Any]:
    """Name every positional group, and say what a bare count means.

    Only for the prompt — `render_numbers_table` reads the positional form and
    is the authority on the numbers either way.
    """
    labelled: dict[str, Any] = {}
    for key, value in facts.items():
        names = _FIELDS.get(key)
        if names and isinstance(value, list) and value:
            if isinstance(value[0], list):
                value = [dict(zip(names, item)) for item in value]
            elif len(value) == len(names):
                value = dict(zip(names, value))
        if key in _MEANS:
            value = {"value": value, "means": _MEANS[key]}
        labelled[key] = value
    return labelled


# ---------------------------------------------------------------------------
# Narrative
# ---------------------------------------------------------------------------

def generate_narrative(facts: dict[str, Any]) -> str:
    """One Claude call: facts in, HTML fragment out. Empty string on failure."""
    import anthropic

    prompts = load_prompts_config()
    template = prompts.get("episode_review", {}).get("template", "")
    if not template:
        print("  ⚠️  No episode_review prompt configured — skipping narrative")
        return ""

    prompt = template.format(
        facts_json=json.dumps(label_facts(facts), indent=2, ensure_ascii=False),
        tell_block=format_static_tell_block(),
    )
    client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    try:
        resp = client.messages.create(
            model=REVIEW_MODEL,
            **quick_call(REVIEW_MODEL, REVIEW_MAX_TOKENS),
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as exc:
        print(f"  ⚠️  Narrative generation failed ({exc}) — publishing the facts table alone")
        return ""

    usage = getattr(resp, "usage", None)
    if usage:
        print(f"  [api] service=claude model={REVIEW_MODEL} "
              f"input_tokens={usage.input_tokens} output_tokens={usage.output_tokens}")
    body = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    return _scrub_html(re.sub(r"^```(?:html)?\s*|\s*```$", "", body))


_UNSAFE_BLOCK = re.compile(r"<(script|style|iframe|object|embed)\b.*?</\1>",
                           re.IGNORECASE | re.DOTALL)
_UNSAFE_TAG = re.compile(r"</?(script|style|iframe|object|embed)\b[^>]*>", re.IGNORECASE)
_EVENT_ATTR = re.compile(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)


def _scrub_html(fragment: str) -> str:
    """Strip anything executable out of the narrative before it is published.

    The prompt asks for a plain fragment and the model obliges, but this page
    goes on the public site and its facts are partly third-party article
    titles. Cheaper to make the bad case impossible than to rely on it staying
    unlikely.
    """
    fragment = _UNSAFE_BLOCK.sub("", fragment)
    fragment = _UNSAFE_TAG.sub("", fragment)
    return _EVENT_ATTR.sub("", fragment)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _run_outcome(run: dict) -> str:
    """The run's conclusion, saying when a green rung only stood down."""
    outcome = run.get("conclusion") or run.get("status") or "—"
    if run.get("stood_down") and run.get("conclusion") == "success":
        return f"{outcome} (stood down: episode already made)"
    return outcome


def render_run_table(runs: list[dict]) -> str:
    if not runs:
        return ""
    rows = []
    for r in runs:
        late = f"{r['minutes_late']:+d} min" if r.get("minutes_late") is not None else "—"
        rows.append(
            f"<tr><td>{escape(r['trigger'])}</td><td>{escape(r['created'])}</td>"
            f"<td>{late}</td><td>{escape(_run_outcome(r))}</td></tr>")
    return ("<h3>The day's triggers</h3>\n<table>\n"
            "<thead><tr><th>Trigger</th><th>Created</th><th>Drift</th><th>Outcome</th></tr></thead>\n"
            f"<tbody>\n{chr(10).join(rows)}\n</tbody>\n</table>")


def _format_calls(raw: str | None) -> str:
    """`{'brave-search': 48, 'claude': 11}` (a dict repr from the log) -> `59 total: brave-search 48 · claude 11`.

    Never returns raw log text: a mangled repr (a stray `}` from the runner's
    masking) is parsed by its pairs, and nothing countable reads `0`.
    """
    try:
        counts = ast.literal_eval(str(raw or "").strip())
    except (ValueError, SyntaxError, TypeError, MemoryError):
        counts = {k: int(v) for k, v in re.findall(r"['\"]([^'\"]+)['\"]\s*:\s*(\d+)", str(raw or ""))}
    if not isinstance(counts, dict) or not counts:
        return "0"
    parts = sorted(counts.items(), key=lambda kv: -kv[1])
    return f"{sum(counts.values())} total: " + " · ".join(f"{k} {v}" for k, v in parts)


def _cost_by_service_row(by_service: dict[str, float] | None) -> tuple[str, str] | None:
    if not by_service:
        return None
    parts = [f"{_SERVICE_LABELS.get(k, k)} ${v:.3f}"
             for k, v in sorted(by_service.items(), key=lambda kv: -kv[1])]
    return "Total cost", f"${sum(by_service.values()):.2f} at list price: " + " · ".join(parts)


def render_numbers_table(facts: dict[str, Any]) -> str:
    """Templated locally on purpose — a model that can restate a number can
    also restate it wrong, and these are the load-bearing ones."""
    def row(label: str, key: str, fmt: str) -> tuple[str, str] | None:
        value = facts.get(key)
        if value is None:
            return None
        return label, fmt.format(*(value if isinstance(value, list) else [value]))

    rows = [
        row("Articles loaded", "articles_loaded", "{}"),
        row("Kept after dedup", "dedup_filtered", "{}"),
        row("Held / released", "focus_routing", "{} released, {} held"),
        row("Roundup pool", "roundup_pool", "{} stories — {}"),
        row("Deep dive", "deep_dive_count", "{} articles"),
        row("Script", "quality", "{} pattern hit(s), voice ratio {}, {} words"),
        row("Deep dive split", "casey_deep_dive_word_pct", "Casey {}% of the words"),
        row("Audio", "audio_minutes", "{} min"),
        row("Audio size", "audio_mb", "{} MB"),
        row("Citations matched", "citation_alignment", "{}/{} roundup, {}/{} deep dive"),
        row("Feed", "rss_episodes", "{} episodes"),
        row("YouTube", "youtube_status", "{} — {}"),
        row("Anthropic input tokens", "spend", "{0}"),
        row("API calls", "spend", "{1}"),
        row("Anthropic cost", "spend_usd", "${} at list price (estimate)"),
        _cost_by_service_row(facts.get("spend_by_service")),
        row("OpenAI balance (est.)", "openai_balance", "${:.2f} left, about {} episodes"),
    ]
    rows = [row_ for row_ in rows if row_]
    if rows and "API calls" not in [label for label, _ in rows]:
        rows.append(("API calls", "0"))  # a missing count reads 0, never a gap
    rows = [(label, _format_calls(value)) if label == "API calls" else (label, value)
            for label, value in rows]
    body = "\n".join(f"<tr><td>{label}</td><td>{escape(str(value))}</td></tr>"
                     for label, value in rows)
    if not body:
        return ""
    return ("<h3>What shipped</h3>\n<table>\n"
            "<thead><tr><th>Measure</th><th>Value</th></tr></thead>\n"
            f"<tbody>\n{body}\n</tbody>\n</table>")


# ---------------------------------------------------------------------------
# Verdict, actions, charts
# ---------------------------------------------------------------------------
#
# The narrative answered "what happened" in eight sections and never "so what
# do I do": the 2026-10-20 review spent its first heading on a word count it
# got wrong and said "the facts do not say" six times. The top of the page is
# now Python — a verdict, the things to act on (one per signal, the same keys
# the roadmap counts), and charts — and the narrative is the detail under it.
# Charts are inline SVG built here: no script, nothing fetched, and every
# number is drawn from the facts rather than restated by a model.

# Signals that are worth a look but never make the night "needs attention".
# (a night without the outside grade costs the comparison a night, not the show anything)
_MINOR_SIGNALS = {"ai-tells-shipped", "voice-ratio", "listening-mismatch", "degraded:listen/check",
                  "degraded:script/outside-grade"}

# What to do about each signal: where to look, in one line. A degrade() row
# gets the generic line with its segment named.
_ACTIONS: dict[str, str] = {
    "run-failed": "Open the failed run's log. A later rung shipping does not make it a non-event: "
                  "it spent a retry window.",
    "short-script": "Read the expand passes in the script stage log. Target and floor are "
                    "<code>TARGET_SCRIPT_WORDS</code> / <code>MIN_SCRIPT_WORDS</code> in "
                    "<code>podcast_generator.py</code>.",
    "citations:roundup": "Open the day's citations JSON and find the roundup stories the script "
                         "paraphrased past matching, or never aired.",
    "citations:deep-dive": "Open the day's citations JSON and check which deep-dive sources the "
                           "script failed to use.",
    "ai-tells-shipped": "Find the phrase in the script. If it recurs, add it to "
                        "<code>config/ai_tells.json</code>.",
    "openai-balance-low": "Top up OpenAI credits (or turn on auto-recharge), then set "
                          "<code>start_usd</code> and <code>start_date</code> in "
                          "<code>podcasts/openai_balance.json</code> to the new balance and today.",
    "listening-mismatch": "Play the cold open and the weather: the transcript does not match what the "
                          "voice was sent. If a name or number is misread, give it a respelling in "
                          "<code>config/pronunciations.json</code>.",
    "voice-ratio": "One host carried the episode. Check the turn split in the script.",
    "storyboard-drift": "The script did not keep to its storyboard. Compare the plan below with the "
                        "script: a dropped beat or a reordered roundup is the script or polish "
                        "overriding the plan.",
    "youtube-failed": "Open the video in YouTube Studio. If it is rejected or abandoned (an unverified "
                      "channel caps uploads at 15 minutes) fix the cause, delete the video, and remove "
                      "that date from <code>podcasts/youtube_uploads.json</code> so the next run "
                      "uploads it again.",
    "off-charter-theme-block": "A story aired as on-theme that the feed's charter scored low. Check its "
                               "<code>_theme_score</code> in the day's podcast feed and the charter gate "
                               "in <code>_annotate_roundup_blocks</code>.",
    "off-theme-deep-dive": "The deep dive's lead fit today's theme poorly. Read the run log's "
                           "deep-dive selection and Cariboo pick against the feed's charter scores.",
    "thin-deep-dive": "The deep dive ran on one source with on-theme candidates unused. Read the "
                      "Cariboo pick line in the run log and the candidates it passed over.",
}

_STATUS = {  # level → (icon, label); colour comes from the CSS class
    "good": ("✓", "Shipped clean"),
    "minor": ("●", "Shipped, minor notes"),
    "warn": ("▲", "Shipped, needs a look"),
    "bad": ("✕", "No episode"),
}


def verdict(facts: dict[str, Any], signals: dict[str, str]) -> tuple[str, str]:
    """(level, one-line summary) for the banner."""
    runs = facts.get("runs") or []
    shipped = "audio_minutes" in facts or any(r.get("conclusion") == "success" for r in runs)
    if not shipped:
        return "bad", "No run produced an episode today."
    major = [k for k in signals if k not in _MINOR_SIGNALS]
    if major:
        n = len(major)
        return "warn", f"{n} thing{'s' if n != 1 else ''} to look at before tomorrow's run."
    if signals:
        return "minor", "Nothing broke. A couple of quality notes below."
    return "good", "Nothing broke and nothing fell back."


def _ledger_note(signal: str, ledger: dict | None) -> str:
    for item in (ledger or {}).get("items", []):
        if item.get("signal") == signal and item.get("status") in ("open", "pending"):
            n = len(item.get("seen") or [])
            where = "on the roadmap" if item["status"] == "open" else "pending for the roadmap"
            return f" <span class=\"recur\">Recurring: {where}, seen {n} night{'s' if n != 1 else ''}.</span>"
    return ""


def render_actions(signals: dict[str, str], ledger: dict | None = None) -> str:
    if not signals:
        return "<h2>What to do</h2>\n<p>Nothing. The run needs no follow-up.</p>"
    order = sorted(signals, key=lambda k: (k in _MINOR_SIGNALS, k))
    items = []
    for key in order:
        if key.startswith("degraded:"):
            seg = key.split(":", 1)[1]
            todo = (f"<code>{escape(seg)}</code> fell back. Search the run log for "
                    f"<code>Degraded '{escape(seg)}'</code> and decide whether the fallback is "
                    "acceptable or the cause needs fixing.")
        else:
            todo = _ACTIONS.get(key, "Investigate.")
        items.append(f"<li><strong>{todo}</strong><br><span class=\"evidence\">"
                     f"{escape(signals[key])}</span>{_ledger_note(key, ledger)}</li>")
    return "<h2>What to do</h2>\n<ol class=\"actions\">\n" + "\n".join(items) + "\n</ol>"


def _attr(text: str) -> str:
    return escape(text, {'"': "&quot;"})


def _hbar(rows: list[tuple[str, float, str]], *, floor: tuple[float, str] | None = None,
          max_value: float | None = None) -> str:
    """Horizontal bars: (label, value, value text). One hue; the value printed at the bar end.

    HTML rather than SVG: a scaled SVG shrinks its text with it, and on a phone
    the labels came out at 6px.
    """
    rows = [r for r in rows if r[1] is not None and r[1] >= 0]
    if not rows:
        return ""
    top = max_value or max(v for _, v, _ in rows) or 1
    # The longest bar takes 75% of the track; the rest holds its value text.
    scale = 75 / top
    ref = (f'<span class="ref" style="left:{scale * floor[0]:.1f}%"></span>' if floor else "")
    out = [f'<div class="row" title="{_attr(label)}: {_attr(text)}"><span class="lbl">{escape(label)}</span>'
           f'<span class="track">{ref}<span class="bar" style="width:{max(1.0, scale * min(v, top)):.1f}%">'
           f'</span><span class="val">{escape(text)}</span></span></div>'
           for label, v, text in rows]
    if floor:
        out.append(f'<div class="row"><span></span><span class="track"><span class="note" '
                   f'style="margin-left:{scale * floor[0]:.1f}%">┆ {escape(floor[1])}</span></span></div>')
    return '<div class="bars">' + "".join(out) + "</div>"


def _length_chart(facts: dict[str, Any]) -> str:
    """Shipped words against the target, with the first draft marked when it came in short."""
    quality = facts.get("quality")
    if not (isinstance(quality, list) and len(quality) == 3):
        return ""
    shipped = quality[2]
    short = facts.get("short_script")
    draft, target = (short if isinstance(short, list) and len(short) == 2 else (None, None))
    top = max(v for v in (shipped, draft, target) if v) * 1.1
    pct = lambda v: f"{100 * v / top:.1f}%"  # noqa: E731
    marks = ""
    if target:
        marks += (f'<span class="tick" style="left:{pct(target)}" title="Target: {target:,} words"></span>'
                  f'<span class="tag" style="left:{pct(target)}">target {target:,}</span>')
    if draft:
        marks += (f'<span class="dot" style="left:{pct(draft)}" title="First draft: {draft:,} words"></span>'
                  f'<span class="tag up" style="left:{pct(draft)}">first draft {draft:,}</span>')
    return (f'<div class="length"><div class="lbl">Shipped {shipped:,} words</div>'
            f'<div class="track"><span class="bar" style="width:{pct(shipped)}" '
            f'title="Shipped: {shipped:,} words"></span>{marks}</div></div>')


def _share(part: float, whole: float) -> str:
    """A share as a whole percent; a sliver reads "<1%", never "0%"."""
    pct = 100 * part / whole
    return "<1%" if 0 < pct < 0.5 else f"{pct:.0f}%"


def _fallout_chart(facts: dict[str, Any]) -> str:
    """Loaded → kept after dedup → on air, each bar with the share the step before it removed."""
    aired = (facts.get("roundup_pool") or [None])[0]
    dive = facts.get("deep_dive_count")
    cut = facts.get("roundup_dropped")
    on_air = (aired + (dive if isinstance(dive, int) else 0)) if isinstance(aired, int) else None
    stages = [(label, v, why) for label, v, why in (
        ("Loaded from feed", facts.get("articles_loaded"), ""),
        ("Kept after dedup", facts.get("dedup_filtered"), "dropped at dedup"),
        ("On air", on_air, "")) if isinstance(v, int)]
    if len(stages) < 2 or stages[0][1] <= 0:
        return ""
    top = stages[0][1]
    scale = 75 / top  # the longest bar takes 75% of the track; the rest holds its value text
    out, prev = [], None
    for label, v, why in stages:
        lost = max(0, prev - v) if prev is not None else 0
        if lost:
            if label == "On air":
                # What the log itemises, and the remainder it doesn't (held for their
                # day, folded into a cluster, filtered).
                parts = [f"{cut} cut for airtime"] if isinstance(cut, int) and cut else []
                other = lost - (cut if isinstance(cut, int) else 0)
                if parts and other > 0:
                    parts.append(f"{other} held, clustered or filtered")
                why = ", ".join(parts)
            out.append(f'<div class="row drop"><span></span><span class="note">↓ −{lost}'
                       f'{": " + escape(why) if why else ""}</span></div>')
        text = f"{v}" if prev is None else f"{v} ({_share(v, top)})"
        ghost = (f'<span class="bar ghost" style="width:{scale * lost:.1f}%"></span>' if lost else "")
        out.append(f'<div class="row" title="{_attr(label)}: {_attr(text)}"><span class="lbl">{escape(label)}'
                   f'</span><span class="track fall"><span class="bar" style="width:'
                   f'{max(1.0, scale * min(v, top)):.1f}%"></span>{ghost}'
                   f'<span class="val">{escape(text)}</span></span></div>')
        if label == "On air" and isinstance(dive, int) and dive:
            out.append(f'<div class="row drop"><span></span><span class="note">{aired} roundup + '
                       f'{dive} deep dive</span></div>')
        prev = v
    return '<div class="bars">' + "".join(out) + "</div>"


_MAX_PARTS = 8  # the categorical palette has eight slots; a ninth part folds into "Other"


def _legend(parts: list[tuple[str, str, str]]) -> str:
    """(slot class, name, value text) → a legend that carries every value, so no part is colour alone."""
    return ('<ul class="legend">' + "".join(
        f'<li><i class="{cls}"></i>{escape(name)} <span class="val">{escape(text)}</span></li>'
        for cls, name, text in parts) + "</ul>")


def _stacked_bar(parts: list[tuple[str, float]]) -> str:
    """One horizontal bar split into its parts, in the order given, with a legend below."""
    if len(parts) > _MAX_PARTS:
        parts = parts[:_MAX_PARTS - 1] + [("Other", sum(v for _, v in parts[_MAX_PARTS - 1:]))]
    total = sum(v for _, v in parts)
    if total <= 0:
        return ""
    rows = [(f"s{i + 1}", name, v, f"{v:.1f} min ({_share(v, total)})") for i, (name, v) in enumerate(parts)]
    segs = "".join(f'<span class="{cls}" style="flex:{v:.3f} 1 0" title="{_attr(name)}: {_attr(text)}"></span>'
                   for cls, name, v, text in rows)
    label = "; ".join(f"{name} {text}" for _, name, _, text in rows)
    return (f'<div class="stack" role="img" aria-label="{_attr(label)}">{segs}</div>'
            + _legend([(cls, name, text) for cls, name, _, text in rows]))


# Colour follows the service, never its rank: Anthropic is the same slice colour every night.
_SERVICE_SLOTS = {"anthropic": 1, "openai-tts": 2, "brave-answers": 3, "kagi-extract": 4,
                  "brave-search": 5, "cohere": 6, "openai-stt": 7, "openai-grader": 8}


def _pie_chart(by_service: dict[str, float]) -> str:
    """Spend as a pie, largest slice first from twelve o'clock; the legend carries the dollars."""
    items = [(k, v) for k, v in sorted(by_service.items(), key=lambda kv: -kv[1])
             if isinstance(v, (int, float)) and v > 0]
    total = sum(v for _, v in items)
    if total <= 0:
        return ""
    spare = iter(n for n in range(1, _MAX_PARTS + 1) if n not in _SERVICE_SLOTS.values())
    rows = []
    for k, v in items:
        slot = _SERVICE_SLOTS.get(k) or next(spare, None)
        rows.append((f"s{slot}" if slot else "s-other", _SERVICE_LABELS.get(k, k), v,
                     f"${v:.3f} ({_share(v, total)})"))
    r, at, slices = 50.0, 0.0, []
    for cls, name, v, text in rows:
        tip = f"<title>{escape(name)}: {escape(text)}</title>"
        if len(rows) == 1:
            slices.append(f'<circle r="{r}" class="{cls}">{tip}</circle>')
            break
        a0, a1 = 2 * math.pi * at / total, 2 * math.pi * (at + v) / total
        at += v
        x0, y0, x1, y1 = r * math.sin(a0), -r * math.cos(a0), r * math.sin(a1), -r * math.cos(a1)
        slices.append(f'<path class="{cls}" d="M0,0 L{x0:.2f},{y0:.2f} A{r},{r} 0 {int(a1 - a0 > math.pi)} 1 '
                      f'{x1:.2f},{y1:.2f} Z">{tip}</path>')
    label = "; ".join(f"{name} {text}" for _, name, _, text in rows)
    return (f'<div class="pie-wrap"><svg class="pie" viewBox="-52 -52 104 104" role="img" '
            f'aria-label="{_attr(label)}">{"".join(slices)}</svg>'
            + _legend([(cls, name, text) for cls, name, _, text in rows]) + "</div>")


def render_charts(facts: dict[str, Any]) -> str:
    figures: list[tuple[str, str, str]] = []  # (title, caption, svg)

    figures.append(("Script length", "Words the listener heard, against the target. The dot is "
                    "the first draft when it came in short and was sent back to expand.",
                    _length_chart(facts)))

    cites = facts.get("citation_alignment")
    if isinstance(cites, list) and len(cites) == 4:
        rows = [(name, 100 * m / t, f"{m}/{t} ({100 * m / t:.0f}%)")
                for name, m, t in (("Roundup", cites[0], cites[1]), ("Deep dive", cites[2], cites[3])) if t]
        figures.append(("Citations that match the script",
                        "Below the line, the roadmap starts counting it.",
                        _hbar(rows, max_value=100, floor=(100 * CITATION_FLOOR, f"{CITATION_FLOOR:.0%} floor"))))

    figures.append(("Where the stories went", "Each bar is what was left after the step, as a "
                    "share of what was loaded; the pale part is what that step took out. Cuts for airtime are by design: "
                    "the pool is larger than one segment.", _fallout_chart(facts)))

    steps = [(s["name"], s["seconds"] / 60) for s in facts.get("slow_steps") or [] if s.get("seconds")]
    if steps:
        figures.append(("Where the time went", f"{sum(m for _, m in steps):.1f} min across the steps "
                        "over a minute, in the run that shipped, in the order they ran.",
                        _stacked_bar(steps)))

    by_service = facts.get("spend_by_service") or {}
    if by_service:
        figures.append(("Spend by service", f"${sum(by_service.values()):.2f} at list price.",
                        _pie_chart(by_service)))

    blocks = [f'<figure><figcaption><strong>{escape(t)}</strong> {escape(c)}</figcaption>{svg}</figure>'
              for t, c, svg in figures if svg]
    return ("<h2>The night in charts</h2>\n<div class=\"grid\">\n" + "\n".join(blocks) + "\n</div>"
            if blocks else "")


def review_metrics(facts: dict[str, Any]) -> dict[str, float]:
    """The handful of numbers worth a trend line; saved with each index entry."""
    m: dict[str, float] = {}
    if isinstance(facts.get("audio_minutes"), float):
        m["audio_minutes"] = facts["audio_minutes"]
    quality = facts.get("quality")
    if isinstance(quality, list) and len(quality) == 3:
        m["script_words"], m["tell_hits"] = quality[2], quality[0]
    cites = facts.get("citation_alignment")
    if isinstance(cites, list) and len(cites) == 4:
        if cites[1]:
            m["roundup_cite_pct"] = round(100 * cites[0] / cites[1], 1)
        if cites[3]:
            m["deep_dive_cite_pct"] = round(100 * cites[2] / cites[3], 1)
    if facts.get("spend_by_service"):
        m["cost_usd"] = round(sum(facts["spend_by_service"].values()), 3)
    return m


# Adherence: each night graded per column for the page's heatmap. Page only and
# never a signal: six columns are a model's judgement (`judge_storyboard_fidelity`).
ADHERENCE_COLUMNS = [("frame", "Frame"), ("order", "Order"), ("bridges", "Bridges"),
                     ("question", "Question"), ("stances", "Stances"), ("beats", "Beats"),
                     ("landing", "Landing"), ("theme", "Theme fit")]
BEATS_KEPT_RATIO = 0.8
BEATS_LOOSE_RATIO = 0.5
# Off-charter theme-block stories that make a night drift. Theme fit is read the way
# `run_signals` reads it; "unused on-theme" alone is never a grade (`_theme_cell`).
THEME_DRIFT_COUNT = 2
# Columns counted from the job log, not judged by a model: `--backfill-adherence` can
# regrade them on a night that already has cells, with no model call.
COUNTED_COLUMNS = ("beats", "theme")
_FIDELITY_GRADES = {
    "frame": {"aired": "kept", "changed": "loose", "dropped": "drift"},
    "order": {"held": "kept", "mostly held": "loose", "changed": "drift"},
    "bridges": {"used": "kept", "partly used": "loose", "ignored": "drift"},
    "question": {"asked": "kept", "reworded": "loose", "dropped": "drift"},
    "stances": {"held": "kept", "blurred": "loose", "swapped": "drift"},
    "landing": {"aired": "kept", "changed": "loose", "dropped": "drift"},
}


def adherence_cells(facts: dict[str, Any], fidelity: dict | None) -> dict[str, str]:
    """One night's grade per `ADHERENCE_COLUMNS` key: kept, loose, drift or none."""
    fid = fidelity if isinstance(fidelity, dict) else {}
    rd = fid.get("roundup") if isinstance(fid.get("roundup"), dict) else {}
    source = {"frame": rd.get("frame"), "order": rd.get("order"), "bridges": rd.get("bridges"),
              "question": fid.get("question"), "stances": fid.get("stances"),
              "landing": fid.get("landing")}
    cells = {k: _FIDELITY_GRADES[k].get(v, "none") if isinstance(v, str) else "none"
             for k, v in source.items()}
    flow = facts.get("storyboard_flow")
    cells["beats"] = "none"
    if isinstance(flow, list) and len(flow) == 6 and flow[5]:
        ratio = flow[4] / flow[5]
        cells["beats"] = ("kept" if ratio >= BEATS_KEPT_RATIO
                          else "loose" if ratio >= BEATS_LOOSE_RATIO else "drift")
    fit = facts.get("theme_fit")
    cells["theme"] = _theme_cell(fit) if isinstance(fit, list) and len(fit) == 5 else "none"
    return {k: cells[k] for k, _ in ADHERENCE_COLUMNS}


def _theme_cell(fit: list) -> str:
    """One night's theme fit from `theme_fit_line`, graded as `run_signals` reads it.

    Drift: two or more theme-block stories under the charter fit, a deep-dive lead under
    the floor, or a one-source deep dive beside unused on-theme candidates. Loose: one
    off-charter theme story, or an unscored lead. "Unused on-theme" alone grades nothing:
    it counts every on-charter story the four-source deep dive left to the 18-story
    roundup, so it was 7-18 every night and the column read drift on 13 of 14 (2026-11-28).
    """
    mislabelled, _, lead, sources, unused = fit
    lead_pct = int(lead[1:]) if isinstance(lead, str) and lead.startswith("p") else None
    if (mislabelled >= THEME_DRIFT_COUNT
            or (lead_pct is not None and lead_pct < DEEP_DIVE_LEAD_MIN_PCT)
            or (sources == 1 and unused >= THIN_DEEP_DIVE_UNUSED)):
        return "drift"
    if mislabelled or lead == "?":
        return "loose"
    return "kept"


_TRENDS = [("audio_minutes", "Episode length", "{:.1f} min"),
           ("script_words", "Script words", "{:,.0f}"),
           ("roundup_cite_pct", "Roundup citations matched", "{:.0f}%"),
           ("deep_dive_cite_pct", "Deep-dive citations matched", "{:.0f}%"),
           ("tell_hits", "AI-tell hits shipped", "{:.0f}"),
           ("cost_usd", "Cost (list price)", "${:.2f}")]


def _sparkline(points: list[tuple[str, float]], fmt: str) -> str:
    width, height, pad = 260, 56, 6
    values = [v for _, v in points]
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    step = (width - 2 * pad) / (len(points) - 1)
    xy = [(pad + i * step, height - pad - (height - 2 * pad) * (v - lo) / span) for i, (_, v) in enumerate(points)]
    path = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(xy))
    hits = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="7" class="hit"><title>{escape(d)}: '
                   f'{escape(fmt.format(v))}</title></circle>' for (x, y), (d, v) in zip(xy, points))
    lx, ly = xy[-1]
    return (f'<svg class="spark" viewBox="0 0 {width} {height}" role="img" aria-label="'
            f'{len(points)} nights, {_attr(fmt.format(lo))} to {_attr(fmt.format(hi))}">'
            f'<path d="{path}" class="line"/><circle cx="{lx:.1f}" cy="{ly:.1f}" r="4" class="today"/>'
            f'{hits}</svg>')


def render_trends(history: list[dict], today: dict[str, float], date: str) -> str:
    """Small multiples over the reviews in the index, today last."""
    nights = sorted(((e["date"], e.get("metrics") or {}) for e in history if e.get("date") != date))
    nights.append((date, today))
    tiles = []
    for key, label, fmt in _TRENDS:
        points = [(d, m[key]) for d, m in nights if isinstance(m.get(key), (int, float))]
        if len(points) < 3:
            continue
        tiles.append(f'<div class="trend"><div class="trend-head"><span>{escape(label)}</span>'
                     f'<strong>{escape(fmt.format(points[-1][1]))}</strong></div>'
                     f'{_sparkline(points, fmt)}<div class="note">{escape(points[0][0][5:])} → '
                     f'{escape(points[-1][0][5:])} · range {escape(fmt.format(min(v for _, v in points)))}'
                     f'–{escape(fmt.format(max(v for _, v in points)))}</div></div>')
    if not tiles:
        return ""
    return ("<h2>Last 30 nights</h2>\n<p class=\"note\">Today is the dot at the right end. "
            "Hover a point for its night.</p>\n<div class=\"trends\">\n" + "\n".join(tiles) + "\n</div>")


def kpi_tiles(facts: dict[str, Any], runs: list[dict]) -> list[tuple[str, str, str]]:
    """(label, value, caption) for each headline number the day has."""
    tiles: list[tuple[str, str, str]] = []
    if facts.get("audio_minutes") is not None:
        tiles.append(("Episode", f"{facts['audio_minutes']} min", "audio runtime"))
    quality = facts.get("quality")
    if isinstance(quality, list) and len(quality) == 3:
        tiles.append(("Script", f"{quality[2]:,}", "words shipped"))
    cites = facts.get("citation_alignment")
    if isinstance(cites, list) and len(cites) == 4:
        tiles.append(("Citations", f"{cites[0]}/{cites[1]} · {cites[2]}/{cites[3]}", "roundup · deep dive"))
    if facts.get("spend_by_service"):
        tiles.append(("Cost", f"${sum(facts['spend_by_service'].values()):.2f}", "list price, all services"))
    bal = facts.get("openai_balance")
    if isinstance(bal, list) and len(bal) == 2:
        tiles.append(("OpenAI credit left", f"~{bal[1]} episodes", f"${bal[0]:.2f} estimated"))
    shipped = _credited_run(runs)
    # A red run finished the episode only if its log shows audio.
    if (shipped and shipped.get("finished")
            and (shipped.get("conclusion") == "success" or "audio_minutes" in facts)):
        tiles.append(("Done at", shipped["finished"].replace(" Pacific", ""),
                      shipped["trigger"].split(" (")[0].split(" —")[0] + " rung"))
    return tiles


def render_kpis(facts: dict[str, Any], runs: list[dict]) -> str:
    tiles = kpi_tiles(facts, runs)
    if not tiles:
        return ""
    return "<div class=\"kpis\">" + "".join(
        f'<div class="kpi"><span>{escape(k)}</span><strong>{escape(v)}</strong><small>{escape(s)}</small></div>'
        for k, v, s in tiles) + "</div>"


PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title}</title>
  <style>
    :root {{ --bg: #fcfcfb; --ink: #0b0b0b; --muted: #52514e; --rule: #e1e0d9; --axis: #c3c2b7;
             --panel: #f4f3ef; --series: #2a78d6; --link: #1c5cab;
             --s1: #2a78d6; --s2: #eb6834; --s3: #1baf7a; --s4: #eda100; --s5: #e87ba4; --s6: #008300;
             --s7: #6250d6; --s8: #e34948;
             --good: #0ca30c; --minor: #2a78d6; --warn: #fab219; --bad: #d03b3b; color-scheme: light; }}
    @media (prefers-color-scheme: dark) {{ :root:not([data-theme="light"]) {{
             --bg: #1a1a19; --ink: #f0efec; --muted: #c3c2b7; --rule: #2c2c2a; --axis: #383835;
             --panel: #242423; --series: #3987e5; --link: #86b6ef;
             --s1: #3987e5; --s2: #d95926; --s3: #199e70; --s4: #c98500; --s5: #d55181;
             --s6: #0ca30c; --s7: #9085e9; --s8: #e66767; color-scheme: dark; }} }}
    :root[data-theme="dark"] {{ --bg: #1a1a19; --ink: #f0efec; --muted: #c3c2b7; --rule: #2c2c2a;
             --axis: #383835; --panel: #242423; --series: #3987e5; --link: #86b6ef;
             --s1: #3987e5; --s2: #d95926; --s3: #199e70; --s4: #c98500; --s5: #d55181;
             --s6: #0ca30c; --s7: #9085e9; --s8: #e66767; color-scheme: dark; }}
    body {{ font-family: system-ui, sans-serif; max-width: 880px; margin: 2rem auto; padding: 0 16px;
            line-height: 1.55; color: var(--ink); background: var(--bg); }}
    h1 {{ font-size: 1.5rem; margin-bottom: 0.25rem; }}
    h2 {{ font-size: 1.15rem; margin-top: 2.25rem; border-bottom: 1px solid var(--rule); padding-bottom: 0.3rem; }}
    h3 {{ margin-top: 1.4rem; font-size: 1.02rem; }}
    a {{ color: var(--link); }}
    code {{ background: var(--panel); padding: 0.05rem 0.3rem; border-radius: 3px; font-size: 0.9em; }}
    .meta, .note, .evidence {{ color: var(--muted); font-size: 0.88rem; }}
    .verdict {{ display: flex; gap: 0.8rem; align-items: center; padding: 0.8rem 1rem; margin: 1.2rem 0;
                border-radius: 8px; background: var(--panel); border-left: 6px solid var(--lvl); }}
    .verdict .icon {{ font-size: 1.4rem; color: var(--lvl); width: 1.4rem; text-align: center; }}
    .verdict strong {{ display: block; }}
    .lvl-good {{ --lvl: var(--good); }} .lvl-minor {{ --lvl: var(--minor); }}
    .lvl-warn {{ --lvl: var(--warn); }} .lvl-bad {{ --lvl: var(--bad); }}
    .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; }}
    .kpi {{ background: var(--panel); border-radius: 8px; padding: 0.6rem 0.8rem; }}
    .kpi span, .kpi small {{ display: block; color: var(--muted); font-size: 0.8rem; }}
    .kpi strong {{ font-size: 1.3rem; font-variant-numeric: tabular-nums; }}
    .actions li {{ margin-bottom: 0.7rem; }} .actions strong {{ font-weight: 600; }}
    .recur {{ color: var(--bad); font-size: 0.85rem; }}
    .grid {{ display: grid; gap: 1.2rem; }}
    figure {{ margin: 0; }} figcaption {{ font-size: 0.9rem; color: var(--muted); margin-bottom: 0.3rem; }}
    figcaption strong {{ color: var(--ink); }}
    .bars {{ display: grid; gap: 6px; }}
    .row {{ display: grid; grid-template-columns: minmax(90px, 30%) 1fr; gap: 10px; align-items: center;
            font-size: 0.85rem; }}
    .row .lbl {{ text-align: right; }}
    .track {{ position: relative; display: flex; align-items: center; gap: 6px; min-height: 18px; }}
    .track .bar {{ display: block; height: 16px; background: var(--series); border-radius: 0 4px 4px 0; flex: none; }}
    .track .val {{ font-variant-numeric: tabular-nums; white-space: nowrap; }}
    .track .ref {{ position: absolute; top: -3px; bottom: -3px; border-left: 1px dashed var(--axis); }}
    .track.fall {{ gap: 0; }} .track.fall .val {{ margin-left: 6px; }}
    .track .bar.ghost {{ opacity: 0.22; margin-left: 2px; }}
    .row.drop {{ margin: -3px 0; }} .row.drop .note {{ font-size: 0.78rem; }}
    .s1 {{ --c: var(--s1); }} .s2 {{ --c: var(--s2); }} .s3 {{ --c: var(--s3); }} .s4 {{ --c: var(--s4); }}
    .s5 {{ --c: var(--s5); }} .s6 {{ --c: var(--s6); }} .s7 {{ --c: var(--s7); }} .s8 {{ --c: var(--s8); }}
    .s-other {{ --c: var(--axis); }}
    .stack {{ display: flex; gap: 2px; height: 22px; border-radius: 4px; overflow: hidden; }}
    .stack span {{ background: var(--c); min-width: 2px; }}
    .legend {{ list-style: none; margin: 0.5rem 0 0; padding: 0; display: flex; flex-wrap: wrap;
               gap: 4px 16px; font-size: 0.85rem; }}
    .legend i {{ display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 6px;
                 background: var(--c); }}
    .legend .val {{ color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }}
    .pie-wrap {{ display: flex; flex-wrap: wrap; gap: 12px 24px; align-items: center; }}
    .pie-wrap .legend {{ flex-direction: column; margin: 0; }}
    svg.pie {{ width: 150px; height: 150px; flex: none; }}
    svg.pie path, svg.pie circle {{ fill: var(--c); stroke: var(--bg); stroke-width: 1.5; stroke-linejoin: round; }}
    .length {{ font-size: 0.85rem; }} .length .track {{ margin: 22px 0 22px; }}
    .length .bar {{ height: 18px; }}
    .length .tick {{ position: absolute; top: -4px; bottom: -4px; border-left: 2px solid var(--ink); }}
    .length .dot {{ position: absolute; width: 10px; height: 10px; margin-left: -7px; border-radius: 50%;
                    background: var(--bg); border: 2px solid var(--ink); }}
    .length .tag {{ position: absolute; top: 22px; transform: translateX(-50%); white-space: nowrap;
                    color: var(--muted); font-size: 0.78rem; }}
    .length .tag.up {{ top: -20px; }}
    .trends {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }}
    .trend {{ background: var(--panel); border-radius: 8px; padding: 0.6rem 0.8rem; }}
    .trend-head {{ display: flex; justify-content: space-between; font-size: 0.85rem; color: var(--muted); }}
    .trend-head strong {{ color: var(--ink); font-variant-numeric: tabular-nums; }}
    svg.spark {{ width: 100%; height: 56px; display: block; margin: 0.3rem 0; }}
    svg .line {{ fill: none; stroke: var(--series); stroke-width: 2; stroke-linejoin: round; }}
    svg .today {{ fill: var(--series); stroke: var(--panel); stroke-width: 2; }}
    svg .hit {{ fill: transparent; }} svg .hit:hover {{ fill: var(--series); fill-opacity: 0.25; }}
    table {{ border-collapse: collapse; width: 100%; margin: 0.5rem 0; font-size: 0.92rem; }}
    th, td {{ border-bottom: 1px solid var(--rule); padding: 0.35rem 0.6rem; text-align: left; vertical-align: top; }}
    th {{ color: var(--muted); font-weight: 600; }}
    .table-wrap {{ overflow-x: auto; }}
    details {{ margin-top: 2rem; }} summary {{ cursor: pointer; font-weight: 600; }}
    .cycle-now {{ background: var(--panel); border-left: 6px solid var(--series); border-radius: 8px;
                  padding: 0.6rem 1rem; }}
    table.cycle tr.today td {{ background: var(--panel); font-weight: 600; }}
    table.cycle tr.today td:first-child {{ box-shadow: inset 4px 0 0 var(--series); }}
    svg.plan {{ width: 100%; max-width: 640px; height: auto; display: block; margin: 0.5rem 0; }}
    svg.plan text {{ font-size: 12px; fill: var(--ink); }} svg.plan .head {{ font-weight: 700; fill: var(--muted); }}
    svg.plan .chip rect {{ fill: var(--panel); stroke: var(--rule); }}
    svg.plan .chip.miss {{ opacity: 0.45; }}
    svg.plan .link {{ fill: none; stroke-width: 2; }} svg.plan .link.ok {{ stroke: var(--good); }}
    svg.plan .link.moved {{ stroke: var(--warn); }}
    svg.plan .link.miss {{ stroke: var(--muted); stroke-dasharray: 4 3; }}
    svg.plan .bridge {{ stroke-width: 3; stroke: var(--muted); }}
    svg.plan .bridge.adh-kept {{ stroke: var(--good); }} svg.plan .bridge.adh-loose {{ stroke: var(--warn); }}
    svg.plan .bridge.adh-drift {{ stroke: var(--bad); }}
    svg.plan .pip.aired {{ fill: var(--good); }} svg.plan .pip.changed {{ fill: var(--warn); }}
    svg.plan .pip.dropped {{ fill: none; stroke: var(--bad); stroke-width: 2; }}
    svg.plan text.adh-kept {{ fill: var(--good); }} svg.plan text.adh-loose {{ fill: var(--warn); }}
    svg.plan text.adh-drift {{ fill: var(--bad); }}
    td.adh {{ text-align: center; font-weight: 700; }}
    table.adherence td:first-child {{ min-width: 8.5rem; }}
    .adh-kept {{ color: var(--good); }} .adh-loose {{ color: var(--warn); }}
    .adh-drift {{ color: var(--bad); }} .adh-none {{ color: var(--muted); }}
    .pips {{ display: inline-flex; gap: 3px; vertical-align: middle; }}
    .pips i {{ width: 8px; height: 8px; border-radius: 50%; border: 1px solid var(--axis); }}
    .pips i.on {{ background: var(--series); border-color: var(--series); }}
  </style>
</head>
<body>
  <h1>{title}</h1>
  <p class="meta">Published {published} &middot; <a href="{site}">Cariboo Signals</a></p>
  {content}
</body>
</html>
"""


CITATIONS_GLOB = "podcasts/citations_{date}_*.json"


def cycle_week(date: str) -> list[dict]:
    """The Mon–Sun rotation around *date*: each day's theme, super-cycle focus and event.

    Calendar-derived like the generator's own lookups, so a re-review weeks later
    shows what that week actually ran. `next` is the focus that day moves to.
    """
    d = datetime.strptime(date, "%Y-%m-%d").date()
    monday = d - timedelta(days=d.weekday())
    rows = []
    for wd in range(7):
        day = monday + timedelta(days=wd)
        focus = get_focus_for_day(wd, day)
        upcoming = get_focus_for_day(wd, day + timedelta(days=7))
        event = get_event_focus_for_day(wd, day)
        rows.append({
            "date": day.isoformat(), "day": day.strftime("%a"), "today": day == d,
            "theme": get_theme_for_day(wd),
            "focus": focus["name"] if focus else None,
            "week": focus["index"] + 1 if focus else None,
            "of": focus["cycle_length"] if focus else None,
            "next": upcoming["name"] if upcoming else None,
            "event": event.get("name") if event else None,
        })
    return rows


def week_anchor(date: str, facts: dict[str, Any]) -> str | None:
    """This ISO week's anchor question: the pinned state first, the run log second."""
    try:
        from weekly_anchor import iso_week_key, load_anchor_state
        week = iso_week_key(datetime.strptime(date, "%Y-%m-%d").date())
        question = (load_anchor_state().get("assigned", {}).get(week) or {}).get("question")
    except (ImportError, OSError, ValueError):
        question = None
    anchor = facts.get("anchor")
    return question or (anchor[0] if isinstance(anchor, list) and anchor else None)


def render_cycle(rows: list[dict], anchor: str | None) -> str:
    """Where every weekday sits in its super-cycle, today's row highlighted."""
    today = next((r for r in rows if r["today"]), None)
    lede = ""
    if today:
        if today["focus"]:
            lede = (f"<p class=\"cycle-now\"><strong>{escape(today['day'])} &middot; "
                    f"{escape(today['theme'])}</strong> &mdash; focus <strong>"
                    f"{escape(today['focus'])}</strong>, week {today['week']} of {today['of']}"
                    f"{'. Next week: ' + escape(today['next']) if today['next'] else ''}.</p>")
        else:
            lede = (f"<p class=\"cycle-now\"><strong>{escape(today['day'])} &middot; "
                    f"{escape(today['theme'])}</strong> &mdash; no super-cycle; the plain theme runs.</p>")
    q = f"<p class=\"note\">This week's running case: <em>{escape(anchor)}</em></p>" if anchor else ""
    body = []
    for r in rows:
        if r["focus"]:
            pos = "".join(f'<i class="{"on" if i + 1 == r["week"] else ""}"></i>' for i in range(r["of"]))
            focus = (f'{escape(r["focus"])} <span class="pips" aria-label="week {r["week"]} of '
                     f'{r["of"]}">{pos}</span> <span class="note">{r["week"]}/{r["of"]}</span>')
        else:
            focus = '<span class="note">broad theme, no cycle</span>'
        if r["event"]:
            focus += f'<br><span class="note">Event: {escape(r["event"])}</span>'
        nxt = escape(r["next"]) if r["next"] and r["next"] != r["focus"] else "&mdash;"
        body.append(f'<tr class="{"today" if r["today"] else ""}"><td>{escape(r["day"])}</td>'
                    f'<td>{escape(r["theme"])}</td><td>{focus}</td><td class="note">{nxt}</td></tr>')
    table = ("<div class=\"table-wrap\"><table class=\"cycle\"><tr><th>Day</th><th>Theme</th>"
             "<th>Super-cycle focus</th><th>Next week</th></tr>" + "".join(body) + "</table></div>")
    return "\n".join(p for p in ["<h2>This week's rotation</h2>", lede, q, table] if p)


HEATMAP_NIGHTS = 14
_ADH_SYMBOL = {"kept": "✓", "loose": "~", "drift": "✗", "none": "·"}


def render_adherence_heatmap(history: list[dict], today: dict[str, str], date: str,
                             theme: str) -> str:
    """Storyboard and theme adherence, one row per night, newest first (page only).

    Rows are read from the review index; an entry from before the heatmap has no
    `adherence` and shows as blank cells. Empty when no night has any grade.
    """
    nights = [(date, theme, today or {})]
    nights += [(e["date"], e.get("theme") or "", e.get("adherence") or {})
               for e in sorted(history, key=lambda e: e.get("date", ""), reverse=True)
               if e.get("date") and e["date"] < date]
    nights = nights[:HEATMAP_NIGHTS]
    if not any(g in ("kept", "loose", "drift") for _, _, cells in nights for g in cells.values()):
        return ""
    head = "<tr><th>Night</th>" + "".join(f"<th>{escape(label)}</th>" for _, label in ADHERENCE_COLUMNS) + "</tr>"
    rows = []
    for d, th, cells in nights:
        day = datetime.strptime(d, "%Y-%m-%d").strftime("%a")
        label = f"{day} {d[5:]}" + (f" &middot; {escape(th)}" if th else "")
        tds = []
        for key, name in ADHERENCE_COLUMNS:
            grade = cells.get(key) if cells.get(key) in _ADH_SYMBOL else "none"
            tds.append(f'<td class="adh adh-{grade}" title="{escape(name)}: {grade}">{_ADH_SYMBOL[grade]}</td>')
        rows.append(f'<tr class="{"today" if d == date else ""}"><td>{label}</td>{"".join(tds)}</tr>')
    legend = ("<p class=\"note\">✓ kept · ~ loose · ✗ drifted · <span aria-hidden=\"true\">·</span> "
              "no data. Frame to landing are a model's reading of the plan against the script; "
              "beats and theme fit are counted.</p>")
    return ("<h2>Plan and theme, night by night</h2>\n" + legend +
            "\n<div class=\"table-wrap\"><table class=\"cycle adherence\">" + head + "".join(rows) +
            "</table></div>")


def _citations_key(date: str, key: str, kind: type) -> Any:
    """One top-level value of the day's citations JSON, or None when missing or the wrong type."""
    for path in sorted(glob.glob(CITATIONS_GLOB.format(date=date))):
        try:
            value = json.loads(Path(path).read_text("utf-8")).get(key)
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(value, kind):
            return value
    return None


def load_storyboard(date: str) -> dict | None:
    """The day's storyboard from its citations JSON, or None."""
    return _citations_key(date, "storyboard", dict)


def load_storyboard_aired(date: str) -> dict | None:
    """Where each planned story first aired and which beats made it (citations), or None."""
    return _citations_key(date, "storyboard_aired", dict)


_CUT_KINDS = ("deep_dive", "roundup")


def load_cuts(date: str) -> list[dict]:
    """The articles the run passed over (`episode_cuts` in the generator), for review.html.

    Only http(s) URLs and plain fields: the page escapes them, but a hand-edited file
    should not reach it with anything else.
    """
    rows = []
    for c in _citations_key(date, "cuts", list) or []:
        if not (isinstance(c, dict) and c.get("kind") in _CUT_KINDS
                and isinstance(c.get("url"), str) and re.match(r"https?://", c["url"])):
            continue
        rows.append({"kind": c["kind"], "url": c["url"],
                     "title": str(c.get("title") or "")[:200],
                     "source": str(c.get("source") or "")[:80],
                     "theme_pct": c["theme_pct"] if isinstance(c.get("theme_pct"), (int, float)) else None,
                     "reason": str(c.get("reason") or "")[:120],
                     "aired": c.get("aired") is True})
    return rows


def load_focus(date: str) -> dict[str, Any]:
    """The focus the run used, the one it moved from, and whether it centred the
    deep dive (`focus_record` in the generator), for review.html's Episode card.

    Plain capped strings; empty when the citations carry none.
    """
    f = (_citations_key(date, "episode", dict) or {}).get("focus")
    if not isinstance(f, dict):
        return {}
    out = {"name": str(f.get("name") or "")[:80], "centred": f.get("centred") is True}
    if isinstance(f.get("moved_from"), str):
        out["moved_from"] = f["moved_from"][:80]
    return out


def focus_meta(today: dict[str, Any], used: dict[str, Any]) -> str:
    """The review header's focus line: the focus the run used, and the calendar's
    when the run moved off it (`load_focus`), else the calendar's.

    2026-12-01: the header said Tourism & the Outdoor Economy while the run had moved
    to Agriculture & Ranching, and the producer read the deep dive against tourism.
    """
    week = f"week {today['week']} of {today['of']}"
    moved = used.get("moved_from")
    if moved and used.get("name"):
        return f"Focus: {escape(used['name'])} (moved from {escape(moved)}, {week})."
    if moved:
        return f"Focus: none, the plain theme ran ({escape(moved)} was due, {week})."
    return f"Focus: {escape(today['focus'])} ({week})."


def load_deep_dive(date: str) -> dict[str, Any]:
    """What the deep dive covered, from the aired script's debate summary, for review.html.

    A reminder beside the verdict, not the review: plain text, capped, empty when missing.
    """
    seg = (_citations_key(date, "segments", dict) or {}).get("deep_dive")
    if not isinstance(seg, dict):
        return {}
    talk = seg.get("discussion") if isinstance(seg.get("discussion"), dict) else {}

    def text(key: str, cap: int = 400) -> str:
        value = talk.get(key)
        return value.strip()[:cap] if isinstance(value, str) else ""

    topics = [t.strip()[:160] for t in talk.get("topics_covered") or []
              if isinstance(t, str) and t.strip()][:6]
    sources = [{"title": re.sub(r"^\[[^\]]*\]\s*", "", str(a.get("title") or ""))[:200],
                "url": a["url"]}
               for a in seg.get("articles") or []
               if isinstance(a, dict) and isinstance(a.get("url"), str)
               and re.match(r"https?://", a["url"]) and a.get("discussed") is not False][:5]
    out = {"question": text("central_question"), "riley": text("riley_position"),
           "casey": text("casey_position"), "resolution": text("resolution"),
           "topics": topics, "sources": sources}
    return {k: v for k, v in out.items() if v}


# Plan-vs-aired diagram. Columns, not rows: a Saturday roundup is 18 stories,
# which a horizontal row can't show legibly at phone width.
_PLAN_COL_W, _PLAN_GAP, _PLAN_ROW, _PLAN_CHIP_H, _PLAN_LABEL = 170, 80, 28, 22, 24
_NO_BRIDGE = ("clean pivot", "handoff", "")


def _chip_label(title: str) -> str:
    text = re.sub(r"^\[[^\]]*\]\s*", "", title or "").strip()
    return text if len(text) <= _PLAN_LABEL else text[:_PLAN_LABEL - 1].rstrip() + "…"


def _kept_in_order(idx: list[int], rank: dict[int, int]) -> set[int]:
    """The largest set of stories that aired in plan order (longest increasing run of ranks).

    Everything outside it is what moved: one story pulled to the end is one move,
    not every story it jumped over.
    """
    best: list[list[int]] = []
    for i in idx:
        chain = max((c for c in best if rank[c[-1]] < rank[i]), key=len, default=[])
        best.append(chain + [i])
    return set(max(best, key=len, default=[]))


def _plan_leads(aired: dict | None) -> list[tuple[str, int | None]]:
    """(title, first roundup turn) per planned story, in plan order; None never aired.

    A folded same-story report rides with its lead and gives it the earlier turn.
    """
    leads: list[tuple[str, int | None]] = []
    for r in (aired or {}).get("roundup") or []:
        turn = r.get("turn") if isinstance(r.get("turn"), int) else None
        if r.get("merged") and leads:
            title, t = leads[-1]
            leads[-1] = (title, turn if t is None else t if turn is None else min(t, turn))
        else:
            leads.append((str(r.get("title") or ""), turn))
    return leads


def _aired_order(leads: list[tuple[str, int | None]]) -> list[int]:
    """Plan positions in the order they aired; the ones that never aired come last."""
    return sorted(range(len(leads)), key=lambda i: (leads[i][1] is None, leads[i][1] or 0, i))


def _is_named(bridge: Any) -> bool:
    return isinstance(bridge, str) and bridge.strip().lower() not in _NO_BRIDGE


def render_plan_diagram(plan: dict | None, aired: dict | None, fidelity: dict | None) -> str:
    """The planned roundup order beside the aired one, and the deep dive's beats (page only).

    One chip per planned story (a folded same-story report rides with its lead and
    takes the lead's earliest turn). A "moved" link is a story outside the longest
    run that aired in the plan's order; a dashed one never aired. Every label is escaped.
    """
    if not plan or not isinstance(aired, dict) or not aired.get("roundup"):
        return ""
    leads = _plan_leads(aired)
    n = len(leads)
    order = _aired_order(leads)
    aired_rank = {i: rank for rank, i in enumerate(order)}
    stayed = _kept_in_order([i for i in range(n) if leads[i][1] is not None], aired_rank)
    fid = fidelity if isinstance(fidelity, dict) else {}
    right_x = _PLAN_COL_W + _PLAN_GAP
    width = right_x + _PLAN_COL_W
    y0 = 24
    ys = lambda rank: y0 + rank * _PLAN_ROW  # noqa: E731
    parts = [f'<text x="0" y="14" class="head">Plan</text>',
             f'<text x="{right_x}" y="14" class="head">Aired</text>']
    for i, (title, turn) in enumerate(leads):
        full, label = escape(title), escape(_chip_label(title))
        missed = turn is None
        link = "miss" if missed else "ok" if i in stayed else "moved"
        ya, yb = ys(i) + _PLAN_CHIP_H / 2, ys(aired_rank[i]) + _PLAN_CHIP_H / 2
        parts.append(f'<path d="M{_PLAN_COL_W},{ya:.0f} C{_PLAN_COL_W + _PLAN_GAP / 2},{ya:.0f} '
                     f'{right_x - _PLAN_GAP / 2},{yb:.0f} {right_x},{yb:.0f}" class="link {link}"/>')
        for x, y, extra in ((0, ys(i), ""), (right_x, ys(aired_rank[i]), " miss" if missed else "")):
            parts.append(f'<g class="chip{extra}"><title>{full}</title><rect x="{x}" y="{y}" '
                         f'width="{_PLAN_COL_W}" height="{_PLAN_CHIP_H}" rx="4"/>'
                         f'<text x="{x + 6}" y="{y + 15}">{label}</text></g>')
    stories = (plan.get("roundup") or {}).get("stories") or []
    bridge_grade = (_FIDELITY_GRADES["bridges"].get((fid.get("roundup") or {}).get("bridges"), "none")
                    if isinstance(fid.get("roundup"), dict) else "none")
    for i, st in enumerate(stories[:max(n - 1, 0)]):
        if isinstance(st, dict) and _is_named(st.get("bridge_to_next")):
            y = ys(i) + _PLAN_CHIP_H
            parts.append(f'<path d="M-4,{y - 6} L-4,{y + _PLAN_ROW - _PLAN_CHIP_H + 6}" '
                         f'class="bridge adh-{bridge_grade}"><title>{escape(st["bridge_to_next"])}</title></path>')
    # Beats: the model's status per beat when it ran, else the counted check.
    beats_fid = [b for b in fid.get("beats") or [] if isinstance(b, dict)]
    counted = [bool(b) for b in aired.get("beats") or []]
    statuses = ([str(b.get("status")) if b.get("status") in _FIDELITY_STATUS else "dropped" for b in beats_fid]
                if beats_fid else ["aired" if b else "dropped" for b in counted])
    yb = y0 + n * _PLAN_ROW + 16
    if statuses:
        parts.append(f'<text x="0" y="{yb + 4}" class="head">Deep-dive beats</text>')
        for j, st in enumerate(statuses):
            parts.append(f'<circle cx="{120 + j * 18}" cy="{yb}" r="6" class="pip {st}">'
                         f'<title>Beat {j + 1}: {st}</title></circle>')
    chips = [(name, _FIDELITY_GRADES[key].get(fid.get(key), "none"))
             for key, name in (("question", "Question"), ("stances", "Stances"), ("landing", "Landing"))
             if fid.get(key)]
    for k, (name, grade) in enumerate(chips):
        parts.append(f'<text x="{k * 110}" y="{yb + 30}" class="adh-{grade}">'
                     f'{_ADH_SYMBOL[grade]} {name}</text>')
    height = yb + (40 if chips else 16)
    in_order = sum(1 for i in range(n) if leads[i][1] is not None and aired_rank[i] == i)
    label = (f"{n} planned stories, {in_order} in their planned slot; "
             f"{statuses.count('aired')}/{len(statuses)} beats aired")
    svg = (f'<svg class="plan" viewBox="-8 0 {width + 8} {height}" role="img" '
           f'aria-label="{_attr(label)}">' + "".join(parts) + "</svg>")
    return ("<h2>Plan vs. aired</h2>\n<p class=\"note\">Left, the storyboard's order; right, the "
            "order the stories first aired. An amber line is a story that moved; a dashed one never aired. The bar "
            "on the left marks a named bridge.</p>\n" + svg)


# How much of the plan names a shared thing, for the summary's first sentence. A clean pivot
# is never a defect (DO NOT MANUFACTURE CONNECTIONS): these words describe the plan's shape,
# and `run_signals` never reads them.
PLAN_LINKED_RATIO = 0.5
PLAN_PARTLY_LINKED_RATIO = 0.25


def _story_name(title: str, cap: int = 90) -> str:
    """A feed title as the summary quotes it: no outlet tag, capped, escaped."""
    text = re.sub(r"^\[[^\]]*\]\s*", "", title or "").strip()
    return "“" + escape(text if len(text) <= cap else text[:cap - 1].rstrip() + "…") + "”"


def _count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def _lead_in_line(plan: dict, leads: list[tuple[str, int | None]]) -> str:
    """How the roundup reached the deep dive: the plan's `closes_on` story against the last
    one aired. A plan from before 2026-12-31 has no `closes_on`, and is not faulted for it."""
    order = [i for i in _aired_order(leads) if leads[i][1] is not None]
    if not order:
        return ""
    closed = f"the roundup closed on {_story_name(leads[order[-1]][0])}"
    n = plan["roundup"].get("closes_on")
    stories = plan["roundup"].get("stories") or []
    at = next((i for i, st in enumerate(stories[:len(leads)]) if isinstance(st, dict) and isinstance(n, int)
               and n in [st.get("n"), *(st.get("merge_with") or [])]), None)
    if at is None:
        return f"{closed[0].upper()}{closed[1:]}. This plan doesn't say which story should lead into it."
    chosen = _story_name(leads[at][0])
    if at not in order:
        return f"The plan chose {chosen} to lead into it, but that story never aired; {closed}."
    after = len(order) - 1 - order.index(at)
    if not after:
        return f"The roundup closed on {chosen}, the story the plan chose to lead into it."
    return (f"The plan chose {chosen} to lead into it, but {_count(after, 'story', 'stories')} "
            f"followed it and {closed}.")


def _fidelity_reading(judged: dict) -> str:
    """The model's reading as its fixed grades only. Its prose stays in the detail: on
    2026-12-31 it called the plan's second story an addition."""
    status = [b.get("status") for b in judged.get("beats") or [] if isinstance(b, dict)]
    counts = [(status.count("aired"), "as planned"), (status.count("changed"), "changed"),
              (status.count("dropped"), "dropped")]
    beats = ", ".join(f"{n} {word}" for n, word in counts if n)
    if beats:
        first, _, rest = beats.partition(" ")
        beats = f"{_count(int(first), 'beat')} {rest}"
    grades = ", ".join(f"{name} {escape(str(judged[key])[:20])}" for key, name in
                       (("question", "question"), ("stances", "stances"),
                        ("cariboo_beat", "Cariboo beat"), ("landing", "landing")) if judged.get(key))
    detail = "; ".join(p for p in (beats, grades) if p)
    return (f"A model's reading, {escape(str(judged.get('verdict', ''))[:20])}"
            + (f": {detail}" if detail else "") + ".")


def render_storyboard_summary(plan: dict | None, aired: dict | None, facts: dict[str, Any],
                              fidelity: dict | None, *, link: bool = False) -> str:
    """The storyboard in a few lines: did it run, what was planned, what aired.

    The sections under it measure whether the script followed the plan. On 2026-12-31 they
    read 9/9 in order and "loosely kept" for a plan with 14 clean pivots in 16 links and three
    stories that never aired, and nothing said so. Counted from the citations and the job log;
    only the reading in the last line is a model's. Shown, never a signal. `link` points at the
    detail, which only the page has.
    """
    fallback = next((str(d[1]) for d in facts.get("degradations") or []
                     if isinstance(d, list) and len(d) == 2 and d[0] == "script/storyboard"), "")
    head = "<h2>The storyboard in short</h2>"
    stories = ((plan or {}).get("roundup") or {}).get("stories") or []
    if not stories:
        return (f"{head}\n<p><strong>There was no storyboard.</strong> {escape(fallback[:200])}</p>"
                if fallback and not plan else "")
    leads = _plan_leads(aired)
    flow = facts.get("storyboard_flow")
    flow = flow if isinstance(flow, list) and len(flow) == 6 else None
    rows: list[tuple[str, str]] = []

    named = [i for i, st in enumerate(stories[:-1]) if isinstance(st, dict) and _is_named(st.get("bridge_to_next"))]
    links = len(stories) - 1
    share = len(named) / links if links else 0
    shape = ("linked most of its stories" if share >= PLAN_LINKED_RATIO
             else "linked some of its stories" if share >= PLAN_PARTLY_LINKED_RATIO
             else "was mostly a list of separate stories")
    lede = f"The plan {shape}"
    text = (f"{len(named)} of {links} links {'names' if len(named) == 1 else 'name'} something the two "
            "stories share"
            + (("; the other is a clean pivot." if links - len(named) == 1
                  else f"; the other {links - len(named)} are clean pivots.") if links > len(named) else "."))
    order = [i for i in _aired_order(leads) if leads[i][1] is not None]
    beside = set(zip(order, order[1:]))
    if named and order:
        text += (f" On air, both stories aired back to back for "
                 f"{sum((i, i + 1) in beside for i in named)} of the {len(named)} named.")
    if links:
        rows.append(("Links in the plan", text))

    if order:
        missing = [i for i in range(len(leads)) if leads[i][1] is None]
        rank = {i: r for r, i in enumerate(order)}
        moved = sorted(set(order) - _kept_in_order(sorted(order), rank))
        total = len(leads)
        did = [f"left out {len(missing)}" if missing else "", f"moved {len(moved)}" if moved else ""]
        did = " and ".join(d for d in did if d)
        lede += (f", and the script {did} of its {total} stories" if did
                 else f", and the script aired all {total} stories in order")
        names = lambda idx: ", ".join(_story_name(leads[i][0]) for i in idx)  # noqa: E731
        text = (f"{len(order)} of {total} planned stories aired. Left out: {names(missing)}." if missing
                else f"All {total} planned stories aired.")
        text += (f" {len(moved)} came up out of the plan's order: {names(moved)}." if moved
                 else f" The {len(order)} that aired kept the plan's order.")
        rows.append(("On air", text))
        rows.append(("Into the deep dive", _lead_in_line(plan, leads)))
        if fallback:
            rows.append(("Fell back", f"{escape(fallback[:200])}."))
    elif "order not applied" in fallback:
        lede = "The storyboard's roundup order was not used"
        rows.append(("Why", f"{escape(fallback[:200])}."))
    else:
        rows.append(("On air", "Which planned stories aired is not recorded for this night."))

    beats = [bool(b) for b in (aired or {}).get("beats") or []]
    done, planned = (sum(beats), len(beats)) if beats else (flow[4], flow[5]) if flow else (0, 0)
    deep = []
    opener = facts.get("deep_dive_opener")
    if isinstance(opener, list) and len(opener) == 3:
        deep.append(f"Planned to open on {_story_name(opener[0])} ({escape(opener[1])}).")
    if planned:
        deep.append(f"{done} of {_count(planned, 'planned beat')} reached the script.")
    if fidelity:
        deep.append(_fidelity_reading(fidelity))
    if deep:
        rows.append(("Deep dive", " ".join(deep)))
    items = "".join(f"<li><strong>{k}:</strong> {v}</li>" for k, v in rows if v)
    foot = ('\n<p class="note"><a href="#storyboard">The plan and the checks behind this</a> are further down.</p>'
            if link else "")
    return f"{head}\n<p><strong>{lede}.</strong></p>\n<ul>{items}</ul>{foot}"


def render_plan(plan: dict | None, facts: dict[str, Any]) -> str:
    """The storyboard the script was written to, for the producer to judge its flow.

    Page only (the RSS copy stays lean). The numbers come from
    `storyboard_flow_line`; the bridges are the plan's own words. The deep dive is its
    question and the beats-aired count, nothing of the argument.
    """
    if not plan:
        return ""
    dd = plan.get("deep_dive") or {}
    rd = plan.get("roundup") or {}
    flow = facts.get("storyboard_flow")
    stats = ""
    if isinstance(flow, list) and len(flow) == 6:
        stats = (f"<p class=\"note\">Roundup: {flow[0]}/{flow[1]} adjacent stories that both aired kept the "
                 f"plan's order; {flow[2]}/{flow[3]} bridges name a shared thing (the rest are clean "
                 f"pivots). Deep dive: {flow[4]}/{flow[5]} planned beats aired.</p>")
    folds = facts.get("storyboard_folds")
    if isinstance(folds, list) and len(folds) == 2 and folds[1]:
        stats += (f"<p class=\"note\">Folded reports: {folds[0]}/{folds[1]} aired with the story "
                  f"the plan folded them into; the rest aired as stories of their own.</p>")
    bridges = "".join(
        f"<li>{escape(st.get('bridge_to_next', ''))}</li>"
        for st in rd.get("stories") or []
        if isinstance(st, dict) and _is_named(st.get("bridge_to_next")))
    rows = [
        "<h2>The plan</h2>", stats,
        f"<p><strong>Roundup frame:</strong> {escape(rd.get('opening_frame', ''))}</p>" if rd.get("opening_frame") else "",
        f"<p><strong>Named bridges:</strong></p><ul>{bridges}</ul>" if bridges else "",
        f"<p><strong>Handoff to the deep dive:</strong> {escape(rd.get('handoff', ''))}</p>" if rd.get("handoff") else "",
        # The question only. The opening positions, the beat chain and the landing are
        # the episode itself: the page judges the plan's shape, it doesn't retell it.
        f"<p><strong>Deep-dive question:</strong> {escape(dd.get('central_question', ''))}</p>"
        if dd.get("central_question") else "",
    ]
    return "\n".join(r for r in rows if r)


# Storyboard fidelity: a model reads the plan beside the aired script. The flow line's
# word overlap counts what reached the script; it cannot tell a beat that aired from one
# that aired as a different point, or a host who argued the other side's stance.
# Judgement, so it is shown, never a signal: run_signals stays what a fact can show.
# ponytail: one Haiku call on the shipped files, no new log line or citations field.
FIDELITY_MAX_TOKENS = 1500
# A 3,300-word script is ~20K characters; the cap only stops a runaway file.
FIDELITY_SCRIPT_CHARS = 40000
SCRIPT_GLOB = "podcasts/podcast_script_{date}_*.txt"
_FIDELITY_STATUS = ["aired", "changed", "dropped"]
_FIDELITY_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["kept", "loosely kept", "drifted"],
                    "description": "How faithfully the script carried out the plan overall."},
        "summary": {"type": "string",
                    "description": "One or two plain sentences on the biggest gap, or that there was none."},
        "roundup": {"type": "object", "properties": {
            "frame": {"type": "string", "enum": _FIDELITY_STATUS,
                      "description": "Whether the roundup opened on the plan's frame."},
            "order": {"type": "string", "enum": ["held", "mostly held", "changed"],
                      "description": "Whether the stories aired in the plan's order."},
            "bridges": {"type": "string", "enum": ["used", "partly used", "ignored", "none planned"],
                        "description": "Whether the named bridges were used where the plan named one."},
            "note": {"type": "string", "description": "The main roundup difference, under 25 words, or empty."},
        }, "required": ["frame", "order", "bridges", "note"], "additionalProperties": False},
        "question": {"type": "string", "enum": ["asked", "reworded", "dropped"],
                     "description": "Whether the deep dive argues the plan's central question."},
        "stances": {"type": "string", "enum": ["held", "blurred", "swapped"],
                    "description": "Whether each host held the stance the plan gave them."},
        "beats": {"type": "array", "description": "One entry per planned beat, in plan order.",
                  "items": {"type": "object", "properties": {
                      "beat": {"type": "integer", "description": "The beat's 1-based position in the plan."},
                      "status": {"type": "string", "enum": _FIDELITY_STATUS},
                      "note": {"type": "string",
                               "description": "What differs, under 25 words; empty when it aired as planned."},
                  }, "required": ["beat", "status", "note"], "additionalProperties": False}},
        "cariboo_beat": {"type": "string", "enum": _FIDELITY_STATUS + ["none planned"]},
        "landing": {"type": "string", "enum": _FIDELITY_STATUS,
                    "description": "Whether the deep dive ended where the plan's landing says."},
        "additions": {"type": "array", "items": {"type": "string"},
                      "description": "Deep-dive material the plan did not plan, under 20 words each; "
                                     "never a roundup story."},
    },
    "required": ["verdict", "summary", "roundup", "question", "stances", "beats",
                 "cariboo_beat", "landing", "additions"],
    "additionalProperties": False,
}


def load_script(date: str) -> str:
    """The day's aired script without its `#` metadata header, or ""."""
    for path in sorted(glob.glob(SCRIPT_GLOB.format(date=date))):
        try:
            lines = Path(path).read_text("utf-8").splitlines()
        except OSError:
            continue
        return "\n".join(l for l in lines if not l.startswith("#")).strip()
    return ""


def judge_storyboard_fidelity(plan: dict | None, script: str) -> dict | None:
    """One Claude call: the storyboard and the aired script in, a fidelity judgement out.

    None when there is no plan or script, or on any failure: the page then shows the
    plan and the flow numbers alone, as before.
    """
    if not plan or not script:
        return None
    import anthropic

    template = load_prompts_config().get("storyboard_fidelity", {}).get("template", "")
    if not template:
        print("  ⚠️  No storyboard_fidelity prompt configured — skipping the fidelity check")
        return None
    prompt = template.format(plan_json=json.dumps(plan, ensure_ascii=False),
                             script=script[:FIDELITY_SCRIPT_CHARS],
                             tell_block=format_static_tell_block())
    try:
        client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
        resp = client.messages.create(
            model=REVIEW_MODEL,
            **quick_call(REVIEW_MODEL, FIDELITY_MAX_TOKENS, json_output_config(_FIDELITY_SCHEMA)),
            messages=[{"role": "user", "content": prompt}],
        )
        usage = getattr(resp, "usage", None)
        if usage:
            print(f"  [api] service=claude model={REVIEW_MODEL} "
                  f"input_tokens={usage.input_tokens} output_tokens={usage.output_tokens}")
        judged = json.loads(message_text(resp))
    except Exception as exc:
        print(f"  ⚠️  Storyboard fidelity check failed ({exc}) — the plan is shown without it")
        return None
    if not (isinstance(judged, dict) and judged.get("verdict") in ("kept", "loosely kept", "drifted")):
        return None
    print(f"  🧩 Storyboard fidelity: {judged['verdict']}")
    return judged


# ---------------------------------------------------------------------------
# Episode grade (the evolution policy's quality signal)
# ---------------------------------------------------------------------------
#
# One small call per episode, six dimensions scored 1-5, so the policy can see
# whether a tuning change moved quality. The model is pinned, never read from env:
# a grader that changes under the series makes every comparison across the change
# meaningless (the weekly reviewer's model drifted twice in 2026). In shadow mode
# each episode is graded twice; the pair difference is the grader's own noise,
# which sets the revert threshold (evolution_policy.grader_sd).
#
# GRADER_VERSION names the series. Bump it whenever the rubric or the grader's
# inputs change: every row carries it, and evolution_policy compares only rows of
# one series (rows without it are series 1). Version 2 (2026-12-30) gives the
# grader the night's source list and claim-check counts: series 1 saw only the
# script and scored source_fidelity 3 on 17 of 26 nights whatever the sources said.
# Change it only outside a measurement window, like GRADER_MODEL.

GRADER_MODEL = "claude-haiku-5-5"
GRADER_VERSION = 2
GRADER_MAX_TOKENS = 600
GRADER_SCRIPT_CHARS = 60000
# The source list's cap (outlet and title lines). The claim-check line rides outside it.
GRADER_SOURCES_CHARS = 4000
GRADER_SOURCE_TITLE_CHARS = 160
GRADES_FILE = Path("podcasts/grades.jsonl")
TUNABLES_FILE = Path("evolution/tunables.yaml")
GRADE_DIMENSIONS = ("mission", "source_fidelity", "theme_adherence", "rural_lens",
                    "host_differentiation", "show_values")
_GRADER_RUBRIC = """You grade one episode script of Cariboo Signals, a daily two-host news show for
the Cariboo region of rural British Columbia. You get the script and, in <sources>, the outlets
and titles the run gave it, with a claim check that matched the script's claims against the
source text. Score each dimension 1-5 (5 best), as integers:

mission: helps a rural listener understand the day's stories and why they matter to them.
source_fidelity: claims are attributed to the listed sources and nothing is invented. Judge
attribution against <sources>; take the claim check's counts as the evidence of support.
theme_adherence: the deep dive serves the day's theme and the episode keeps to its segments.
rural_lens: the stories are read through rural and Cariboo life, not a big-city default.
host_differentiation: the two hosts hold distinct views and voices instead of agreeing in turn.
show_values: fair, curious and respectful; no hype, scolding or false balance.

Grade the script as written. Return only the JSON object."""
_GRADE_SCHEMA = {
    "type": "object",
    "properties": {d: {"type": "integer"} for d in GRADE_DIMENSIONS},
    "required": list(GRADE_DIMENSIONS),
    "additionalProperties": False,
}


def _source_line(article: dict) -> str:
    """One "outlet: title" line, the feed's "[Outlet] " prefix dropped, on one line and capped."""
    title = " ".join(str(article.get("title") or "").split())
    bracket = re.match(r"\[([^\]]{1,80})\]\s*", title)
    outlet = " ".join(str(article.get("source") or "").split()) or (bracket.group(1) if bracket else "")
    if bracket:
        title = title[bracket.end():]
    title = title[:GRADER_SOURCE_TITLE_CHARS]
    return f"- {outlet[:80]}: {title}" if outlet else f"- {title}"


def grader_sources(date: str) -> str:
    """What the grader judges source_fidelity against: the night's aired sources and claim check.

    Outlet and title only, no URLs or bodies, split into roundup and deep dive (an article the
    citations mark `discussed: false` did not air and is left out), plus the deep dive's
    answered research questions; capped at GRADER_SOURCES_CHARS. "" when the night has no
    citations. Third-party text, so each line is flattened to one line.
    """
    segments = _citations_key(date, "segments", dict) or {}
    groups: list[tuple[str, list[str]]] = []
    for key, label in (("news_roundup", "Roundup"), ("deep_dive", "Deep dive")):
        seg = segments.get(key) if isinstance(segments.get(key), dict) else {}
        rows = [a for a in seg.get("articles") or [] if isinstance(a, dict) and a.get("discussed") is not False]
        groups.append((label, [_source_line(a) for a in rows if a.get("title")]))
    block = str((_citations_key(date, "research", dict) or {}).get("block") or "")
    questions = [" ".join(q.split())[:GRADER_SOURCE_TITLE_CHARS]
                 for q in re.findall(r"RESEARCH QUESTION:\s*(.+)", block)]
    groups.append(("Deep-dive research questions answered from web lookups", [f"- {q}" for q in questions]))
    claims = load_claims(date)
    if not any(lines for _, lines in groups) and not claims:
        return ""
    out: list[str] = []
    used = 0
    for label, lines in groups:
        if not lines:
            continue
        kept = []
        for line in lines:
            if used + len(line) + 1 > GRADER_SOURCES_CHARS:
                break
            kept.append(line)
            used += len(line) + 1
        if len(kept) < len(lines):
            kept.append(f"- ({len(lines) - len(kept)} more not listed)")
        out.append(f"{label}:\n" + "\n".join(kept))
    if claims:
        out.append(f"Claim check: {claims['checked']} claims checked, {claims['matched']} matched their "
                   f"source, {claims['cleared']} supported in other words, {claims['fixed']} fixed from "
                   f"the source, {claims['cut']} cut, {claims['left']} aired without support.")
    else:
        out.append("Claim check: not available tonight.")
    return "\n\n".join(out)


def grade_episode(script: str, theme: str, client, sources: str = "", cache: bool = False) -> dict | None:
    """Six 1-5 scores plus their mean as `overall`, or None (no script, refusal, bad JSON).

    `sources` is `grader_sources`' block. `cache` marks the whole prompt for caching, for a
    night graded twice: the rubric alone is under Haiku 5.5's 512-token minimum, so a mark on
    the system prompt cached nothing, and a lone pass would only pay the write premium.
    """
    if not script:
        return None
    listed = sources or "No source list was available tonight."
    block: dict[str, Any] = {"type": "text",
                             "text": f"Today's theme: {theme or 'unknown'}\n\n<sources>\n{listed}\n</sources>"
                                     f"\n\n<script>\n{script[:GRADER_SCRIPT_CHARS]}\n</script>"}
    if cache:
        block["cache_control"] = {"type": "ephemeral"}
    try:
        resp = client.messages.create(
            model=GRADER_MODEL,
            thinking=thinking_off(GRADER_MODEL),
            max_tokens=GRADER_MAX_TOKENS,
            system=_GRADER_RUBRIC,
            messages=[{"role": "user", "content": [block]}],
            output_config=json_output_config(_GRADE_SCHEMA),
        )
        usage = getattr(resp, "usage", None)
        if usage:
            print(f"  [api] service=claude model={GRADER_MODEL} "
                  f"input_tokens={usage.input_tokens} output_tokens={usage.output_tokens}")
        graded = json.loads(message_text(resp))
    except Exception as exc:
        print(f"  ⚠️  Episode grade failed ({exc}) — no grade recorded tonight")
        return None
    if not isinstance(graded, dict):
        return None
    scores = {d: graded.get(d) for d in GRADE_DIMENSIONS}
    if not all(isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 5 for v in scores.values()):
        print("  ⚠️  Episode grade out of range — no grade recorded tonight")
        return None
    return {**scores, "overall": sum(scores.values()) / len(scores)}


def record_grade(date: str, theme: str, grades: list[dict], path: Path | None = None,
                 claims: dict[str, Any] | None = None) -> dict:
    """Write the night's row to grades.jsonl, replacing any earlier row for the date."""
    path = path or GRADES_FILE
    first = grades[0]
    row: dict[str, Any] = {
        "date": date,
        "weekday": datetime.strptime(date, "%Y-%m-%d").strftime("%A"),
        "theme": theme,
        "model": GRADER_MODEL,
        "grader_version": GRADER_VERSION,
        "overall": round(first["overall"], 3),
        "dims": {d: first[d] for d in GRADE_DIMENSIONS if d in first},
        "n": len(grades),
    }
    if len(grades) > 1:
        row["pair_diff"] = round(grades[0]["overall"] - grades[1]["overall"], 4)
    if claims:
        row["claims"] = claims
    kept: list[str] = []
    if path.exists():
        for line in path.read_text("utf-8").splitlines():
            try:
                if line.strip() and json.loads(line).get("date") != date:
                    kept.append(line)
            except json.JSONDecodeError:
                continue
    kept.append(json.dumps(row, ensure_ascii=False))
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, "\n".join(kept) + "\n")
    return row


def evolution_mode() -> str:
    """`mode` from evolution/tunables.yaml; shadow when unreadable (grading twice is the safe side)."""
    try:
        import yaml
        return str((yaml.safe_load(TUNABLES_FILE.read_text("utf-8")) or {}).get("mode", "shadow"))
    except Exception:
        return "shadow"


def grade_and_record(date: str, theme: str, script: str, client) -> dict | None:
    """Grade the episode (twice in shadow mode) and record it. Never raises."""
    passes = 2 if evolution_mode() == "shadow" else 1
    sources = grader_sources(date)
    grades = []
    for _ in range(passes):
        g = grade_episode(script, theme, client, sources=sources, cache=passes > 1)
        if g is None:
            break
        grades.append(g)
    if not grades:
        return None
    row = record_grade(date, theme, grades, claims=claim_score(load_claims(date)))
    print(f"  🎓 Episode grade: {row['overall']:.2f} ({row['n']} pass(es))")
    return row


def _public_rows(rows: list[dict] | None) -> list[dict]:
    """Ledger rows safe to publish: anything carrying a note or a rating is dropped whole."""
    return [r for r in rows or [] if isinstance(r, dict) and "note" not in r and "rating" not in r]


def render_ledger_summary(own: list[dict] | None, peer: list[dict] | None, mode: str,
                          today: Any) -> str:
    """The evolution section of the night's review.

    Sundays (Pacific): the week's changes in both repos. In live mode, until the
    first live change appears in either ledger, every night says auto-merge is on.
    `peer` None means the other repo's ledger could not be read. Escaped throughout.
    """
    from evolution_policy import current_entries

    own_rows, peer_rows = _public_rows(own), _public_rows(peer)
    parts: list[str] = []
    if mode == "live" and not any(r.get("mode") == "live" for r in own_rows + peer_rows):
        parts.append("<p><strong>Auto-merge is on.</strong> The evolution policy left shadow mode: "
                     "tuning changes inside the envelope now merge on their own, are measured "
                     "for 7 days and revert themselves on a regression.</p>")
    if today.weekday() == 6:
        since = (today - timedelta(days=7)).isoformat()
        sections = []
        for label, rows, missing in (("This repo", own_rows, False), ("Peer repo", peer_rows, peer is None)):
            if missing:
                sections.append(f"<li>{label}: its ledger could not be read.</li>")
                continue
            for e in current_entries(rows):
                when = str(e.get("decided_at") or e.get("proposed_at") or "")[:10]
                if when < since and e.get("status") not in ("measuring", "stuck"):
                    continue
                state = e.get("outcome") or e.get("status") or ""
                sections.append(
                    f"<li>{escape(label)}: <code>{escape(str(e.get('knob') or e.get('branch') or ''))}</code> "
                    f"{escape(str(e.get('old')))} → {escape(str(e.get('new')))}: "
                    f"<strong>{escape(str(state))}</strong>. {escape(str(e.get('reason') or '')[:300])}</li>")
        body = "".join(sections) or "<li>No changes proposed or measured this week.</li>"
        parts.append(f"<h2>Evolution ledger ({escape(mode)} mode)</h2>\n<ul>{body}</ul>")
    return "\n".join(parts)


def evolution_section(today: Any) -> str:
    """The ledger summary for tonight's review, or "" on any failure: it must not cost the review."""
    try:
        from evolution_policy import fetch_peer_ledger, load_envelope, read_ledger
        mode = evolution_mode()
        env = load_envelope()
        if mode != "live" and today.weekday() != 6:
            return ""
        return render_ledger_summary(read_ledger(), fetch_peer_ledger(env.get("peer_ledger_url", "")),
                                     mode, today)
    except Exception as exc:
        print(f"  ⚠️  Evolution ledger summary skipped ({exc})")
        return ""


# Where to look when billed and estimated part: the constant each estimate is priced from.
_PRICE_CONSTANTS = {
    ("podcast", "anthropic"): "podcast_generator._CLAUDE_PRICES",
    ("podcast", "openai"): "podcast_generator._OPENAI_STT_USD_PER_MINUTE and outside_grader.PRICE_USD_PER_M",
    ("podcast", "brave"): "podcast_generator._FLAT_USD_PER_UNIT and _BRAVE_ANSWERS_USD",
    ("podcast", "kagi"): "podcast_generator._FLAT_USD_PER_UNIT",
    ("curator", "anthropic"): "super-rss-feed api_usage.HAIKU_PRICING",
}


def cost_section(today: Any) -> str:
    """Sundays: billed vs estimated per repo and provider, from the private calibration file.

    "" on weekdays and on any failure: it must not cost the review.
    """
    try:
        if today.weekday() != 6:
            return ""
        path = Path(os.getenv("CURATOR_DATA_DIR", "_data")) / "costs" / "calibration.json"
        if not path.exists():
            return "<h2>Billed vs estimated</h2>\n<p>No billed data yet.</p>"
        cal = json.loads(path.read_text(encoding="utf-8"))
        items = []
        for repo, providers in sorted((cal.get("providers") or {}).items()):
            for provider, r in sorted(providers.items()):
                ratio = r.get("ratio")
                line = (f"{escape(repo)} · {escape(provider)}: billed ${float(r.get('billed_usd') or 0):.2f}"
                        f" vs estimated ${float(r.get('estimated_usd') or 0):.2f}"
                        f" over {int(r.get('days') or 0)} days"
                        + (f", ratio {float(ratio):.2f}" if ratio is not None else "")
                        + f" ({escape(str(r.get('status', '')))})")
                if r.get("drift") and provider != "all":
                    const = _PRICE_CONSTANTS.get(
                        (repo, provider),
                        "super-rss-feed api_usage.FLAT_COST_PER_CALL" if repo == "curator" else "")
                    line += " — <strong>drift</strong>" + (f": check <code>{escape(const)}</code>" if const else "")
                items.append(f"<li>{line}</li>")
        as_of = escape(str(cal.get("as_of", "")))
        return (f"<h2>Billed vs estimated</h2>\n<p>Provider exports to {as_of}.</p>\n"
                f"<ul>{''.join(items)}</ul>")
    except Exception as exc:
        print(f"  ⚠️  Billed-cost section skipped ({exc})")
        return ""


def index_metrics(facts: dict[str, Any]) -> dict[str, Any]:
    """review_metrics plus per-service cost and calls: API-cost-manager prices estimates from these."""
    m: dict[str, Any] = dict(review_metrics(facts))
    if facts.get("spend_by_service"):
        m["cost_by_service"] = dict(facts["spend_by_service"])
    if facts.get("calls_by_service"):
        m["calls_by_service"] = dict(facts["calls_by_service"])
    return m


def _fidelity_lede(judged: dict) -> str:
    return (f"<p><strong>Script vs. storyboard: {escape(str(judged.get('verdict', '')))}.</strong> "
            f"{escape(str(judged.get('summary', ''))[:400])}</p>")


def render_fidelity(judged: dict | None) -> str:
    """The fidelity judgement as HTML (page only; the summary carries its grades).

    Every string came from a model reading third-party text, so all of it is escaped.
    """
    if not judged:
        return ""
    s = lambda v, cap=200: escape(str(v or "")[:cap])  # noqa: E731
    rd = judged.get("roundup") if isinstance(judged.get("roundup"), dict) else {}
    rows = [("Roundup frame", s(rd.get("frame"))), ("Roundup order", s(rd.get("order"))),
            ("Named bridges", s(rd.get("bridges"))),
            ("Deep-dive question", s(judged.get("question"))),
            ("Host stances", s(judged.get("stances"))),
            ("Cariboo beat", s(judged.get("cariboo_beat"))),
            ("Landing", s(judged.get("landing")))]
    for b in judged.get("beats") or []:
        if isinstance(b, dict):
            note = f" — {s(b.get('note'))}" if b.get("note") else ""
            rows.append((f"Beat {s(b.get('beat'), 4)}", f"{s(b.get('status'))}{note}"))
    table = "<table>" + "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in rows if v) + "</table>"
    parts = ["<h2>Did the script keep to the plan?</h2>", _fidelity_lede(judged), table]
    if rd.get("note"):
        parts.append(f"<p class=\"note\">Roundup: {s(rd['note'])}</p>")
    adds = [f"<li>{s(a)}</li>" for a in judged.get("additions") or [] if isinstance(a, str) and a.strip()]
    if adds:
        parts.append(f"<p><strong>Not in the plan:</strong></p><ul>{''.join(adds[:6])}</ul>")
    parts.append("<p class=\"note\">A model's reading of the plan against the aired script; "
                 "the flow numbers above are the counted check.</p>")
    return "\n".join(parts)


# The research log's paid kinds, by the service that billed them. Pages read, candidate
# profiles and a reused ballot pass cost nothing and stay off the page.
_RESEARCH_SERVICES = (
    ("brave-search", {"agent-search": "research pass", "roll-call": "election roll call",
                      "body-search": "roundup body backfill",
                      "page-search": "stand-in for a thin page"}),
    ("brave-answers", {"question": "fact question"}),
    ("kagi-extract", {"kagi-extract": "roundup page read"}),
)


_CLAIM_COUNTS = ("checked", "matched", "cleared", "fixed", "cut", "left")
_CLAIM_OUTCOMES = {"cleared": "supported in other words", "fixed": "fixed from the source",
                   "cut": "cut", "left": "aired without support"}


def load_claims(date: str) -> dict[str, Any] | None:
    """The claim check's counts, score and rows from the day's citations JSON, or None."""
    claims = _citations_key(date, "claims", dict)
    if not claims or not all(isinstance(claims.get(k), int) for k in _CLAIM_COUNTS):
        return None
    return claims


def claim_score(claims: dict[str, Any] | None) -> dict[str, Any] | None:
    """The numbers alone, for grades.jsonl: beside the grade, never part of `overall`.

    `left_reasons` is codes and counts (claim_check.LEFT_REASONS), never claim text.
    """
    if not claims:
        return None
    row = {k: claims.get(k) for k in ("score", *_CLAIM_COUNTS)}
    reasons = claims.get("left_reasons")
    if isinstance(reasons, dict):
        row["left_reasons"] = {str(k): v for k, v in reasons.items() if isinstance(v, int)}
    return row


def render_claims(claims: dict[str, Any] | None) -> str:
    """How many on-air claims their sources carry, and what happened to the rest."""
    if not claims or not claims["checked"]:
        return ""
    score = claims.get("score")
    lede = (f"<strong>{score:.1f}%</strong> of {claims['checked']} claims, as written, are in their sources"
            if isinstance(score, (int, float)) else
            f"{claims['matched']} of {claims['checked']} claims matched their sources; the rest were not judged")
    counts = ", ".join(f"{claims[k]} {label}" for k, label in _CLAIM_OUTCOMES.items())
    items = []
    for r in claims.get("rows") or []:
        if not isinstance(r, dict) or r.get("outcome") not in ("fixed", "cut", "left"):
            continue
        kinds = ", ".join(str(k) for k in r.get("kinds") or [])
        aired = f" Aired: “{escape(str(r['aired'])[:300])}”" if r.get("aired") else ""
        items.append(f"<li>{escape(str(r.get('story') or '')[:200])} <span class=\"note\">— "
                     f"{escape(kinds)}, {_CLAIM_OUTCOMES[r['outcome']]}.{aired}</span></li>")
    listing = f"<ul>{''.join(items)}</ul>" if items else ""
    return f"<h2>Claims against sources</h2>\n<p>{lede}. {counts}.</p>{listing}"


LISTENING_WORDS_ALERT = 3  # this many words out, or any number, makes it a signal


def load_listening(date: str) -> dict[str, Any] | None:
    """The cold open and weather listening check from the day's citations JSON, or None."""
    return _citations_key(date, "listening", dict)


def _listening_clips(check: dict[str, Any] | None) -> list[dict]:
    clips = (check or {}).get("clips")
    return [c for c in clips if isinstance(c, dict)] if isinstance(clips, list) else []


def _difference_line(d: dict) -> str:
    """One difference in plain words (unescaped)."""
    script, heard, after = (str(d.get(k) or "")[:120] for k in ("script", "heard", "after"))
    text = {"missing": f"“{script}” was not heard", "repeated": f"“{heard}” was heard twice",
            "extra": f"“{heard}” was heard but is not in the script"}.get(
        str(d.get("kind")), f"“{script}” was heard as “{heard}”")
    return text + (f", after “{after}”" if after else "")


def listening_fact(check: dict[str, Any] | None) -> list[str]:
    """The differences worth acting on, or []: any number, or LISTENING_WORDS_ALERT words in all.

    One odd word is as likely the transcriber's as the voice's, so it stays on the page.
    """
    diffs = [(c, d) for c in _listening_clips(check) for d in c.get("differences") or []
             if isinstance(d, dict)]
    out = sum(max(len(str(d.get(k) or "").split()) for k in ("script", "heard")) for _, d in diffs)
    if out < LISTENING_WORDS_ALERT and not any(d.get("number") for _, d in diffs):
        return []
    return [f"{c.get('part')}: {_difference_line(d)}" for c, d in diffs]


def render_listening(check: dict[str, Any] | None) -> str:
    """What a transcriber heard in the cold open and the weather, against the script."""
    items = []
    for c in _listening_clips(check):
        diffs = [d for d in c.get("differences") or [] if isinstance(d, dict)]
        spelled = [s for s in c.get("spellings") or [] if isinstance(s, dict)]
        who = f"{escape(str(c.get('part')))} ({escape(str(c.get('speaker')).title())})"
        lines = "".join(f"<li>{escape(_difference_line(d))}</li>" for d in diffs)
        items.append(
            f"<p><strong>{who}:</strong> "
            + (f"{len(diffs)} difference{'s' if len(diffs) != 1 else ''} in {c.get('words')} words."
               if diffs else f"nothing missing or changed in {c.get('words')} words." if spelled
               else f"all {c.get('words')} words matched.") + "</p>"
            + (f"<ul>{lines}</ul>" if lines else "")
            + ("<p class=\"note\">Close enough to be spelling, worth an ear: "
               + ", ".join(f"“{escape(str(s.get('script')))}” written “{escape(str(s.get('heard')))}”"
                           for s in spelled) + ".</p>" if spelled else "")
            + f"<details><summary>What was heard</summary><p>{escape(str(c.get('heard') or ''))}</p></details>")
    notes = [n for n in (check or {}).get("missing") or [] if isinstance(n, str)]
    if notes and isinstance((check or {}).get("clips"), list):
        items.append(f"<p class=\"note\">Not checked. {escape('; '.join(notes))}.</p>")
    if not items:
        return ""
    return ("<h2>Listening check</h2>\n" + "\n".join(items)
            + "\n<p class=\"note\">The finished audio, transcribed and compared with what the voice was "
              "sent. A mispronounced word the transcriber still recognised reads as a match.</p>")


def load_research(date: str) -> list[dict]:
    """The paid lookups the run made (`_RESEARCH_LOG` in the generator), for review.html."""
    log = (_citations_key(date, "research", dict) or {}).get("log")
    return [r for r in log if isinstance(r, dict)] if isinstance(log, list) else []


def render_research(rows: list[dict], facts: dict[str, Any] | None = None) -> str:
    """What Brave and Kagi were spent on, one list per service, for the producer.

    Page only. Each line is the query or story and why it was looked up; the outcome
    when the log has one. The run's own call count rides beside a list that is shorter
    than it (2026-12-31 listed 7 of 13 searches and called it 7), and the lookups the run
    answered from what it already had (`_LOOKUPS_REUSED`) close the section.
    """
    facts = facts or {}
    calls = facts.get("calls_by_service") or {}
    sections = []
    for key, kinds in _RESEARCH_SERVICES:
        service = _SERVICE_LABELS[key]
        items = []
        for r in rows:
            why = kinds.get(r.get("kind"))
            what = str(r.get("query") or r.get("story") or "").strip()[:200]
            if not (why and what):
                continue
            how = str(r.get("result") or "")[:40]
            if r.get("kind") == "agent-search" and r.get("pass"):
                why = f"{why} ({str(r['pass'])[:30]})"
            if r.get("kind") == "roll-call" and isinstance(r.get("results"), int):
                how = f"{r['results']} results"
            items.append(f"<li>{escape(what)} <span class=\"note\">— {escape(why)}"
                         f"{', ' + escape(how) if how else ''}</span></li>")
        unlisted = max(int(calls.get(key) or 0) - len(items), 0)
        if unlisted:
            sections.append(f"<p><strong>{service}</strong> ({calls[key]} calls, {len(items)} listed). "
                            f"{unlisted} {'is' if unlisted == 1 else 'are'} not in the run's lookup log.</p>"
                            + (f"<ul>{''.join(items)}</ul>" if items else ""))
        elif items:
            sections.append(f"<p><strong>{service}</strong> ({len(items)})</p><ul>{''.join(items)}</ul>")
    reused = str(facts.get("lookups_reused") or "")
    if reused:
        for key, label in _SERVICE_LABELS.items():
            reused = reused.replace(key, label)
        sections.append(f"<p><strong>Not paid for:</strong> {escape(reused[:200])} "
                        "<span class=\"note\">— lookups answered from what the run already had.</span></p>")
    return "\n".join(["<h2>Research spend</h2>", *sections]) if sections else ""


def build_review(date: str, runs: list[dict], facts: dict[str, Any], narrative: str,
                 history: list[dict] | None = None,
                 ledger: dict | None = None,
                 fidelity: dict | None = None,
                 adherence: dict[str, str] | None = None,
                 evolution: str = "") -> tuple[str, str, str]:
    """Return (title, content_html, page_html).

    content_html goes into the RSS feed, which super-rss-feed reads as text, so
    it carries the verdict, the actions, the prose and the storyboard summary
    but no charts. `fidelity` is `judge_storyboard_fidelity`'s judgement.
    """
    runs = published_runs(runs)
    theme = facts.get("theme_feed") or facts.get("theme_configured") or ""
    # The day's theme makes each title distinct: a templated "Cariboo Signals,
    # <date>" title shares its term set with yesterday's, and super-rss-feed's
    # story dedup read every review after the first as a repeat.
    title = f"Episode Review — {theme or 'Cariboo Signals'}, {_human_date(date)}"
    generated = _credited_run(runs)

    parts = []
    if theme:
        parts.append(f"Theme: {escape(theme)}.")
    rows = cycle_week(date)
    today = next((r for r in rows if r["today"]), None)
    if today and today["focus"]:
        parts.append(focus_meta(today, load_focus(date)))
    if generated and generated.get("url"):
        parts.append(f'Run <a href="{escape(generated["url"])}">{generated["run_id"]}</a>.')
    lede = f"<p class=\"meta\">{' '.join(parts)}</p>" if parts else ""

    signals = run_signals({**facts, "runs": runs})
    level, summary = verdict({**facts, "runs": runs}, signals)
    icon, label = _STATUS[level]
    banner = (f'<div class="verdict lvl-{level}"><span class="icon" aria-hidden="true">{icon}</span>'
              f'<div><strong>{label}</strong>{escape(summary)}</div></div>')
    actions = render_actions(signals, ledger)
    detail = f"<h2>What happened</h2>\n{narrative}" if narrative else ""
    tables = "\n\n".join(t for t in [render_run_table(runs), render_numbers_table(facts)] if t)

    plan, aired = load_storyboard(date), load_storyboard_aired(date)
    # The summary leads; everything it rests on sits together further down.
    storyboard = "\n\n".join(p for p in [
        render_plan_diagram(plan, aired, fidelity), render_plan(plan, facts), render_fidelity(fidelity),
        render_adherence_heatmap(history or [], adherence or {}, date, theme)] if p)

    content = "\n\n".join(p for p in [lede, banner, evolution, actions, detail,
                                      render_storyboard_summary(plan, aired, facts, fidelity),
                                      outside_grader.render(date, GRADES_FILE, detail=False), tables] if p)
    page_body = "\n\n".join(p for p in [
        lede, banner, evolution, render_kpis(facts, runs),
        render_storyboard_summary(plan, aired, facts, fidelity, link=True),
        render_cycle(rows, week_anchor(date, facts)), actions, render_charts(facts),
        render_trends(history or [], review_metrics(facts), date), detail,
        f'<section id="storyboard">\n{storyboard}\n</section>' if storyboard else "",
        outside_grader.render(date, GRADES_FILE),
        render_claims(load_claims(date)),
        render_listening(load_listening(date)),
        render_research(load_research(date), facts),
        f"<details><summary>Raw numbers</summary>\n{tables}\n</details>" if tables else ""] if p)
    page = PAGE.format(title=escape(title), published=_human_date(date),
                       site=SITE_URL, content=page_body)
    return title, content, page


def review_summary(date: str, runs: list[dict], facts: dict[str, Any],
                   ledger: dict | None = None) -> dict[str, Any]:
    """The review as data, for the ratings page (reader.html) to show beside the episode's articles.

    Plain text only: the reader escapes everything it is given.
    """
    runs = published_runs(runs)
    signals = run_signals({**facts, "runs": runs})
    level, summary = verdict({**facts, "runs": runs}, signals)
    order = sorted(signals, key=lambda k: (k in _MINOR_SIGNALS, k))
    actions = []
    for key in order:
        todo = (f"{key.split(':', 1)[1]} fell back." if key.startswith("degraded:")
                else _ACTIONS.get(key, "Investigate."))
        item = next((i for i in (ledger or {}).get("items", [])
                     if i.get("signal") == key and i.get("status") in ("open", "pending")), None)
        actions.append({"signal": key, "todo": re.sub(r"<[^>]+>", "", todo),
                        "evidence": signals[key], "minor": key in _MINOR_SIGNALS,
                        "nights_seen": len(item.get("seen") or []) if item else 0})
    return {
        "level": level, "label": _STATUS[level][1], "summary": summary,
        "theme": facts.get("theme_feed") or facts.get("theme_configured") or "",
        "kpis": [list(t) for t in kpi_tiles(facts, runs)],
        "actions": actions,
        "cycle": cycle_week(date),
        "anchor": week_anchor(date, facts),
        # The focus the run used, which can differ from the calendar's `cycle` row.
        "focus": load_focus(date),
        # review.html's Episode tab asks whether each cut was the right call.
        "cuts": load_cuts(date),
        # ...and reminds the listener what the deep dive covered before they rate it.
        "deep_dive": load_deep_dive(date),
    }


def _human_date(date: str) -> str:
    return datetime.strptime(date, "%Y-%m-%d").strftime("%B %-d, %Y")


# ---------------------------------------------------------------------------
# Index + RSS
# ---------------------------------------------------------------------------

def load_index() -> list[dict]:
    if not INDEX_FILE.exists():
        return []
    try:
        return json.loads(INDEX_FILE.read_text("utf-8"))
    except json.JSONDecodeError:
        print("  ⚠️  reviews index unreadable — rebuilding from this review alone")
        return []


def update_index(date: str, title: str, content: str,
                 metrics: dict[str, Any] | None = None,
                 summary: dict[str, Any] | None = None,
                 adherence: dict[str, str] | None = None,
                 theme: str = "",
                 signals: dict[str, str] | None = None) -> list[dict]:
    """Record this review in the index, replacing any entry for the same date."""
    index = [e for e in load_index() if e.get("date") != date]
    index.append({
        "date": date,
        "title": title,
        "url": f"{SITE_URL}/podcasts/reviews/episode-review-{date}.html",
        "content_html": content,
        "published": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        # The trend charts read these; the index is the only history the review keeps.
        "metrics": metrics or {},
        # reader.html shows this beside the day's articles; Pages serves the index.
        "summary": summary or {},
        # The adherence heatmap's history: this night's graded cells and its theme.
        "adherence": adherence or {},
        "theme": theme,
        # The night's run signals (key -> evidence): the evolution policy's signal
        # proposer reads them (evolution_policy.propose_signals). Already on the page.
        "signals": signals or {},
    })
    index.sort(key=lambda e: e["date"], reverse=True)
    atomic_write_json(INDEX_FILE, index[:FEED_LIMIT], ensure_ascii=False)
    return index[:FEED_LIMIT]


def build_feed(index: list[dict]) -> str:
    items = []
    for entry in index:
        pub = _parse(entry["published"]) if entry.get("published") else _parse(entry["date"] + "T12:00:00+00:00")
        items.append(f"""    <item>
      <title>{escape(entry['title'])}</title>
      <link>{escape(entry['url'])}</link>
      <guid isPermaLink="true">{escape(entry['url'])}</guid>
      <pubDate>{format_datetime(pub)}</pubDate>
      <description>{escape(entry['content_html'])}</description>
    </item>""")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Cariboo Signals — Episode Reviews</title>
    <link>{SITE_URL}</link>
    <description>A daily editorial review of the Cariboo Signals generation run: what it produced, what failed, and what it chose instead.</description>
    <language>en-ca</language>
    <lastBuildDate>{format_datetime(datetime.now(timezone.utc))}</lastBuildDate>
{chr(10).join(items)}
  </channel>
</rss>
"""


# ---------------------------------------------------------------------------
# Roadmap distillation
# ---------------------------------------------------------------------------
#
# The reviews were being distilled into ROADMAP.md by hand (7d3fd10, four
# reviews in), which is the part that stops happening. What made that
# distillation worth reading was not any one night's narrative — it was that
# the same items came back. So the model's job here is narrow: read one day's
# facts and name what would need changing. The recurrence, the dedup and the
# rendering are local, because they are arithmetic and a model that can restate
# a number can also restate it wrong.
#
# An item reaches ROADMAP.md on its ROADMAP_MIN_OCCURRENCES'th sighting, not
# its first: one bad night is an incident, the same bad night twice is a
# roadmap item. Checking a box in the file closes it, and the ledger remembers
# that so tomorrow's review cannot re-open it by mentioning it again.
#
# Each finding also names the *signal* it is about — a degrade() row or a
# metric past a line, read off the facts by `run_signals`. The model's ids and
# titles drift ("dropped 48 articles", "dropped 55 articles"), and by
# 2026-09-23 the ledger held three items for the Brave body budget, five for
# deep-dive citations and seven for script expansion. A signal does not drift, so it is the dedup key; and
# because it comes from the facts, an item closes once its signal stops
# appearing rather than once the model stops mentioning it.

ROADMAP_FILE = Path("ROADMAP.md")
LEDGER_FILE = Path("podcasts/roadmap_ledger.json")

SECTION_BEGIN = "<!-- reviews:begin -->"
SECTION_END = "<!-- reviews:end -->"

ROADMAP_MODEL = os.getenv("CLAUDE_ROADMAP_MODEL", REVIEW_MODEL)
ROADMAP_MAX_TOKENS = 1600
# Sightings before an item is written down, and days of silence before one the
# reviews stopped raising is retired. Seeded and hand-written items never
# retire — a human wrote them, only a human closes them.
ROADMAP_MIN_OCCURRENCES = int(os.getenv("ROADMAP_MIN_OCCURRENCES", "2"))
ROADMAP_RETIRE_DAYS = int(os.getenv("ROADMAP_RETIRE_DAYS", "14"))
ROADMAP_MAX_FINDINGS = 4
ROADMAP_WRAP = 96
_SEEN_KEPT = 10
# Days a signal must be absent from the facts before its item closes. Three,
# not one: a problem that skips a night has not been fixed.
SIGNAL_QUIET_DAYS = int(os.getenv("ROADMAP_SIGNAL_QUIET_DAYS", "3"))
# Where a metric becomes a signal. Below half the articles reaching the script
# is a matching problem. A host imbalance is Casey's share of the deep dive's
# words outside this band (one host near twice the other), never the voice
# ratio: that compares average turn length, and the persona gives Casey the
# shorter turns. The ratio band (0.8, 1.25) fired 11 nights in 60, every one
# with Casey on 39-54% of the words.
CITATION_FLOOR = 0.5
VOICE_SHARE_BAND = (35, 65)
# Shipped tell hits that are a signal: more than the count that sends the polish
# to Opus (podcast_generator.OPUS_QUALITY_HIT_THRESHOLD; a test pins the two
# together). One or two hits are the scan counting idiom, 28 of 40 scripts
# 2026-09-01..10-11 had at least one, so the item could not stay closed.
AI_TELL_SIGNAL_ABOVE = 3
# A shipped script under this is a short episode (~17 min at 167 wpm): the old
# publish floor. Between it and TARGET_SCRIPT_WORDS a short day is the design
# since 2026-10-27 (docs/MANIFESTO.md, "short and strong beats full and thin"),
# and flagging it would keep a roadmap item open over intended behaviour.
SHORT_EPISODE_WORDS = 2800
# Theme fit (`theme_fit_line`). The first two mirror podcast_generator's
# THEME_BLOCK_MIN_PCT and DEEP_DIVE_PICK_MIN_PCT (a test pins them together): a
# story the gates should have kept out is the signal. A one-source deep dive is
# a signal only when on-theme material sat unused, since some days have no more.
THEME_BLOCK_MIN_PCT = 50
DEEP_DIVE_LEAD_MIN_PCT = 70
THIN_DEEP_DIVE_UNUSED = 2
# Storyboard flow (`storyboard_flow_line`): the script kept to its plan. Under these
# shares it drifted. Roundup order needs enough placed pairs to mean anything: story
# matching misses some, and 2026-11-03 placed 11 of 17 (9 in order, 0.82).
FLOW_BEATS_AIRED_MIN = 0.6
FLOW_ORDER_MIN = 0.75
FLOW_ORDER_MIN_PAIRS = 6
_CLOSED_SHOWN = 25

_FINDING_SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "description": ("Findings from this run that imply a change to the code, config "
                            "or workflow. Empty on a run with nothing to act on."),
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string",
                           "description": ("Lowercase hyphenated slug naming the underlying "
                                           "problem, not the day. Reuse an existing id exactly "
                                           "when this is the same finding.")},
                    "title": {"type": "string",
                              "description": ("One sentence stating the problem flatly, ending "
                                              "in a period. No date, no hedging.")},
                    "detail": {"type": "string",
                               "description": ("2-5 sentences: the evidence with its date and "
                                               "numbers, the mechanism, and what would close it. "
                                               "Plain prose, no markdown headings or bullets.")},
                    "signal": {"type": "string",
                               "description": ("The signal from TODAY'S SIGNALS this finding is "
                                               "about, or `other` when none fits.")},
                },
                "required": ["id", "title", "detail", "signal"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["findings"],
    "additionalProperties": False,
}


def _slug(text: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")[:60]


def _finding_schema(signals: dict[str, str]) -> dict:
    """The schema with `signal` pinned to today's signals plus `other`."""
    import copy

    schema = copy.deepcopy(_FINDING_SCHEMA)
    item = schema["properties"]["findings"]["items"]
    item["properties"]["signal"]["enum"] = sorted(signals) + ["other"]
    return schema


# The OpenAI prepaid balance is not readable through the API, so it is estimated:
# the balance at the last top-up minus the OpenAI spend the review already parses
# from each night's log. `start_usd`/`start_date` are set by hand after a top-up.
OPENAI_BALANCE_FILE = Path("podcasts/openai_balance.json")
OPENAI_LOW_EPISODES = 3  # warn at this many episodes left or fewer


def openai_balance(date: str, facts: dict[str, Any], path: Path | None = None) -> list[float] | None:
    """[remaining USD, episodes left] after recording the night's OpenAI spend; None with no ledger.

    A night that spent nothing (a failed render) is not recorded, so it never
    counts as a free episode in the per-episode average.
    """
    path = path or OPENAI_BALANCE_FILE
    try:
        ledger = json.loads(path.read_text("utf-8"))
        start = float(ledger["start_usd"])
        since = str(ledger["start_date"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    spend: dict[str, float] = dict(ledger.get("spend") or {})
    tonight = sum(v for k, v in (facts.get("spend_by_service") or {}).items() if k.startswith("openai-"))
    if tonight > 0 and date >= since:
        spend[date] = round(tonight, 4)
        atomic_write_json(path, {**ledger, "spend": dict(sorted(spend.items()))})
    counted = {d: v for d, v in spend.items() if d >= since and v > 0}
    remaining = start - sum(counted.values())
    recent = sorted(counted)[-7:]
    if not recent:
        return [round(remaining, 2), 0]
    per_episode = sum(counted[d] for d in recent) / len(recent)
    return [round(remaining, 2), int(max(remaining, 0) // per_episode)]


def run_signals(facts: dict[str, Any]) -> dict[str, str]:
    """Stable key → one line of evidence, for each thing the facts show going wrong.

    Only what a fact can show without judgement: a degrade() row, a first
    draft sent back as short, a metric past its line, a run that failed. The
    unknown unknowns in `other_warnings` have no key until they earn one.
    """
    signals: dict[str, str] = {}
    for entry in facts.get("degradations", []):
        if isinstance(entry, list) and len(entry) == 2:
            signals.setdefault(f"degraded:{entry[0]}", f"degrade() row: {entry[1][:160]}")
    # A short first draft that the expand pass brought to target is the
    # pipeline working (2026-09-28: 2,877 → 3,548 shipped). The listener hears
    # what shipped, so that is what keeps the item open, and only below
    # SHORT_EPISODE_WORDS: a thin day shipping short is intended.
    short = facts.get("short_script")
    quality = facts.get("quality")
    shipped = quality[2] if isinstance(quality, list) and len(quality) == 3 else None
    if (isinstance(short, list) and len(short) == 2
            and (shipped is None or shipped < SHORT_EPISODE_WORDS)):
        signals["short-script"] = (f"shipped {shipped if shipped is not None else '?'} words "
                                   f"against a {short[1]}-word target (first draft {short[0]})")
    cites = facts.get("citation_alignment")
    if isinstance(cites, list) and len(cites) == 4:
        for name, matched, total in (("roundup", cites[0], cites[1]),
                                     ("deep-dive", cites[2], cites[3])):
            if total and matched / total < CITATION_FLOOR:
                signals[f"citations:{name}"] = f"{matched}/{total} {name} citations matched the script"
    quality = facts.get("quality")
    if isinstance(quality, list) and len(quality) == 3:
        hits = quality[0]
        if hits > AI_TELL_SIGNAL_ABOVE:
            signals["ai-tells-shipped"] = f"{hits} AI-tell pattern hit(s) in the shipped script"
    bal = facts.get("openai_balance")
    if isinstance(bal, list) and len(bal) == 2 and bal[1] <= OPENAI_LOW_EPISODES:
        signals["openai-balance-low"] = f"about {bal[1]} episode(s) of OpenAI credit left (${bal[0]:.2f} estimated)"
    share = facts.get("casey_deep_dive_word_pct")
    if isinstance(share, int) and not VOICE_SHARE_BAND[0] <= share <= VOICE_SHARE_BAND[1]:
        signals["voice-ratio"] = f"Casey spoke {share}% of the deep dive's words"
    # The episode's shape, from `roundup_shape_line`: local news leads, one
    # subject airs in one place, the deep dive reaches the Cariboo.
    shape = facts.get("roundup_shape")
    if isinstance(shape, list) and len(shape) == 5:
        available, aired, opened, split, dd_local = shape
        if available and (not aired or opened == "no"):
            signals["no-local-roundup"] = (f"{available} local stor(ies) in the pool, {aired} "
                                           f"aired, roundup opened local: {opened}")
        if split != "none":
            signals["split-topic"] = f"one subject aired in separate places: {split}"
        if dd_local == "no":
            signals["deep-dive-non-local"] = ("the deep dive had no local source and named no "
                                              "Cariboo community on air")
    # Theme fit, from `theme_fit_line`: the charter scores the feed already sends,
    # compared the way the 2026-11-03 producer note had to compare them by hand.
    fit = facts.get("theme_fit")
    if isinstance(fit, list) and len(fit) == 5:
        mislabelled, titles, lead, sources, unused = fit
        if mislabelled:
            signals["off-charter-theme-block"] = (
                f"{mislabelled} theme-block stor(ies) under the p{THEME_BLOCK_MIN_PCT} charter fit"
                + (f": {titles}" if titles else ""))
        if isinstance(lead, str) and lead.startswith("p") and int(lead[1:]) < DEEP_DIVE_LEAD_MIN_PCT:
            signals["off-theme-deep-dive"] = f"the deep dive's lead sat at {lead} on today's charter"
        if sources == 1 and unused >= THIN_DEEP_DIVE_UNUSED:
            signals["thin-deep-dive"] = (f"the deep dive aired on one source while {unused} "
                                         f"on-theme candidate(s) went unused")
    flow = facts.get("storyboard_flow")
    if isinstance(flow, list) and len(flow) == 6:
        in_order, placed, _, _, aired, planned = flow
        drift = []
        if planned and aired / planned < FLOW_BEATS_AIRED_MIN:
            drift.append(f"{aired}/{planned} planned deep-dive beats aired")
        if placed >= FLOW_ORDER_MIN_PAIRS and in_order / placed < FLOW_ORDER_MIN:
            drift.append(f"{in_order}/{placed} roundup pairs aired in the plan's order")
        if drift:
            signals["storyboard-drift"] = "the script left its storyboard: " + "; ".join(drift)
    if facts.get("listening"):
        signals["listening-mismatch"] = "; ".join(facts["listening"])[:300]
    yt = facts.get("youtube_status")
    if isinstance(yt, list) and len(yt) == 2 and yt[0] in ("failed", "missing"):
        signals["youtube-failed"] = f"YouTube {yt[0]}: {yt[1]}"
    failed = [r["trigger"] for r in facts.get("runs", []) if r.get("conclusion") == "failure"]
    if failed:
        signals["run-failed"] = "failed: " + ", ".join(failed) + _failure_cause(facts)
    return signals


def _failure_cause(facts: dict[str, Any]) -> str:
    """Why the failed run the review read stopped, named for that run; '' when its log
    doesn't say. Only one failed run's log is read, so the cause is never pinned on
    the others."""
    code = facts.get("exit_code")
    wall = facts.get("credit_wall") or facts.get("budget_abort")
    who = (facts.get("log_trigger") or "the run read").split(" (")[0]
    if code in EXIT_MEANINGS:
        return f"; {who} exited {code}: {EXIT_MEANINGS[code]}" + (f" ({wall})" if wall else "")
    if wall:
        return f"; {who} stopped at a money wall ({wall})"
    return ""


def load_ledger() -> dict:
    """The roadmap ledger, or an empty one. A corrupt ledger is not fatal.

    Losing the ledger costs recurrence history — items start counting again and
    take an extra day to reach the file. Refusing to publish a review over it
    would cost the day's review, which is worth more.
    """
    if not LEDGER_FILE.exists():
        return {"items": []}
    try:
        data = json.loads(LEDGER_FILE.read_text("utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"  ⚠️  Roadmap ledger unreadable ({exc}) — starting a fresh one")
        return {"items": []}
    return data if isinstance(data, dict) and isinstance(data.get("items"), list) else {"items": []}


# ---------------------------------------------------------------------------
# The managed section: parse and render
# ---------------------------------------------------------------------------

_ITEM_BOX = re.compile(r"^- \[[ xX]\] ")
_ITEM_START = re.compile(r"^- \[( |x|X)\] \*\*(.+?)\*\*[ ]?(.*)$")


def parse_section(text: str) -> list[dict]:
    """Read the managed section back into items.

    Inverse of `render_section`, and the reason no id ever has to be written
    into the markdown: an item is matched back by its title. It runs on the
    hand-written section too, which is how the existing roadmap items seed the
    ledger instead of being competed with by a second list.

    An item is its box line plus the indented lines under it, rejoined before
    the title is matched. `_render_item` wraps at ROADMAP_WRAP, so a long
    title's closing `**` lands on a continuation line; matched line by line,
    four of the six open items on 2026-10-09 never parsed, and checking their
    boxes closed nothing.
    """
    body = _section_body(text)
    if body is None:
        return []
    paragraphs: list[str] = []
    for line in body.splitlines():
        if _ITEM_BOX.match(line):
            paragraphs.append(line.strip())
        elif paragraphs and line.startswith("  ") and line.strip():
            paragraphs[-1] += " " + line.strip()
    items: list[dict] = []
    for paragraph in paragraphs:
        match = _ITEM_START.match(paragraph)
        if match:
            checked, title, rest = match.groups()
            items.append({"title": title.strip(), "detail": rest.strip(),
                          "done": checked.lower() == "x"})
    return items


def _title_key(title: str) -> str:
    """A title as the file can give it back. The render's wrap folds a double
    space, tab or newline at the break into the one space parse_section rejoins
    with, so an exact match would seed a wrapped title a second time, as a
    manual item that never retires."""
    return " ".join(title.split())


def _section_body(text: str) -> str | None:
    """The text between the markers, or None when the section is absent."""
    start = text.find(SECTION_BEGIN)
    end = text.find(SECTION_END)
    if start == -1 or end == -1 or end < start:
        return None
    return text[start + len(SECTION_BEGIN):end]


def _render_item(item: dict) -> str:
    seen = item.get("seen", [])
    signal = f"signal `{item['signal']}`; " if item.get("signal") else ""
    provenance = (f"({signal}seen in {item['occurrences']} reviews, latest {item['last_seen']})"
                  if item.get("source") == "review" and seen else "")
    box = "[x]" if item.get("status") == "done" else "[ ]"
    line = " ".join(filter(None, [f"- {box} **{item['title']}**",
                                  item.get("detail", "").strip(), provenance]))
    # One flowed paragraph, as the hand-written items were: the detail carries
    # on from the title line when it fits. Long words are never split, so an
    # inline `path/to/thing` or a URL survives the wrap intact.
    return "\n".join(textwrap.wrap(line, width=ROADMAP_WRAP, subsequent_indent="      ",
                                   break_long_words=False, break_on_hyphens=False))


def render_section(items: list[dict]) -> str:
    """The managed block, markers included.

    Ledger order, which is discovery order — seeded items in the order a human
    wrote them, then each new item after the last. Deliberately not sorted by
    recurrence: those counts move every night, and re-sorting on them would
    rewrite the whole block daily for no reader.

    Nothing here reads the run's date, for the same reason. The window is the
    span of reviews that produced the items on show, so it moves when one of
    them does and not otherwise — dating the block by the run instead put a
    one-line diff on ROADMAP.md every single night, which is how a generated
    file teaches its reader to stop looking at it.
    """
    shown = [i for i in items if i.get("status") == "open"]
    dates = sorted({d for i in shown for d in i.get("seen", [])})
    window = ""
    if dates:
        window = f" ({dates[0]}..{dates[-1]})" if dates[0] != dates[-1] else f" ({dates[-1]})"
    stat = "\n".join(textwrap.wrap(
        f"_Distilled from the daily reviews by `episode_review.py`{window} — "
        f"{len(shown)} open. An item with a signal closes itself once the signal has been "
        f"absent for {SIGNAL_QUIET_DAYS} days. Check a box to close one; it comes back only if "
        f"the reviews raise it {ROADMAP_MIN_OCCURRENCES} more times._", width=ROADMAP_WRAP))
    body = "\n".join(_render_item(i) for i in shown) or "_Nothing recurring in the window._"
    return f"{SECTION_BEGIN}\n\n{stat}\n\n{body}\n\n{SECTION_END}"


def apply_section(text: str, section: str) -> str:
    """Swap the managed block into ROADMAP.md, leaving everything else alone."""
    start = text.find(SECTION_BEGIN)
    end = text.find(SECTION_END)
    if start == -1 or end == -1 or end < start:
        return text
    return text[:start] + section + text[end + len(SECTION_END):]


# ---------------------------------------------------------------------------
# Ledger merge
# ---------------------------------------------------------------------------

def seed_ledger(ledger: dict, text: str, date: str) -> dict:
    """Adopt whatever is already in the section as ledger items, once.

    The section was written by hand before this existed. Reproducing those
    items rather than starting empty is what makes the first automated run an
    edit instead of a replacement. They are marked `source: "manual"`, which
    exempts them from retirement.
    """
    known = {_title_key(i["title"]) for i in ledger["items"]}
    for parsed in parse_section(text):
        if _title_key(parsed["title"]) in known:
            continue
        ledger["items"].append({
            "id": _slug(parsed["title"]),
            "title": parsed["title"],
            "detail": parsed["detail"],
            "source": "manual",
            "status": "done" if parsed["done"] else "open",
            "occurrences": ROADMAP_MIN_OCCURRENCES,
            "first_seen": date,
            "last_seen": date,
            "seen": [],
        })
    return ledger


def harvest_checked(ledger: dict, text: str) -> list[str]:
    """Close every item whose box is checked in the file.

    The file is where a human answers, so it is read before it is written.
    Closing resets the counter rather than blocklisting the id: a finding that
    is genuinely still happening earns its way back after
    ROADMAP_MIN_OCCURRENCES more sightings, and one that was actually fixed
    never does.
    """
    checked = {_title_key(i["title"]) for i in parse_section(text) if i["done"]}
    closed = []
    for item in ledger["items"]:
        if _title_key(item["title"]) in checked and item.get("status") != "done":
            item["status"] = "done"
            item["occurrences"] = 0
            closed.append(item["title"])
    return closed


def _finding_signal(finding: dict) -> str:
    signal = str(finding.get("signal") or "")
    return "" if signal == "other" else signal


def _match(ledger: dict, finding: dict) -> dict | None:
    """Find the ledger item a finding is about — by signal, then id, then title.

    The signal is read off the facts, so it does not drift. The id and title
    are the model's, and do: the same problem came back as
    `credit-balance-preflight` and `credit-balance-not-usage-limit` in testing,
    and as five titles that differed only in their numbers in production. A
    finding with a signal falls back to id and title only among items that
    have none yet — a close title under another signal is a different problem
    worded alike.
    """
    from difflib import SequenceMatcher

    signal = _finding_signal(finding)
    if signal:
        for item in ledger["items"]:
            if item.get("signal") == signal:
                return item
    candidates = [i for i in ledger["items"] if not (signal and i.get("signal"))]
    wanted = _slug(finding["id"])
    for item in candidates:
        if item["id"] == wanted:
            return item
    best, score = None, 0.0
    for item in candidates:
        ratio = SequenceMatcher(None, item["title"].lower(), finding["title"].lower()).ratio()
        if ratio > score:
            best, score = item, ratio
    return best if score >= 0.72 else None


def merge_findings(ledger: dict, findings: list[dict], date: str) -> dict:
    """Fold one day's findings in. Recurrence is counted here, not asked for."""
    for finding in findings[:ROADMAP_MAX_FINDINGS]:
        signal = _finding_signal(finding)
        item = _match(ledger, finding)
        if item is not None and item.get("signal") and not signal:
            # The facts decide whether a signalled item recurred, not the model's
            # wording: 2026-10-27 shipped 3,955 words with no short-script signal,
            # yet a finding reusing the item's id logged a sighting.
            continue
        if item is None:
            item = {
                "id": _slug(finding["id"]) or _slug(finding["title"]),
                "title": finding["title"].strip(),
                # First sighting's wording wins for the life of the item. A
                # detail rewritten nightly is a daily diff on a file nobody
                # asked to change, and the reader gains nothing.
                "detail": finding["detail"].strip(),
                "source": "review",
                "status": "pending",
                "occurrences": 0,
                "first_seen": date,
                "seen": [],
            }
            ledger["items"].append(item)
        if signal and not item.get("signal"):
            item["signal"] = signal  # an item from before signals adopts one
        if signal:
            item["signal_seen"] = max(item.get("signal_seen", ""), date)
        if date in item.get("seen", []):
            continue  # idempotent: a re-run of the same date is not a recurrence
        item["occurrences"] = item.get("occurrences", 0) + 1
        item["seen"] = (item.get("seen", []) + [date])[-_SEEN_KEPT:]
        item["last_seen"] = date
        if (item.get("status") in ("pending", "done", "retired")
                and item["occurrences"] >= ROADMAP_MIN_OCCURRENCES):
            item["status"] = "open"
            print(f"  📌 Roadmap item promoted: {item['title']}")
    return ledger


def retire_stale(ledger: dict, date: str, signals: dict[str, str] | None = None) -> list[str]:
    """Close tool-written items whose problem has stopped showing.

    An item with a signal closes once the signal has been absent from the
    facts for SIGNAL_QUIET_DAYS: whether the problem is still happening is a
    better answer than whether the model still mentions it, and a present
    signal keeps its item open on nights the model says nothing. `signals` is
    None when the day's log could not be read — no facts is not a fix, so
    nothing closes on a signal that day.

    An item without one falls back to silence: ROADMAP_RETIRE_DAYS without a
    sighting — a quiet week is not a fix — pending ones included, so a single
    sighting no longer sits in the prompt for ever.

    Only `source: "review"` items; a human wrote the rest, only a human closes
    them. The record stays in the ledger with its count restarted, and
    ROADMAP_MIN_OCCURRENCES new sightings put it back.
    """
    today = datetime.strptime(date, "%Y-%m-%d")
    retired = []
    for item in ledger["items"]:
        if item.get("status") not in ("open", "pending") or item.get("source") != "review":
            continue
        signal = item.get("signal")
        if signal:
            if signals is None:
                continue
            if signal in signals:
                item["signal_seen"] = max(item.get("signal_seen", ""), date)
                continue
            last, quiet = item.get("signal_seen") or item.get("last_seen"), SIGNAL_QUIET_DAYS
        else:
            last, quiet = item.get("last_seen"), ROADMAP_RETIRE_DAYS + 1
        if last and (today - datetime.strptime(last, "%Y-%m-%d")).days >= quiet:
            item["status"] = "retired"
            item["occurrences"] = 0
            retired.append(item["title"])
    return retired


# ---------------------------------------------------------------------------
# The call, and the orchestrator
# ---------------------------------------------------------------------------

def propose_findings(facts: dict[str, Any], narrative: str, ledger: dict,
                     roadmap: str, signals: dict[str, str] | None = None) -> list[dict]:
    """One Claude call: today's run in, candidate roadmap items out.

    The open ledger and the rest of ROADMAP.md both go in so the model reuses
    an id instead of coining a synonym, and does not propose work that is
    already written down. Returns [] on any failure — a day without a
    distillation is a day the roadmap does not move, which is the correct cost.
    """
    import anthropic

    template = load_prompts_config().get("roadmap_distill", {}).get("template", "")
    if not template:
        print("  ⚠️  No roadmap_distill prompt configured — skipping distillation")
        return []

    signals = signals or {}

    def line(i: dict) -> str:
        return f"- {i['id']}" + (f" [{i['signal']}]" if i.get("signal") else "") + f": {i['title']}"

    open_items = "\n".join(
        line(i) for i in ledger["items"] if i.get("status") in ("open", "pending")) or "(none)"
    # The most recent only: the closed list grows every week and the model
    # needs it to avoid re-raising what was just fixed, not the whole archive.
    recent = sorted((i for i in ledger["items"] if i.get("status") in ("done", "retired")),
                    key=lambda i: i.get("last_seen", ""), reverse=True)[:_CLOSED_SHOWN]
    closed = "\n".join(line(i) for i in recent) or "(none)"
    signal_lines = "\n".join(f"- {k}: {v}" for k, v in sorted(signals.items())) or "(none)"
    planned = "\n".join(
        line.strip()[6:].strip() for line in roadmap.splitlines()
        if line.strip().startswith("- [ ] "))[:4000]

    prompt = template.format(
        facts_json=json.dumps(label_facts(facts), indent=2, ensure_ascii=False),
        narrative=re.sub(r"<[^>]+>", " ", narrative)[:4000],
        open_items=open_items,
        closed_items=closed,
        planned_items=planned,
        signals=signal_lines,
        max_findings=ROADMAP_MAX_FINDINGS,
        min_occurrences=ROADMAP_MIN_OCCURRENCES,
        tell_block=format_static_tell_block(),
    )
    try:
        client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
        resp = client.messages.create(
            model=ROADMAP_MODEL,
            **quick_call(ROADMAP_MODEL, ROADMAP_MAX_TOKENS,
                         json_output_config(_finding_schema(signals))),
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as exc:
        print(f"  ⚠️  Roadmap distillation failed ({exc}) — the roadmap is unchanged")
        return []

    usage = getattr(resp, "usage", None)
    if usage:
        print(f"  [api] service=claude model={ROADMAP_MODEL} "
              f"input_tokens={usage.input_tokens} output_tokens={usage.output_tokens}")
    try:
        findings = json.loads(message_text(resp)).get("findings", [])
    except (json.JSONDecodeError, AttributeError) as exc:
        print(f"  ⚠️  Roadmap reply unparseable ({exc}) — the roadmap is unchanged")
        return []
    return [f for f in findings
            if isinstance(f, dict) and f.get("id") and f.get("title") and f.get("detail")]


def distill_roadmap(date: str, facts: dict[str, Any], narrative: str,
                    log_read: bool = False) -> bool:
    """Fold today's review into ROADMAP.md. True when the file changed.

    `log_read` says the facts came from a job log. Without one, today's
    signals are unknown rather than absent, and nothing closes on a signal.

    Never raises: this is a surface on top of the review, and a review that
    published is worth more than a roadmap that updated.
    """
    if not ROADMAP_FILE.exists():
        print(f"  ⚠️  {ROADMAP_FILE} not found — skipping distillation")
        return False
    text = ROADMAP_FILE.read_text("utf-8")
    if _section_body(text) is None:
        print(f"  ⚠️  No {SECTION_BEGIN} … {SECTION_END} block in {ROADMAP_FILE} — "
              "add one where the distilled items should go")
        return False

    ledger = seed_ledger(load_ledger(), text, date)
    for title in harvest_checked(ledger, text):
        print(f"  ☑️  Closed by hand: {title}")

    signals = run_signals(facts)
    if signals:
        print(f"  📡 Signals: {', '.join(sorted(signals))}")
    findings = propose_findings(facts, narrative, ledger, text, signals)
    print(f"  🧭 {len(findings)} finding(s) from the {date} review")
    merge_findings(ledger, findings, date)
    for title in retire_stale(ledger, date, signals if log_read else None):
        print(f"  🗑️  Retired, no longer showing: {title}")

    ledger["updated"] = date
    atomic_write_json(LEDGER_FILE, ledger, ensure_ascii=False)

    updated = apply_section(text, render_section(ledger["items"]))
    if updated == text:
        print(f"  ↔️  {ROADMAP_FILE} unchanged")
        return False
    atomic_write_text(ROADMAP_FILE, updated)
    print(f"✅ {ROADMAP_FILE}")
    return True


def _job_ran(session: requests.Session, run_id: int) -> bool:
    """Whether the run's generate-podcast job ran, rather than being skipped
    because an earlier rung had already made the episode."""
    resp = session.get(f"{API_ROOT}/repos/{REPO}/actions/runs/{run_id}/jobs",
                       params={"per_page": 50}, timeout=30)
    resp.raise_for_status()
    return any(j.get("name") == GENERATING_JOB and j.get("conclusion") not in (None, "skipped")
               for j in resp.json().get("jobs", []))


def _generating_run(session: requests.Session, runs: list[dict]) -> dict | None:
    """The run that made the episode; failing that, the newest one that failed.

    A green run is not proof: once the episode exists, later rungs go green with
    the generating job skipped. On 2026-12-27 the episode shipped and a late check
    turned its run red, so the review read the next rung's empty log. The chosen
    run is marked `generated`, for the page's run link and "Done at" tile.
    """
    ordered = ([r for r in runs if r.get("conclusion") == "success"]
               + [r for r in reversed(runs) if r.get("conclusion") == "failure"])
    ran: dict[int, bool] = {}

    def job_ran(run: dict) -> bool:
        ran[run["run_id"]] = _job_ran(session, run["run_id"])
        return ran[run["run_id"]]

    chosen = next((r for r in ordered if job_ran(r)), None)
    # Every run says whether it made the episode, and a finished one whether its
    # generate-podcast job stood down: unmarked, three green rungs read to the
    # narrative as three builds (2026-12-29).
    for r in runs:
        r["generated"] = r is chosen
        if r is chosen or r.get("conclusion") not in ("success", "failure"):
            continue
        if r["run_id"] not in ran:
            try:
                job_ran(r)
            except requests.RequestException as exc:
                # ponytail: an unread rung stays unlabelled rather than costing the review its log
                print(f"  ⚠️  Run {r['run_id']}: jobs unreadable ({exc}) — left unlabelled")
                continue
        r["stood_down"] = not ran[r["run_id"]]
    return chosen


def _credited_run(runs: list[dict]) -> dict | None:
    """The run `_generating_run` marked, else the first green one."""
    return (next((r for r in runs if r.get("generated")), None)
            or next((r for r in runs if r.get("conclusion") == "success"), None))


def _night_facts(session, date: str) -> dict:
    """The facts scanned from a past night's generating job log; {} when it can't be read."""
    try:
        generated = _generating_run(session, summarize_runs(fetch_runs(session, date)))
        log = fetch_job_log(session, generated["run_id"])[0] if generated else ""
    except requests.RequestException as exc:
        print(f"  ⚠️  {date}: Actions API unreachable ({exc}) — counted columns stay as they are")
        return {}
    return scan_log(log) if log else {}


def backfill_adherence(dry_run: bool = False) -> int:
    """Grade the heatmap cells for nights reviewed before the heatmap existed.

    Only `adherence` (and a blank `theme`) in the index changes: no page, feed,
    narrative or roadmap is touched, so it is cheap (one Haiku fidelity call a
    night) and idempotent. A night that already has cells gets no model call: its
    `COUNTED_COLUMNS` are regraded from its job log, so a fix to how they are counted
    reaches the past nights too. A night whose plan or script is gone keeps blank
    cells rather than invented ones.
    """
    index = load_index()
    todo = [e for e in index if e.get("date") and not e.get("adherence")][:HEATMAP_NIGHTS - 1]
    regrade = [e for e in index if e.get("date") and e.get("adherence")][:HEATMAP_NIGHTS]
    print(f"📝 Backfilling adherence: {len(todo)} night(s) without cells, "
          f"{len(regrade)} to recount")
    if not todo and not regrade:
        return 0
    session = _session()
    changed = 0
    for entry in regrade:
        counted = adherence_cells(_night_facts(session, entry["date"]), None)
        new = {k: counted[k] for k in COUNTED_COLUMNS if counted[k] != "none"}
        moved = {k: f"{entry['adherence'].get(k)} → {v}" for k, v in new.items()
                 if entry["adherence"].get(k) != v}
        if moved:
            print(f"  ↻ {entry['date']}: " + ", ".join(f"{k} {m}" for k, m in moved.items()))
        if moved and not dry_run:
            entry["adherence"] = {**entry["adherence"], **new}
            changed += 1
    for entry in todo:
        date = entry["date"]
        plan, script = load_storyboard(date), load_script(date)
        facts = _night_facts(session, date)
        print(f"  {date}: plan={'yes' if plan else 'no'} script={'yes' if script else 'no'} "
              f"log={'yes' if facts else 'no'}")
        if dry_run:
            continue
        cells = adherence_cells(facts, judge_storyboard_fidelity(plan, script))
        if not any(g in ("kept", "loose", "drift") for g in cells.values()):
            print(f"  ↷ {date}: nothing to grade — left blank")
            continue
        entry["adherence"] = cells
        entry["theme"] = entry.get("theme") or (
            facts.get("theme_feed") or facts.get("theme_configured") or "")
        changed += 1
    if changed:
        atomic_write_json(INDEX_FILE, index, ensure_ascii=False)
    print(f"✅ {changed} night(s) graded" + (" (dry run: nothing written)" if dry_run else ""))
    return 0


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", help="Episode date (YYYY-MM-DD). Defaults to today, Pacific.")
    parser.add_argument("--log", help="Read the job log from a file instead of the API.")
    parser.add_argument("--no-llm", action="store_true", help="Skip the narrative call.")
    parser.add_argument("--no-roadmap", action="store_true",
                        help="Publish the review without distilling it into ROADMAP.md.")
    parser.add_argument("--dry-run", action="store_true", help="Print the facts, write nothing.")
    parser.add_argument("--skip-if-reviewed", action="store_true",
                        help="Exit if the date already has a review (the backstop after rung 3).")
    parser.add_argument("--backfill-adherence", action="store_true",
                        help="Grade the heatmap cells for past nights that lack them; "
                             "rewrites only the index (--dry-run lists the nights, spends nothing).")
    args = parser.parse_args()

    if args.backfill_adherence:
        return backfill_adherence(dry_run=args.dry_run)

    date = args.date or datetime.now(PACIFIC).strftime("%Y-%m-%d")
    # Both rung 3 and the backstop carry the review job, for the nights the
    # Worker is down. On every other night the backstop's review repeated
    # rung 3's — two narratives, two distillations — and described its own
    # 20-second no-op as the day's unfinished run.
    if args.skip_if_reviewed and (REVIEWS_DIR / f"episode-review-{date}.html").exists():
        print(f"📝 {date} already reviewed — nothing to do")
        return 0
    print(f"📝 Reviewing the {date} generation run")

    runs: list[dict] = []
    slow_steps: list[dict] = []
    log = ""
    generated: dict | None = None
    if args.log:
        log = Path(args.log).read_text("utf-8", errors="replace")
        print(f"  📄 Log from {args.log} ({len(log.splitlines())} lines)")
    else:
        session = _session()
        try:
            raw_runs = fetch_runs(session, date)
            runs = summarize_runs(raw_runs)
            print(f"  🔁 {len(runs)} trigger(s): "
                  + ", ".join(f"{r['trigger'].split()[0]}={r.get('conclusion') or r['status']}" for r in runs))
            # The run that made the episode; failing that, the newest one that
            # failed, because a day with no success is the day most worth a
            # review and its log says why (2026-08-23 published a bare table).
            generated = _generating_run(session, runs)
            if generated:
                log, steps = fetch_job_log(session, generated["run_id"])
                # Only the steps worth a sentence: sub-minute ones are setup.
                slow_steps = [s for s in steps if (s.get("seconds") or 0) >= 60]
        except requests.RequestException as exc:
            print(f"  ⚠️  Actions API unreachable ({exc}) — reviewing from the log alone")

    facts = scan_log(log) if log else {}
    facts["date"] = date
    facts["runs"] = runs
    if log and generated:
        facts["log_trigger"] = generated.get("trigger")
    if not args.dry_run:
        yt = check_youtube(facts)
        if yt:
            facts["youtube_status"] = yt
            print(f"  📺 YouTube: {yt[0]} — {yt[1]}")
    if slow_steps:
        facts["slow_steps"] = slow_steps
    print(f"  🔍 {len(facts)} fact group(s) extracted")

    if args.dry_run:
        print(json.dumps(facts, indent=2, ensure_ascii=False))
        return 0

    if not facts.get("runs") and not log:
        print("❌ Nothing to review — no runs and no log.")
        return 1

    bal = openai_balance(date, facts)
    if bal:
        facts["openai_balance"] = bal
    listening = listening_fact(load_listening(date))
    if listening:
        facts["listening"] = listening
    narrative = "" if args.no_llm else generate_narrative(facts)
    fidelity = None if args.no_llm else judge_storyboard_fidelity(load_storyboard(date),
                                                                  load_script(date))
    cells = adherence_cells(facts, fidelity)
    theme = facts.get("theme_feed") or facts.get("theme_configured") or ""
    if not args.no_llm:
        # The evolution policy's quality signal; a failure records nothing and the review goes on.
        try:
            import anthropic
            grade_and_record(date, theme, load_script(date),
                             anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY")))
        except Exception as exc:
            print(f"  ⚠️  Episode grade skipped ({exc})")
    title, content, page = build_review(date, runs, facts, narrative,
                                        history=load_index(), ledger=load_ledger(),
                                        fidelity=fidelity, adherence=cells,
                                        evolution=evolution_section(
                                            datetime.strptime(date, "%Y-%m-%d").date())
                                        + cost_section(datetime.strptime(date, "%Y-%m-%d").date()))

    REVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    page_path = REVIEWS_DIR / f"episode-review-{date}.html"
    atomic_write_text(page_path, page)
    index = update_index(date, title, content, index_metrics(facts),
                         review_summary(date, runs, facts, load_ledger()),
                         adherence=cells,
                         theme=theme,
                         signals={k: v[:200] for k, v in run_signals(facts).items()})
    atomic_write_text(FEED_FILE, build_feed(index))

    print(f"✅ {page_path}")
    print(f"✅ {FEED_FILE} ({len(index)} review(s))")

    # After the review is on disk, never before: the distillation is a surface
    # on top of it and must not be able to cost the day's review.
    if not (args.no_roadmap or args.no_llm):
        try:
            distill_roadmap(date, facts, narrative, log_read=bool(log))
        except Exception as exc:
            print(f"  ⚠️  Roadmap distillation failed ({exc}) — the review still published")
    return 0


if __name__ == "__main__":
    sys.exit(main())
