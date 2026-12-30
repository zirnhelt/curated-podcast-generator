#!/usr/bin/env python3
"""Evolution policy: bounded auto-tuning with measurement and automatic rollback.

The same file lives in super-rss-feed and curated-podcast-generator (keep the two
copies identical; `__version__` is pinned in each repo's tests). Data lives in
`evolution/`: `tunables.yaml` (the envelope, producer-owned), `ledger.jsonl`
(every change and its outcome) and `health.jsonl` (one run-health row a day).

Why this shape: the calibration agent already proposes bounded changes, but it
committed up to six a week straight to main and never checked the result. This
module puts one change at a time (across both repos, for grade-measured changes)
through a PR, proves CI green on the exact head, measures it against a 7-day
baseline and reverts it when the grade or run health regresses. In `shadow`
mode every step runs except the merge and the revert, which become ledger rows.

Spec: docs/superpowers/specs/2026-12-04-evolution-policy-design.md (super-rss-feed).

    python evolution_policy.py propose --branch auto-tune/2026-12-05-x --hypothesis "…" --metric grade
    python evolution_policy.py evaluate
    python evolution_policy.py summary --days 7
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import yaml

__version__ = "1.0.6"

ROOT = Path(__file__).resolve().parent
EVOLUTION_DIR = ROOT / "evolution"
ENVELOPE_PATH = EVOLUTION_DIR / "tunables.yaml"
LEDGER_PATH = EVOLUTION_DIR / "ledger.jsonl"
HEALTH_PATH = EVOLUTION_DIR / "health.jsonl"
CALIBRATION_BOUNDS_PATH = ROOT / "config" / "calibration_bounds.json"

TOLERANCE = 1e-9


# ── Envelope ─────────────────────────────────────────────────────────────────

def _tighten_from_calibration(knobs: dict[str, dict]) -> None:
    """Where calibration_bounds.json also lists a knob, the stricter limit wins."""
    if not CALIBRATION_BOUNDS_PATH.exists():
        return
    try:
        bounds = json.loads(CALIBRATION_BOUNDS_PATH.read_text()).get("knobs", {})
    except (json.JSONDecodeError, OSError):
        return
    for name, cb in bounds.items():
        knob = knobs.get(name)
        if not knob or knob.get("proposal_only"):
            continue
        knob["min"] = max(knob["min"], cb.get("min", knob["min"]))
        knob["max"] = min(knob["max"], cb.get("max", knob["max"]))
        knob["max_step"] = min(knob["max_step"], cb.get("max_step", knob["max_step"]))


def load_envelope(path: Path = ENVELOPE_PATH) -> dict:
    """The envelope with defaults filled in. Missing or unreadable means nothing is tunable."""
    raw = yaml.safe_load(Path(path).read_text()) or {}
    env = {
        "mode": raw.get("mode", "shadow"),
        "repo": raw.get("repo", ""),
        "peer_repo": raw.get("peer_repo", ""),
        "peer_ledger_url": raw.get("peer_ledger_url", ""),
        "spend_cap_usd": float(raw.get("spend_cap_usd", 0)),
        "measurement_days": int(raw.get("measurement_days", 7)),
        "retry_block_days": int(raw.get("retry_block_days", 14)),
        "forbidden_paths": list(raw.get("forbidden_paths") or []),
        "allowed_paths": list(raw.get("allowed_paths") or []),
        # Where the evaluator and the signal proposer read. Dropped here until 1.0.1:
        # the podcast's evaluator fell back to the curator's workflow and 404'd.
        "health_workflow": str(raw.get("health_workflow") or ""),
        "cost_source": str(raw.get("cost_source") or ""),
        # With cost_source "billed", where the plain estimate comes from (1.0.5).
        "estimate_source": str(raw.get("estimate_source") or ""),
        "grades_source": str(raw.get("grades_source") or ""),
        "signals_index": str(raw.get("signals_index") or ""),
        "knobs": {},
        "groups": {},
    }
    for name, spec in (raw.get("knobs") or {}).items():
        knob = dict(spec)
        knob.setdefault("proposal_only", False)
        knob.setdefault("cost_bearing", False)
        knob.setdefault("cost_per_unit_usd_month", None)
        knob.setdefault("signal", "both")
        if not knob["proposal_only"]:
            knob.setdefault("drift_budget", 2 * knob["max_step"])
            if not _finite(knob.get("baseline")):   # step, drift and cost all measure from it
                # refused per knob, not raised: the evaluator loads this too, and must still roll back
                knob["config_error"] = f"knob {name} has no finite baseline"
        env["knobs"][name] = knob
    for name, spec in (raw.get("groups") or {}).items():
        group = dict(spec)
        group.setdefault("floors", {})
        group.setdefault("signal", "both")
        group.setdefault("drift_budget", 2 * group["max_step"])
        env["groups"][name] = group
    _tighten_from_calibration(env["knobs"])
    return env


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


MAX_MAGNITUDE = 1e15   # far past any knob or cost; bigger values overflow sums and float maths


def _finite(value: Any) -> bool:
    """A real number of sane size. NaN and inf slip past every `<`/`>` bound, and a huge
    int overflows sums and math.isfinite, so all three read as not finite."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and abs(value) < MAX_MAGNITUDE
    except OverflowError:
        return False


def check_knob(knob: dict, old: float, new: float) -> list[str]:
    """Violations of one knob's bounds, step and drift budget; empty means in bounds."""
    if knob.get("proposal_only"):
        return ["proposal_only knob"]
    if knob.get("config_error"):
        return [knob["config_error"]]
    out: list[str] = []
    if not isinstance(new, (int, float)) or isinstance(new, bool):
        return [f"not a number: {new!r}"]
    if knob.get("type") == "int" and not _is_int(new):
        return [f"expected int, got {new!r}"]
    if not _finite(new):
        return [f"not a finite number: {new!r}"]
    if new < knob["min"] - TOLERANCE:
        out.append(f"{new} below min {knob['min']}")
    if new > knob["max"] + TOLERANCE:
        out.append(f"{new} above max {knob['max']}")
    if not _finite(old):   # after the baseline fallback: no step to measure, so refuse
        out.append(f"old value not a finite number: {old!r}")
    elif abs(new - old) > knob["max_step"] + TOLERANCE:
        out.append(f"step {abs(new - old):g} exceeds max_step {knob['max_step']}")
    baseline = knob.get("baseline")
    if isinstance(baseline, (int, float)) and abs(new - baseline) > knob["drift_budget"] + TOLERANCE:
        out.append(f"drift {abs(new - baseline):g} from baseline {baseline} exceeds drift_budget {knob['drift_budget']}")
    return out


def check_group(group: dict, old: dict[str, float], new: dict[str, float]) -> list[str]:
    """Violations for a weight profile: members' bounds, steps, drift, floors and sum."""
    out: list[str] = []
    members = group["members"]
    if set(new) != set(members):
        return [f"members changed: {sorted(set(new) ^ set(members))}"]
    for name, spec in members.items():
        value = new[name]
        if not _finite(value):
            out.append(f"{name} not a finite number: {value!r}")
            continue
        if value < spec["min"] - TOLERANCE or value > spec["max"] + TOLERANCE:
            out.append(f"{name}={value} outside [{spec['min']}, {spec['max']}]")
        prev = old.get(name, value)
        if not _finite(prev):
            out.append(f"{name} old value not a finite number: {prev!r}")
        elif abs(value - prev) > group["max_step"] + TOLERANCE:
            out.append(f"{name} step {abs(value - prev):g} exceeds max_step {group['max_step']}")
        if abs(value - spec["baseline"]) > group["drift_budget"] + TOLERANCE:
            out.append(f"{name} drift from baseline {spec['baseline']} exceeds drift_budget {group['drift_budget']}")
        floor = group["floors"].get(name)
        if floor is not None and value < floor - TOLERANCE:
            out.append(f"{name}={value} below floor {floor}")
    total = sum(v for v in new.values() if _finite(v))
    if not math.isclose(total, group.get("sum", 1.0), abs_tol=1e-6):
        out.append(f"members sum to {total:g}, not {group.get('sum', 1.0)}")
    return out


