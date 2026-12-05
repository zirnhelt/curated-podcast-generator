#!/usr/bin/env python3
"""
review_scripts.py — Periodic script quality reviewer

Reads the last N days of podcast scripts and evaluates them against
the project's mission, goals, and quality standards using Claude.

Usage:
    python review_scripts.py                  # review last 7 days
    python review_scripts.py --days 7         # review last 7 days
    python review_scripts.py --output stdout  # print to terminal only
"""

import argparse
import difflib
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import anthropic
import requests

from config_loader import (HAIKU_MODEL, SONNET_MODEL, atomic_write_text, json_output_config, message_text,
                           private_path, thinking_off)

SCRIPTS_DIR = Path(os.environ.get("MEMORY_DIR", Path(__file__).parent)) / "podcasts"
CONFIG_DIR = Path(__file__).parent / "config"
REVIEWS_DIR = Path("reviews")

# CLAUDE_REVIEW_MODEL pins the reviewer apart from the Sonnet roles. Since
# 2026-10-08 those default to Haiku 5.5, so without a pin the model grading the
# scripts changes whenever the model writing them does.
REVIEW_MODEL = os.getenv("CLAUDE_REVIEW_MODEL") or SONNET_MODEL

# The reader's own verdict on each episode: review.html's "How was the episode?" card saves
# {rating: 'episode', episode_date, episode_verdict, episode_reasons, episode_segments,
# episode_note, episode_cuts} into super-rss-feed's
# feedback/YYYY-MM-DD.json (named for the day it was saved, not the episode's date). Article
# ratings grade story choice; the polish never changes which stories air, so only this grades
# the writing. The window is wider than the report's --days so a trial that spans weeks
# accumulates in one table.
FEEDBACK_REPO = "zirnhelt/curator-data"  # private: the reader's ratings
EPISODE_RATING = "episode"
VERDICT_ORDER = ("keep", "meh", "skip")
VERDICT_WINDOW_DAYS = 28
POLISH_ORDER = ("batch", "realtime", "skipped", "original", "not recorded")
# review.html's per-segment thumbs (since 2026-10-14), in airing order: {segment: 'up' | 'down'}.
# "flow" (2026-11-03) is the whole episode's: how one story and one beat led to the next.
EPISODE_SEGMENTS = (("cold_open", "Cold open"), ("roundup", "News roundup"), ("deep_dive", "Deep dive"),
                    ("flow", "Flow"))
# review.html's agree / disagree on each article the run passed over (since 2026-11-06):
# [{url, title, kind: 'deep_dive' | 'roundup', call: 'agree' | 'disagree'}]. 'disagree' means
# "that should have aired". The list comes from the citations JSON's `cuts` via the reviews index.
CUT_KINDS = (("deep_dive", "Passed over for the deep dive"), ("roundup", "Cut from the roundup"))
CUT_CALLS = ("agree", "disagree")
# The page caps a note at 1,500 characters; this bounds what a hand-edited file can put in the prompt.
EPISODE_NOTE_MAX = 1500

WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# Files that shape episode content — used to summarize "what changed" for the reviewer.
GENERATION_PATHS = [
    "podcast_generator.py",
    "config/prompts.json",
    "config/hosts.json",
    "config/podcast.json",
    "config/themes.json",
]

SYSTEM_PROMPT = """\
You are the editorial director for Cariboo Signals, an AI-generated daily podcast.
Your job is to review recent episode scripts and provide honest, specific, actionable feedback.
Cite exact quotes when flagging problems. Be direct — praise what works, name what doesn't.\
"""

