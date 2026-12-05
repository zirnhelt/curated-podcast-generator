"""Evolution policy: the envelope an auto-tuner's config PR must stay inside.

``check_change`` is the gate. It fails closed: any doubt appends a reason and the
result is not ok.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import math
import subprocess
import sys
import urllib.error
import statistics
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import yaml

from config_loader import HAIKU_MODEL, atomic_write_text, json_output_config, message_text, thinking_off

TUNABLES_FILE = Path(__file__).resolve().parent / "tunables.yaml"

MISSING: object = object()

_REQUIRED = ("id", "file", "path", "type", "min", "max", "max_step", "max_drift",
             "anchor", "direction", "cost_when_raised")
_NUMERIC = ("min", "max", "max_step", "max_drift", "anchor")
_TYPES = ("int", "float", "opml_add")
_DIRECTIONS = ("both", "up_only", "down_only")
_COSTS = ("up", "down", "none")
_EPS = 1e-9

SPEND_TARGET_USD = 25.0
SPEND_CAP_USD = 35.0
RETRY_BLOCK_DAYS = 14
OPML_MIN_SCORE = 65  # an opml_add outline must be a source candidate scoring at least this
FITTING_ONLY_REASON = "fitting_only: no fitter (fit_ref unsupported)"

LEDGER_KEYS: tuple[str, ...] = (
    "change_id", "repo", "event", "tunable", "old", "new", "hypothesis",
    "target_metric", "pr", "sha", "effective_from", "baseline", "after",
    "confounders", "outcome", "reason", "at",
)
EVENTS: tuple[str, ...] = (
    "proposed", "blocked", "merged", "shadow", "evaluated", "kept", "reverted",
    "shadow-closed",
)
_CLOSERS = ("kept", "reverted", "shadow-closed")
SIBLING_LEDGER_URL = (
    "https://raw.githubusercontent.com/zirnhelt/super-rss-feed/main/evolution/ledger.jsonl"
)

PROTECTED: tuple[str, ...] = (
    "evolution/*", ".github/*", "requirements*", "CLAUDE.md", ".claude/*", "docs/*",
    "*.py", "config/prompts.json", "config/hosts.json", "config/credits.json",
    "config/standing_*", "config/*interests*", "config/ai_tells.json",
    "config/themes.json", "config/super_cycles.json", "config/weekly_anchors.json",
    "podcasts/*", "cloudflare/*",
)


@dataclass
class CheckResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    tunable_id: str | None = None
    old: Any = None
    new: Any = None
    cost_up: bool = False


@dataclass
class Spend:
    trailing_30d_usd: float
    projected_delta_usd: float = 0.0


def load_tunables(path: Path = TUNABLES_FILE) -> list[dict]:
    """Load and validate the envelope. Raises ValueError on any malformed entry."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    entries = raw.get("tunables") if isinstance(raw, dict) else None
    if not isinstance(entries, list):
        raise ValueError("tunables file needs a top-level 'tunables' list")
    seen: set[str] = set()
    for e in entries:
        if not isinstance(e, dict):
            raise ValueError(f"tunable entry is not a mapping: {e!r}")
        for key in _REQUIRED:
            if key not in e:
                raise ValueError(f"tunable {e.get('id', '?')}: missing key {key!r}")
        tid = e["id"]
        if tid in seen:
            raise ValueError(f"duplicate tunable id {tid!r}")
        seen.add(tid)
        if e["type"] not in _TYPES:
            raise ValueError(f"tunable {tid}: unsupported type {e['type']!r}")
        for key in _NUMERIC:
            v = e[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ValueError(f"tunable {tid}: {key} must be a number")
        if not (isinstance(e["path"], list) and e["path"] and all(isinstance(p, str) for p in e["path"])):
            raise ValueError(f"tunable {tid}: path must be a non-empty list of keys")
        if not e["min"] <= e["anchor"] <= e["max"]:
            raise ValueError(f"tunable {tid}: anchor outside [min, max]")
        if e["max_drift"] < e["max_step"]:
            raise ValueError(f"tunable {tid}: max_drift below max_step")
        if e["direction"] not in _DIRECTIONS:
            raise ValueError(f"tunable {tid}: bad direction {e['direction']!r}")
        if e["cost_when_raised"] not in _COSTS:
            raise ValueError(f"tunable {tid}: bad cost_when_raised {e['cost_when_raised']!r}")
        if not isinstance(e.get("fitting_only", False), bool):
            raise ValueError(f"tunable {tid}: fitting_only must be true or false")
    return entries


def json_leaf_changes(old: Any, new: Any, prefix: tuple = ()) -> list[tuple[tuple, Any, Any]]:
    """Structural diff: (path, old, new) per changed leaf. Lists are leaves."""
    if isinstance(old, dict) and isinstance(new, dict):
        out: list[tuple[tuple, Any, Any]] = []
        for k in sorted(set(old) | set(new), key=str):
            o, n = old.get(k, MISSING), new.get(k, MISSING)
            if o is MISSING or n is MISSING:
                out.append((prefix + (k,), o, n))
            else:
                out.extend(json_leaf_changes(o, n, prefix + (k,)))
        return out
    if old == new and type(old) is type(new):
        return []
    return [(prefix, old, new)]


def read_ledger(text: str) -> list[dict]:
    """Parse JSONL, skipping blank lines. Raises ValueError on a bad row."""
    rows: list[dict] = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"ledger line {n}: bad JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"ledger line {n}: not an object")
        rows.append(row)
    return rows


def append_event(path: Path, event: dict) -> dict:
    """Append one event: read whole file, add the row, rewrite atomically."""
    if event.get("event") not in EVENTS:
        raise ValueError(f"unknown ledger event {event.get('event')!r}")
    if not event.get("change_id"):
        raise ValueError("ledger event needs a non-empty change_id")
    unknown = set(event) - set(LEDGER_KEYS)
    if unknown:
        raise ValueError(f"unknown ledger keys {sorted(unknown)}")
    row = {k: event.get(k) for k in LEDGER_KEYS}
    if row["at"] is None:
        row["at"] = datetime.now(timezone.utc).isoformat()
    path = Path(path)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    read_ledger(existing)  # refuse to extend a corrupt ledger
    if existing and not existing.endswith("\n"):
        existing += "\n"
    atomic_write_text(path, existing + json.dumps(row) + "\n")
    return row


def live_change(events: list[dict]) -> dict | None:
    """Latest merged/shadow row whose change_id has no later kept/reverted/shadow-closed."""
    for i in range(len(events) - 1, -1, -1):
        ev = events[i]
        if ev.get("event") not in ("merged", "shadow"):
            continue
        cid = ev.get("change_id")
        if not cid:
            return ev  # no id: can never be closed, so it stays live (fail closed)
        if not any(e.get("change_id") == cid and e.get("event") in _CLOSERS
                   for e in events[i + 1:]):
            return ev
    return None


def fetch_text(url: str, timeout: float = 15.0) -> str | None:
    """GET text. "" on 404 (no ledger yet); None on any other failure. Never raises."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return "" if exc.code == 404 else None
    except Exception:  # noqa: BLE001 - fail closed on anything else
        return None


def lock_held(own: list[dict], sibling_text: str | None, open_autotune_prs: int) -> tuple[bool, str]:
    """One live auto-tune across both repos. Fails closed on any doubt."""
    if sibling_text is None:
        return True, "sibling ledger unreachable"
    if open_autotune_prs > 0:
        return True, f"{open_autotune_prs} open auto-tune PR(s)"
    live = live_change(own)
    if live is not None:
        return True, f"own live change {live.get('change_id')}"
    try:
        sib_rows = read_ledger(sibling_text)
    except ValueError:
        return True, "sibling ledger unparseable"
    for row in sib_rows:
        if row.get("event") not in EVENTS:
            return True, f"sibling ledger has unknown event {row.get('event')!r}"
    sib = live_change(sib_rows)
    if sib is not None:
        return True, f"sibling live change {sib.get('change_id')}"
    return False, ""


def retry_blocked(events: list[dict], tunable_id: str, today: date) -> bool:
    """True when this tunable was reverted fewer than 14 days before ``today``."""
    for ev in events:
        if ev.get("event") != "reverted" or ev.get("tunable") != tunable_id:
            continue
        try:
            at = datetime.fromisoformat(str(ev["at"])).date()
        except (KeyError, ValueError):
            return True  # unreadable timestamp: fail closed
        if (today - at).days < RETRY_BLOCK_DAYS:
            return True
    return False


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _fail(reasons: list[str]) -> CheckResult:
    return CheckResult(False, reasons)


def _check_value(t: dict, old: Any, new: Any, reasons: list[str]) -> None:
    tid = t["id"]
    if not (_is_num(old) and _is_num(new)):
        reasons.append(f"{tid}: old/new values must be numbers (got {old!r} -> {new!r})")
        return
    if not (math.isfinite(old) and math.isfinite(new)):
        reasons.append(f"{tid}: non-finite value ({old!r} -> {new!r})")
        return
    if t["type"] == "int" and not (isinstance(old, int) and isinstance(new, int)):
        reasons.append(f"{tid}: int tunable must stay an integer")
        return
    lo, hi, anchor = t["min"], t["max"], t["anchor"]
    delta = new - old
    toward = abs(new - anchor) < abs(old - anchor) - _EPS
    if not (lo - _EPS <= new <= hi + _EPS):
        # Already outside bounds: may only move back toward (not past) the anchor.
        a, b = sorted((old, anchor))
        if not (not (lo - _EPS <= old <= hi + _EPS) and a - _EPS <= new <= b + _EPS and toward):
            reasons.append(f"{tid}: {new} outside bounds [{lo}, {hi}]")
    if abs(delta) > t["max_step"] + _EPS:
        reasons.append(f"{tid}: step {abs(delta)} exceeds max_step {t['max_step']}")
    if abs(new - anchor) > t["max_drift"] + _EPS and not toward:
        reasons.append(f"{tid}: {new} drifts more than {t['max_drift']} from anchor {anchor}")
    if t["direction"] == "up_only" and delta < 0:
        reasons.append(f"{tid}: up_only tunable cannot go down")
    if t["direction"] == "down_only" and delta > 0:
        reasons.append(f"{tid}: down_only tunable cannot go up")


def _canon(el: ET.Element) -> tuple:
    """Order-preserving structure of an element; whitespace and tails ignored."""
    return (el.tag, tuple(sorted(el.attrib.items())), (el.text or "").strip(),
            tuple(_canon(c) for c in el))


def opml_added(old_text: str, new_text: str) -> tuple[list[dict] | None, int, str | None]:
    """(added outlines' attributes, old outline count, error).

    Ok only when the new OPML is the old one plus childless outlines whose xmlUrl the
    old file lacks: any removal, attribute or structure change is an error.
    """
    for text in (old_text, new_text):
        if "<!DOCTYPE" in text or "<!ENTITY" in text:
            return None, 0, "OPML with a DTD or entities refused"
    try:
        old_root, new_root = ET.fromstring(old_text), ET.fromstring(new_text)
    except ET.ParseError as exc:
        return None, 0, f"not valid OPML ({exc})"
    old_n = sum(1 for _ in old_root.iter("outline"))
    old_urls = {o.get("xmlUrl") for o in old_root.iter("outline")}
    added: list[dict] = []
    for parent in list(new_root.iter()):
        for child in list(parent):
            url = child.get("xmlUrl")
            if child.tag != "outline" or not url or url in old_urls:
                continue
            if len(child):
                return None, old_n, f"added outline {url} has children"
            if any(a.get("xmlUrl") == url for a in added):
                return None, old_n, f"{url} added twice"
            added.append(dict(child.attrib))
            parent.remove(child)
    if _canon(old_root) != _canon(new_root):
        return None, old_n, "OPML changed beyond added outlines"
    return added, old_n, None


def _check_opml(t: dict, added: list[dict], candidates: list[dict] | None,
                reasons: list[str]) -> None:
    tid = t["id"]
    if len(added) > t["max_step"]:
        reasons.append(f"{tid}: {len(added)} outlines added; at most {t['max_step']:g}")
    scores: dict[str, Any] = {}
    for c in candidates or []:
        if isinstance(c, dict) and isinstance(c.get("xmlUrl"), str):
            scores[c["xmlUrl"]] = c.get("score")
    for a in added:
        url = a.get("xmlUrl")
        score = scores.get(url)
        if url not in scores:
            reasons.append(f"{tid}: {url} is not a source candidate")
        elif not _is_num(score) or score < OPML_MIN_SCORE:
            reasons.append(f"{tid}: {url} scores {score!r}, below {OPML_MIN_SCORE}")


def check_change(
    changed: dict[str, tuple[str | None, str | None]],
    tunables: list[dict],
    events: list[dict],
    spend: Spend,
    today: date,
    source_candidates: list[dict] | None = None,
) -> CheckResult:
    reasons: list[str] = []
    by_loc = {(t["file"], tuple(t["path"])): t for t in tunables if t["type"] != "opml_add"}
    opml_by_file = {t["file"]: t for t in tunables if t["type"] == "opml_add"}
    files = {t["file"] for t in tunables}
    hits: dict[str, tuple[dict, Any, Any]] = {}
    added: list[dict] = []

    for path, (old_text, new_text) in changed.items():
        if any(fnmatch.fnmatch(path, g) for g in PROTECTED):
            reasons.append(f"{path}: protected path")
            continue
        if path not in files:
            reasons.append(f"{path}: not a tunable file")
            continue
        if old_text is None or new_text is None:
            reasons.append(f"{path}: file missing on one side")
            continue
        if path in opml_by_file:
            got, old_n, err = opml_added(old_text, new_text)
            if err or got is None:
                reasons.append(f"{path}: {err}")
            elif got:
                t = opml_by_file[path]
                added = got
                hits[t["id"]] = (t, old_n, old_n + len(got))
            continue
        try:
            old_doc, new_doc = json.loads(old_text), json.loads(new_text)
        except ValueError:
            reasons.append(f"{path}: not valid JSON")
            continue
        for leaf, o, n in json_leaf_changes(old_doc, new_doc):
            t = by_loc.get((path, tuple(str(k) for k in leaf)))
            if t is None:
                reasons.append(f"{path}: {'.'.join(map(str, leaf))} is not a listed tunable")
            elif o is MISSING or n is MISSING:
                reasons.append(f"{t['id']}: key added or removed")
            elif _is_num(o) and _is_num(n) and o == n:
                continue  # 1 -> 1.0: same value, not a change
            else:
                hits[t["id"]] = (t, o, n)

    if len(hits) == 0 and not reasons:
        reasons.append("no tunable changed")
    elif len(hits) > 1:
        reasons.append(f"{len(hits)} tunables changed; exactly one allowed")
    if reasons or len(hits) != 1:
        if len(hits) == 0 and "no tunable changed" not in reasons:
            reasons.append("no tunable changed")
        return _fail(reasons)

    tid, (t, old, new) = next(iter(hits.items()))
    if t["type"] == "opml_add":
        _check_opml(t, added, source_candidates, reasons)  # never the numeric leaf logic
    elif t.get("fitting_only"):
        reasons.append(f"{tid}: {FITTING_ONLY_REASON}")
    else:
        _check_value(t, old, new, reasons)
    if retry_blocked(events, tid, today):
        reasons.append(f"{tid}: reverted within the last {RETRY_BLOCK_DAYS} days")

    if not all(math.isfinite(x) for x in (spend.trailing_30d_usd, spend.projected_delta_usd)):
        reasons.append("spend figures are not finite")
    cost_up = False
    if _is_num(old) and _is_num(new):
        d = new - old
        cost_up = (d > 0 and t["cost_when_raised"] == "up") or (d < 0 and t["cost_when_raised"] == "down")
    if cost_up and spend.trailing_30d_usd > SPEND_TARGET_USD:
        reasons.append(f"{tid}: raises cost while trailing 30d spend ${spend.trailing_30d_usd:.2f} > ${SPEND_TARGET_USD:.0f}")
    if spend.trailing_30d_usd + spend.projected_delta_usd > SPEND_CAP_USD:
        reasons.append(f"{tid}: projected spend exceeds ${SPEND_CAP_USD:.0f} cap")
    return CheckResult(not reasons, reasons, tid, old, new, cost_up)


def check_revert(
    changed: dict[str, tuple[str | None, str | None]],
    recorded: dict[str, tuple[str, str]],
) -> CheckResult:
    """A revert PR is ok only if it is the exact inverse of the recorded change."""
    reasons: list[str] = []
    if not recorded:
        reasons.append("no recorded change to revert")
    for path in sorted(set(changed) | set(recorded)):
        if path not in recorded:
            reasons.append(f"{path}: not part of the recorded change")
        elif path not in changed:
            reasons.append(f"{path}: recorded change not reverted")
        elif changed[path] != (recorded[path][1], recorded[path][0]):
            reasons.append(f"{path}: not the exact inverse of the recorded change")
    return CheckResult(not reasons, reasons)


# --- Evaluation: baseline, after-window, revert decision (pure) -------------

BASELINE_NIGHTS = 7
BASELINE_MIN_GRADED = 5
GRADE_FLOOR_DROP = 0.3
STREAK_REVERT = 3
KEEP_GRADED = 7
HEALTH_NIGHTS = 7
INCONCLUSIVE_DAYS = 10
HARD_STOP_DAYS = 14  # ponytail: 5-6 graded nights never keep; don't stay pending forever
COST_RATIO = 1.15
REPAIR_DELTA_MIN = 60.0


@dataclass
class Night:
    date: str
    grade: float | None
    grader: str | None
    rubric_hash: str | None
    failed: bool
    cost_usd: float | None
    repair_minutes: float | None


@dataclass
class Baseline:
    grade_mean: float
    grade_sd: float
    failed_nights: int
    cost_mean: float | None
    repair_median: float | None
    grader: str
    rubric_hash: str
    dates: list[str]


@dataclass
class Verdict:
    outcome: Literal["pending", "keep", "revert", "inconclusive"]
    reason: str
    after: dict


def nights_from(grades: list[dict], review_index: list[dict], start: str, end: str,
                source_pref: str = "nightly") -> list[Night]:
    """One Night per calendar date start..end inclusive. Fails closed: a date missing
    from the index is failed; a date with no source_pref grade row is ungraded."""
    by_date: dict[str, dict] = {}
    for row in grades:
        if row.get("source") == source_pref and row.get("date"):
            by_date[row["date"]] = row  # last row wins
    index = {e["date"]: e for e in review_index if e.get("date")}
    nights = []
    day, last = date.fromisoformat(start), date.fromisoformat(end)
    while day <= last:
        d = day.isoformat()
        row, entry = by_date.get(d), index.get(d)
        metrics = (entry or {}).get("metrics") or {}
        level = ((entry or {}).get("summary") or {}).get("level")
        nights.append(Night(
            date=d,
            grade=row.get("grade") if row else None,
            grader=row.get("grader") if row else None,
            rubric_hash=row.get("rubric_hash") if row else None,
            failed=entry is None or level == "bad",
            cost_usd=metrics.get("cost_usd"),
            repair_minutes=metrics.get("repair_minutes"),
        ))
        day += timedelta(days=1)
    return nights


def build_baseline(nights: list[Night], effective_from: str) -> Baseline | None:
    """Last 7 nights strictly before effective_from; None if < 5 of them graded."""
    window = sorted((n for n in nights if n.date < effective_from),
                    key=lambda n: n.date)[-BASELINE_NIGHTS:]
    graded = [n for n in window if n.grade is not None and n.grader and n.rubric_hash]
    if len(graded) < BASELINE_MIN_GRADED:
        return None
    counts = Counter((n.grader, n.rubric_hash) for n in graded)
    latest = {}  # pair -> most recent date; ties on count go to the most recent pair
    for n in graded:
        latest[(n.grader, n.rubric_hash)] = n.date
    pair = max(counts, key=lambda k: (counts[k], latest[k]))
    same = [n.grade for n in graded if (n.grader, n.rubric_hash) == pair]
    if len(same) < BASELINE_MIN_GRADED:
        return None
    costs = [n.cost_usd for n in window if n.cost_usd is not None]
    repairs = [n.repair_minutes for n in window if n.repair_minutes is not None]
    return Baseline(
        grade_mean=statistics.mean(same),
        grade_sd=statistics.stdev(same) if len(same) > 1 else 0.0,
        failed_nights=sum(n.failed for n in window),
        cost_mean=statistics.mean(costs) if len(costs) >= 2 else None,
        repair_median=statistics.median(repairs) if len(repairs) >= 2 else None,
        grader=pair[0], rubric_hash=pair[1], dates=[n.date for n in window],
    )


def _run_health(baseline: Baseline, window: list[Night]) -> tuple[dict, str | None]:
    """Compare the first 7 after-nights to the baseline; returns (figures, trigger)."""
    figs: dict[str, Any] = {"health_nights": len(window)}
    failed = sum(n.failed for n in window)
    figs["failed_nights"] = failed
    costs = [n.cost_usd for n in window if n.cost_usd is not None]
    repairs = [n.repair_minutes for n in window if n.repair_minutes is not None]
    figs["cost_mean"] = statistics.mean(costs) if costs else None
    figs["repair_median"] = statistics.median(repairs) if repairs else None
    if failed > baseline.failed_nights:
        return figs, f"failed nights {failed} > baseline {baseline.failed_nights}"
    if len(costs) >= 2 and baseline.cost_mean is not None:
        if figs["cost_mean"] >= baseline.cost_mean * COST_RATIO:
            return figs, (f"mean cost {figs['cost_mean']:.2f} >= "
                          f"{COST_RATIO}x baseline {baseline.cost_mean:.2f}")
    if len(repairs) >= 2 and baseline.repair_median is not None:
        if figs["repair_median"] >= baseline.repair_median + REPAIR_DELTA_MIN:
            return figs, (f"median repair {figs['repair_median']:.0f} min >= baseline "
                          f"{baseline.repair_median:.0f} + {REPAIR_DELTA_MIN:.0f}")
    return figs, None


def evaluate(baseline: Baseline, after: list[Night], days_elapsed: int) -> Verdict:
    bar = baseline.grade_mean - max(baseline.grade_sd, GRADE_FLOOR_DROP)
    comparable = [n.grade for n in after if n.grade is not None
                  and n.grader == baseline.grader and n.rubric_hash == baseline.rubric_hash]
    streak = max_streak = 0
    for g in comparable:  # ungraded/incomparable nights never reach here
        streak = streak + 1 if g < bar else 0
        max_streak = max(max_streak, streak)
    info: dict[str, Any] = {
        "graded_count": len(comparable), "streak": streak, "bar": round(bar, 3),
        "grade_mean": statistics.mean(comparable) if comparable else None,
    }
    if max_streak >= STREAK_REVERT:
        return Verdict("revert", f"{STREAK_REVERT} consecutive episodes below {bar:.2f}", info)
    health_ok = False
    if len(after) >= HEALTH_NIGHTS or days_elapsed >= HEALTH_NIGHTS:
        figs, trigger = _run_health(baseline, after[:HEALTH_NIGHTS])
        info.update(figs)
        if trigger:
            return Verdict("revert", f"run health: {trigger}", info)
        health_ok = len(after) >= HEALTH_NIGHTS
    if len(comparable) >= KEEP_GRADED and health_ok:
        return Verdict("keep", f"{len(comparable)} graded episodes, no trigger", info)
    if days_elapsed >= HARD_STOP_DAYS or (
            days_elapsed >= INCONCLUSIVE_DAYS and len(comparable) < BASELINE_MIN_GRADED):
        return Verdict("inconclusive",
                       f"only {len(comparable)} comparable graded episodes after "
                       f"{days_elapsed} days", info)
    return Verdict("pending", f"{len(comparable)} graded episodes, day {days_elapsed}", info)


# --- Proposer and CLI ---------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
SIBLING_SPEND_URL = (
    "https://raw.githubusercontent.com/zirnhelt/super-rss-feed/main/evolution/spend_30d.json"
)
UNKNOWN_SIBLING_COST_USD = 15.0  # above the feed's ~$6-10/month so unknown errs toward blocking
UNKNOWN_PODCAST_COST_USD = 25.0  # own cost unknown: above the podcast's ~$21/month (feed uses the same)
SHADOW_DAYS = 7
PACIFIC = ZoneInfo("America/Vancouver")
# Haiku 5.5 list price, USD per million tokens
_PRICE_IN, _PRICE_OUT, _PRICE_CACHE_READ, _CACHE_WRITE_X = 0.10, 0.50, 0.01, 1.25

PROPOSER_SYSTEM = (
    "You tune one numeric setting of a daily podcast pipeline. You are given a list of legal "
    "moves, recent nightly grades (1-5) and run-health numbers, and recent ledger rows. Pick "
    "exactly one move from the list, copying tunable_id and new unchanged. State a one-sentence "
    "hypothesis, the metric you expect to move, and its direction. sibling_note is a finding "
    "that applies to the other repo's settings, or null. Prefer moves that have not been tried "
    "recently; never invent a value."
)


def _today() -> date:
    return datetime.now(PACIFIC).date()


def effective_from(merged_at: datetime) -> str:
    """Pacific calendar date after the merge (naive datetimes are UTC)."""
    if merged_at.tzinfo is None:
        merged_at = merged_at.replace(tzinfo=timezone.utc)
    return (merged_at.astimezone(PACIFIC).date() + timedelta(days=1)).isoformat()


def _get_path(doc: Any, path: list[str]) -> Any:
    for key in path:
        if not isinstance(doc, dict) or key not in doc:
            return MISSING
        doc = doc[key]
    return doc


def _nest(path: list[str], value: Any) -> dict:
    out: Any = value
    for key in reversed(path):
        out = {key: out}
    return out


def _projected_delta(t: dict, old: Any, new: Any, trailing: float) -> float:
    d = new - old
    cost_up = (d > 0 and t["cost_when_raised"] == "up") or (d < 0 and t["cost_when_raised"] == "down")
    return trailing * abs(d) / max(abs(old), 1) if cost_up else 0.0


def legal_moves(tunables: list[dict], current: dict[str, Any], events: list[dict],
                spend: Spend, today: date) -> list[dict]:
    """For each tunable, the values one max_step up and down that pass check_change."""
    moves: list[dict] = []
    for t in tunables:
        old = current.get(t["id"], MISSING)
        if old is MISSING or not _is_num(old):
            continue
        seen: set = set()
        for sign in (1, -1):
            new = old + sign * t["max_step"]
            new = int(new) if t["type"] == "int" else round(float(new), 6)
            if new == old or new in seen:
                continue
            seen.add(new)
            sp = Spend(spend.trailing_30d_usd, _projected_delta(t, old, new, spend.trailing_30d_usd))
            res = check_change(
                {t["file"]: (json.dumps(_nest(t["path"], old)), json.dumps(_nest(t["path"], new)))},
                [t], events, sp, today)
            if res.ok:
                moves.append({"tunable_id": t["id"], "old": old, "new": new,
                              "cost_up": res.cost_up, "projected_delta_usd": sp.projected_delta_usd})
    return moves


COST_MIN_ROWS = 7


def index_cost_30d(index: list[dict], today: date) -> float | None:
    """metrics.cost_usd over the last 30 days of a review index.

    A row without a cost is imputed at the mean of the rows that carry one (a $0 row
    would understate spend). None when fewer than 7 rows carry a cost or any cost is
    not a finite number: the caller then counts the unknown figure.
    """
    floor = (today - timedelta(days=30)).isoformat()
    rows = [e for e in index if isinstance(e, dict) and str(e.get("date", "")) > floor]
    costs: list[float] = []
    for e in rows:
        metrics = e.get("metrics")
        v = metrics.get("cost_usd") if isinstance(metrics, dict) else None
        if v is None:
            continue
        if not (_is_num(v) and math.isfinite(v)):
            return None
        costs.append(float(v))
    if len(costs) < COST_MIN_ROWS:
        return None
    return sum(costs) + statistics.mean(costs) * (len(rows) - len(costs))


def trailing_spend(review_index: list[dict], sibling_cost_30d: float | None,
                   today: date | None = None) -> float:
    """Podcast cost over the last 30 days plus the feed's (unknown podcast = $25, feed = $15)."""
    today = today or _today()
    own = index_cost_30d(review_index, today)
    return ((UNKNOWN_PODCAST_COST_USD if own is None else own)
            + (UNKNOWN_SIBLING_COST_USD if sibling_cost_30d is None else sibling_cost_30d))


def _object_schema(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props),
            "additionalProperties": False}


PROPOSER_SCHEMA = _object_schema({
    "tunable_id": {"type": "string"},
    "new": {"type": "number"},
    "hypothesis": {"type": "string"},
    "target_metric": {"type": "string"},
    "expected_direction": {"type": "string"},
    "sibling_note": {"type": ["string", "null"]},
})


def _log_usage(response: Any) -> None:
    u = getattr(response, "usage", None)
    if u is None:
        return
    inp = getattr(u, "input_tokens", 0) or 0
    out = getattr(u, "output_tokens", 0) or 0
    read = getattr(u, "cache_read_input_tokens", 0) or 0
    write = getattr(u, "cache_creation_input_tokens", 0) or 0
    usd = (inp * _PRICE_IN + out * _PRICE_OUT + read * _PRICE_CACHE_READ
           + write * _PRICE_IN * _CACHE_WRITE_X) / 1e6
    print(f"evolve proposer usage: in={inp} out={out} cache_read={read} "
          f"cache_write={write} ${usd:.5f}", file=sys.stderr)


def ask_proposer(moves: list[dict], nights: list[Night], ledger_tail: list[dict],
                 client: Any) -> dict | None:
    """One Haiku call. None unless the reply is exactly one of ``moves``."""
    if not moves:
        return None
    keys = ("change_id", "event", "tunable", "old", "new", "outcome", "reason")
    payload = {
        "legal_moves": [{k: m[k] for k in ("tunable_id", "old", "new")} for m in moves],
        "nights": [{"date": n.date, "grade": n.grade, "failed": n.failed,
                    "cost_usd": n.cost_usd, "repair_minutes": n.repair_minutes} for n in nights],
        "ledger_tail": [{k: r.get(k) for k in keys} for r in ledger_tail],
    }
    try:
        response = client.messages.create(
            model=HAIKU_MODEL,
            max_tokens=600,
            thinking=thinking_off(HAIKU_MODEL),
            output_config=json_output_config(PROPOSER_SCHEMA),
            system=[{"type": "text", "text": PROPOSER_SYSTEM,
                     "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": json.dumps(payload)}],
        )
        _log_usage(response)
        reply = json.loads(message_text(response))
    except Exception as exc:  # noqa: BLE001 - fail closed: no proposal
        print(f"evolve proposer failed: {exc}", file=sys.stderr)
        return None
    if not isinstance(reply, dict):
        return None
    for key in ("hypothesis", "target_metric", "expected_direction"):
        if not isinstance(reply.get(key), str) or not reply[key].strip():
            return None
    note = reply.get("sibling_note")
    if note is not None and not isinstance(note, str):
        return None
    new = reply.get("new")
    for m in moves:
        if m["tunable_id"] == reply.get("tunable_id") and _is_num(new) and new == m["new"]:
            return {**reply, "new": m["new"], "old": m["old"]}
    return None


# -- data loading ---------------------------------------------------------------

def _ledger_path(root: Path) -> Path:
    return root / "evolution" / "ledger.jsonl"


def _read_own_ledger(root: Path) -> list[dict]:
    p = _ledger_path(root)
    return read_ledger(p.read_text(encoding="utf-8")) if p.exists() else []


def _read_index(root: Path) -> list[dict]:
    p = root / "podcasts" / "reviews" / "index.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def _read_grades(root: Path) -> list[dict]:
    p = root / "evolution" / "grades.jsonl"
    return read_ledger(p.read_text(encoding="utf-8")) if p.exists() else []


def _sibling_cost() -> float | None:
    text = fetch_text(SIBLING_SPEND_URL)
    if not text:
        return None
    try:
        v = json.loads(text)["usd_30d"]
    except (ValueError, KeyError, TypeError):
        return None
    return float(v) if _is_num(v) and math.isfinite(v) else None


def _first_index_date(index: list[dict]) -> str | None:
    dates = [e["date"] for e in index if e.get("date")]
    return min(dates) if dates else None


def _baseline_for(root: Path, eff: str, end: str) -> Baseline | None:
    """Baseline from the 7 nights before ``eff``; never reaches before the index starts."""
    index = _read_index(root)
    first = _first_index_date(index)
    if first is None:
        return None
    last = min(date.fromisoformat(end), date.fromisoformat(eff) - timedelta(days=1)).isoformat()
    start = max(first, (date.fromisoformat(eff) - timedelta(days=BASELINE_NIGHTS + 3)).isoformat())
    if start > last:
        return None
    return build_baseline(nights_from(_read_grades(root), index, start, last), eff)


def _row_day(row: dict) -> str:
    try:
        at = datetime.fromisoformat(str(row["at"]))
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return at.astimezone(PACIFIC).date().isoformat()
    except (KeyError, ValueError):
        return ""


def _git(root: Path, *args: str, check: bool = True) -> str:
    res = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=check)
    return res.stdout


