"""Evolution policy: the envelope an auto-tuner's config PR must stay inside.

``check_change`` is the gate. It fails closed: any doubt appends a reason and the
result is not ok.
"""
from __future__ import annotations

import fnmatch
import json
import math
import urllib.error
import statistics
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import yaml

from config_loader import atomic_write_text

TUNABLES_FILE = Path(__file__).resolve().parent / "tunables.yaml"

MISSING: object = object()

_REQUIRED = ("id", "file", "path", "type", "min", "max", "max_step", "max_drift",
             "anchor", "direction", "cost_when_raised")
_NUMERIC = ("min", "max", "max_step", "max_drift", "anchor")
_TYPES = ("int", "float")
_DIRECTIONS = ("both", "up_only", "down_only")
_COSTS = ("up", "down", "none")
_EPS = 1e-9

SPEND_TARGET_USD = 25.0
SPEND_CAP_USD = 35.0
RETRY_BLOCK_DAYS = 14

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


def check_change(
    changed: dict[str, tuple[str | None, str | None]],
    tunables: list[dict],
    events: list[dict],
    spend: Spend,
    today: date,
) -> CheckResult:
    reasons: list[str] = []
    by_loc = {(t["file"], tuple(t["path"])): t for t in tunables}
    files = {t["file"] for t in tunables}
    hits: dict[str, tuple[dict, Any, Any]] = {}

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