# ── Hard-stop validator: the diff is the authority ───────────────────────────

def json_changes(old_doc: Any, new_doc: Any, prefix: Optional[list[str]] = None) -> list[tuple[list[str], Any, Any]]:
    """Leaf-level differences between two JSON documents: (path, old, new); None = absent."""
    prefix = prefix or []
    if isinstance(old_doc, dict) and isinstance(new_doc, dict):
        out: list[tuple[list[str], Any, Any]] = []
        for key in sorted(set(old_doc) | set(new_doc), key=str):
            out += json_changes(old_doc.get(key), new_doc.get(key), prefix + [str(key)])
        return out
    if isinstance(old_doc, dict) and new_doc is None:
        return [c for c in json_changes(old_doc, {}, prefix)]
    if old_doc is None and isinstance(new_doc, dict):
        return [c for c in json_changes({}, new_doc, prefix)]
    # The type counts too, inside lists as well: 2 -> 2.0 and [1] -> [1.0] are changes
    # (an int knob must reject them), not no-ops. Canonical JSON text keeps the types.
    same = _canonical(old_doc) == _canonical(new_doc)
    return [] if same else [(prefix, old_doc, new_doc)]


def _canonical(doc: Any) -> str:
    return json.dumps(doc, sort_keys=True, default=repr)