def _show(root: Path, ref: str, path: str) -> str | None:
    res = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=root, capture_output=True, text=True)
    return res.stdout if res.returncode == 0 else None


def _blocked(root: Path, today: date, reason: str, tunable: str | None = None) -> int:
    append_event(_ledger_path(root), {
        "change_id": f"blocked-{today.isoformat()}", "repo": "podcast", "event": "blocked",
        "tunable": tunable, "reason": reason})
    print(f"blocked: {reason}", file=sys.stderr)
    print("NONE")
    return 0


def _baseline_text(b: Baseline | None) -> str:
    if b is None:
        return "baseline unavailable"
    return (f"{b.dates[0]}..{b.dates[-1]}: grade mean {b.grade_mean:.2f} (sd {b.grade_sd:.2f}), "
            f"failed nights {b.failed_nights}, cost mean {b.cost_mean}, repair median {b.repair_median}")


def build_pr_body(pick: dict, t: dict, baseline: Baseline | None, mode: str,
                  cost_delta: float) -> str:
    drift = abs(pick["new"] - t["anchor"])
    return "\n".join([
        f"Hypothesis: {pick['hypothesis']}",
        f"Target metric: {pick['target_metric']} ({pick['expected_direction']})",
        f"Tunable: {t['id']}",
        f"Change: {pick['old']} -> {pick['new']}",
        f"Anchor: {t['anchor']}; drift used: {drift:g} of {t['max_drift']:g}",
        f"Baseline: {_baseline_text(baseline)}",
        f"Cost effect: projected +${cost_delta:.2f}/30d" if cost_delta else "Cost effect: none expected",
        f"EVOLUTION_MODE: {mode}",
    ])