REVIEW_CRITERIA = """\
## Mission
"{title}" — {tagline}

{description}

## Hosts
- **Riley** (she/her): {riley_bio}{riley_voice}
- **Casey** (they/them): {casey_bio}{casey_voice}

## Daily Theme Rotation
Each weekday carries a fixed assigned theme — the show doesn't free-float between topics, and a given date is always reviewed against the theme its weekday owns:

{themes_overview}

Each script below is labeled with the theme its date is assigned. Use that label (not just the filename slug) as ground truth when scoring Dimension 12.

## Quality Dimensions to Score (1–5 each)

1. **Mission Alignment** — Does the episode serve the show's listeners: rural BC communities, responsible tech, the Cariboo? A story can earn its place without a local angle (docs/MANIFESTO.md: the Cariboo is a beat, not a filter). Is the Indigenous context handled naturally (not forced or ignored)?

2. **Host Voice Differentiation** — Do Riley and Casey sound genuinely distinct? Riley: declarative, evidence-first, optimistic, faster cadence. Casey: blunter, drier, skeptical, shorter turns in debate, willing to hold a position. Where a host has a voice card above, score them against it too: quote one line that lands a card move and one that drifts from it. Flag a card move repeated until it reads as a tic (the same move in most turns, or every episode), a host voicing a personal anecdote or life of their own, and any card lens that turns into a stance on local politics or candidates.

3. **Banned Pattern Violations** — Flag any of these (quote the line, name the pattern):
   - `I want to [verb]...` / `Let me [verb]...` (announcing intent instead of acting)
   - Any sentence opening with `Here's [anything]`
   - `That's a fair/meaningful/important point` before a counterpoint
   - `steelman` (should be "strongest case for")
   - Stage directions: `(laughs)`, `*chuckles*`, `(shuffles papers)`, etc.
   - `weekly show` instead of `today's episode`
   - Personal family references (`my dad`, `my partner`, etc.)
   - `circling back to where we started`
   - Pre-announcing structure (`What I want to do is walk through...`)

4. **Counterpoint Quality** — Does the Deep Dive have at least 3–4 genuine point/counterpoint exchanges? Does each counterpoint introduce NEW information (not just "but that's risky")? Can either host maintain disagreement without conceding just to move the conversation along?

5. **Evidence Honesty** — Are specific statistics, dollar amounts, named studies, or project details grounded in the verified source articles? Flag any that appear fabricated or unverifiable.

6. **Segment Structure** — Welcome ≤160 words; News Roundup is efficient anchor-style (not chatty); Community Spotlight is warm and brief (~50–75 words from one host + a sentence from the other); Deep Dive is the longest and most substantive segment.

7. **Land Acknowledgement** — Is it present in the Welcome? Is the phrasing varied (check for repetition across the reviewed episodes)?

8. **Humor & Tone** — Is the humour dry and earned, arising from the material? There is no quota: a forced joke scores lower than none. AI self-reference used at most once across the whole week (not every episode).

9. **Transition Variety** — Are transitions unique each time? Any say "after the music" (banned)?

10. **Rural Cariboo Lens** — Where a story has a real local angle, does the episode find it and say it plainly, naming the Cariboo community, First Nation or organization the sources name? Where it has none, does the episode leave it alone? A manufactured local tie ("communities like ours" with nothing sourced behind it, a Cariboo name attached to a story set elsewhere) scores lower than no local angle at all. For Indigenous-topic episodes, a named entity should be the one the source names, never a house nation borrowed for a story outside its territory.

11. **Named Attribution (C1 — Consent)** — Flag any line where a real, named individual appears to be quoted or paraphrased but the phrasing goes beyond what is directly supported by the source article. Patterns to flag: (a) direct-speech quotes not present verbatim in source articles, (b) paraphrased opinions attributed to a named person ("X believes…", "X told us…", "According to X…") where no such statement exists in the citations, (c) fabricated anecdotes or positions assigned to real people. Score: 5 = no unanchored attributions; 3 = at least one paraphrased attribution that is plausible but not verifiable; 1 = a fabricated or unsupported direct quote attributed to a named real individual.

12. **Theme Adherence** — Does the episode actually commit to *its assigned* daily theme (labeled above each script), from Welcome through Deep Dive — or does it drift into another day's theme territory, lean on generic tech commentary, or land on an angle that could air under any theme without changing a word? Name the specific point where the episode drifts off-theme, and call out when a segment would honestly belong to a different day's theme. Score 5 = the theme visibly shapes the episode's choices throughout; 3 = the theme is present but thin or front-loaded then abandoned; 1 = the theme is a label only — the content is interchangeable with another day's episode. Episodes marked **Format: Standalone introduction/trailer** are not part of the daily theme rotation — score Theme Adherence N/A for these rather than penalizing them against a date-based theme.

13. **Show Values** — Score against the producer's values (docs/MANIFESTO.md). Never mislead: a story that can't be told from its sources is left out, not stretched. Where a story holds something being fixed, built or protected, it gets its due. Technology gets an evidence-led tone, neither booster nor skeptic. Indigenous stories lead with self-determination and achievement. The hosts weigh stakes and costs but never endorse. A past story returns only with a new fact. The roundup's last story is a deliberate wildcard, the one furthest from the day's theme: say whether it earned its place. Quote the line that best keeps these values and the one that most breaks them.\
"""


# --- Per-episode grade series (evolution policy) -----------------------------------------
# The weekly reviewer scores 13 dimensions in prose; the nightly grader scores the same 13
# with Haiku so every auto-tune change is measured against one series. Rows carry the grader
# and a hash of the rubric so a model or rubric change is visible and never mixed silently.
GRADES_FILE = Path("evolution/grades.jsonl")
RUBRIC_HASH = hashlib.sha256(REVIEW_CRITERIA.encode()).hexdigest()[:12]
# Haiku 5.5 list price, USD per million tokens (docs: .claude/rules/api-cost.md).
_HAIKU_PRICE = {"in": 0.10, "out": 0.50, "cache_read": 0.01}
_DIM_RE = re.compile(r"^\d+\.\s+\*\*(.+?)\*\*", re.MULTILINE)
DIMENSIONS: list[str] = _DIM_RE.findall(REVIEW_CRITERIA)
_HEADING_RE = re.compile(r"^(#{1,3}) [^\n]*$", re.MULTILINE)
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TABLE_HEAD_RE = re.compile(r"^\|\s*Dimension\s*\|\s*Score", re.MULTILINE)


def _grade_row(day: str, dims: dict[str, int], grader: str, source: str,
               rubric_hash: str = RUBRIC_HASH) -> dict[str, Any]:
    return {"date": day, "grade": round(sum(dims.values()) / len(dims), 2), "dims": dims,
            "grader": grader, "rubric_hash": rubric_hash, "source": source}


def _score_table(body: str) -> dict[str, int] | None:
    """Scores from the one contiguous table under a `| Dimension | Score |` header.

    None when the section has no table, more than one, or a row repeats a dimension
    number: a table that cannot be read unambiguously is skipped, never guessed at.
    """
    heads = list(_TABLE_HEAD_RE.finditer(body))
    if len(heads) != 1:
        return None
    dims: dict[str, int] = {}
    seen: set[int] = set()
    for line in body[heads[0].start():].splitlines():
        if not line.startswith("|"):
            break
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        if cells[0].rstrip(".").isdigit() and len(cells) >= 3:   # | 5 | Evidence Honesty | 5 | ... |
            num, score = int(cells[0].rstrip(".")), cells[2]
        else:                                                      # | 1 Mission Alignment | 3 | ... |
            head = re.match(r"(\d+)\.?\s+\S", cells[0])
            if not head:
                continue
            num, score = int(head.group(1)), cells[1]
        if not 1 <= num <= len(DIMENSIONS):
            continue
        if num in seen:
            return None
        seen.add(num)
        if score.isdigit() and 1 <= int(score) <= 5:
            dims[DIMENSIONS[num - 1]] = int(score)
    return dims or None


