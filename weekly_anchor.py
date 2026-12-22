#!/usr/bin/env python3
"""
Weekly anchor question — the third rotation layer.

The show already rotates a daily theme (7, by weekday) and a super-cycle focus
within each theme. Both narrow *what* a deep dive is about. Neither gives a week
a spine: a single open question the seven deep dives all circle from their own
theme's angle.

This module picks that question. One per ISO week, named on air (unlike the
focus, which is deliberately silent), affecting framing only — article selection
is untouched.

Idempotency: the focus gets it for free by being calendar-derived. An anchor
cannot be, because the pool is eventually LLM-generated, so it is bought with
state instead — the week's choice is pinned in podcasts/weekly_anchor_state.json
on first use and every later run that week returns it unchanged. A Thursday
re-render sees exactly what Monday chose.

Since 2026-W52 the week has two parts, because one thing doing both jobs forced
a pulp-mill closure into a science episode's deep dive ("...that's all today's
sources give on the Quesnel pulp mill. Now the telescope."). The LENS is a way
of looking ("Who keeps it running?") that every deep dive applies to its own
material; it is a pure function of the date, so it needs no state. The RUNNING
CASE airs as a short dated status beat in the News Roundup, after the CLOSE TO
HOME stories, and only on a day with coverage the show has not yet given it
(`status_aired`). See
docs/superpowers/specs/2026-12-20-weekly-lens-and-case-status-design.md.

Since 2026-W49 an anchor is a running case, not an abstract question: one real,
still-open project, decision or document the show has already cited, built from
the last DIGEST_WEEKS of podcasts/citations_*.json and carrying those citations
as its sources, so every on-air mention can be sourced (see
docs/superpowers/specs/2026-11-26-weekly-anchor-running-case-design.md — the
question pool produced sixteen weeks of seminar dichotomies nobody noticed).

No repetition: an `id` and a `subject` (the real-world thing) are never reused,
and a case sharing a source URL with a used one is skipped. Freshness: a case
whose newest source is older than CASE_SOURCE_MAX_AGE_WEEKS, or that has sat in
the pool longer than CASE_POOL_MAX_AGE_WEEKS, has gone cold and is skipped.
"""

import html
import json
import os
import re
from datetime import date, timedelta
from pathlib import Path

from config_loader import (
    atomic_write_json,
    SONNET_MODEL,
    json_output_config,
    load_podcast_config,
    load_prompts_config,
    load_weekly_anchors_config,
    message_text,
    quick_call,
)

# ponytail: MEMORY_DIR mirrors psa_selector — a future multi-tenant deployment
# points each show at its own state directory without changing any other code.
_MEMORY_BASE = Path(os.environ.get("MEMORY_DIR", Path(__file__).parent))
PODCASTS_DIR = _MEMORY_BASE / "podcasts"
ANCHOR_STATE_FILE = PODCASTS_DIR / "weekly_anchor_state.json"

# Refill the pool before it empties, so a top-up failure costs a warning rather
# than the week's anchor. Small and frequent, because a case goes cold.
MIN_POOL_REMAINING = 2
TOP_UP_COUNT = 3

# Freshness. A case is news, not a value: past these it is no longer live.
CASE_SOURCE_MAX_AGE_WEEKS = 8
CASE_POOL_MAX_AGE_WEEKS = 6

# The citation digest a top-up builds cases from. Per day, every deep-dive
# article plus the first few discussed roundup stories (the roundup is sequenced,
# so the first are the day's leads). Newest first, the cap is reached after
# roughly three weeks of a full show and bounds the prompt at ~6K tokens; the
# eight-week window only matters when the show has been thin.
DIGEST_WEEKS = 8
DIGEST_ROUNDUP_PER_DAY = 2
DIGEST_CAP = 120
DIGEST_SUMMARY_CHARS = 110
CASE_MIN_SOURCES = 2
CASE_MAX_SOURCES = 4
# Newer coverage a refresh may add on top of the case's own sources, which are
# always kept.
CASE_REFRESH_EXTRA = 2