def propose(mode: str, root: Path, client: Any, open_prs: int = 0,
            today: date | None = None) -> int:
    today = today or _today()
    # An uncommitted ledger row from an earlier step must survive: never touch a dirty tree.
    if _git(root, "status", "--porcelain", "--untracked-files=no").strip():
        return _blocked(root, today, "dirty tree")
    events = _read_own_ledger(root)
    held, why = lock_held(events, fetch_text(SIBLING_LEDGER_URL), open_prs)
    if held:
        return _blocked(root, today, f"lock held: {why}")
    index = _read_index(root)
    spend = Spend(trailing_spend(index, _sibling_cost(), today))
    tunables = load_tunables(root / "evolution" / "tunables.yaml")
    current: dict[str, Any] = {}
    for t in tunables:
        f = root / t["file"]
        if f.exists():
            v = _get_path(json.loads(f.read_text(encoding="utf-8")), t["path"])
            if v is not MISSING:
                current[t["id"]] = v
    moves = legal_moves(tunables, current, events, spend, today)
    if not moves:
        return _blocked(root, today, "no legal moves")
    first = _first_index_date(index)
    start = max(first, (today - timedelta(days=14)).isoformat()) if first else today.isoformat()
    yesterday = (today - timedelta(days=1)).isoformat()
    nights = nights_from(_read_grades(root), index, start, yesterday) if start <= yesterday else []
    pick = ask_proposer(moves, nights, events[-10:], client)
    if pick is None:
        return _blocked(root, today, "proposer returned no legal move")
    t = next(x for x in tunables if x["id"] == pick["tunable_id"])
    move = next(m for m in moves if m["tunable_id"] == t["id"] and m["new"] == pick["new"])
    held, why = lock_held(_read_own_ledger(root), fetch_text(SIBLING_LEDGER_URL), open_prs)
    if held:
        return _blocked(root, today, "lock taken during proposal")
    eff = (today + timedelta(days=1)).isoformat()
    baseline = _baseline_for(root, eff, yesterday)
    change_id = f"{t['id']}-{today.isoformat()}"
    branch = f"auto-tune/{change_id}"
    body = build_pr_body(pick, t, baseline, mode, move["projected_delta_usd"])
    cfg = root / t["file"]
    doc = json.loads(cfg.read_text(encoding="utf-8"))
    parent = doc
    for key in t["path"][:-1]:
        parent = parent[key]
    parent[t["path"][-1]] = pick["new"]
    orig = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if orig == "HEAD":
        orig = _git(root, "rev-parse", "HEAD").strip()
    try:
        _git(root, "checkout", "-b", branch)
        try:
            atomic_write_text(cfg, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
            _git(root, "add", t["file"])
            _git(root, "commit", "-m", f"auto-tune: {t['id']} {pick['old']} -> {pick['new']}",
                 "-m", body, "--", t["file"])
        except (subprocess.CalledProcessError, OSError):
            _git(root, "checkout", orig)
            _git(root, "checkout", orig, "--", t["file"])  # restore only the config file
            raise
        _git(root, "checkout", orig)
    except (subprocess.CalledProcessError, OSError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        return _blocked(root, today, f"branch failed: {detail.strip()[:200]}", t["id"])
    append_event(_ledger_path(root), {
        "change_id": change_id, "repo": "podcast", "event": "shadow" if mode == "shadow" else "proposed",
        "tunable": t["id"], "old": pick["old"], "new": pick["new"],
        "hypothesis": pick["hypothesis"], "target_metric": pick["target_metric"],
        "effective_from": eff, "baseline": asdict(baseline) if baseline else None,
        "reason": None if baseline else "baseline unavailable"})
    note = pick.get("sibling_note")
    if note and note.strip():
        p = root / "evolution" / "cross_repo.json"
        rows = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        rows.append({"date": today.isoformat(), "note": note.strip(), "evidence_change_id": change_id})
        atomic_write_text(p, json.dumps(rows, indent=2, ensure_ascii=False) + "\n")
    print(branch)
    return 0


def record_merge(root: Path, change_id: str, sha: str, merged_at: datetime,
                 today: date | None = None) -> int:
    today = today or _today()
    events = _read_own_ledger(root)
    prop = next((e for e in reversed(events)
                 if e.get("change_id") == change_id and e.get("event") == "proposed"), None)
    if prop is None:
        print(f"no proposed row for {change_id}", file=sys.stderr)
        return 1
    eff = effective_from(merged_at)
    baseline = _baseline_for(root, eff, (today - timedelta(days=1)).isoformat())
    append_event(_ledger_path(root), {
        "change_id": change_id, "repo": "podcast", "event": "merged", "tunable": prop.get("tunable"),
        "old": prop.get("old"), "new": prop.get("new"), "hypothesis": prop.get("hypothesis"),
        "target_metric": prop.get("target_metric"), "sha": sha, "effective_from": eff,
        "baseline": asdict(baseline) if baseline else None,
        "reason": None if baseline else "baseline unavailable"})
    print("OK")
    return 0


def _after_nights(root: Path, eff: str, yesterday: date) -> tuple[list[Night], int]:
    days = (yesterday - date.fromisoformat(eff)).days + 1
    if days <= 0:
        return [], days
    return nights_from(_read_grades(root), _read_index(root), eff, yesterday.isoformat()), days


def evaluate_cmd(mode: str, root: Path, today: date | None = None) -> int:
    today = today or _today()
    yesterday = today - timedelta(days=1)  # never today: its episode may not be graded yet
    ledger = _ledger_path(root)
    events = _read_own_ledger(root)
    last_line = "OK"
    live = live_change(events)
    if live is not None and live.get("event") in ("merged", "shadow"):
        cid, eff = live["change_id"], live.get("effective_from")
        base = live.get("baseline")
        if not eff or date.fromisoformat(eff) > yesterday:
            verdict = None
        elif not isinstance(base, dict):
            verdict = Verdict("inconclusive", "baseline unavailable", {})
            days = (yesterday - date.fromisoformat(eff)).days + 1
        else:
            after, days = _after_nights(root, eff, yesterday)
            verdict = evaluate(Baseline(**base), after, days)
        common = {"change_id": cid, "repo": "podcast", "tunable": live.get("tunable"),
                  "old": live.get("old"), "new": live.get("new"), "sha": live.get("sha"),
                  "effective_from": eff}
        if verdict is not None and live["event"] == "merged":
            if verdict.outcome in ("revert", "inconclusive"):
                append_event(ledger, {**common, "event": "reverted", "outcome": verdict.outcome,
                                      "reason": verdict.reason, "after": verdict.after})
                last_line = f"REVERT {cid} {live.get('sha')}"
            elif verdict.outcome == "keep":
                append_event(ledger, {**common, "event": "kept", "outcome": "keep",
                                      "reason": verdict.reason, "after": verdict.after})
            else:
                _evaluated_once(ledger, events, today, common, verdict)
        elif verdict is not None:  # shadow row
            if verdict.outcome != "pending" or days >= SHADOW_DAYS:
                would = {"keep": "would_keep", "pending": "would_pending"}.get(
                    verdict.outcome, "would_revert")
                append_event(ledger, {**common, "event": "shadow-closed", "outcome": would,
                                      "reason": verdict.reason, "after": verdict.after})
            else:
                _evaluated_once(ledger, events, today, common, verdict)
    if mode == "shadow":
        _noise_row(root, ledger, today)
    print(last_line)
    return 0


def _evaluated_once(ledger: Path, events: list[dict], today: date, common: dict,
                    verdict: Verdict) -> None:
    if any(e.get("change_id") == common["change_id"] and e.get("event") == "evaluated"
           and _row_day(e) == today.isoformat() for e in events):
        return
    noon = datetime(today.year, today.month, today.day, 12, tzinfo=PACIFIC).isoformat()
    append_event(ledger, {**common, "event": "evaluated", "outcome": verdict.outcome,
                          "reason": verdict.reason, "after": verdict.after, "at": noon})


def _noise_row(root: Path, ledger: Path, today: date) -> None:
    """False-revert measurement: judge the last 7 real nights as if a change went live then."""
    cid = f"noise-{today.isoformat()}"
    if any(e.get("change_id") == cid for e in _read_own_ledger(root)):
        return
    yesterday = today - timedelta(days=1)
    eff = (today - timedelta(days=SHADOW_DAYS)).isoformat()
    baseline = _baseline_for(root, eff, yesterday.isoformat())
    row: dict[str, Any] = {"change_id": cid, "repo": "podcast", "event": "evaluated",
                           "effective_from": eff,
                           "baseline": asdict(baseline) if baseline else None}
    if baseline is None:
        row.update(outcome="inconclusive", reason="baseline unavailable")
    else:
        after, days = _after_nights(root, eff, yesterday)
        v = evaluate(baseline, after, days)
        # Same labels as a shadow close: live mode reverts an inconclusive change too.
        outcome = {"keep": "would_keep", "pending": "would_pending"}.get(v.outcome, "would_revert")
        row.update(outcome=outcome, reason=v.reason, after=v.after)
    append_event(ledger, row)


def _changed_between(root: Path, base: str) -> dict[str, tuple[str | None, str | None]]:
    names = _git(root, "diff", "--name-only", f"{base}...HEAD").split()
    return {p: (_show(root, base, p), _show(root, "HEAD", p)) for p in names}


def check_cmd(root: Path, base: str, today: date | None = None) -> int:
    today = today or _today()
    try:
        changed = _changed_between(root, base)
        tunables = load_tunables(root / "evolution" / "tunables.yaml")
        events = _read_own_ledger(root)
        trailing = trailing_spend(_read_index(root), _sibling_cost(), today)
    except (subprocess.CalledProcessError, ValueError, OSError) as exc:
        print(f"check failed closed: {exc}")
        return 1
    res = check_change(changed, tunables, events, Spend(trailing), today)
    if res.cost_up and res.tunable_id:
        t = next(x for x in tunables if x["id"] == res.tunable_id)
        res = check_change(changed, tunables, events,
                           Spend(trailing, _projected_delta(t, res.old, res.new, trailing)), today)
    for r in res.reasons:
        print(r)
    if not res.ok:
        return 1
    print(f"ok: {res.tunable_id} {res.old} -> {res.new}")
    return 0


def check_revert_cmd(root: Path, change_id: str, base: str) -> int:
    try:
        events = _read_own_ledger(root)
        row = next((e for e in reversed(events)
                    if e.get("change_id") == change_id and e.get("event") == "merged"), None)
        recorded: dict[str, tuple[str | None, str | None]] = {}
        if row and row.get("sha"):
            sha = str(row["sha"])
            for p in _git(root, "diff", "--name-only", f"{sha}^", sha).split():
                recorded[p] = (_show(root, f"{sha}^", p), _show(root, sha, p))
        res = check_revert(_changed_between(root, base), recorded)
    except (subprocess.CalledProcessError, ValueError, OSError) as exc:
        print(f"check-revert failed closed: {exc}")
        return 1
    for r in res.reasons:
        print(r)
    return 0 if res.ok else 1


def summary_text(root: Path, days: int, today: date | None = None) -> str:
    """The weekly ledger summary as plain text (the Sunday episode review appends it)."""
    today = today or _today()
    floor = (today - timedelta(days=days)).isoformat()
    own = _read_own_ledger(root)
    sib_text = fetch_text(SIBLING_LEDGER_URL)
    lines = [f"# Evolution summary, last {days} days", ""]

    def rows_md(title: str, rows: list[dict]) -> None:
        lines.append(f"## {title}")
        recent = [r for r in rows if _row_day(r) >= floor]
        if not recent:
            lines.append("- no rows")
        for r in recent:
            lines.append(f"- {_row_day(r)} {r.get('change_id')} {r.get('event')} "
                         f"{r.get('outcome') or ''} {r.get('reason') or ''}".rstrip())
        lines.append("")

    rows_md("Podcast ledger", own)
    if sib_text is None:
        lines += ["## Feed ledger", "- unreachable", ""]
    else:
        try:
            rows_md("Feed ledger", read_ledger(sib_text))
        except ValueError:
            lines += ["## Feed ledger", "- unparseable", ""]
    live = live_change(own)
    lines += ["## Live change", f"- {live.get('change_id') if live else 'none'}", ""]
    noise = [r for r in own if str(r.get("change_id", "")).startswith("noise-")]
    lines += ["## Noise (false-revert measurement)",
              f"- would_revert: {sum(r.get('outcome') == 'would_revert' for r in noise)}",
              f"- would_keep: {sum(r.get('outcome') == 'would_keep' for r in noise)}",
              f"- would_pending: {sum(r.get('outcome') == 'would_pending' for r in noise)}",
              f"- inconclusive: {sum(r.get('outcome') == 'inconclusive' for r in noise)}"
              " (no baseline)", ""]
    spend = trailing_spend(_read_index(root), _sibling_cost(), today)
    lines += ["## Spend",
              f"- trailing 30d, both repos: ${spend:.2f} vs target ${SPEND_TARGET_USD:.0f} "
              f"and cap ${SPEND_CAP_USD:.0f}"]
    return "\n".join(lines)


def summary_cmd(root: Path, days: int, today: date | None = None) -> int:
    print(summary_text(root, days, today))
    return 0


def _make_client() -> Any:
    import anthropic  # lazy: only propose needs it
    return anthropic.Anthropic()


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    root = Path(root) if root else ROOT
    ap = argparse.ArgumentParser(prog="evolution.evolve")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose")
    p.add_argument("--mode", choices=("shadow", "live"), required=True)
    p.add_argument("--open-prs", type=int, default=0)
    p = sub.add_parser("check")
    p.add_argument("--base", required=True)
    p = sub.add_parser("check-revert")
    p.add_argument("--change-id", required=True)
    p.add_argument("--base", default="origin/main")
    p = sub.add_parser("record-merge")
    p.add_argument("--change-id", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--merged-at", required=True)
    p = sub.add_parser("evaluate")
    p.add_argument("--mode", choices=("shadow", "live"), required=True)
    p = sub.add_parser("summary")
    p.add_argument("--days", type=int, default=7)
    a = ap.parse_args(argv)
    if a.cmd == "propose":
        return propose(a.mode, root, _make_client(), a.open_prs)
    if a.cmd == "check":
        return check_cmd(root, a.base)
    if a.cmd == "check-revert":
        return check_revert_cmd(root, a.change_id, a.base)
    if a.cmd == "record-merge":
        return record_merge(root, a.change_id, a.sha, datetime.fromisoformat(a.merged_at.replace("Z", "+00:00")))
    if a.cmd == "evaluate":
        return evaluate_cmd(a.mode, root)
    return summary_cmd(root, a.days)


if __name__ == "__main__":
    sys.exit(main())