def parse_review_scores(md: str) -> list[dict]:
    """One {date, grade, dims} per dated `##`/`###` section holding one score table.

    Sections end at the next heading of any kind, so an undated synthesis table never
    attaches to the episode above it. The date is the first one in the heading line.
    Dimension names are keyed by number from the current rubric, because the weekly
    reviewer has worded them differently over time. N/A rows are left out of the mean.
    """
    rows: list[dict] = []
    marks = list(_HEADING_RE.finditer(md))
    for i, m in enumerate(marks):
        day = _DATE_RE.search(m.group(0))
        if len(m.group(1)) == 1 or not day:
            continue
        end = marks[i + 1].start() if i + 1 < len(marks) else len(md)
        dims = _score_table(md[m.end():end])
        if dims:
            rows.append({"date": day.group(0), "grade": round(sum(dims.values()) / len(dims), 2), "dims": dims})
    return rows


def _log_grader_usage(response: Any) -> None:
    u = response.usage
    inp = getattr(u, "input_tokens", 0) or 0
    out = getattr(u, "output_tokens", 0) or 0
    cached = getattr(u, "cache_read_input_tokens", 0) or 0
    cost = (inp * _HAIKU_PRICE["in"] + out * _HAIKU_PRICE["out"] + cached * _HAIKU_PRICE["cache_read"]) / 1e6
    print(f"  grader usage: in={inp} out={out} cache_read={cached} ~${cost:.4f}")


def grade_episode(script: str, date: str, client: Any, config: dict) -> dict:
    """Grade one full script on the weekly rubric with Haiku. Raises ValueError on a bad reply."""
    # null = the rubric's own "N/A" (e.g. Theme Adherence on a trailer); it stays out of the mean.
    schema = {"type": "object", "properties": {d: {"type": ["integer", "null"]} for d in DIMENSIONS},
              "required": list(DIMENSIONS), "additionalProperties": False}
    system = [{"type": "text", "text": SYSTEM_PROMPT},
              {"type": "text", "text": REVIEW_CRITERIA.format(**config),
               "cache_control": {"type": "ephemeral"}}]
    user = (f"Score this episode script ({date}) on every dimension above, 1-5 each. "
            f"Reply with JSON only.\n\n{script}")
    response = client.messages.create(
        model=HAIKU_MODEL, max_tokens=1024, system=system,
        messages=[{"role": "user", "content": user}],
        thinking=thinking_off(HAIKU_MODEL), output_config=json_output_config(schema))
    _log_grader_usage(response)
    try:
        scores = json.loads(message_text(response))
    except json.JSONDecodeError as exc:
        raise ValueError(f"grader reply is not JSON: {exc}") from exc
    dims: dict[str, int] = {}
    for name in DIMENSIONS:
        if not isinstance(scores, dict) or name not in scores:
            raise ValueError(f"grader reply is missing {name!r}")
        v = scores[name]
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 5:
            raise ValueError(f"grader reply has no valid 1-5 score for {name!r}: {v!r}")
        dims[name] = v
    if not dims:
        raise ValueError("grader reply scored no dimension")
    return _grade_row(date, dims, HAIKU_MODEL, "nightly")


def load_grades(path: Path = GRADES_FILE) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text("utf-8").splitlines() if ln.strip()]


def append_grades(rows: list[dict], path: Path = GRADES_FILE) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    old = path.read_text("utf-8") if path.exists() else ""
    if old and not old.endswith("\n"):
        old += "\n"
    atomic_write_text(path, old + "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def run_nightly(day: str, client: Any | None = None, path: Path = GRADES_FILE,
                scripts_dir: Path | None = None) -> int:
    if any(r["date"] == day and r["source"] == "nightly" for r in load_grades(path)):
        print(f"{day} already has a nightly grade.")
        return 0
    matches = sorted(glob.glob(str((scripts_dir or SCRIPTS_DIR) / f"podcast_script_{day}_*.txt")))
    if not matches:
        print(f"::warning::No script for {day}; nothing to grade.")
        return 0
    client = client or anthropic.Anthropic()
    row = grade_episode(Path(matches[0]).read_text("utf-8"), day, client, load_config())
    append_grades([row], path)
    print(f"Graded {day}: {row['grade']}")
    return 0


def backfill_grades(since: str = "", path: Path = GRADES_FILE, reviews_dir: Path | None = None) -> int:
    """Append weekly-review scores not already present; returns rows added."""
    have = {r["date"] for r in load_grades(path) if r["source"] == "weekly"}
    new: list[dict] = []
    for f in sorted((reviews_dir or REVIEWS_DIR).glob("review_*.md")):
        if since and f.stem.removeprefix("review_") < since:
            continue
        md = f.read_text("utf-8")
        by = re.search(r"\*Reviewed by: (.+?)\*", md)
        grader = by.group(1).strip() if by else "weekly-review"
        for r in parse_review_scores(md):
            if r["date"] in have:
                continue
            have.add(r["date"])
            new.append(_grade_row(r["date"], r["dims"], grader, "weekly", "legacy"))
    append_grades(new, path)
    print(f"Backfilled {len(new)} weekly grade row(s) into {path}")
    return len(new)


def _format_voice_card(host: dict) -> str:
    """Indented bullets of a host's `voice_style` card, or nothing when unset."""
    lines = host.get("voice_style", [])
    if not lines:
        return ""
    return "\n  Voice card:" + "".join(f"\n  - {line}" for line in lines)