# The status beat names at most this many unaired stories, newest first: on a
# case's first day every source is unaired, and a beat is two or three sentences.
STATUS_MAX_SOURCES = 2

# Lens rotation is counted in whole weeks from this Monday (2026-W52's), so the
# first lens in config/weekly_anchors.json runs the week the lens shipped.
LENS_EPOCH = date(2026, 12, 21)

# Retention. `assigned` only needs to outlive a re-render; `used` is the
# no-repeat ledger and is a few hundred bytes a year.
ASSIGNED_RETENTION_WEEKS = 8
USED_RETENTION_WEEKS = 104

ANCHOR_MODEL = os.getenv("CLAUDE_ANCHOR_MODEL") or SONNET_MODEL

# This module cannot import degrade() from podcast_generator without a circular
# import — same constraint gemini_tts lives under, same solution.
_degradations: list[str] = []


def drain_degradations() -> list[str]:
    """Return and clear the degradations recorded since the last drain."""
    global _degradations
    drained, _degradations = _degradations, []
    return drained


def iso_week_key(d: date) -> str:
    """ISO week identifier, e.g. '2026-W34'. Monday starts the week."""
    year, week, _ = d.isocalendar()
    return f"{year}-W{week:02d}"


def _week_start(week_key: str) -> date:
    """Monday of an ISO week key, for arithmetic on the retention windows."""
    year, _, week = week_key.partition("-W")
    return date.fromisocalendar(int(year), int(week), 1)


def _weeks_between(a: str, b: str) -> int:
    """Whole weeks from ISO week *a* to ISO week *b*."""
    return (_week_start(b) - _week_start(a)).days // 7