class _Refused:
    """One side of a changed .json file that cannot be judged (branch_diff): the reason."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def __repr__(self) -> str:
        return f"<{self.reason}>"


UNPARSEABLE = _Refused("not valid JSON")


class _Absent:
    """One side of a changed .json file that does not exist at that ref (branch_diff)."""

    def __repr__(self) -> str:
        return "<absent>"


ABSENT = _Absent()


def _matches_any(path: str, patterns: list[str]) -> bool:
    from fnmatch import fnmatch
    return any(fnmatch(path, p) for p in patterns)


def _get_path(doc: Any, path: list[str]) -> Any:
    for part in path:
        if not isinstance(doc, dict) or part not in doc:
            return None
        doc = doc[part]
    return doc


def validate_change(env: dict, changed_files: list[str], file_docs: dict[str, tuple[Any, Any]],
                    projected_monthly_usd: Optional[float]) -> dict:
    """Is this change auto-mergeable? Anything doubtful makes it a proposal.

    `file_docs` maps each changed JSON file to (old, new) parsed content. Returns
    {auto_ok, knob, old, new, signal, reasons}.
    """
    reasons: list[str] = []
    touched: dict[str, tuple[Any, Any]] = {}   # knob/group name -> (old, new)
    proposal_only_files = {k["file"]: n for n, k in env["knobs"].items() if k.get("proposal_only")}

    if not changed_files:
        reasons.append("no change")
    for path in changed_files:
        if path == NON_UTF8_PATH:
            reasons.append("a changed path is not UTF-8")
        elif _matches_any(path, env["forbidden_paths"]):
            reasons.append(f"forbidden path: {path}")
        elif path in proposal_only_files:
            reasons.append(f"proposal_only knob: {proposal_only_files[path]}")
        elif path not in file_docs:
            reasons.append(f"file not in the envelope: {path}")

    for path, (old_doc, new_doc) in file_docs.items():
        if _matches_any(path, env["forbidden_paths"]):
            continue
        refused = [d.reason for d in (old_doc, new_doc) if isinstance(d, _Refused)]
        if refused:
            reasons += [f"{r}: {path}" for r in dict.fromkeys(refused)]
            continue
        if old_doc is ABSENT or new_doc is ABSENT:
            if path not in envelope_files(env):   # a {} file appearing or going rides no knob
                reasons.append(f"JSON file added or removed outside the envelope: {path}")
                continue
            old_doc, new_doc = ({} if d is ABSENT else d for d in (old_doc, new_doc))
        try:
            changes = json_changes(old_doc, new_doc)
        except RecursionError:   # parses, but too deep to walk: never a crash, never auto
            reasons.append(f"JSON too deeply nested to compare: {path}")
            continue
        for key_path, old, new in changes:
            name = _owner(env, path, key_path)
            if name is None:
                reasons.append(f"key not in the envelope: {path}:{'.'.join(key_path)}")
                continue
            if name in env["groups"]:
                gpath = env["groups"][name]["path"]
                touched[name] = (_get_path(old_doc, gpath) or {}, _get_path(new_doc, gpath) or {})
            else:
                knob = env["knobs"][name]
                touched[name] = (knob.get("baseline") if old is None else old, new)

    if changed_files and not touched and not reasons:
        reasons.append("no tunable changed")   # a reformat or a key reorder: nothing moved
    if len(touched) > 1:
        reasons.append(f"more than one envelope entry changed: {sorted(touched)}")

    knob_name = old_value = new_value = signal = None
    if len(touched) == 1:
        knob_name, (old_value, new_value) = next(iter(touched.items()))
        if knob_name in env["groups"]:
            group = env["groups"][knob_name]
            signal = group["signal"]
            reasons += check_group(group, old_value, new_value)
        else:
            knob = env["knobs"][knob_name]
            signal = knob["signal"]
            reasons += check_knob(knob, old_value, new_value)
            reasons += _cost_reasons(env, knob, old_value, new_value, projected_monthly_usd)
        if old_value == new_value:   # 300 -> 300.0: the value did not move
            reasons.append(f"no change: {knob_name} keeps {old_value}")

    return {"auto_ok": not reasons, "knob": knob_name, "old": old_value, "new": new_value,
            "signal": signal, "reasons": reasons}


def _owner(env: dict, path: str, key_path: list[str]) -> Optional[str]:
    """The knob or group that owns a changed key, or None when the key is unlisted."""
    for name, knob in env["knobs"].items():
        if knob.get("file") == path and list(knob.get("path") or []) == key_path:
            return name
    for name, group in env["groups"].items():
        gpath = list(group["path"])
        if group["file"] == path and key_path[:len(gpath)] == gpath and len(key_path) == len(gpath) + 1 \
                and key_path[-1] in group["members"]:
            return name
    return None


def _cost_reasons(env: dict, knob: dict, old: Any, new: Any, projected: Optional[float]) -> list[str]:
    """Hard stop 3: a cost-raising change that would or might break the monthly cap."""
    if not knob.get("cost_bearing"):
        return []
    per_unit = knob.get("cost_per_unit_usd_month")
    if per_unit is None:
        return ["cost-bearing knob has no cost estimate"]
    if not _finite(old) or not _finite(new):
        return []   # check_knob has already rejected the value
    delta = per_unit * (new - old)
    if delta <= 0:
        return []
    if projected is None or not _finite(projected) or projected < 0:
        return ["cost-bearing change with no spend projection"]
    if projected + delta > env["spend_cap_usd"] + TOLERANCE:
        return [f"projected ${projected + delta:.2f}/month exceeds the ${env['spend_cap_usd']:g} cap"]
    return []


# ── Ledger, lock, retry block ────────────────────────────────────────────────
# The ledger is append-only: a change is re-appended under the same id each time
# its status moves (measuring → closed), so the file keeps the whole story and
# `current_entries` reads the latest row per id. Every proposal gets a fresh id
# (`new_entry_id`): a re-run's `skipped` row must never land on a live change's id.

GRADE_SIGNALS = ("grade", "both")
# The lock fails closed: only these statuses free it, and only on rows with an id.
# Everything else holds: "measuring", "stuck" (a revert that failed; the change may
# still be live until the producer clears it), and any status nobody planned for.
CLOSED_STATUSES = ("closed",)
# `evaluate` finished but a change is stuck: the workflow still publishes the night's
# rows and stays red. A crash exits 1 and publishes nothing.
EXIT_STUCK = 3


def _atomic_write_text(path: Path, text: str) -> None:
    """Write via a temp file and rename (both repos' helpers do the same)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_ledger(path: Path = LEDGER_PATH) -> list[dict]:
    """Every row, oldest first; unreadable lines are skipped, a missing file is empty."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def append_entry(entry: dict, path: Path = LEDGER_PATH) -> None:
    """Append one row (read and rewrite whole, atomically: CI commits what is on disk)."""
    path = Path(path)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    _atomic_write_text(path, existing + json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")


def current_entries(rows: list[dict]) -> list[dict]:
    """The latest row per id, in first-seen order. Id-less rows never collapse, and a
    row that frees the lock replaces a holding one only as a decision (`decided_at`):
    a stray `skipped` row under a live change's id (pre-1.0.3 ids) cannot free it."""
    latest: dict[str, dict] = {}
    for i, row in enumerate(rows):
        key = str(row["id"]) if row.get("id") else f"\0row{i}"
        prev = latest.get(key)
        if prev is not None and _holds(prev) and not _holds(row) and not row.get("decided_at"):
            continue
        latest[key] = row
    return list(latest.values())


def new_entry_id(rows: list[dict], today: date, name: str) -> str:
    """`date:name:n`, unused in this ledger (a second run the same day gets n+1)."""
    taken = {str(r.get("id")) for r in rows}
    n = 1
    while f"{today.isoformat()}:{name}:{n}" in taken:
        n += 1
    return f"{today.isoformat()}:{name}:{n}"


def _holds(entry: dict, peer: bool = False) -> bool:
    """Fail closed: a row without an id, or with a status not known to be closed, holds.
    A peer row holds grade changes unless it says it is run-health only."""
    if not entry.get("id"):
        return True
    if entry.get("status") in CLOSED_STATUSES:
        return False
    return not peer or entry.get("signal") != "run_health"


def fetch_peer_ledger(url: str, timeout: float = 10) -> Optional[list[dict]]:
    """The other repo's ledger, or None on any failure (the caller treats None as locked)."""
    if not url:
        return None
    try:
        cafile = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE") or None
        ctx = ssl.create_default_context(cafile=cafile)
        with urllib.request.urlopen(url, timeout=timeout, context=ctx) as resp:
            text = resp.read().decode("utf-8")
    except Exception:  # noqa: BLE001 -- network, 404, TLS: all mean "can't tell"
        return None
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            return None   # a half-served file is not evidence the lock is free
        if isinstance(row, dict):
            rows.append(row)
    return rows


def lock_holder(own: list[dict], peer: Optional[list[dict]], signal: str) -> Optional[dict]:
    """The entry that blocks a new change with this signal, or None when free.

    One change at a time per repo, whatever its signal. Grade-measured changes are
    also one at a time across both repos, because the episode grade depends on both.
    An unreachable peer ledger blocks grade-measured changes.
    """
    for entry in current_entries(own):
        if _holds(entry):
            return entry
    if signal not in GRADE_SIGNALS:
        return None
    if peer is None:
        return {"id": "peer-unreachable", "reason": "peer ledger could not be read"}
    for entry in current_entries(peer):
        if _holds(entry, peer=True):
            return entry
    return None


def retry_blocked(ledger: list[dict], knob: str, direction: int, today: date) -> Optional[date]:
    """The date a reverted knob+direction may be tried again, if that is still ahead."""
    until: Optional[date] = None
    for entry in current_entries(ledger):
        if entry.get("knob") != knob or entry.get("direction") != direction:
            continue
        if entry.get("outcome") not in ("reverted", "would_revert") or not entry.get("blocked_until"):
            continue
        blocked = date.fromisoformat(entry["blocked_until"])
        if blocked > today and (until is None or blocked > until):
            until = blocked
    return until


# ── Evaluator ────────────────────────────────────────────────────────────────
# Grades are {date, overall, grader_version}; health rows are {date, failed, repair_minutes,
# cost_per_episode}. Thresholds are the spec's (design §5).

GRADE_FLOOR_DROP = 0.3          # points on the 1-5 scale
GRADE_SD_MULTIPLE = 2.0
CONSECUTIVE = 3
REPAIR_MULTIPLE = 2.0
COST_MULTIPLE = 1.15
MAX_EXTENSION_DAYS = 3          # a sparse window may run to 7 + 3 days


def _day(row: dict) -> date:
    return date.fromisoformat(str(row["date"])[:10])


def baseline_window(series: list[dict], merged_at: date, excluded: set[date], days: int = 7) -> list[dict]:
    """The `days` before the merge day, minus days inside another change's window."""
    start = merged_at - timedelta(days=days)
    return [r for r in series if start <= _day(r) < merged_at and _day(r) not in excluded]


GRADER_SERIES_DEFAULT = "1"   # rows written before grades.jsonl carried grader_version


def grade_series(row: dict) -> str:
    """The grader version a grade row was scored under; a row without one is series 1."""
    v = row.get("grader_version")
    return GRADER_SERIES_DEFAULT if v in (None, "") or isinstance(v, bool) else str(v)


def same_series(grades: list[dict], merged_at: date, today: date) -> list[dict]:
    """Only the rows of one grader series, so a rubric or input change never reads as a
    quality jump or drop. The series is the newest graded row's after the merge (else the
    newest before it); a baseline with none of that series leaves the change inconclusive."""
    after = [r for r in grades if merged_at < _day(r) <= today]
    pool = after or [r for r in grades if _day(r) <= merged_at]
    if not pool:
        return grades
    current = grade_series(max(pool, key=_day))
    return [r for r in grades if grade_series(r) == current]


def _mean(values: list[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


def _median(values: list[float]) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def grade_regressed(baseline: list[dict], after: list[dict], grader_sd: float) -> Optional[str]:
    """Any 3 consecutive graded episodes averaging more than the threshold below reference.

    Each episode's reference is the baseline episode on the same weekday when one
    exists (themes rotate by weekday), else the baseline mean.
    """
    base_mean = _mean([r["overall"] for r in baseline if isinstance(r.get("overall"), (int, float))])
    if base_mean is None:
        return None
    by_weekday = {_day(r).weekday(): r["overall"] for r in baseline if isinstance(r.get("overall"), (int, float))}
    graded = sorted((r for r in after if isinstance(r.get("overall"), (int, float))), key=_day)
    threshold = max(GRADE_FLOOR_DROP, GRADE_SD_MULTIPLE * grader_sd)
    deficits = [by_weekday.get(_day(r).weekday(), base_mean) - r["overall"] for r in graded]
    for i in range(len(deficits) - CONSECUTIVE + 1):
        run = deficits[i:i + CONSECUTIVE]
        if sum(run) / CONSECUTIVE > threshold + TOLERANCE:
            dates = ", ".join(_day(r).isoformat() for r in graded[i:i + CONSECUTIVE])
            return (f"grade fell {sum(run) / CONSECUTIVE:.2f} below baseline over {dates} "
                    f"(threshold {threshold:.2f})")
    return None


def health_regressed(baseline: list[dict], after: list[dict]) -> Optional[str]:
    """A new failed day, repair time over 2x baseline, or 3-day cost over 1.15x baseline."""
    base_failed = sum(1 for r in baseline if r.get("failed"))
    after_failed = [r for r in after if r.get("failed")]
    if after_failed and base_failed == 0:
        return f"failed run on {_day(after_failed[0]).isoformat()}; the baseline week had none"
    if after_failed and len(after) >= CONSECUTIVE and baseline \
            and len(after_failed) / len(after) > base_failed / len(baseline) + TOLERANCE:
        return f"failure rate {len(after_failed)}/{len(after)} above baseline {base_failed}/{len(baseline)}"
    base_repair = _median([r["repair_minutes"] for r in baseline if isinstance(r.get("repair_minutes"), (int, float))])
    after_repair = _median([r["repair_minutes"] for r in after if isinstance(r.get("repair_minutes"), (int, float))])
    if base_repair and after_repair is not None and after_repair > REPAIR_MULTIPLE * base_repair + TOLERANCE:
        return f"median repair {after_repair:g} min, over {REPAIR_MULTIPLE:g}x baseline {base_repair:g}"
    costed = [r for r in baseline + after if isinstance(r.get("cost_per_episode"), (int, float))]
    bases = {r.get("cost_basis") or "estimate" for r in costed}
    if {"billed", "estimate"} <= bases:
        return None   # a window that mixes billed with plain estimates is not judged on cost
    base_cost = _mean([r["cost_per_episode"] for r in baseline if isinstance(r.get("cost_per_episode"), (int, float))])
    costs = [r for r in sorted(after, key=_day) if isinstance(r.get("cost_per_episode"), (int, float))]
    if base_cost and len(costs) >= CONSECUTIVE:
        for i in range(len(costs) - CONSECUTIVE + 1):
            window = _mean([r["cost_per_episode"] for r in costs[i:i + CONSECUTIVE]])
            if window > COST_MULTIPLE * base_cost + TOLERANCE:
                return f"3-day cost per episode {window:.3f}, over {COST_MULTIPLE:g}x baseline {base_cost:.3f}"
    return None


def decide(entry: dict, grades: list[dict], health: list[dict], grader_sd: float, today: date,
           confounders: list[dict], excluded: Optional[set[date]] = None, days: int = 7) -> tuple[str, str]:
    """continue | revert | kept | inconclusive, with the reason.

    A regression reverts even with confounders present (reverting a doubtful change
    is safe); a clean window with an envelope-touching confounder is inconclusive.
    """
    merged = date.fromisoformat(str(entry["merged_at"])[:10])
    excluded = excluded or set()
    grades = same_series(grades, merged, today)
    signal = entry.get("signal", "both")
    use_grade = signal in GRADE_SIGNALS
    use_health = signal in ("run_health", "both")

    elapsed = (today - merged).days
    graded_days = {_day(r) for r in grades if merged < _day(r) <= today}
    missing = max(0, min(elapsed, days) - len([d for d in graded_days if d <= merged + timedelta(days=days)]))
    window = days + (min(missing, MAX_EXTENSION_DAYS) if use_grade else 0)
    end = merged + timedelta(days=window)

    def after(series: list[dict]) -> list[dict]:
        return [r for r in series if merged < _day(r) <= min(today, end)]

    if use_grade:
        reason = grade_regressed(baseline_window(grades, merged, excluded, days), after(grades), grader_sd)
        if reason:
            return "revert", reason
    if use_health:
        reason = health_regressed(baseline_window(health, merged, excluded, days), after(health))
        if reason:
            return "revert", reason

    if today < end:
        return "continue", f"day {elapsed} of {window}"
    if use_grade and len(after(grades)) < CONSECUTIVE:
        return "inconclusive", f"only {len(after(grades))} graded episodes in the window"
    if use_grade and not any(isinstance(r.get("overall"), (int, float))
                             for r in baseline_window(grades, merged, excluded, days)):
        return "inconclusive", "no graded episode in the baseline week to compare against"
    envelope_conf = [c for c in confounders if c.get("envelope")]
    if envelope_conf:
        return "inconclusive", "another change touched the envelope: " + ", ".join(c.get("sha", "?")[:7] for c in envelope_conf)
    return "kept", f"no regression over {window} days"


def backtest(change_history: list[dict], health: list[dict]) -> list[dict]:
    """Replay past calibration changes against the run-health history (no grades existed)."""
    if not health:
        return []
    today = max(_day(r) for r in health)
    out = []
    for change in change_history:
        entry = {"id": f"backtest:{change.get('run_date')}:{change.get('knob')}",
                 "merged_at": change["run_date"], "signal": "run_health"}
        verdict, reason = decide(entry, [], health, 0.0, today, [])
        outcome = {"revert": "reverted", "continue": "measuring"}.get(verdict, verdict)
        out.append({"knob": change.get("knob"), "run_date": change["run_date"],
                    "old": change.get("old_value"), "new": change.get("new_value"),
                    "outcome": outcome, "reason": reason})
    return out


# ── GitHub and git ───────────────────────────────────────────────────────────

API = "https://api.github.com/"
MERGEABLE_LABELS = {"auto-tune", "auto-tune-revert"}
LABELS = {"auto-tune": "0e8a16", "auto-tune-revert": "d93f0b", "auto-tune-proposal": "fbca04",
          "cross-repo-proposal": "5319e7"}
CI_TIMEOUT_S = 1500
CI_POLL_S = 30
_sleep = time.sleep


class GhError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status


class GitError(Exception):
    pass


def gh(method: str, path: str, body: Optional[dict] = None) -> Any:
    """One GitHub REST call with the workflow's token. Raises GhError on HTTP errors."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json"})
    cafile = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE") or None
    try:
        with urllib.request.urlopen(req, timeout=15, context=ssl.create_default_context(cafile=cafile)) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise GhError(exc.code, exc.read().decode("utf-8", "replace")[:300]) from exc
    return json.loads(raw) if raw else {}


def git(*args: str) -> str:
    """Run git in the repo root; raise GitError with stderr on failure."""
    # Bytes, decoded strictly: text=True folds "\r" into "\n", so a filename with a
    # carriage return would read as a different file. Non-UTF-8 raises UnicodeDecodeError.
    proc = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    if proc.returncode:
        err = proc.stderr or proc.stdout
        raise GitError(err.decode(errors="replace").strip()[:500])
    return proc.stdout.decode()


def ensure_labels(repo: str) -> None:
    for name, color in LABELS.items():
        try:
            gh("POST", f"repos/{repo}/labels", {"name": name, "color": color})
        except GhError as exc:
            if exc.status != 422:   # 422 = already exists
                raise


def open_pr(repo: str, branch: str, title: str, body: str, label: str, draft: bool = False) -> int:
    pr = gh("POST", f"repos/{repo}/pulls", {"title": title, "head": branch, "base": "main",
                                             "body": body, "draft": draft})
    gh("POST", f"repos/{repo}/issues/{pr['number']}/labels", {"labels": [label]})
    return int(pr["number"])


def close_pr(repo: str, number: int, comment: str) -> None:
    gh("POST", f"repos/{repo}/issues/{number}/comments", {"body": comment + FOOTER})
    gh("PATCH", f"repos/{repo}/pulls/{number}", {"state": "closed"})


def dispatch_tests(repo: str, ref: str) -> None:
    """GITHUB_TOKEN can't trigger workflows by pushing, but workflow_dispatch is the exception."""
    gh("POST", f"repos/{repo}/actions/workflows/tests.yml/dispatches", {"ref": ref})


def wait_for_check(repo: str, sha: str, name: str = "pytest", timeout_s: int = CI_TIMEOUT_S) -> str:
    """The named check's conclusion on exactly this SHA, or "timeout"."""
    for _ in range(max(1, timeout_s // CI_POLL_S)):
        runs = gh("GET", f"repos/{repo}/commits/{sha}/check-runs?per_page=100").get("check_runs", [])
        done = [r for r in runs if r.get("name") == name and r.get("status") == "completed"]
        if done:
            return "success" if all(r.get("conclusion") == "success" for r in done) else done[-1].get("conclusion", "failure")
        _sleep(CI_POLL_S)
    return "timeout"


def _merge(repo: str, number: int, sha: str) -> Optional[str]:
    """Squash-merge only an auto-tune PR, not a draft, and only at this exact head SHA.
    Returns the merge commit SHA, or None when refused."""
    pr = gh("GET", f"repos/{repo}/pulls/{number}")
    labels = {label.get("name") for label in pr.get("labels", [])}
    if pr.get("draft") or not (labels & MERGEABLE_LABELS) or pr.get("head", {}).get("sha") != sha:
        return None
    try:
        result = gh("PUT", f"repos/{repo}/pulls/{number}/merge", {"sha": sha, "merge_method": "squash"})
    except GhError as exc:
        if exc.status in (405, 409, 422):
            return None
        raise
    return result.get("sha") if result.get("merged") else None


def merge_pr(repo: str, number: int, sha: str) -> bool:
    return _merge(repo, number, sha) is not None


def delete_branch(repo: str, branch: str) -> None:
    try:
        gh("DELETE", f"repos/{repo}/git/refs/heads/{branch}")
    except GhError:
        pass


def _ci_then_merge(repo: str, number: int, branch: str) -> tuple[bool, str, Optional[str]]:
    """Dispatch tests on the branch, wait for pytest on the PR's head, merge at that head."""
    head = gh("GET", f"repos/{repo}/pulls/{number}").get("head", {}).get("sha")
    dispatch_tests(repo, branch)
    conclusion = wait_for_check(repo, head)
    if conclusion != "success":
        return False, f"CI {conclusion} on {str(head)[:8]}", None
    current = gh("GET", f"repos/{repo}/pulls/{number}").get("head", {}).get("sha")
    if current != head:
        return False, f"head moved from {str(head)[:8]} to {str(current)[:8]} after CI", None
    merge_sha = _merge(repo, number, head)
    if merge_sha is None:
        return False, "merge refused (conflict, moved head or missing label)", None
    return True, "merged", merge_sha


FOOTER = "\n\n---\n_Generated by the evolution policy (`evolution_policy.py`)._"


# ── Inputs: diffs, spend, health, grades, confounders ────────────────────────

def _parsed(ref: str, path: str) -> Any:
    """A file's JSON at a ref: ABSENT when it is not there, UNPARSEABLE when it does not
    parse (bad JSON, bytes that are not UTF-8: git() raises UnicodeDecodeError, a
    ValueError; or nesting deep enough to raise RecursionError)."""
    try:
        return json.loads(git("show", f"{ref}:{path}"))
    except GitError:
        return ABSENT
    except (ValueError, RecursionError):
        return UNPARSEABLE


PLAIN_FILE_MODES = ("100644", "000000")   # a regular file, or no file on that side
NON_UTF8_PATH = "(a changed path that is not UTF-8)"   # never in the envelope: always refused


def _mode(ref: str, path: str) -> str:
    """The file's mode at a ref; 000000 when it is not there."""
    try:   # literal: a filename is a tree entry, never pathspec magic
        out = git("--literal-pathspecs", "ls-tree", "-z", ref, "--", path)
    except GitError:
        return "unreadable"   # not a plain mode: refused
    return out.split(" ", 1)[0] if out else "000000"


def branch_diff(branch: str) -> tuple[list[str], dict[str, tuple[Any, Any]]]:
    """Changed files on the branch against origin/main, with JSON files parsed both sides.

    --no-renames lists a rename as a deletion plus an addition: with rename detection
    `git mv CLAUDE.md notes.json` lists only notes.json and the hard stop never fires.
    --raw gives each side's mode: `git show` prints a symlink's target text, so a JSON
    file that is a symlink or executable on either side is refused, not parsed. (Every
    non-JSON path is refused by validate_change already.)"""
    git("fetch", "--quiet", "origin", "main", branch)
    try:
        raw = git("diff", "--raw", "-z", "--no-renames", f"origin/main...origin/{branch}").split("\0")
    except UnicodeDecodeError:   # -z prints paths unquoted: refuse the branch, never crash
        return [NON_UTF8_PATH], {}
    files: list[str] = []
    docs: dict[str, tuple[Any, Any]] = {}
    for meta, path in zip(raw[0::2], raw[1::2]):
        files.append(path)
        if not path.endswith(".json"):
            continue
        # The diff's old side is the merge base, but the old JSON is read from origin/main:
        # check the mode at both refs actually read, too.
        modes = meta.lstrip(":").split()[:2] + [_mode("origin/main", path), _mode(f"origin/{branch}", path)]
        bad = [m for m in modes if m not in PLAIN_FILE_MODES]
        if bad:
            docs[path] = (_Refused(f"file mode {bad[0]}"),) * 2
        else:
            docs[path] = (_parsed("origin/main", path), _parsed(f"origin/{branch}", path))
    return files, docs


MIN_COST_ROWS = 7   # fewer nights carrying a finite, non-negative cost: the spend is unknown


def _costs(rows: list[dict], days: int = 30) -> Optional[float]:
    vals = [v for v in (r.get("cost_per_episode") for r in rows[-days:]) if _finite(v) and v >= 0]
    return sum(vals) / len(vals) if len(vals) >= MIN_COST_ROWS else None


def projected_monthly_usd(env: dict) -> Optional[float]:
    """30 x the mean daily cost of both repos (list price, every vendor: a superset of
    the Anthropic-only cap, so it errs toward proposals). None when either is unknown;
    `_cost_reasons` then turns every cost-raising change into a proposal."""
    own = _costs(read_ledger(HEALTH_PATH))
    peer_url = env.get("peer_ledger_url", "").replace("ledger.jsonl", "health.jsonl")
    peer_rows = fetch_peer_ledger(peer_url) if peer_url else None
    peer = _costs(peer_rows) if peer_rows else None
    if own is None or peer is None:
        return None
    return 30 * (own + peer)


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def collect_health(repo: str, day: date, workflow: str) -> dict:
    """One day's run health from the Actions API (UTC day)."""
    runs = gh("GET", f"repos/{repo}/actions/workflows/{workflow}/runs?created={day.isoformat()}&per_page=100")
    rows = sorted((r for r in runs.get("workflow_runs", []) if r.get("conclusion") not in (None, "skipped", "cancelled")),
                  key=lambda r: r["created_at"])
    successes = [r for r in rows if r.get("conclusion") == "success"]
    failures = [r for r in rows if r.get("conclusion") != "success"]
    repair = None
    if failures:
        first_fail = _parse_ts(failures[0]["created_at"])
        later = [r for r in successes if _parse_ts(r["created_at"]) > first_fail]
        if later:
            repair = round((_parse_ts(later[0]["updated_at"]) - first_fail).total_seconds() / 60, 1)
    return {"date": day.isoformat(), "failed": bool(rows) and not successes,
            "repair_minutes": repair, "runs": len(rows), "cost_per_episode": None}


def _estimate_cost(source: str, day: date) -> Optional[float]:
    """The day's spend at list price, from the repo's own records."""
    try:
        if source == "calibration_stats":
            runs = json.loads((ROOT / "calibration_stats_cache.json").read_text())
            vals = [r.get("api_usage", {}).get("est_cost_usd") for r in runs
                    if str(r.get("timestamp", ""))[:10] == day.isoformat()]
        elif source == "review_index":
            index = json.loads((ROOT / "podcasts" / "reviews" / "index.json").read_text())
            vals = [e.get("metrics", {}).get("cost_usd") for e in index if e.get("date") == day.isoformat()]
        else:
            return None
    except (OSError, json.JSONDecodeError, AttributeError, TypeError):
        return None
    vals = [v for v in vals if isinstance(v, (int, float))]
    return round(sum(vals), 4) if vals else None


# Billed cost (1.0.5): API-cost-manager turns the providers' console exports into
# costs/billed_daily.json and costs/calibration.json in the private curator-data repo,
# checked out at $CURATOR_DATA_DIR. Missing or malformed, every reader falls back to the
# estimate: billed data must never cost a run.
REPO_NAMES = {"zirnhelt/curated-podcast-generator": "podcast", "zirnhelt/super-rss-feed": "curator"}
CALIBRATION_MAX_AGE_DAYS = 21
COST_REFRESH_DAYS = 35


def load_billed(env: dict) -> tuple[dict[date, float], Optional[float], Optional[date]]:
    """This repo's billed USD per day, its applied all-provider ratio, and the ratio's as_of."""
    repo = REPO_NAMES.get(env.get("repo", ""))
    root = os.environ.get("CURATOR_DATA_DIR")
    if not repo or not root:
        return {}, None, None
    costs = Path(root) / "costs"
    billed: dict[date, float] = {}
    try:
        for row in json.loads((costs / "billed_daily.json").read_text()):
            if row.get("repo") == repo and _finite(row.get("billed_usd")):
                d = date.fromisoformat(str(row["date"])[:10])
                billed[d] = billed.get(d, 0.0) + float(row["billed_usd"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        billed = {}
    ratio, as_of = None, None
    try:
        cal = json.loads((costs / "calibration.json").read_text())
        entry = cal["providers"][repo]["all"]
        if entry.get("applied") and _finite(entry.get("ratio")) and entry["ratio"] > 0:
            ratio, as_of = float(entry["ratio"]), date.fromisoformat(str(cal["as_of"])[:10])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return billed, ratio, as_of


def day_cost_basis(env: dict, day: date) -> tuple[Optional[float], str]:
    """The day's cost and its basis: billed | calibrated | estimate | none."""
    source = env.get("cost_source")
    estimate = _estimate_cost(env.get("estimate_source") if source == "billed" else source, day)
    if source == "billed":
        billed, ratio, as_of = load_billed(env)
        if day in billed:
            return round(billed[day], 4), "billed"
        if estimate is not None and ratio and as_of and abs((day - as_of).days) <= CALIBRATION_MAX_AGE_DAYS:
            return round(estimate * ratio, 4), "calibrated"
    return (estimate, "estimate") if estimate is not None else (None, "none")


def day_cost(env: dict, day: date) -> Optional[float]:
    """The day's spend: billed first under cost_source "billed", else the list-price estimate."""
    return day_cost_basis(env, day)[0]


def refresh_costs(env: dict, health: list[dict], today: date, days: int = COST_REFRESH_DAYS) -> bool:
    """Re-cost the last `days` health rows once billed data lands. True when any row changed."""
    if env.get("cost_source") != "billed":
        return False
    changed = False
    for row in health:
        try:
            day = date.fromisoformat(str(row.get("date", ""))[:10])
        except ValueError:
            continue
        if not today - timedelta(days=days) <= day < today:
            continue
        cost, basis = day_cost_basis(env, day)
        if cost is None:
            continue
        if row.get("cost_per_episode") != cost or row.get("cost_basis") != basis:
            row["cost_per_episode"], row["cost_basis"] = cost, basis
            changed = True
    return changed


def load_grades(env: dict) -> list[dict]:
    """Per-episode grades: the podcast's podcasts/grades.jsonl (local path or raw URL)."""
    source = env.get("grades_source", "")
    if source.startswith("http"):
        rows = fetch_peer_ledger(source) or []
    else:
        rows = read_ledger(ROOT / source) if source else []
    good = []
    for r in rows:
        try:
            _day(r)
        except (KeyError, TypeError, ValueError):
            continue
        if isinstance(r.get("overall"), (int, float)) and not isinstance(r.get("overall"), bool):
            good.append(r)
    if len(good) < len(rows):
        # One bad producer row must not stop the evaluator, nor pass silently.
        print(f"⚠️  {len(rows) - len(good)} grade row(s) skipped: no valid date or overall")
    return good


def grader_sd(rows: list[dict]) -> float:
    """The grader's own noise from double-graded episodes: sqrt(mean(d^2)/2); 0.3 until 5 pairs."""
    diffs = [r["pair_diff"] for r in rows if isinstance(r.get("pair_diff"), (int, float))]
    if len(diffs) < 5:
        return 0.3
    return math.sqrt(sum(d * d for d in diffs) / len(diffs) / 2)


CONFOUNDER_KINDS = [("fixer", re.compile(r"roadmap", re.I)),
                    ("trainer", re.compile(r"feedback|training", re.I)),
                    ("discovery", re.compile(r"discover", re.I)),
                    ("heal", re.compile(r"feed health|heal", re.I))]


def envelope_files(env: dict) -> set[str]:
    files = {k["file"] for k in env["knobs"].values() if not k.get("proposal_only")}
    return files | {g["file"] for g in env["groups"].values()}


def collect_confounders(repo: str, since: datetime, env: dict, exclude: tuple[str, ...] = ()) -> list[dict]:
    """Other commits to main during a window that could move the same metrics."""
    commits = gh("GET", f"repos/{repo}/commits?sha=main&since={since.isoformat()}&per_page=100") or []
    watched = envelope_files(env)
    out = []
    for c in commits:
        sha = c.get("sha", "")
        if sha in exclude:
            continue
        message = c.get("commit", {}).get("message", "")
        kind = next((k for k, rx in CONFOUNDER_KINDS if rx.search(message)), None)
        files = [f.get("filename") for f in gh("GET", f"repos/{repo}/commits/{sha}").get("files", [])]
        touches = any(f in watched for f in files)
        if kind is None and not touches:
            continue
        out.append({"sha": sha, "kind": kind or "other", "paths": files, "envelope": touches,
                    "message": message.splitlines()[0][:120]})
    return out


def open_cross_repo_proposal(repo: str, title: str, body: str, today: Optional[date] = None) -> int:
    """A draft, docs-only PR in the other repo: never config, never auto-merged."""
    today = today or date.today()
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "proposal"
    branch = f"evolution-proposal/{today.isoformat()}-{slug}"
    base = gh("GET", f"repos/{repo}/git/ref/heads/main")["object"]["sha"]
    gh("POST", f"repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": base})
    import base64
    text = f"# {title}\n\n{body}\n"
    gh("PUT", f"repos/{repo}/contents/docs/proposals/{today.isoformat()}-{slug}.md",
       {"message": f"Cross-repo proposal: {title}", "branch": branch,
        "content": base64.b64encode(text.encode()).decode()})
    pr = gh("POST", f"repos/{repo}/pulls", {"title": f"Cross-repo proposal: {title}", "head": branch,
                                             "base": "main", "draft": True, "body": body + FOOTER})
    gh("POST", f"repos/{repo}/issues/{pr['number']}/labels", {"labels": ["cross-repo-proposal"]})
    return int(pr["number"])


# ── Signal proposer (the podcast's run-health knobs) ─────────────────────────
# A knob with `raise_on: {signal, evidence}` in tunables.yaml is raised one step
# when that run signal, with evidence matching the regex, shows on 2 or more of
# the last 7 reviewed nights. Only timeouts are mapped: a Brave limit biting
# means the pool was thin, not that the run broke, so nothing raises spend here.

SIGNAL_NIGHTS = 7
SIGNAL_MIN_HITS = 2


def current_values(env: dict) -> dict[str, Any]:
    """Each numeric knob's value on disk right now."""
    out: dict[str, Any] = {}
    for name, knob in env["knobs"].items():
        if knob.get("proposal_only") or not str(knob.get("file", "")).endswith(".json"):
            continue
        try:
            doc = json.loads((ROOT / knob["file"]).read_text())
        except (OSError, json.JSONDecodeError):
            continue
        value = _get_path(doc, list(knob["path"]))
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[name] = value
    return out


def propose_from_signals(index: list[dict], env: dict, values: dict[str, Any],
                         today: Optional[date] = None) -> Optional[dict]:
    """The first mapped knob whose signal fired on 2+ of the last 7 nights, one step up.

    With `today`, only nights dated in the 7 days ending today count: when reviews
    stop, the newest index entries are old and must not raise anything.
    """
    if today is not None:
        start = (today - timedelta(days=SIGNAL_NIGHTS - 1)).isoformat()
        index = [e for e in index if start <= str(e.get("date", ""))[:10] <= today.isoformat()]
    nights = sorted(index, key=lambda e: str(e.get("date", "")), reverse=True)[:SIGNAL_NIGHTS]
    for name, knob in env["knobs"].items():
        rule = knob.get("raise_on")
        if not rule or name not in values:
            continue
        pattern = re.compile(rule.get("evidence", ""), re.I)
        hits = [n["date"] for n in nights
                if rule["signal"] in (n.get("signals") or {})
                and pattern.search(str(n["signals"][rule["signal"]]))]
        if len(hits) < SIGNAL_MIN_HITS:
            continue
        old = values[name]
        new = min(knob["max"], old + knob["max_step"])
        if knob.get("type") == "int":
            new = int(new)
        if new <= old:
            continue
        return {"knob": name, "old": old, "new": new,
                "hypothesis": (f"`{rule['signal']}` ({rule.get('evidence')}) fired on {len(hits)} of the last "
                               f"{SIGNAL_NIGHTS} nights ({', '.join(sorted(hits))}); one step more headroom "
                               f"should stop the fallback."),
                "metric": "run health: the fallback stops firing; failure rate and cost per episode hold"}
    return None


def apply_knob_text(path: Path, key_path: list[str], new: Any) -> None:
    """Change one number in a JSON file without reformatting it: the leaf key must
    appear exactly once, and the parsed result must differ only at key_path."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(r'("' + re.escape(key_path[-1]) + r'"\s*:\s*)(-?\d+(?:\.\d+)?)')
    if len(pattern.findall(text)) != 1:
        raise ValueError(f"{key_path[-1]} is not unique in {path}")
    updated = pattern.sub(lambda m: m.group(1) + json.dumps(new), text)
    before, after = json.loads(text), json.loads(updated)
    changes = json_changes(before, after)
    if [c[0] for c in changes] != list(map(list, [key_path])):
        raise ValueError(f"edit to {path} changed {[c[0] for c in changes]}, expected {key_path}")
    _atomic_write_text(path, updated)


def propose_signals(today: Optional[date] = None) -> Optional[dict]:
    """Daily (podcast): read the review index, and if a mapped timeout keeps firing,
    put one step on an auto-tune branch and run it through `propose`."""
    today = today or date.today()
    env = load_envelope()
    source = env.get("signals_index")
    if not source:
        return None
    try:
        index = json.loads((ROOT / source).read_text())
    except (OSError, json.JSONDecodeError):
        return None
    found = propose_from_signals(index, env, current_values(env), today=today)
    if not found:
        return None
    knob = env["knobs"][found["knob"]]
    branch = f"auto-tune/{today.isoformat()}-{re.sub(r'[^A-Za-z0-9._-]+', '-', found['knob'])}"
    git("fetch", "--quiet", "origin", "main")
    git("checkout", "-B", branch, "origin/main")
    try:
        apply_knob_text(ROOT / knob["file"], list(knob["path"]), found["new"])
        git("add", knob["file"])
        git("commit", "-m", f"auto-tune: {found['knob']} {found['old']} -> {found['new']}")
        git("push", "--force-with-lease", "-u", "origin", branch)
    finally:
        git("checkout", "main")
    return propose(branch, found["hypothesis"], found["metric"], today=today)


# ── Propose ──────────────────────────────────────────────────────────────────

def _direction(verdict: dict) -> int:
    old, new = verdict.get("old"), verdict.get("new")
    if isinstance(old, dict) and isinstance(new, dict):
        deltas = {k: new.get(k, 0) - old.get(k, 0) for k in new}
        if not deltas:
            return 0
        member = max(deltas, key=lambda k: abs(deltas[k]))
        return (1 if deltas[member] > 0 else -1) * (list(new).index(member) + 1)
    if isinstance(old, (int, float)) and isinstance(new, (int, float)):
        return (new > old) - (new < old)
    return 0


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _pr_body(hypothesis: str, metric: str, verdict: dict, history: list[dict]) -> str:
    lines = [f"**Hypothesis:** {hypothesis}", f"**Metric it should move:** {metric}",
             f"**Change:** `{verdict.get('knob')}` {verdict.get('old')} → {verdict.get('new')}",
             f"**Measured by:** {verdict.get('signal')} against a 7-day baseline; reverts on its own on regression."]
    if verdict.get("reasons"):
        lines.append("**Why this is a proposal, not an auto-merge:**\n" + "\n".join(f"- {r}" for r in verdict["reasons"]))
    if history:
        lines.append("**This knob's ledger history:**\n" + "\n".join(
            f"- {str(h.get('merged_at') or '')[:10]} {h.get('old')} → {h.get('new')}: {h.get('outcome')}" for h in history[-5:]))
    return "\n\n".join(lines) + FOOTER


def propose(branch: str, hypothesis: str, metric: str, today: Optional[date] = None) -> dict:
    """Validate the branch's change and, in live mode and inside the envelope, merge it."""
    today = today or date.today()
    env = load_envelope()
    repo = env["repo"]
    own = read_ledger(LEDGER_PATH)
    files, docs = branch_diff(branch)
    verdict = validate_change(env, files, docs, projected_monthly_usd(env))
    direction = _direction(verdict)
    entry = {"id": new_entry_id(own, today, verdict.get("knob") or branch), "repo": repo, "mode": env["mode"],
             "knob": verdict.get("knob"), "old": verdict.get("old"), "new": verdict.get("new"),
             "direction": direction, "signal": verdict.get("signal") or "both", "hypothesis": hypothesis,
             "metric": metric, "expected_direction": metric, "branch": branch, "pr": None,
             "proposed_at": _now_iso(), "merged_at": None, "status": "closed", "outcome": None,
             "reason": None, "blocked_until": None, "reasons": verdict["reasons"]}
    history = [e for e in current_entries(own) if e.get("knob") == verdict.get("knob")]

    def finish(outcome: str, reason: str, status: str = "closed", **extra: Any) -> dict:
        entry.update(outcome=outcome, reason=reason, status=status, **extra)
        append_entry(entry, LEDGER_PATH)
        return entry

    if not verdict["auto_ok"]:
        if env["mode"] == "live":
            number = open_pr(repo, branch, f"Proposal: {verdict.get('knob') or branch}",
                             _pr_body(hypothesis, metric, verdict, history), "auto-tune-proposal", draft=True)
            return finish("proposal", "; ".join(verdict["reasons"]), pr=number)
        delete_branch(repo, branch)
        return finish("proposal", "; ".join(verdict["reasons"]))

    holder = lock_holder(own, fetch_peer_ledger(env["peer_ledger_url"]), entry["signal"])
    if holder is None and env["mode"] == "live":
        open_prs = gh("GET", f"repos/{repo}/pulls?state=open&per_page=100") or []
        busy = [p for p in open_prs if {l.get("name") for l in p.get("labels", [])} & MERGEABLE_LABELS]
        holder = {"id": f"open PR #{busy[0]['number']}"} if busy else None
    blocked = retry_blocked(own, entry["knob"], direction, today)
    if holder is not None or blocked is not None:
        delete_branch(repo, branch)
        why = f"lock held by {holder.get('id') or 'a ledger row with no id'}" if holder is not None else f"retry blocked until {blocked.isoformat()}"
        return finish("skipped", why)

    if env["mode"] != "live":
        delete_branch(repo, branch)   # the change never reaches main in shadow mode
        return finish("would_merge", "inside the envelope; shadow mode records instead of merging",
                      status="measuring", merged_at=_now_iso())

    ensure_labels(repo)
    number = open_pr(repo, branch, f"auto-tune: {entry['knob']} {entry['old']} → {entry['new']}",
                     _pr_body(hypothesis, metric, verdict, history), "auto-tune")
    entry["pr"] = number
    ok, why, merge_sha = _ci_then_merge(repo, number, branch)
    if not ok:
        close_pr(repo, number, f"Not merged: {why}. Recorded in the evolution ledger as a proposal.")
        return finish("proposal", why)
    return finish(None, "merged; measuring", status="measuring", merged_at=_now_iso(), merge_sha=merge_sha)


# ── Evaluate ─────────────────────────────────────────────────────────────────

def _aggregate(grades: list[dict], health: list[dict]) -> dict:
    g = [r["overall"] for r in grades if isinstance(r.get("overall"), (int, float))]
    c = [r["cost_per_episode"] for r in health if isinstance(r.get("cost_per_episode"), (int, float))]
    return {"grade_mean": round(sum(g) / len(g), 3) if g else None, "grade_n": len(g),
            "failed_days": sum(1 for r in health if r.get("failed")), "health_days": len(health),
            "cost_mean": round(sum(c) / len(c), 4) if c else None}


def revert_branch(entry: dict) -> str:
    return f"auto-tune-revert/{re.sub(r'[^A-Za-z0-9._-]+', '-', str(entry['id']))}"


def open_revert_pr(repo: str, entry: dict) -> int:
    """`git revert` of the change's merge commit on a fresh branch, pushed and opened."""
    branch = revert_branch(entry)
    git("fetch", "--quiet", "origin", "main")
    git("checkout", "-B", branch, "origin/main")
    try:
        git("revert", "--no-edit", entry["merge_sha"])
    except GitError:
        try:
            git("revert", "--abort")
        except GitError:
            pass
        raise
    git("push", "--force-with-lease", "-u", "origin", branch)
    return open_pr(repo, branch, f"auto-tune-revert: {entry.get('knob')} back to {entry.get('old')}",
                   f"Reverts #{entry.get('pr')}: {entry.get('reason')}" + FOOTER, "auto-tune-revert")


def _excluded_days(entries: list[dict], current_id: str, days: int) -> set[date]:
    out: set[date] = set()
    for e in entries:
        if not e.get("id") or e.get("id") == current_id or not e.get("merged_at"):
            continue   # an id-less row is a hand typo, not a measured window; commits still confound
        start = date.fromisoformat(str(e["merged_at"])[:10])
        out |= {start + timedelta(days=i) for i in range(days + 1)}
    return out


def evaluate(today: Optional[date] = None) -> list[dict]:
    """Record yesterday's run health, then judge every change still being measured."""
    today = today or date.today()
    env = load_envelope()
    repo = env["repo"]
    yesterday = today - timedelta(days=1)
    health = read_ledger(HEALTH_PATH)
    if not any(r.get("date") == yesterday.isoformat() for r in health):
        if not env.get("health_workflow"):
            raise ValueError("evolution/tunables.yaml names no health_workflow")
        row = collect_health(repo, yesterday, env["health_workflow"])
        if row.get("cost_per_episode") is None:
            row["cost_per_episode"], row["cost_basis"] = day_cost_basis(env, yesterday)
        append_entry(row, HEALTH_PATH)
        health.append(row)
    if refresh_costs(env, health, today):
        _atomic_write_text(HEALTH_PATH, "".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n"
                                                for r in health))
    grades = load_grades(env)
    entries = current_entries(read_ledger(LEDGER_PATH))
    closed = []
    for entry in entries:
        if entry.get("status") != "measuring" or not entry.get("merged_at") or not entry.get("id"):
            continue   # an id-less row still holds the lock; main() warns about it
        merged = date.fromisoformat(str(entry["merged_at"])[:10])
        conf = collect_confounders(repo, datetime.combine(merged, datetime.min.time(), timezone.utc), env,
                                   exclude=tuple(x for x in (entry.get("merge_sha"),) if x))
        excluded = _excluded_days(entries, entry["id"], env["measurement_days"])
        series = same_series(grades, merged, today)   # the noise, baseline and after of one grader
        verdict, reason = decide(entry, series, health, grader_sd(series), today, conf, excluded,
                                 env["measurement_days"])
        if verdict == "continue":
            continue
        base = _aggregate(baseline_window(series, merged, excluded), baseline_window(health, merged, excluded))
        after_rows = [r for r in series if merged < _day(r) <= today]
        after = _aggregate(after_rows, [r for r in health if merged < _day(r) <= today])
        row = dict(entry, baseline=base, after=after, confounders=conf, reason=reason,
                   decided_at=_now_iso(), status="closed")
        if verdict == "revert":
            row["blocked_until"] = (today + timedelta(days=env["retry_block_days"])).isoformat()
            if entry.get("mode") != "live" or env["mode"] != "live":
                row["outcome"] = "would_revert"
            else:
                try:
                    number = open_revert_pr(repo, entry)
                    ok, why, _ = _ci_then_merge(repo, number, revert_branch(entry))
                except (GitError, GhError) as exc:
                    ok, why, number = False, str(exc)[:200], None
                if ok:
                    row.update(outcome="reverted", revert_pr=number)
                else:
                    row.update(outcome="proposal", status="stuck", revert_pr=number,
                               reason=f"revert failed ({why}); the change may still be live: {reason}")
        else:
            row["outcome"] = verdict
        append_entry(row, LEDGER_PATH)
        closed.append(row)
    return closed


# ── Summary and CLI ──────────────────────────────────────────────────────────

def summary(days: int = 7, today: Optional[date] = None) -> str:
    """Markdown: what changed, what was kept or reverted, and anything stuck."""
    today = today or date.today()
    since = today - timedelta(days=days)
    rows = [e for e in current_entries(read_ledger(LEDGER_PATH))
            if str(e.get("decided_at") or e.get("proposed_at") or "")[:10] >= since.isoformat()
            or _holds(e)]
    env = load_envelope()
    lines = [f"### Evolution ledger: {env['repo']} ({env['mode']} mode), {since.isoformat()} to {today.isoformat()}"]
    if not rows:
        lines.append("No changes proposed or measured.")
    for e in rows:
        state = e.get("outcome") or e.get("status")
        lines.append(f"- **{e.get('knob') or e.get('branch')}** {e.get('old')} → {e.get('new')}: "
                     f"{state}. {e.get('reason') or ''}".rstrip())
    return "\n".join(lines) + "\n"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose")
    p.add_argument("--branch", required=True)
    p.add_argument("--hypothesis", required=True)
    p.add_argument("--metric", required=True)
    sub.add_parser("evaluate")
    sub.add_parser("propose-signals")
    s = sub.add_parser("summary")
    s.add_argument("--days", type=int, default=7)
    args = parser.parse_args(argv)
    if args.cmd == "propose":
        entry = propose(args.branch, args.hypothesis, args.metric)
        print(f"{entry['knob']}: {entry['outcome'] or entry['status']} ({entry['reason']})")
    elif args.cmd == "propose-signals":
        entry = propose_signals()
        print("No run signal calls for a change." if entry is None
              else f"{entry['knob']}: {entry['outcome'] or entry['status']} ({entry['reason']})")
    elif args.cmd == "evaluate":
        for row in evaluate():
            print(f"{row['knob']}: {row['outcome']} ({row['reason']})")
        rows = current_entries(read_ledger(LEDGER_PATH))
        for e in rows:   # a hand-row typo holds the lock forever while the run stays green
            if _holds(e) and (not e.get("id") or e.get("status") not in ("measuring", "stuck", "merging")):
                print(f"::warning::ledger row {e.get('id') or '(no id)'} holds the lock (status {e.get('status')!r})")
        stuck = [e for e in rows if e.get("status") == "stuck"]
        for e in stuck:   # red run: the change may still be live (runbook: clear it by hand)
            print(f"::error::evolution change {e.get('id')} is stuck: {e.get('reason')}")
        if stuck:
            return EXIT_STUCK
    else:
        print(summary(args.days))
    return 0


if __name__ == "__main__":
    sys.exit(main())