def load_config() -> dict:
    with open(CONFIG_DIR / "podcast.json") as f:
        podcast = json.load(f)
    with open(CONFIG_DIR / "hosts.json") as f:
        hosts = json.load(f)
    with open(CONFIG_DIR / "themes.json") as f:
        themes = json.load(f)

    themes_overview = "\n".join(
        f"- {WEEKDAY_NAMES[int(day)]}: **{theme['name']}** — {theme['description']}"
        for day, theme in sorted(themes.items(), key=lambda kv: int(kv[0]))
    )

    return {
        "title": podcast["title"],
        "tagline": podcast["tagline"],
        "description": podcast["description"],
        "riley_bio": hosts["riley"]["full_bio"],
        "casey_bio": hosts["casey"]["full_bio"],
        "riley_voice": _format_voice_card(hosts["riley"]),
        "casey_voice": _format_voice_card(hosts["casey"]),
        "themes": themes,
        "themes_overview": themes_overview,
    }


def is_trailer_episode(filename: str, themes_config: dict) -> bool:
    """True if the script's sibling citations file marks it as a standalone trailer
    (e.g. the "introducing the show" episode), which is exempt from the daily
    theme rotation and should not be scored against a date-derived theme.

    Detected either via an explicit `episode_type: "trailer"` field, or by the
    citations' declared theme not matching any theme in the weekday rotation
    (e.g. "Introducing The Show").
    """
    match = re.match(r"podcast_script_(\d{4}-\d{2}-\d{2})_(.+)\.txt$", filename)
    if not match:
        return False
    date_str, slug = match.groups()
    citations_path = SCRIPTS_DIR / f"citations_{date_str}_{slug}.json"
    if not citations_path.exists():
        return False
    try:
        with open(citations_path) as f:
            citations = json.load(f)
    except (json.JSONDecodeError, OSError):
        return False
    episode = citations.get("episode", {})
    if episode.get("episode_type") == "trailer":
        return True
    declared_theme = episode.get("theme")
    rotation_theme_names = {theme["name"] for theme in themes_config.values()}
    return bool(declared_theme) and declared_theme not in rotation_theme_names


def assigned_theme_for(filename: str, themes_config: dict) -> str | None:
    """The theme this script's date is assigned under the fixed weekday rotation.

    Returns None for standalone/trailer episodes (e.g. the show intro), which
    are not part of the rotation and should not be scored against whatever
    theme happens to own that date.
    """
    if is_trailer_episode(filename, themes_config):
        return None
    match = re.search(r"(\d{4}-\d{2}-\d{2})", filename)
    if not match:
        return None
    weekday = datetime.strptime(match.group(1), "%Y-%m-%d").weekday()
    theme = themes_config.get(str(weekday))
    return theme["name"] if theme else None


def find_recent_scripts(days: int) -> list[tuple[str, str]]:
    """Return (filename, content) for scripts from the last N days, newest first."""
    scripts = []
    for i in range(days):
        date = datetime.now() - timedelta(days=i + 1)
        date_str = date.strftime("%Y-%m-%d")
        matches = sorted(glob.glob(str(SCRIPTS_DIR / f"podcast_script_{date_str}_*.txt")))
        for path in matches:
            with open(path) as f:
                content = f.read()
            scripts.append((Path(path).name, content))
    return scripts


def excerpt_script(content: str, max_chars: int = 8000) -> str:
    """Return a representative excerpt: full Welcome + News Roundup start + full Deep Dive."""
    if len(content) <= max_chars:
        return content

    # Find the Deep Dive marker
    deep_dive_marker = "**DEEP DIVE:"
    dd_idx = content.find(deep_dive_marker)

    if dd_idx == -1:
        # No Deep Dive found — take first chunk + last chunk
        half = max_chars // 2
        return content[:half] + "\n\n[...middle omitted...]\n\n" + content[-half:]

    # Take the first part up to a reasonable cutoff, then the full Deep Dive
    pre_dd = content[:dd_idx]
    deep_dive = content[dd_idx:]

    # The Welcome (including the land acknowledgement) is short — always keep
    # it verbatim so it doesn't get scored as "omitted" even when the rest of
    # the News Roundup has to be dropped for length.
    news_roundup_marker = "**NEWS ROUNDUP**"
    nr_idx = pre_dd.find(news_roundup_marker)
    welcome = pre_dd[:nr_idx] if nr_idx != -1 else ""

    pre_budget = max_chars - len(deep_dive)
    if pre_budget < 1000:
        # Deep Dive alone exceeds budget — keep the Welcome, drop the rest
        return welcome + "\n\n[News Roundup omitted for length]\n\n" + deep_dive
    if pre_budget >= len(pre_dd):
        return content

    return pre_dd[:pre_budget] + "\n\n[...News Roundup continues, omitted...]\n\n" + deep_dive