def load_anchor_state() -> dict:
    """Load anchor state from disk, defaulting to an empty ledger.

    A truncated file would deserialize as an exception here rather than silently
    as {} — every write goes through atomic_write_json, so a partial file should
    be impossible, and swallowing one would quietly discard the no-repeat ledger.
    """
    if ANCHOR_STATE_FILE.exists():
        with open(ANCHOR_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("assigned", {})
        data.setdefault("used", [])
        data.setdefault("generated", [])
        return data
    return {"assigned": {}, "used": [], "generated": []}


def save_anchor_state(state: dict) -> None:
    """Persist anchor state atomically.

    # ponytail: no mkdir here — atomic_write_text already creates the parent
    # with parents=True, which also handles a MEMORY_DIR that does not exist yet.
    """
    atomic_write_json(ANCHOR_STATE_FILE, state)


def _prune(state: dict, now_week: str) -> dict:
    """Drop assigned weeks, used entries and pool entries past their windows.

    Generated entries without sources (the pre-W49 question format) or older
    than CASE_POOL_MAX_AGE_WEEKS can never be picked again, so they go too.
    """
    state["assigned"] = {
        wk: rec for wk, rec in state.get("assigned", {}).items()
        if _weeks_between(wk, now_week) <= ASSIGNED_RETENTION_WEEKS
    }
    state["used"] = [
        u for u in state.get("used", [])
        if _weeks_between(u.get("week", now_week), now_week) <= USED_RETENTION_WEEKS
    ]
    start = _week_start(now_week)
    state["generated"] = [
        g for g in state.get("generated", [])
        if _is_case(g) and not _older_than(_parse_date(g.get("generated_at")), start,
                                           CASE_POOL_MAX_AGE_WEEKS)
    ]
    return state


def _pool(state: dict) -> list:
    """Every candidate anchor: the seeded config pool, then generated top-ups."""
    seeded = load_weekly_anchors_config().get("pool", [])
    return list(seeded) + list(state.get("generated", []))


def _parse_date(value) -> date | None:
    """The date part of an ISO date or datetime string, or None."""
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _older_than(d: date | None, ref: date, weeks: int) -> bool:
    """True when *d* is known and more than *weeks* before *ref*."""
    return d is not None and (ref - d).days > weeks * 7


def _is_case(c: dict) -> bool:
    """A running case carries sources; a pre-W49 abstract question does not."""
    return bool(c.get("sources"))


def _source_urls(c: dict) -> set:
    return {s.get("url") for s in c.get("sources", []) if s.get("url")}


def _source_date(s: dict) -> date | None:
    """Publication date when known, else the date the show cited it."""
    return _parse_date(s.get("date")) or _parse_date(s.get("cited"))


def _newest_source(c: dict) -> date | None:
    dates = [d for d in (_source_date(s) for s in c.get("sources", [])) if d]
    return max(dates) if dates else None


def _is_local_case(c: dict) -> bool:
    """True when any source names a place in config/podcast.json `local_places`."""
    places = [p.lower() for p in load_podcast_config().get("local_places", [])]
    text = " ".join(f"{s.get('title', '')} {s.get('summary', '')}" for s in c.get("sources", [])).lower()
    return any(re.search(rf"\b{re.escape(p)}\b", text) for p in places)


def _eligible(candidates: list, used: list, now_week: str) -> list:
    """Cases that are fresh and repeat nothing already followed, in pool order."""
    used_ids = {u.get("id") for u in used}
    used_subjects = {u.get("subject") for u in used if u.get("subject")}
    used_urls = {url for u in used for url in u.get("urls", [])}
    start = _week_start(now_week)
    eligible = []
    for c in candidates:
        if not _is_case(c) or c.get("id") in used_ids or c.get("subject") in used_subjects:
            continue
        if _source_urls(c) & used_urls:
            continue
        if _older_than(_newest_source(c), start, CASE_SOURCE_MAX_AGE_WEEKS):
            continue
        if _older_than(_parse_date(c.get("generated_at")), start, CASE_POOL_MAX_AGE_WEEKS):
            continue
        eligible.append(c)
    return eligible


def week_pin(week: str) -> dict:
    """The producer's pick for `week` (config/weekly_anchors.json → pins), or {}.

    `{"case": <pool id>, "lens": <lens id>}`, either key optional. The roadmap fixer
    floats next week's candidates on the Proposals tab on Friday (Saturday as the
    backup) and commits the one the producer approves here; with no pin the automatic
    pick stands (the producer's call on the 2026-12-18 episode note, 2026-12-20).
    """
    pin = (load_weekly_anchors_config().get("pins") or {}).get(week)
    return pin if isinstance(pin, dict) else {}


def _pick_order(c: dict) -> tuple:
    """Local before far-off, then freshest (see `_pick`)."""
    return (not _is_local_case(c), -(_newest_source(c) or date.min).toordinal())


def _pick(candidates: list, used: list, week: str):
    """Choose this week's anchor: the producer's pin, a week-pinned entry, else pool order."""
    eligible = _eligible(candidates, used, week)
    pinned = week_pin(week).get("case")
    for c in eligible:
        if pinned and c.get("id") == pinned:
            return c
    for c in eligible:
        if c.get("pin_week") == week:
            return c
    # A pin for a *future* week must not be taken early — that is the whole
    # point of pinning it. A pin for a week already past is overdue rather than
    # void (the feature shipped late, a run was skipped), so it stays in the
    # queue and runs at its pool position.
    available = [
        c for c in eligible
        if not c.get("pin_week") or _weeks_between(c["pin_week"], week) >= 0
    ]
    # Local before far-off, then freshest. The model's list order is not a
    # ranking: W50 aired a northwest-BC mine ahead of the Quesnel mill because
    # the top-up happened to list it first. Freshness only breaks ties — every
    # eligible case is already inside CASE_SOURCE_MAX_AGE_WEEKS.
    available.sort(key=_pick_order)
    return available[0] if available else None


def candidates_for_week(d: date, n: int = 3) -> list:
    """The next `n` eligible running cases for `d`'s ISO week, in pick order, without
    writing state or calling Claude: what the fixer floats on the Proposals tab."""
    week = iso_week_key(d - timedelta(days=d.weekday()))
    state = load_anchor_state()
    eligible = _eligible(_pool(state), state.get("used", []), week)
    future_pin = lambda c: c.get("pin_week") and _weeks_between(c["pin_week"], week) < 0  # noqa: E731
    return sorted((c for c in eligible if not future_pin(c)), key=_pick_order)[:n]


def _subject_tokens(c: dict) -> list:
    return [t for t in re.split(r"[^a-z0-9]+", str(c.get("subject", "")).lower()) if len(t) >= 3]


def _matches_case(case: dict, text: str) -> bool:
    """True when *text* carries most of the case subject's words.

    At least two, and 60% of them, so "Williams Lake" alone never pulls a story
    into an airport case.
    """
    tokens = _subject_tokens(case)
    if len(tokens) < 2:
        return False
    need = max(2, -(-len(tokens) * 3 // 5))
    text = text.lower()
    return sum(1 for t in tokens if re.search(rf"\b{t}\b", text)) >= need


def _refresh_sources(case: dict, today: date, exclude_urls=frozenset()) -> list:
    """The case's sources plus newer cited stories on the same subject, newest first.

    Sources are frozen when a case is generated, so without this a case picked
    weeks later airs a month-old status while the show has already covered what
    happened since (W51: the Quesnel case kept its November stories after the
    Dec 8 episode covered the transition letter). A cited story joins when
    `_matches_case` says it is about the subject. It scans every discussed story, not just the top-up digest's leads.

    The case's own sources are always kept and at most CASE_REFRESH_EXTRA newer
    stories join. `exclude_urls` are
    other cases' stories: the no-repeat rule covers what a case airs, not just
    what it was generated with.
    """
    sources = list(case.get("sources", []))
    if len(_subject_tokens(case)) < 2:
        return sources
    have = {s.get("url") for s in sources} | set(exclude_urls)
    # Only coverage newer than what the case already has: an older story on
    # the subject is background, not a status update (W51 would otherwise have
    # gained a Nov 9 story that predates all three of its own sources).
    newest = _newest_source(case) or date.min
    added = []
    for art in citation_digest(today, roundup_per_day=None, cap=None):
        if art["url"] in have or (_source_date(art) or date.min) <= newest:
            continue
        if _matches_case(case, f"{art['title']} {art['summary']}"):
            added.append(art)
            have.add(art["url"])
    newest_first = lambda s: _source_date(s) or date.min
    added.sort(key=newest_first, reverse=True)
    return sorted(sources + added[:CASE_REFRESH_EXTRA], key=newest_first, reverse=True)


def _other_case_urls(used: list, case_id: str) -> set:
    return {url for u in used if u.get("id") != case_id for url in u.get("urls", [])}


def _call_claude(client, prompt: str, max_tokens: int, schema: dict, log_usage=None):
    """One Anthropic call, returning parsed JSON, or None on any failure.

    `schema` constrains the reply server-side, which is what replaced the
    tolerate-a-``` -fence regex this used to parse through.

    log_usage is the caller's token logger (podcast_generator._log_api_call),
    injected rather than imported to keep this module free of a circular import.
    """
    if not client:
        return None
    try:
        # Thinking off, explicitly. Sonnet 5 thinks when `thinking` is omitted, and
        # thinking shares max_tokens with the answer: every framings call since this
        # module shipped (W33-W39 2026) spent its 1,500 tokens thinking and returned
        # no text, which json.loads reported as "Expecting value: line 1 column 1".
        # A seven-line JSON answer does not need the reasoning budget.
        response = client.messages.create(
            model=ANCHOR_MODEL,
            messages=[{"role": "user", "content": prompt}],
            **quick_call(ANCHOR_MODEL, max_tokens, json_output_config(schema)),
        )
        if log_usage:
            usage = getattr(response, "usage", None)
            log_usage("claude", "input_tokens", getattr(usage, "input_tokens", 0))
            log_usage("claude", "output_tokens", getattr(usage, "output_tokens", 0))
        return json.loads(message_text(response))
    except Exception as exc:
        print(f"⚠️  Weekly anchor: Claude call failed ({exc})")
        return None


def _sources_block(anchor: dict, sources: list | None = None) -> str:
    """The case's sources, one line each, for the status-beat prompt."""
    return "\n".join(
        f"- {src.get('title', '')} ({src.get('source', '')}, "
        f"{src.get('date') or 'publication date unknown'}): "
        f"{src.get('summary', '')}"
        for src in (anchor.get("sources", []) if sources is None else sources)
    )


def _clean(text) -> str:
    """Feed text as plain prose: entities decoded, whitespace collapsed."""
    return " ".join(html.unescape(str(text or "")).split())


def citation_digest(today: date, roundup_per_day: int | None = DIGEST_ROUNDUP_PER_DAY,
                    cap: int | None = DIGEST_CAP) -> list[dict]:
    """Stories the show cited in the last DIGEST_WEEKS, newest first, deduped by URL.

    Local and free: this is what a top-up builds cases from, and what each
    case's `sources` are copied out of — the model only ever returns indexes.
    """
    cutoff = today - timedelta(weeks=DIGEST_WEEKS)
    dated = []
    for path in PODCASTS_DIR.glob("citations_*.json"):
        file_date = _parse_date(path.name[len("citations_"):])
        if file_date is None or not (cutoff <= file_date <= today):
            continue
        dated.append((file_date, path))

    digest, seen = [], set()
    for file_date, path in sorted(dated, reverse=True):
        try:
            with open(path, "r", encoding="utf-8") as f:
                segments = json.load(f).get("segments") or {}
            picks = [a for a in (segments.get("deep_dive") or {}).get("articles") or []
                     if a.get("discussed", True)]
            discussed = [a for a in (segments.get("news_roundup") or {}).get("articles") or []
                         if a.get("discussed", True)]
            picks += discussed[:roundup_per_day]
        except (OSError, ValueError, AttributeError):
            continue
        for art in picks:
            url = art.get("url") if isinstance(art, dict) else None
            if not url or url in seen or not art.get("title"):
                continue
            seen.add(url)
            published = _parse_date(art.get("date_published"))
            digest.append({
                # Titles arrive as "[Outlet] Headline"; the outlet has its own field.
                "title": re.sub(r"^\[[^\]]*\]\s*", "", _clean(art["title"])),
                "source": _clean(art.get("source", "")),
                "url": str(url),
                # `date` is the outlet's publication date or empty: the on-air
                # status line credits it to the outlet. `cited` is the episode.
                "date": published.isoformat() if published else "",
                "cited": file_date.isoformat(),
                "summary": _clean(art.get("summary", ""))[:DIGEST_SUMMARY_CHARS],
            })
            if cap is not None and len(digest) >= cap:
                return digest
    return digest


def top_up_pool(client, used: list, count: int = TOP_UP_COUNT, log_usage=None,
                today: date | None = None) -> list:
    """Generate fresh running cases from recent citations.

    The model sees a numbered digest and returns `source_indexes`; sources are
    then copied from the digest here, so no URL or summary is model-written. A
    case left with fewer than CASE_MIN_SOURCES valid sources is discarded.
    """
    cfg = load_prompts_config().get("weekly_anchor", {}).get("pool_top_up", {})
    template = cfg.get("template")
    if not template:
        return []

    today = today or date.today()
    digest = citation_digest(today)
    if not digest:
        _degradations.append("no recent citations to build a running case from — pool not refilled")
        return []

    digest_block = "\n".join(
        f"[{i}] {a['date'] or 'undated'} · {a['source']} · {a['title']} — {a['summary']}"
        for i, a in enumerate(digest)
    )
    used_block = "\n".join(
        f"- {u.get('question', '?')}" + (f"  [subject: {u['subject']}]" if u.get("subject") else "")
        for u in used[-20:]
    ) or "- (none yet)"

    parsed = _call_claude(
        client,
        template.format(digest_block=digest_block, used_block=used_block, count=count),
        max_tokens=2000,
        schema={
            "type": "object",
            "properties": {
                "cases": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "subject": {"type": "string"},
                            "question": {"type": "string"},
                            "premise": {"type": "string"},
                            "source_indexes": {"type": "array", "items": {"type": "integer"}},
                        },
                        "required": ["id", "subject", "question", "premise", "source_indexes"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["cases"],
            "additionalProperties": False,
        },
        log_usage=log_usage,
    )
    entries = parsed.get("cases") if isinstance(parsed, dict) else None
    if not isinstance(entries, list):
        _degradations.append("anchor pool top-up produced nothing — pool not refilled")
        return []

    fresh = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if not (entry.get("id") and entry.get("question") and entry.get("subject")):
            continue
        indexes = []
        for i in entry.get("source_indexes") or []:
            if type(i) is int and 0 <= i < len(digest) and i not in indexes:
                indexes.append(i)
        if len(indexes) < CASE_MIN_SOURCES:
            continue
        fresh.append({
            "id": str(entry["id"]),
            "subject": str(entry["subject"]),
            "question": str(entry["question"]),
            "premise": str(entry.get("premise", "")),
            "sources": [dict(digest[i]) for i in indexes[:CASE_MAX_SOURCES]],
            "generated_at": today.isoformat(),
            "origin": "generated",
        })
    return fresh


def select_anchor(d: date, client=None, log_usage=None) -> dict | None:
    """This week's running case, assigning one if the week has none yet.

    Idempotent within an ISO week: the first call of the week picks and pins,
    every later call returns that same record. Picking makes no Claude call; a
    top-up, when the pool runs low, makes one. Returns None when no anchor is
    available — a configured-empty pool, or a top-up that failed — which the
    caller treats as "run the show exactly as it ran before this feature".
    """
    week = iso_week_key(d)
    state = load_anchor_state()

    existing = state.get("assigned", {}).get(week)
    if existing:
        # The pin fixes the case, not its status: a mid-week story on the case
        # reaches the next day's sources. The record stays as Monday pinned it;
        # the URLs it gains go into the no-repeat ledger.
        used = state.get("used", [])
        sources = _refresh_sources(existing, d, _other_case_urls(used, existing.get("id")))
        entry = next((u for u in used if u.get("id") == existing.get("id")
                      and u.get("week") == week), None)
        new_urls = {s.get("url") for s in sources if s.get("url")}
        if entry is not None and not new_urls <= set(entry.get("urls", [])):
            entry["urls"] = sorted(new_urls | set(entry.get("urls", [])))
            # The ledger update is bookkeeping; a failed write must not cost
            # the day its already-pinned case.
            try:
                save_anchor_state(state)
            except OSError as exc:
                _degradations.append(
                    f"could not record {week}'s refreshed source URLs ({exc}) — "
                    "case airs, no-repeat ledger misses them")
        return dict(existing, sources=sources)

    candidates = _pool(state)
    chosen = _pick(candidates, state.get("used", []), week)
    pinned = week_pin(week).get("case")
    if pinned and (chosen or {}).get("id") != pinned:
        _degradations.append(f"pinned case {pinned} for {week} is not eligible — the automatic pick stands")

    # Pool running dry — refill and retry once. Checked on the miss rather than
    # on a count, so a week whose only eligible entries are cooling down still
    # triggers a refill.
    if chosen is None or len(_eligible(candidates, state.get("used", []), week)) < MIN_POOL_REMAINING:
        fresh = top_up_pool(client, state.get("used", []), log_usage=log_usage, today=d)
        if fresh:
            state.setdefault("generated", []).extend(fresh)
            candidates = _pool(state)
            chosen = chosen or _pick(candidates, state.get("used", []), week)

    if chosen is None:
        _degradations.append(
            f"no eligible running case for {week} — episode runs without one"
        )
        save_anchor_state(_prune(state, week))
        return None

    record = {
        "id": chosen["id"],
        "question": chosen["question"],
        "subject": chosen.get("subject", ""),
        "premise": chosen.get("premise", ""),
        "sources": _refresh_sources(
            chosen, d, _other_case_urls(state.get("used", []), chosen.get("id"))),
        "status_aired": {},
        "assigned_at": d.isoformat(),
        "origin": chosen.get("origin", "seeded"),
    }

    state.setdefault("assigned", {})[week] = record
    state.setdefault("used", []).append({
        "id": record["id"],
        "subject": record["subject"],
        "question": record["question"],
        "urls": sorted(_source_urls(record)),
        "week": week,
    })
    save_anchor_state(_prune(state, week))
    return record


def lens_for_week(d: date) -> dict | None:
    """This week's deep-dive lens, or None when config/weekly_anchors.json has none.

    A pure function of the ISO week, like the super-cycle focus: every run of the
    week, re-renders included, gets the same lens without touching state. The
    rotation never repeats a lens before it has used all of them.
    """
    lenses = [l for l in load_weekly_anchors_config().get("lenses", [])
              if l.get("id") and l.get("question")]
    if not lenses:
        return None
    monday = d - timedelta(days=d.weekday())
    pinned = week_pin(iso_week_key(monday)).get("lens")
    chosen = next((l for l in lenses if l["id"] == pinned), None) if pinned else None
    return dict(chosen or lenses[((monday - LENS_EPOCH).days // 7) % len(lenses)])


def format_lens_for_prompt(lens: dict | None) -> str:
    """The deep-dive lens block for the storyboard and script prompts, or ''.

    Padded with blank lines so the surrounding template reads the same with or
    without it.
    """
    template = load_prompts_config().get("weekly_anchor", {}).get("lens_block")
    if not lens or not lens.get("question") or not template:
        return ""
    return "\n" + template.format(question=lens["question"],
                                  gloss=(lens.get("gloss") or "").strip()) + "\n"


def _aired_before(anchor: dict, today: date) -> set:
    """URLs the status beat or a roundup story already gave on an earlier day.

    Keyed by air date so a re-run of today's script stage sees today's beat
    again rather than an empty one.
    """
    return {url for day, urls in (anchor.get("status_aired") or {}).items()
            if (_parse_date(day) or today) < today for url in urls}


def unaired_sources(anchor: dict | None, today: date) -> list:
    """The case's sources the show has not mentioned before today, newest first."""
    if not anchor:
        return []
    aired = _aired_before(anchor, today)
    return [s for s in anchor.get("sources", []) if s.get("url") not in aired]


def format_case_status_for_prompt(anchor: dict | None, today: date) -> str:
    """The running case's status-beat block, or '' when there is nothing new.

    A case with no unaired coverage stays off the air that day: the beat exists
    to report what happened, never to remind listeners the case exists.
    """
    cfg = load_prompts_config().get("weekly_anchor", {})
    template = cfg.get("case_status_block")
    fresh = unaired_sources(anchor, today)[:STATUS_MAX_SOURCES]
    if not template or not anchor or not anchor.get("question") or not fresh:
        return ""
    first = not _aired_before(anchor, today)
    premise = (anchor.get("premise") or "").strip()
    return "\n" + template.format(
        question=anchor["question"],
        premise_line=f"BACKGROUND: {premise}\n" if premise and first else "",
        sources_block=_sources_block(anchor, fresh),
        intro_line=cfg.get("case_intro_first" if first else "case_intro_later", ""),
    ) + "\n"


def record_case_status(d: date, anchor: dict | None, script: str,
                       todays_articles: list | None = None) -> list:
    """Mark today's case coverage as aired, so tomorrow's beat reports only what's new.

    Aired means the script names the case (its short name, a leading "the"
    ignored) while a status beat was offered, or one of today's discussed
    articles is about the case: a roundup story on the mill is coverage the
    status beat must not repeat tomorrow. Returns the URLs recorded.
    """
    if not anchor or not anchor.get("id"):
        return []
    urls = set()
    name = re.sub(r"^the\s+", "", str(anchor.get("question", "")).strip(), flags=re.I)
    if name and re.search(re.escape(name), script or "", re.I):
        urls |= {s.get("url") for s in unaired_sources(anchor, d)[:STATUS_MAX_SOURCES]
                 if s.get("url")}
    for art in todays_articles or []:
        if art.get("url") and _matches_case(anchor, f"{art.get('title', '')} {art.get('summary', '')}"):
            urls.add(art["url"])
    if not urls:
        return []
    state = load_anchor_state()
    record = state.get("assigned", {}).get(iso_week_key(d))
    if not record or record.get("id") != anchor["id"]:
        return []
    aired = record.setdefault("status_aired", {})
    day = d.isoformat()
    aired[day] = sorted(urls | set(aired.get(day, [])))
    save_anchor_state(state)
    return sorted(urls)


def preview(start: date, weeks: int = 12) -> list:
    """Dry-run the next *weeks* assignments without calling Claude or writing state.

    Answers "what is the show asking in October?" — the reason the pool is
    seeded and ordered rather than generated fresh every week.
    """
    state = load_anchor_state()
    used = list(state.get("used", []))
    rows = []
    for i in range(weeks):
        monday = start + timedelta(weeks=i)
        week = iso_week_key(monday)
        assigned = state.get("assigned", {}).get(week)
        if assigned:
            rows.append((week, monday, assigned["question"], assigned.get("subject", ""), "assigned"))
            continue
        chosen = _pick(_pool(state), used, week)
        if chosen is None:
            rows.append((week, monday, "(pool exhausted — top-up would run)", "", "generate"))
            continue
        rows.append((week, monday, chosen["question"], chosen.get("subject", ""), "pending"))
        used.append({"id": chosen["id"], "subject": chosen.get("subject", ""),
                     "urls": sorted(_source_urls(chosen)), "week": week})
    return rows


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Preview upcoming weekly running cases and lenses")
    parser.add_argument("--preview", type=int, default=12, metavar="WEEKS",
                        help="how many weeks to show (default 12)")
    parser.add_argument("--from", dest="start", metavar="YYYY-MM-DD",
                        help="first Monday to show (default: this week's Monday)")
    parser.add_argument("--candidates", type=int, metavar="N",
                        help="list next week's top N running cases and its lens, for the Proposals tab")
    args = parser.parse_args()

    today = date.fromisoformat(args.start) if args.start else date.today()
    monday = today - timedelta(days=today.weekday())
    if args.candidates:
        nxt = monday + timedelta(weeks=1)
        lens = lens_for_week(nxt)
        print(f"{iso_week_key(nxt)} lens: {lens['id'] + ' | ' + lens['question'] if lens else 'none'}")
        for c in candidates_for_week(nxt, args.candidates):
            print(f"case {c['id']} | {c['question']} | {len(c.get('sources') or [])} sources")
        raise SystemExit(0)

    print(f"Weekly running cases from {monday} ({iso_week_key(monday)}):\n")
    for week, start_date, question, subject, status in preview(monday, args.preview):
        flag = {"assigned": "●", "pending": "○", "generate": "+"}[status]
        print(f" {flag} {week}  {start_date}  {question}")
        lens = lens_for_week(start_date)
        if lens:
            print(f"              lens: {lens['question']}")
        if subject:
            print(f"              subject: {subject}")
    print("\n ● already assigned   ○ next in pool   + pool exhausted, top-up runs")
