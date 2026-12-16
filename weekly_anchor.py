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
    load_themes_config,
    load_weekly_anchors_config,
    message_text,
    thinking_off,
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
# Newer coverage a refresh may add on top of the sources the framings were
# written against; those are always kept, so a framing never loses its evidence.
CASE_REFRESH_EXTRA = 2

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


def _pick(candidates: list, used: list, week: str):
    """Choose this week's anchor: a week-pinned entry first, else pool order."""
    eligible = _eligible(candidates, used, week)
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
    available.sort(key=lambda c: (not _is_local_case(c),
                                  -(_newest_source(c) or date.min).toordinal()))
    return available[0] if available else None


def _subject_tokens(c: dict) -> list:
    return [t for t in re.split(r"[^a-z0-9]+", str(c.get("subject", "")).lower()) if len(t) >= 3]


def _refresh_sources(case: dict, today: date, exclude_urls=frozenset()) -> list:
    """The case's sources plus newer cited stories on the same subject, newest first.

    Sources are frozen when a case is generated, so without this a case picked
    weeks later airs a month-old status while the show has already covered what
    happened since (W51: the Quesnel case kept its November stories after the
    Dec 8 episode covered the transition letter). A cited story joins when its
    title and summary carry most of the subject slug's words — at least two, and
    60% of them — so "Williams Lake" alone never pulls a story into an airport
    case. It scans every discussed story, not just the top-up digest's leads.

    The case's own sources are always kept (the framings were written against
    them) and at most CASE_REFRESH_EXTRA newer stories join. `exclude_urls` are
    other cases' stories: the no-repeat rule covers what a case airs, not just
    what it was generated with.
    """
    sources = list(case.get("sources", []))
    tokens = _subject_tokens(case)
    if len(tokens) < 2:
        return sources
    need = max(2, -(-len(tokens) * 3 // 5))
    have = {s.get("url") for s in sources} | set(exclude_urls)
    # Only coverage newer than what the case already has: an older story on
    # the subject is background, not a status update (W51 would otherwise have
    # gained a Nov 9 story that predates all three of its own sources).
    newest = _newest_source(case) or date.min
    added = []
    for art in citation_digest(today, roundup_per_day=None, cap=None):
        text = f"{art['title']} {art['summary']}".lower()
        if art["url"] in have or (_source_date(art) or date.min) <= newest:
            continue
        if sum(1 for t in tokens if re.search(rf"\b{t}\b", text)) >= need:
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
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}],
            output_config=json_output_config(schema),
            thinking=thinking_off(ANCHOR_MODEL),
        )
        if log_usage:
            usage = getattr(response, "usage", None)
            log_usage("claude", "input_tokens", getattr(usage, "input_tokens", 0))
            log_usage("claude", "output_tokens", getattr(usage, "output_tokens", 0))
        return json.loads(message_text(response))
    except Exception as exc:
        print(f"⚠️  Weekly anchor: Claude call failed ({exc})")
        return None


def _themes_block() -> str:
    """The seven themes, numbered by weekday, for the framing prompt."""
    themes = load_themes_config()
    return "\n".join(
        f"{wd} ({['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'][int(wd)]}): "
        f"{info['name']} — {info.get('description', '')}"
        for wd, info in sorted(themes.items(), key=lambda kv: int(kv[0]))
    )


def _sources_block(anchor: dict) -> str:
    """The case's sources, one line each, for the framing and on-air prompts."""
    return "\n".join(
        f"- {src.get('title', '')} ({src.get('source', '')}, "
        f"{src.get('date') or 'publication date unknown'}): "
        f"{src.get('summary', '')}"
        for src in anchor.get("sources", [])
    )


def generate_framings(anchor: dict, client, log_usage=None) -> dict:
    """The per-weekday angles on this week's case. One call per week.

    Returns {} on any failure — an anchor with no framings still works, the
    case just reaches each day with less shaping. A theme with no honest way in
    gets an empty string from the model and is dropped here, so that day falls
    back to the one-line status mention.
    """
    cfg = load_prompts_config().get("weekly_anchor", {}).get("framings", {})
    template = cfg.get("template")
    if not template:
        return {}

    parsed = _call_claude(
        client,
        template.format(
            question=anchor.get("question", ""),
            premise=anchor.get("premise", ""),
            sources_block=_sources_block(anchor) or "- (none)",
            themes_block=_themes_block(),
        ),
        max_tokens=1500,
        schema={
            "type": "object",
            "properties": {str(wd): {"type": "string"} for wd in range(7)},
            "required": [str(wd) for wd in range(7)],
            "additionalProperties": False,
        },
        log_usage=log_usage,
    )
    if not isinstance(parsed, dict):
        _degradations.append(
            f"no per-weekday framings for {anchor.get('question', '?')!r} — "
            "each day frames the case unaided"
        )
        return {}
    return {
        str(k): str(v).strip() for k, v in parsed.items()
        if str(k) in "0123456" and len(str(k)) == 1 and str(v).strip()
    }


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
    every later call returns that same record. Returns None when no anchor is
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

    # One refreshed snapshot for both the record and the framings, so every
    # stored framing was written against sources the record still carries.
    framed = dict(chosen, sources=_refresh_sources(
        chosen, d, _other_case_urls(state.get("used", []), chosen.get("id"))))
    record = {
        "id": chosen["id"],
        "question": chosen["question"],
        "subject": chosen.get("subject", ""),
        "premise": chosen.get("premise", ""),
        "sources": framed["sources"],
        "reading": chosen.get("reading"),
        "framings": generate_framings(framed, client, log_usage=log_usage),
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


def format_anchor_for_prompt(anchor: dict | None, weekday: int, theme_name: str) -> str:
    """Render the on-air anchor block for the script prompt, or '' if no anchor.

    The block is bracketed by blank lines so the surrounding template reads the
    same whether or not an anchor is present.
    """
    if not anchor or not anchor.get("question"):
        return ""
    template = load_prompts_config().get("weekly_anchor", {}).get("on_air_block")
    if not template:
        return ""

    premise = (anchor.get("premise") or "").strip()
    framing = (anchor.get("framings") or {}).get(str(weekday), "").strip()

    return "\n" + template.format(
        question=anchor["question"],
        theme_name=theme_name,
        premise_line=f"WHERE IT STANDS: {premise}\n" if premise else "",
        framing_line=f"TODAY'S ANGLE: {framing}\n" if framing else "",
        sources_block=(f"SOURCES ON THE CASE:\n{_sources_block(anchor)}\n"
                       if anchor.get("sources") else ""),
    ) + "\n"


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

    parser = argparse.ArgumentParser(description="Preview upcoming weekly running cases")
    parser.add_argument("--preview", type=int, default=12, metavar="WEEKS",
                        help="how many weeks to show (default 12)")
    parser.add_argument("--from", dest="start", metavar="YYYY-MM-DD",
                        help="first Monday to show (default: this week's Monday)")
    args = parser.parse_args()

    today = date.fromisoformat(args.start) if args.start else date.today()
    monday = today - timedelta(days=today.weekday())

    print(f"Weekly running cases from {monday} ({iso_week_key(monday)}):\n")
    for week, start_date, question, subject, status in preview(monday, args.preview):
        flag = {"assigned": "●", "pending": "○", "generate": "+"}[status]
        print(f" {flag} {week}  {start_date}  {question}")
        if subject:
            print(f"              subject: {subject}")
    print("\n ● already assigned   ○ next in pool   + pool exhausted, top-up runs")