def _git(*args: str, timeout: float | None = None) -> str:
    """Run git, returning stdout — or "" when the command fails.

    The failure is printed rather than swallowed. An empty result reads as "no
    commits this week" to every caller, so a broken git (a shallow clone, a
    missing pathspec, dubious ownership) looks exactly like a quiet week: the
    Sunday Meta Moment vanished on 2026-09-13 with nothing in the log naming
    which of the two it was.
    """
    try:
        result = subprocess.run(["git", *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"   ⚠️  git {' '.join(args[:2])} timed out after {timeout}s")
        return ""
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()
        print(f"   ⚠️  git {' '.join(args[:2])} failed (exit {result.returncode}): "
              f"{detail[0] if detail else 'no stderr'}")
        return ""
    return result.stdout.strip()


def _prompt_template_diff(commit_hash: str) -> str:
    """Diff the actual prompt *text* a commit changed (not raw JSON lines).

    config/prompts.json stores each template as one giant escaped string, so a
    plain `git diff` just shows two enormous opaque lines. Parsing both sides as
    JSON and diffing the unescaped template text line-by-line gives the reviewer
    something it can actually read and reason about.
    """
    try:
        new = json.loads(_git("show", f"{commit_hash}:config/prompts.json"))
        old = json.loads(_git("show", f"{commit_hash}^:config/prompts.json"))
    except (json.JSONDecodeError, ValueError):
        return ""

    sections = []
    for key in sorted(set(new) | set(old)):
        old_text = (old.get(key) or {}).get("template", "")
        new_text = (new.get(key) or {}).get("template", "")
        if old_text == new_text:
            continue
        diff_lines = [
            line for line in difflib.unified_diff(old_text.splitlines(), new_text.splitlines(), lineterm="", n=1)
            if line[:3] not in ("---", "+++") and not line.startswith("@@")
        ]
        if diff_lines:
            sections.append(f"`{key}`:\n" + "\n".join(diff_lines))

    return "\n\n".join(sections)


def summarize_recent_changes(days: int, max_diff_chars: int = 6000) -> str:
    """Summarize commits + prompt-text diffs touching generation code in the review window.

    Gives the reviewer a basis for connecting episode-quality shifts to actual
    prompt/code changes — and for grounding the Improvement Action Plan in what's
    already been tried versus what's still untouched.
    """
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")

    log = _git(
        "log", "--reverse", f"--since={since}", "--date=short",
        "--pretty=format:%h|%ad|%s", "--", *GENERATION_PATHS,
    )
    if not log:
        return (
            "No commits touched the generation code, prompts, or show/host configuration "
            "in this window — any quality shifts below aren't explained by recent system changes."
        )

    commit_lines = []
    diff_chunks = []
    remaining = max_diff_chars
    for entry in log.splitlines():
        commit_hash, date, subject = entry.split("|", 2)
        touched = _git("show", "--name-only", "--format=", commit_hash, "--", *GENERATION_PATHS)
        touched = ", ".join(line.strip() for line in touched.splitlines() if line.strip())
        commit_lines.append(f"- **{date}** `{commit_hash}` {subject} _(touched: {touched})_")

        if remaining > 0 and "config/prompts.json" in touched:
            prompt_diff = _prompt_template_diff(commit_hash)
            if prompt_diff:
                chunk = f"### {date} `{commit_hash}` — {subject}\n\n{prompt_diff}"
                if len(chunk) > remaining:
                    chunk = chunk[:remaining] + "\n[...truncated...]"
                diff_chunks.append(chunk)
                remaining -= len(chunk)

    parts = [f"**Commits touching generation code/config since {since}** (oldest first):\n\n" + "\n".join(commit_lines)]
    if diff_chunks:
        parts.append(
            "**Prompt text changes** — the actual instructions given to the show's writers, diffed as "
            "readable text rather than raw JSON (use these to judge whether episodes after a given date "
            "reflect the new instructions, and whether the change had the intended effect):\n\n"
            + "\n\n---\n\n".join(diff_chunks)
        )
    return "\n\n".join(parts)


def build_review_prompt(scripts: list[tuple[str, str]], config: dict, recent_changes: str,
                        listener_notes: str = "") -> str:
    criteria = REVIEW_CRITERIA.format(**config)
    themes_config = config["themes"]

    script_blocks = []
    for filename, content in scripts:
        excerpt = excerpt_script(content)
        theme = assigned_theme_for(filename, themes_config)
        if theme:
            theme_line = f"**Assigned theme for this date:** {theme}\n\n"
        elif is_trailer_episode(filename, themes_config):
            theme_line = "**Format:** Standalone introduction/trailer episode — not part of the daily theme rotation.\n\n"
        else:
            theme_line = ""
        script_blocks.append(f"### {filename}\n\n{theme_line}{excerpt}")

    scripts_text = "\n\n---\n\n".join(script_blocks)
    listener_section = f"\n{listener_notes}\n\n---\n" if listener_notes else ""

    return f"""\
{criteria}

---

## Recent Code & Prompt Changes

These episodes were generated by the prompts and code shown below (as of when each ran). Use this
history to judge whether episode quality reflects recent changes — call out when a change is clearly
working, clearly not, or too recent to tell — and to root your Improvement Action Plan in what's
already been tried versus what's still untouched.

{recent_changes}

---

## Scripts to Review

Each script is labeled with the theme assigned to its date (see Daily Theme Rotation above and Dimension 12).

{scripts_text}

---
{listener_section}
## Instructions

For **each script**, provide:
- A score table (dimension → score 1–5 → one-line rationale)
- **Flags**: Specific problems with exact quotes and the rule violated
- **Strengths**: What worked well with specific examples

Then provide a **Cross-Episode Synthesis** covering:
- Recurring patterns across these episodes (good and bad)
- Whether the prompt/code changes listed above are visible in this week's episodes — did a change
  measurably help, measurably hurt, or is it too early to judge?
- Overall theme adherence across the week — is the daily rotation doing real editorial work, or are
  episodes converging on the same handful of moves regardless of their assigned theme?
- The 2–3 most urgent issues to fix

Finally, close with a section titled `## Improvement Action Plan` — a numbered, priority-ordered list
of concrete next steps (most urgent first). For each item, include all four of:
1. **Problem** — one line, naming the episode(s) where it showed up
2. **Lever** — the exact thing to change: a template key in `config/prompts.json`, a specific config
   file/key, or a step in `podcast_generator.py` — name it precisely, don't say "the prompt"
3. **Change** — the specific edit to make, in enough detail that someone could make it without
   re-reading the scripts
4. **Signal** — what to look for in next week's episodes that would confirm it worked

Format as clean Markdown. Be direct and specific — vague feedback is not useful.\
"""


def fetch_episode_verdicts(today: date, days: int = VERDICT_WINDOW_DAYS, get=requests.get):
    """(episode date -> the reader's latest verdict row, problem or None).

    Reads the feed repo's feedback files for the last `days` save dates, newest first. A day
    with no file is a 404 and normal. A failed read (network, rate limit, bad JSON) does not
    stop the others, but is counted in `problem`; and finding no file at all in the window is a
    problem too (the repo, path or token access changed), because the reader reviews articles
    most days and an empty window is not "nobody rated". Either way the table says so instead
    of passing for a quiet fortnight.
    """
    headers = {"Accept": "application/vnd.github.raw+json"}
    token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    verdicts: dict[str, dict] = {}
    files, failures = 0, []
    for back in range(days + 1):
        day = (today - timedelta(days=back)).isoformat()
        try:
            resp = get(f"https://api.github.com/repos/{FEEDBACK_REPO}/contents/feedback/{day}.json",
                       headers=headers, timeout=15)
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            rows = resp.json().get("ratings", [])
        except (requests.RequestException, ValueError, AttributeError) as exc:
            failures.append(f"{type(exc).__name__} reading feedback/{day}.json")
            continue
        files += 1
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or row.get("rating") != EPISODE_RATING:
                continue
            when, verdict = row.get("episode_date"), row.get("episode_verdict")
            if not isinstance(when, str) or verdict not in VERDICT_ORDER:
                continue
            prior = verdicts.get(when)
            # Changing your mind about an episode replaces the earlier answer: latest wins. Files
            # are read newest first, so on a tie (or no timestamp) the newer file's row stays.
            if prior is None or str(row.get("rated_at") or "") > str(prior.get("rated_at") or ""):
                verdicts[when] = row
    if failures:
        return verdicts, f"{len(failures)} of {days + 1} reads failed, first: {failures[0]}"
    if not files:
        return verdicts, (f"no feedback file found in the last {days + 1} days; the repo, the path "
                          "or the token's access may have changed")
    return verdicts, None


def load_episode_models(today: date, days: int = VERDICT_WINDOW_DAYS) -> dict[str, dict]:
    """Episode date -> its `models` block, from the citations files in the window."""
    cutoff = (today - timedelta(days=days)).isoformat()
    found: dict[str, dict] = {}
    for path in sorted(glob.glob(str(SCRIPTS_DIR / "citations_*.json"))):
        try:
            episode = json.loads(Path(path).read_text(encoding="utf-8")).get("episode") or {}
        except (OSError, ValueError, AttributeError):
            continue
        when = episode.get("date")
        if isinstance(when, str) and when >= cutoff:
            found[when] = episode.get("models") or {}
    return found


def verdict_table(verdicts: dict[str, dict], episode_models: dict[str, dict], today: date,
                  days: int = VERDICT_WINDOW_DAYS, problem: str | None = None) -> str:
    """The reader's verdicts grouped by (review model, polish outcome), as a markdown section.

    `models.review` is the model *selected*; `models.polish` says whether its text shipped
    (`original` is the unpolished draft). Episodes before the outcome was logged are
    `not recorded`. Python only: this is the ground truth the model's report is read against.
    """
    heading = "## Listener verdicts by polish arm"
    lines = [heading, ""]
    if problem:
        lines += [f"⚠️ Verdicts could not be read in full ({problem}); what follows is partial.", ""]
    if not verdicts:
        lines.append(f"No episode verdicts in the last {days} days. Rate one with the card at the top of review.html.")
        return "\n".join(lines) + "\n"

    groups: dict[tuple[str, str], list[str]] = {}
    for when, models in episode_models.items():
        key = (str(models.get("review") or "?"), str(models.get("polish") or "not recorded"))
        groups.setdefault(key, []).append(when)

    def order(key: tuple[str, str]):
        review, polish = key
        return (POLISH_ORDER.index(polish) if polish in POLISH_ORDER else len(POLISH_ORDER), review)

    lines += [
        f"*Your keep / meh / skip per episode (review.html, \"How was the episode?\"), grouped by the episode's "
        f"`models.review` and `models.polish`; `original` means the unpolished draft aired. "
        f"The {days} days to {today.isoformat()}.*",
        "",
        "| Review model | Polish outcome | Episodes | Rated | Keep | Meh | Skip | Keep rate | Reasons ticked |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    rated_total = 0
    for key in sorted(groups, key=order):
        dates = groups[key]
        rated = [verdicts[d] for d in dates if d in verdicts]
        rated_total += len(rated)
        counts = Counter(r["episode_verdict"] for r in rated)
        reasons = Counter(x for r in rated for x in (r.get("episode_reasons") or []) if isinstance(x, str))
        rate = f"{round(100 * counts['keep'] / len(rated))}%" if rated else "—"
        # All of them (the page offers six): the caption's Writing-versus-Stories comparison is
        # the one thing a top-three cut can hide.
        top = ", ".join(f"{name} ×{n}" for name, n in reasons.most_common()) or "—"
        lines.append(f"| {key[0]} | {key[1]} | {len(dates)} | {len(rated)} | {counts['keep']} | "
                     f"{counts['meh']} | {counts['skip']} | {rate} | {top} |")

    unmatched = sorted(d for d in verdicts if d not in episode_models)
    lines += ["", f"Rated {rated_total} of {len(episode_models)} episodes with citations in the window."]
    writers = sorted({str(m.get("script") or "?") for m in episode_models.values()})
    if len(writers) > 1:
        lines.append(f"⚠️ More than one script model in this window ({', '.join(writers)}): "
                     "a row can mix episodes written by different models.")
    if unmatched:
        lines.append(f"Verdicts for dates with no citations in the window (not in the table): {', '.join(unmatched)}.")
    lines += segment_lines(verdicts) + cut_lines(verdicts) + note_lines(verdicts)
    lines += [
        "",
        "*Small samples. Count the Rated column, not Episodes: at 7 rated per arm only about a 5-keep gap "
        "shows (1 against 6, or 2 against 7); at 14 per arm about 6 (6 against 12 is p = 0.046, 7 against 11 "
        "is not). Read anything smaller as no detectable difference, and a row with fewer than about 5 rated "
        "as an anecdote. \"Writing\" ticked more than \"Stories\" points at the polish rather than story choice.*",
    ]
    return "\n".join(lines) + "\n"


def _segments(row: dict) -> dict[str, str]:
    raw = row.get("episode_segments")
    if not isinstance(raw, dict):
        return {}
    return {key: raw[key] for key, _ in EPISODE_SEGMENTS if raw.get(key) in ("up", "down")}


def _cut_calls(row: dict) -> list[dict]:
    raw = row.get("episode_cuts")
    kinds = {k for k, _ in CUT_KINDS}
    return [c for c in raw if isinstance(c, dict) and c.get("kind") in kinds
            and c.get("call") in CUT_CALLS and isinstance(c.get("title"), str)][:50] \
        if isinstance(raw, list) else []


def cut_lines(verdicts: dict[str, dict]) -> list[str]:
    """Agree / disagree with the run's cuts across the window, and every cut you'd have aired."""
    tally = {key: Counter() for key, _ in CUT_KINDS}
    missed = []
    for when in sorted(verdicts, reverse=True):
        for c in _cut_calls(verdicts[when]):
            tally[c["kind"]][c["call"]] += 1
            if c["call"] == "disagree":
                missed.append(f"- **{when}** ({dict(CUT_KINDS)[c['kind']].lower()}): {c['title'][:120]}")
    if not any(tally.values()):
        return []
    lines = ["", "| Cut | Agreed | Should have aired |", "|---|---|---|"]
    lines += [f"| {name} | {tally[k]['agree']} | {tally[k]['disagree']} |" for k, name in CUT_KINDS]
    return lines + (["", "**Cuts you'd have aired**", "", *missed] if missed else [])


def _note(row: dict) -> str:
    note = row.get("episode_note")
    return " ".join(note.split())[:EPISODE_NOTE_MAX] if isinstance(note, str) else ""


def segment_lines(verdicts: dict[str, dict]) -> list[str]:
    """Thumbs per segment across the window; nothing when no verdict carries any."""
    tally = {key: Counter() for key, _ in EPISODE_SEGMENTS}
    for row in verdicts.values():
        for key, thumb in _segments(row).items():
            tally[key][thumb] += 1
    if not any(tally.values()):
        return []
    lines = ["", "| Segment | 👍 | 👎 |", "|---|---|---|"]
    lines += [f"| {name} | {tally[key]['up']} | {tally[key]['down']} |" for key, name in EPISODE_SEGMENTS]
    return lines


def _segment_summary(row: dict) -> str:
    marks = _segments(row)
    return ", ".join(f"{name} {'👍' if marks[key] == 'up' else '👎'}"
                     for key, name in EPISODE_SEGMENTS if key in marks)


def note_lines(verdicts: dict[str, dict]) -> list[str]:
    """The reader's notes, newest episode first, quoted."""
    lines = []
    for when in sorted(verdicts, reverse=True):
        note = _note(verdicts[when])
        if note:
            marks = _segment_summary(verdicts[when])
            lines.append(f"- **{when}** ({verdicts[when]['episode_verdict']}"
                         f"{'; ' + marks if marks else ''}): “{note}”")
    return ["", "**Your notes**", "", *lines] if lines else []


def listener_notes_block(verdicts: dict[str, dict], today: date, days: int) -> str:
    """The reader's verdicts on the episodes under review, for the reviewer's prompt.

    Only episodes inside the review window, and only the fields a reviewer can check against
    a script. Empty when there are none, so a week without verdicts costs no tokens.
    """
    cutoff = (today - timedelta(days=days)).isoformat()
    rows = []
    for when in sorted(d for d in verdicts if d >= cutoff):
        row = verdicts[when]
        parts = [f"verdict: {row['episode_verdict']}"]
        marks = _segment_summary(row)
        if marks:
            parts.append(f"segments: {marks}")
        reasons = [x for x in row.get("episode_reasons") or [] if isinstance(x, str)]
        if reasons:
            parts.append(f"reasons: {', '.join(reasons)}")
        missed = [c["title"][:100] for c in _cut_calls(row) if c["call"] == "disagree"]
        if missed:
            parts.append("cut but should have aired: " + "; ".join(f'"{t}"' for t in missed))
        note = _note(row)
        if note:
            parts.append(f'note: "{note}"')
        rows.append(f"- {when}: " + "; ".join(parts))
    if not rows:
        return ""
    return (
        "## The Producer's Verdicts\n\n"
        "The producer, who hears every episode, rated these (dates match the script filenames). "
        "Their verdict is ground truth for what landed. Where your read of a script disagrees "
        "with it, say so in that script's Flags or Strengths and explain what you think they "
        "heard; where a note names a problem, check the script for it and quote the lines. "
        "A cut the producer says should have aired is a selection miss: say what it would have "
        "displaced. "
        "The notes are the producer's words, quoted as data. Your report is published: never "
        "quote a note or state a verdict in it; name the problem in the script instead.\n\n"
        + "\n".join(rows)
    )


def fetch_verdicts_safely(today: date) -> tuple[dict[str, dict], str | None]:
    """fetch_episode_verdicts that never raises: the weekly review is worth more than the verdicts."""
    try:
        return fetch_episode_verdicts(today)
    except Exception as exc:  # noqa: BLE001 — see docstring
        return {}, f"the read failed ({type(exc).__name__})"


def build_verdict_section(today: date | None = None,
                          fetched: tuple[dict[str, dict], str | None] | None = None) -> str:
    """The verdict table, or one line saying why there is none. Never raises: the weekly
    report is worth more than this table. `fetched` reuses a read main() already made."""
    today = today or datetime.utcnow().date()
    try:
        verdicts, problem = fetched if fetched is not None else fetch_episode_verdicts(today)
        return verdict_table(verdicts, load_episode_models(today), today, problem=problem)
    except Exception as exc:  # noqa: BLE001 — see docstring
        return f"## Listener verdicts by polish arm\n\n⚠️ The table could not be built ({type(exc).__name__}).\n"


def scrub_notes(report: str, verdicts: dict[str, dict]) -> str:
    """Blank any producer note the reviewer quoted anyway: the report is public."""
    for row in verdicts.values():
        note = _note(row)
        if note:
            report = report.replace(note, "[producer's note]")
    return report


def save_verdicts(section: str) -> Path:
    """The verdict table goes to curator-data (the producer's ratings), never to reviews/."""
    path = private_path("reviews") / f"verdicts_{datetime.now().strftime('%Y-%m-%d')}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, section)
    return path


def run_review(days: int, listener_notes: str = "") -> str:
    config = load_config()
    scripts = find_recent_scripts(days)

    if not scripts:
        print(f"No scripts found in the last {days} days under {SCRIPTS_DIR}/", file=sys.stderr)
        sys.exit(1)

    print(f"Reviewing {len(scripts)} script(s) from the last {days} day(s) with {REVIEW_MODEL}...")
    for name, _ in scripts:
        print(f"  • {name}")

    recent_changes = summarize_recent_changes(days)

    client = anthropic.Anthropic()

    # Thinking off and a larger budget. Sonnet 5 thinks when `thinking` is omitted,
    # and thinking shares max_tokens with the report: from the switch on 2026-07-04
    # every weekly review spent its 8,192 tokens thinking and saved a bare header
    # (reviews/review_2026-07-12.md onwards, 132 bytes each). The reports that did
    # arrive ran to ~9k tokens, so 16k leaves room without needing to stream.
    response = client.messages.create(
        model=REVIEW_MODEL,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": build_review_prompt(scripts, config, recent_changes, listener_notes)}],
        thinking=thinking_off(REVIEW_MODEL),
    )

    report = message_text(response)
    stop = getattr(response, "stop_reason", None)
    if not report.strip():
        # Fail the workflow rather than commit another empty review.
        sys.exit(f"Review came back with no text (stop_reason={stop}); nothing saved.")
    if stop == "max_tokens":
        report += "\n\n*(Review truncated at the output limit.)*\n"
    return report


def save_report(report: str, days: int) -> Path:
    REVIEWS_DIR.mkdir(exist_ok=True)
    date_str = datetime.now().strftime("%Y-%m-%d")
    path = REVIEWS_DIR / f"review_{date_str}.md"

    with open(path, "w") as f:
        f.write(f"# Cariboo Signals Script Review — {date_str}\n\n")
        f.write(f"*Covering the last {days} day(s) of episodes.*  \n")
        # Without this a week's grades cannot be tied to a grader: the reviewer has
        # followed CLAUDE_SONNET_MODEL, and then CLAUDE_REVIEW_MODEL, as they changed.
        f.write(f"*Reviewed by: {REVIEW_MODEL}*  \n")
        f.write(f"*Generated: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}*\n\n")
        f.write("---\n\n")
        f.write(report)

    return path


def main() -> int | None:
    parser = argparse.ArgumentParser(description="Review recent podcast scripts against mission and quality standards")
    parser.add_argument("--days", type=int, default=7, help="Number of days to review (default: 7)")
    parser.add_argument(
        "--output",
        choices=["file", "stdout", "both"],
        default="both",
        help="Where to send the report (default: both)",
    )
    parser.add_argument("--nightly", action="store_true", help="Grade one episode (--date) with Haiku")
    parser.add_argument("--date", help="Episode date for --nightly (YYYY-MM-DD)")
    parser.add_argument("--backfill-grades", action="store_true", help="Append weekly review scores to the grade series")
    parser.add_argument("--since", default="", help="With --backfill-grades: only reviews dated on/after this")
    args = parser.parse_args()

    if args.nightly:
        if not args.date:
            parser.error("--nightly needs --date")
        return run_nightly(args.date)
    if args.backfill_grades:
        backfill_grades(args.since)
        return 0

    # One read of the verdicts serves both the reviewer's prompt and the table.
    today = datetime.utcnow().date()
    fetched = fetch_verdicts_safely(today)
    report = run_review(args.days, listener_notes_block(fetched[0], today, args.days))
    report = scrub_notes(report, fetched[0])
    # The table and the notes are the producer's ratings: curator-data only, never the
    # public reviews/, issue or Actions log.
    print(f"Verdict table saved → {save_verdicts(build_verdict_section(today, fetched))}")

    if args.output in ("stdout", "both"):
        print("\n" + "=" * 72 + "\n")
        print(report)

    if args.output in ("file", "both"):
        path = save_report(report, args.days)
        print(f"\nReport saved → {path}")


if __name__ == "__main__":
    sys.exit(main() or 0)
