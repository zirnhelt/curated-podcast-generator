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
    python evolution_policy.py merge-reserved     # live: after the workflow pushed the reservation
    python evolution_policy.py evaluate
    python evolution_policy.py summary --days 7
"""
from __future__ import annotations

import argparse
import base64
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
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import yaml

__version__ = "1.7.1"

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
        # Spend neither repo's health log sees (feed refresh-hot, weekly maintenance).
        "unlogged_usd_month": float(raw.get("unlogged_usd_month", 0)),
        "measurement_days": int(raw.get("measurement_days", 7)),
        "retry_block_days": int(raw.get("retry_block_days", 14)),
        "forbidden_paths": list(raw.get("forbidden_paths") or []),
        "allowed_paths": list(raw.get("allowed_paths") or []),
        "pairs": list(raw.get("pairs") or []),   # [{low, high, strict?}]: knob order the code assumes
        # Where the evaluator and the signal proposer read. Dropped here until 1.0.1:
        # the podcast's evaluator fell back to the curator's workflow and 404'd.
        "health_workflow": str(raw.get("health_workflow") or ""),
        "cost_source": str(raw.get("cost_source") or ""),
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


def _finite(value: Any) -> bool:
    """A real, finite number. NaN and inf slip past every `<`/`>` bound, and a huge
    int overflows math.isfinite, so all three read as not finite."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def check_knob(knob: dict, old: float, new: float) -> list[str]:
    """Violations of one knob's bounds, step and drift budget; empty means in bounds."""
    if knob.get("proposal_only"):
        return ["proposal_only knob"]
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
    if isinstance(old, (int, float)) and abs(new - old) > knob["max_step"] + TOLERANCE:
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
        if abs(value - old.get(name, value)) > group["max_step"] + TOLERANCE:
            out.append(f"{name} step {abs(value - old.get(name, value)):g} exceeds max_step {group['max_step']}")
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
    # The type counts too: 2 -> 2.0 is a change (an int knob must reject it), not a no-op.
    same = old_doc == new_doc and type(old_doc) is type(new_doc)
    return [] if same else [(prefix, old_doc, new_doc)]


class _Unparseable:
    """One side of a changed .json file that does not parse (branch_diff)."""

    def __repr__(self) -> str:
        return "<unparseable JSON>"


UNPARSEABLE = _Unparseable()


def _matches_any(path: str, patterns: list[str]) -> bool:
    from fnmatch import fnmatch
    return any(fnmatch(path, p) for p in patterns)


def _get_path(doc: Any, path: list[str]) -> Any:
    for part in path:
        if not isinstance(doc, dict) or part not in doc:
            return None
        doc = doc[part]
    return doc


def validate_change(env: dict, changed_files: list[str], file_docs: dict[str, tuple[dict, dict]],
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
        if _matches_any(path, env["forbidden_paths"]):
            reasons.append(f"forbidden path: {path}")
        elif path in proposal_only_files:
            reasons.append(f"proposal_only knob: {proposal_only_files[path]}")
        elif path not in file_docs:
            reasons.append(f"file not in the envelope: {path}")

    for path, (old_doc, new_doc) in file_docs.items():
        if _matches_any(path, env["forbidden_paths"]):
            continue
        if old_doc is UNPARSEABLE or new_doc is UNPARSEABLE:
            reasons.append(f"not valid JSON: {path}")
            continue
        for key_path, old, new in json_changes(old_doc, new_doc):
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
            reasons += _pair_reasons(env, knob_name, new_value, file_docs)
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


def _pair_reasons(env: dict, name: str, value: Any, file_docs: dict[str, tuple[Any, Any]]) -> list[str]:
    """Each `pairs:` entry naming this knob must hold after the change: low <= high
    (low < high when strict). A partner not readable in the changed file fails closed."""
    out: list[str] = []
    if not _finite(value):
        return out   # check_knob has already rejected the value
    for pair in env.get("pairs") or []:
        low, high = pair.get("low"), pair.get("high")
        if name not in (low, high):
            continue
        other = high if name == low else low
        knob = env["knobs"].get(other) or {}
        doc = file_docs.get(knob.get("file", ""), (None, None))[1]
        partner = _get_path(doc, list(knob.get("path") or [None]))
        if not _finite(partner):
            out.append(f"pair: {other} unreadable beside {name}")
            continue
        lo, hi = (value, partner) if name == low else (partner, value)
        if lo > hi or (pair.get("strict") and lo == hi):
            out.append(f"pair: {low} {lo} must be {'<' if pair.get('strict') else '<='} {high} {hi}")
    return out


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
    if projected is None or not _finite(projected):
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
# Everything else holds: "measuring", "merging" (live: reserved before the PR's CI wait),
# "stuck" (a revert that failed; the change may still be live until the producer clears
# it), and any status nobody planned for.
CLOSED_STATUSES = ("closed",)
MERGING_STALE = timedelta(hours=2)   # a reservation older than this lost its run: stuck, red
MERGING_RELEASE = timedelta(hours=1)   # reconcile frees one this old whose PR never opened


# A shadow row never reads as a live outcome (feed audit 17): every outcome a row with
# `mode: shadow` carries is a would_*. Live rows never carry the prefix.
SHADOW_LABELS = {"merged": "would_merge", "kept": "would_keep", "reverted": "would_revert",
                 "proposal": "would_propose", "skipped": "would_skip"}


def _labelled(entry: dict, outcome: Optional[str]) -> Optional[str]:
    """`outcome` as this row's mode records it."""
    return outcome if entry.get("mode") == "live" else SHADOW_LABELS.get(outcome or "", outcome)


def _stale_merging(entry: dict) -> bool:
    """A `merging` row whose run is over (or whose time can't be read)."""
    if entry.get("status") != "merging":
        return False
    try:
        return datetime.now(timezone.utc) - _parse_ts(str(entry.get("proposed_at"))) > MERGING_STALE
    except (ValueError, TypeError):
        return True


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
    """The latest row per id, in first-seen order. Id-less rows never collapse."""
    latest: dict[str, dict] = {}
    for i, row in enumerate(rows):
        latest[str(row["id"]) if row.get("id") else f"\0row{i}"] = row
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


def fetch_peer_ledger(url: str, timeout: float = 10, skip_bad: bool = False) -> Optional[list[dict]]:
    """The other repo's ledger, or None on any failure (the caller treats None as locked).
    `skip_bad` drops unreadable lines instead (grades: one bad line must not drop them all)."""
    if not url:
        return None
    try:
        cafile = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE") or None
        ctx = ssl.create_default_context(cafile=cafile)
        with urllib.request.urlopen(url, timeout=timeout, context=ctx) as resp:
            text = resp.read().decode("utf-8")
    except Exception:  # noqa: BLE001 -- network, 404, TLS: all mean "can't tell"
        return None
    return _parse_ledger(text, skip_bad)


def _parse_ledger(text: str, skip_bad: bool = False) -> Optional[list[dict]]:
    """Ledger rows from JSONL text; None when a line is unreadable (unless `skip_bad`)."""
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            if skip_bad:
                continue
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
# Grades are {date, overall, model, rubric}; health rows are {date, failed,
# repair_minutes, cost_per_episode}. Thresholds are the spec's (design §5). No keep
# without evidence: an `inconclusive` change is reverted like a regression.

GRADE_FLOOR_DROP = 0.3          # points on the 1-5 scale
GRADE_SD_MULTIPLE = 2.0
CONSECUTIVE = 3
REPAIR_MULTIPLE = 2.0
COST_MULTIPLE = 1.15
MIN_EVIDENCE_NIGHTS = 7         # kept needs this many graded nights and health rows
MAX_WINDOW_DAYS = 14            # a short window waits for them until this day, then inconclusive
MIN_BASELINE_GRADES = 5         # comparable graded nights before the merge, else inconclusive
MIN_BASELINE_HEALTH = 5         # health rows before the merge, else inconclusive
BASELINE_LOOKBACK_DAYS = 30     # how far back the baseline may reach past excluded days
REPAIR_FLOOR_MINUTES = 30.0     # the repair check compares against max(baseline median, this)
MIN_REPAIRED_NIGHTS = 2         # one flaky night a later rung repaired is not a regression
NO_DATA_DAYS = 10               # past this day with no health (or grade) rows at all: revert, "no data"


def _day(row: dict) -> date:
    return date.fromisoformat(str(row["date"])[:10])


def baseline_window(series: list[dict], merged_at: date, excluded: set[date], days: int = 7,
                    need: int = 0) -> list[dict]:
    """Rows from the `days` days before the merge that lie outside other changes' windows,
    reaching further back (at most BASELINE_LOOKBACK_DAYS) until those days hold `need` rows."""
    by_day: dict[date, list[dict]] = {}
    for r in series:
        by_day.setdefault(_day(r), []).append(r)
    out: list[dict] = []
    used = 0
    for back in range(1, BASELINE_LOOKBACK_DAYS + 1):
        if used >= days and len(out) >= need:
            break
        d = merged_at - timedelta(days=back)
        if d not in excluded:
            out += by_day.get(d, [])
            used += 1
    return sorted(out, key=_day)


def grader_key(row: dict) -> tuple:
    """Grades compare only within one grader: the same `model` and `rubric` (absent matches absent)."""
    return (row.get("model"), row.get("rubric"))


def _graded(rows: list[dict]) -> list[dict]:
    """One graded row per night (the last written), oldest first."""
    nights = {_day(r): r for r in rows if _finite(r.get("overall"))}
    return [nights[d] for d in sorted(nights)]


def comparable_grades(grades: list[dict], merged: date, end: date, excluded: set[date],
                      days: int = 7) -> tuple[list[dict], list[dict]]:
    """(baseline, after): graded nights from the after window's commonest grader (ties go to
    the latest); the baseline holds only that grader's nights, reaching back for enough of them."""
    after = _graded([r for r in grades if merged < _day(r) <= end])
    if not after:
        return [], []
    key = Counter(grader_key(r) for r in reversed(after)).most_common(1)[0][0]
    same = _graded([r for r in grades if grader_key(r) == key])
    return (baseline_window(same, merged, excluded, days, MIN_BASELINE_GRADES),
            [r for r in after if grader_key(r) == key])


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
    base_mean = _mean([r["overall"] for r in baseline if _finite(r.get("overall"))])
    if base_mean is None:
        return None
    by_weekday = {_day(r).weekday(): r["overall"] for r in baseline if _finite(r.get("overall"))}
    graded = sorted((r for r in after if _finite(r.get("overall"))), key=_day)
    threshold = max(GRADE_FLOOR_DROP, GRADE_SD_MULTIPLE * grader_sd)
    deficits = [by_weekday.get(_day(r).weekday(), base_mean) - r["overall"] for r in graded]
    for i in range(len(deficits) - CONSECUTIVE + 1):
        run = deficits[i:i + CONSECUTIVE]
        if sum(run) / CONSECUTIVE > threshold + TOLERANCE:
            dates = ", ".join(_day(r).isoformat() for r in graded[i:i + CONSECUTIVE])
            return (f"grade fell {sum(run) / CONSECUTIVE:.2f} below baseline over {dates} "
                    f"(threshold {threshold:.2f})")
    return None


def _repaired(row: dict) -> bool:
    return not row.get("failed") and _finite(row.get("repair_minutes")) and row["repair_minutes"] > 0


def health_regressed(baseline: list[dict], after: list[dict]) -> Optional[str]:
    """A new failed day, a higher failure rate, repaired nights (at least MIN_REPAIRED_NIGHTS,
    a higher share than the baseline's, repair over 2x max(baseline, 30 min)), or 3-day cost
    over 1.15x baseline."""
    base_failed = sum(1 for r in baseline if r.get("failed"))
    after_failed = [r for r in after if r.get("failed")]
    if after_failed and base_failed == 0:
        return f"failed run on {_day(after_failed[0]).isoformat()}; the baseline week had none"
    if after_failed and len(after) >= CONSECUTIVE and baseline \
            and len(after_failed) / len(after) > base_failed / len(baseline) + TOLERANCE:
        return f"failure rate {len(after_failed)}/{len(after)} above baseline {base_failed}/{len(baseline)}"
    base_rep = [r["repair_minutes"] for r in baseline if _repaired(r)]
    after_rep = [r["repair_minutes"] for r in after if _repaired(r)]
    floor = max(_median(base_rep) or 0.0, REPAIR_FLOOR_MINUTES)
    if len(after_rep) >= MIN_REPAIRED_NIGHTS \
            and len(after_rep) / len(after) > (len(base_rep) / len(baseline) if baseline else 0) + TOLERANCE \
            and _median(after_rep) > REPAIR_MULTIPLE * floor + TOLERANCE:
        return (f"{len(after_rep)}/{len(after)} nights repaired by a later rung (baseline {len(base_rep)}/"
                f"{len(baseline)}), median repair {_median(after_rep):g} min over {REPAIR_MULTIPLE:g}x {floor:g}")
    base_cost = _mean([r["cost_per_episode"] for r in baseline if _finite(r.get("cost_per_episode"))])
    costs = [r for r in sorted(after, key=_day) if _finite(r.get("cost_per_episode"))]
    if base_cost and len(costs) >= CONSECUTIVE:
        for i in range(len(costs) - CONSECUTIVE + 1):
            window = _mean([r["cost_per_episode"] for r in costs[i:i + CONSECUTIVE]])
            if window > COST_MULTIPLE * base_cost + TOLERANCE:
                return f"3-day cost per episode {window:.3f}, over {COST_MULTIPLE:g}x baseline {base_cost:.3f}"
    return None


def decide(entry: dict, grades: list[dict], health: list[dict], grader_sd: float, today: date,
           confounders: list[dict], excluded: Optional[set[date]] = None, days: int = 7) -> tuple[str, str]:
    """continue | revert | kept | inconclusive, with the reason.

    A regression reverts at any point, confounders or not (reverting a doubtful change is
    safe). Keeping needs evidence: MIN_EVIDENCE_NIGHTS graded nights (grade signal) and
    health rows (health signal), and a baseline of MIN_BASELINE_GRADES nights from the
    same grader. A short window waits until MAX_WINDOW_DAYS; without the evidence then,
    or with an envelope-touching confounder, it is inconclusive (the caller reverts it).
    The window ends yesterday (today's night is not in yet). A night with no health row
    before the newest one is failed; past NO_DATA_DAYS with no rows at all, "no data" reverts.
    """
    merged = date.fromisoformat(str(entry["merged_at"])[:10])
    excluded = excluded or set()
    signal = entry.get("signal", "both")
    use_grade = signal in GRADE_SIGNALS
    use_health = signal in ("run_health", "both")
    elapsed = (today - merged).days
    cap = merged + timedelta(days=max(days, MAX_WINDOW_DAYS))
    upto = min(today - timedelta(days=1), cap)
    base_g, after_g = comparable_grades(grades, merged, upto, excluded, days)
    real_h = [r for r in health if merged < _day(r) <= upto]
    health_days = sorted({_day(r) for r in real_h})
    newest = max((_day(r) for r in health), default=merged)
    gaps = [{"date": d.isoformat(), "failed": True, "gap": True}
            for d in (merged + timedelta(days=n) for n in range(1, (min(upto, newest) - merged).days + 1))
            if d not in health_days]

    def enough(d: date) -> bool:
        return ((not use_grade or sum(_day(r) <= d for r in after_g) >= MIN_EVIDENCE_NIGHTS)
                and (not use_health or sum(x <= d for x in health_days) >= MIN_EVIDENCE_NIGHTS))
    # The window closes on the first day from `days` on that holds the evidence, else at the cap.
    end = next((merged + timedelta(days=n) for n in range(days, (cap - merged).days + 1)
                if enough(merged + timedelta(days=n))), cap)
    # Regressions are judged on every night up to yesterday, past `end` too (review M3).
    after_h = sorted(real_h + gaps, key=_day)
    base_h = baseline_window(health, merged, excluded, days, MIN_BASELINE_HEALTH)

    if use_grade and len(base_g) >= MIN_BASELINE_GRADES:
        reason = grade_regressed(base_g, after_g, grader_sd)
        if reason:
            return "revert", reason
    if use_health:
        reason = health_regressed(base_h, after_h)
        if reason:
            return "revert", reason

    missing = (["health"] if use_health and not real_h else []) + (["grade"] if use_grade and not after_g else [])
    if elapsed > NO_DATA_DAYS and missing:
        return "revert", f"no data: no {' or '.join(missing)} rows in the {elapsed} days since the merge"
    if elapsed < days:
        return "continue", f"day {elapsed} of {days}"
    short = ([f"{len(after_g)} graded nights"] if use_grade and len(after_g) < MIN_EVIDENCE_NIGHTS else []) \
        + ([f"{len(health_days)} health rows"] if use_health and len(health_days) < MIN_EVIDENCE_NIGHTS else [])
    if short:
        if today <= cap:   # the cap night is judged the day after (audit #20)
            return "continue", f"day {elapsed}: {' and '.join(short)} of {MIN_EVIDENCE_NIGHTS} needed"
        return "inconclusive", f"only {' and '.join(short)} by day {elapsed}; {MIN_EVIDENCE_NIGHTS} needed"
    if use_grade and len(base_g) < MIN_BASELINE_GRADES:
        model, rubric = grader_key(after_g[-1])
        return "inconclusive", (f"baseline has {len(base_g)} graded nights from grader {model} "
                                f"(rubric {rubric}); {MIN_BASELINE_GRADES} needed")
    if use_health and len(base_h) < MIN_BASELINE_HEALTH:
        return "inconclusive", f"baseline has {len(base_h)} health rows; {MIN_BASELINE_HEALTH} needed"
    envelope_conf = [c for c in confounders if c.get("envelope")]
    if envelope_conf:
        return "inconclusive", "another change touched the envelope: " + ", ".join(c.get("sha", "?")[:7] for c in envelope_conf)
    return "kept", f"no regression over {(end - merged).days} days"


def backtest(change_history: list[dict], health: list[dict]) -> list[dict]:
    """Replay past calibration changes against the run-health history (no grades existed),
    one evaluate day at a time, as the daily run would have judged them."""
    if not health:
        return []
    last = max(_day(r) for r in health) + timedelta(days=1)   # every recorded night is in
    out = []
    for change in change_history:
        entry = {"id": f"backtest:{change.get('run_date')}:{change.get('knob')}",
                 "merged_at": change["run_date"], "signal": "run_health"}
        day = date.fromisoformat(str(change["run_date"])[:10]) + timedelta(days=1)
        while True:
            verdict, reason = decide(entry, [], health, 0.0, day, [])
            if verdict != "continue" or day >= last:
                break
            day += timedelta(days=1)
        outcome = {"revert": "reverted", "continue": "measuring"}.get(verdict, verdict)
        out.append({"knob": change.get("knob"), "run_date": change["run_date"],
                    "old": change.get("old_value"), "new": change.get("new_value"),
                    "outcome": outcome, "reason": reason})
    return out


def revert_class(reason: Any) -> str:
    """regression | inconclusive | no data, from a revert's reason."""
    text = str(reason or "")
    return "no data" if text.startswith("no data:") else "inconclusive" if text.startswith("inconclusive:") \
        else "regression"


def false_revert_backtest(grades: list[dict], health: list[dict], start: date, today: date,
                          excluded: frozenset = frozenset(), days: int = 7, signal: str = "both",
                          sd: float = 0.3) -> Counter:
    """Spec §9 (feed audit E3): a no-op change "merged" on every night from `start`, judged one
    evaluate day at a time as `evaluate` would. Counts kept / regression / inconclusive /
    no data / open. `start` bounds which windows count; their baselines read earlier rows,
    as `decide` does in `evaluate` (review-fix7 I1). Confounders are not replayed.
    Windows overlap: not independent samples."""
    out: Counter = Counter()
    for n in range((today - start).days):
        merged = start + timedelta(days=n)
        if merged in excluded:
            continue
        entry = {"id": f"noop:{merged}", "merged_at": merged.isoformat(), "signal": signal}
        verdict, reason = "continue", ""
        for d in range(1, (today - merged).days + 1):
            verdict, reason = decide(entry, grades, health, sd, merged + timedelta(days=d), [], set(excluded), days)
            if verdict != "continue":
                break
        out[{"continue": "open", "kept": "kept", "inconclusive": "inconclusive"}.get(verdict)
            or revert_class(reason)] += 1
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
    proc = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if proc.returncode:
        raise GitError((proc.stderr or proc.stdout).strip()[:500])
    return proc.stdout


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


def _ci_then_merge(repo: str, number: int, branch: str,
                   recheck: Optional[Any] = None) -> tuple[bool, str, Optional[str]]:
    """Dispatch tests on the branch, wait for pytest on the PR's head, merge at that head.
    `recheck()` runs right before the merge; a reason from it refuses the merge."""
    head = gh("GET", f"repos/{repo}/pulls/{number}").get("head", {}).get("sha")
    dispatch_tests(repo, branch)
    conclusion = wait_for_check(repo, head)
    if conclusion != "success":
        return False, f"CI {conclusion} on {str(head)[:8]}", None
    current = gh("GET", f"repos/{repo}/pulls/{number}").get("head", {}).get("sha")
    if current != head:
        return False, f"head moved from {str(head)[:8]} to {str(current)[:8]} after CI", None
    taken = recheck() if recheck else None
    if taken:
        return False, f"lock taken during CI: {taken}", None
    merge_sha = _merge(repo, number, head)
    if merge_sha is None:
        return False, "merge refused (conflict, moved head or missing label)", None
    return True, "merged", merge_sha


FOOTER = "\n\n---\n_Generated by the evolution policy (`evolution_policy.py`)._"
ENTRY_MARK = "<!-- evolution-ledger-entry "
BOT_LOGIN = "github-actions[bot]"   # the author of every PR this module opens


def _entry_marker(entry: dict) -> str:
    """The ledger entry, hidden in the PR body: the merged PR is the durable record."""
    text = json.dumps(entry, sort_keys=True).replace("-->", "--\\u003e")   # still valid JSON
    return f"\n\n{ENTRY_MARK}{text} -->"


def _marked_entry(body: Optional[str]) -> Optional[dict]:
    start = (body or "").rfind(ENTRY_MARK)   # ours is appended last; model text sits before it
    if start < 0:
        return None
    try:
        entry = json.loads(body[start + len(ENTRY_MARK):].split(" -->", 1)[0])
    except json.JSONDecodeError:
        return None
    return entry if isinstance(entry, dict) and entry.get("id") else None


def reconcile(env: dict, today: date) -> list[dict]:
    """Rebuild the rows a run lost after a live merge or revert (commit step failed,
    runner died): a merged `auto-tune` PR with no row is measuring; a merged
    `auto-tune-revert` PR whose change still holds is reverted; a `merging` row is
    measuring once its PR merged, closed once its PR closed unmerged. Live mode only."""
    if env["mode"] != "live":
        return []
    repo = env["repo"]
    current = {str(e.get("id")): e for e in current_entries(read_ledger(LEDGER_PATH))}
    # A row lost longer ago than a whole window would have been decided already: don't
    # resurrect old merges as `measuring` (a wiped ledger would re-judge them all).
    stale = (today - timedelta(days=max(env["measurement_days"], MAX_WINDOW_DAYS))).isoformat()
    added = []
    for pr in gh("GET", f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100") or []:
        labels = {label.get("name") for label in pr.get("labels", [])}
        entry = _marked_entry(pr.get("body"))
        # Only the workflow's own PRs: a body anyone with write access can edit is not a ledger.
        if entry is None or (pr.get("user") or {}).get("login") != BOT_LOGIN:
            continue
        known = current.get(str(entry["id"]))
        why = f"its ledger row was lost; rebuilt from PR #{pr['number']}"
        # The body is editable; the head ref of a merged PR is not. Pin the marker's id to it.
        head = str((pr.get("head") or {}).get("ref") or "")
        if (known is not None and known.get("status") == "merging" and "auto-tune" in labels
                and head == known.get("branch")):   # its merge step died: settle it from the PR
            row = (dict(known, status="measuring", outcome=None, pr=pr["number"], merged_at=pr["merged_at"],
                        merge_sha=pr.get("merge_commit_sha"), reason=f"merged; measuring; settled from PR #{pr['number']}")
                   if pr.get("merged_at") else
                   dict(known, status="closed", outcome="proposal", pr=pr["number"],
                        reason=f"PR #{pr['number']} closed unmerged; settled from the PR"))
        elif not pr.get("merged_at"):
            continue
        elif ("auto-tune-revert" in labels and known is not None and known.get("status") != "closed"
                and head == revert_branch(known)):
            blocked = date.fromisoformat(pr["merged_at"][:10]) + timedelta(days=env["retry_block_days"])
            row = dict(known, status="closed", outcome="reverted", revert_pr=pr["number"],
                       decided_at=_now_iso(), blocked_until=blocked.isoformat(), reason=f"reverted; {why}")
        elif ("auto-tune" in labels and known is None and head.startswith("auto-tune/")
              and head == entry.get("branch") and pr["merged_at"][:10] >= stale
              and not any(e.get("pr") == pr["number"] or e.get("branch") == head for e in current.values())):
            row = dict(entry, status="measuring", outcome=None, pr=pr["number"], merged_at=pr["merged_at"],
                       merge_sha=pr.get("merge_commit_sha"), reason=f"merged; measuring; {why}")
        else:
            continue
        append_entry(row, LEDGER_PATH)
        current[str(row["id"])] = row
        added.append(row)
    # A reservation whose PR never opened: evaluate shares the merge's concurrency group, so
    # its run is over and the change never reached main. Free it; an open PR stays red.
    owner = repo.split("/")[0]
    for known in list(current.values()):
        if known.get("status") != "merging" or known.get("pr") or not known.get("branch"):
            continue
        try:
            if datetime.now(timezone.utc) - _parse_ts(str(known.get("proposed_at"))) < MERGING_RELEASE:
                continue
        except (ValueError, TypeError):
            pass
        if gh("GET", f"repos/{repo}/pulls?state=all&head={owner}:{known['branch']}"):
            continue
        delete_branch(repo, known["branch"])
        row = dict(known, status="closed", outcome="proposal",
                   reason="run died before its PR opened; released by reconcile")
        print(f"::warning::evolution reservation {known.get('id')} released: its PR never opened")
        append_entry(row, LEDGER_PATH)
        added.append(row)
    return added


# ── Inputs: diffs, spend, health, grades, confounders ────────────────────────

def _parsed(ref: str, path: str) -> Any:
    """A file's JSON at a ref: {} when absent there, UNPARSEABLE when it does not parse."""
    try:
        text = git("show", f"{ref}:{path}")
    except GitError:
        return {}
    except UnicodeDecodeError:   # not UTF-8 text, so not JSON either
        return UNPARSEABLE
    try:
        return json.loads(text)
    except ValueError:
        return UNPARSEABLE


def branch_diff(branch: str, remote: bool = True) -> tuple[list[str], dict[str, tuple[Any, Any]]]:
    """Changed files on the branch against origin/main, with JSON files parsed both sides.
    Live reads origin's copy (what would merge); shadow never pushes, so reads the local one.

    --no-renames lists a rename as a deletion plus an addition: with rename detection
    `git mv CLAUDE.md notes.json` lists only notes.json and the hard stop never fires."""
    git("fetch", "--quiet", "origin", "main", *([branch] if remote else []))
    ref = f"origin/{branch}" if remote else branch
    files = [f for f in git("diff", "--name-only", "--no-renames", f"origin/main...{ref}").splitlines() if f]
    docs = {p: (_parsed("origin/main", p), _parsed(ref, p)) for p in files if p.endswith(".json")}
    return files, docs


MIN_COST_ROWS = 7   # fewer nights carrying a finite cost: the spend is unknown


def _costs(rows: list[dict], days: int = 30) -> Optional[float]:
    vals = [r["cost_per_episode"] for r in rows[-days:] if _finite(r.get("cost_per_episode"))]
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
    return 30 * (own + peer) + env.get("unlogged_usd_month", 0.0)


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def collect_health(repo: str, day: date, workflow: str) -> dict:
    """One day's run health from the Actions API (UTC day)."""
    runs = gh("GET", f"repos/{repo}/actions/workflows/{workflow}/runs?created={day.isoformat()}&per_page=100")
    rows = sorted((r for r in runs.get("workflow_runs", []) if r.get("conclusion") not in (None, "skipped", "cancelled")),
                  key=lambda r: r["created_at"])
    successes = [r for r in rows if r.get("conclusion") == "success"]
    # Only failures before the night's first success need repairing; a later one (a review
    # job after the episode shipped) is not a repair (review-fix4 I1).
    first_ok = _parse_ts(successes[0]["created_at"]) if successes else None
    failures = [r for r in rows if r.get("conclusion") != "success"
                and (first_ok is None or _parse_ts(r["created_at"]) < first_ok)]
    repair: Optional[float] = None if failures else 0.0   # a clean night repairs in 0 minutes
    if failures:
        first_fail = _parse_ts(failures[0]["created_at"])
        later = [r for r in successes if _parse_ts(r["created_at"]) > first_fail]
        if later:
            repair = round((_parse_ts(later[0]["updated_at"]) - first_fail).total_seconds() / 60, 1)
    return {"date": day.isoformat(), "failed": not successes,   # zero runs is a failed night
            "repair_minutes": repair, "runs": len(rows), "cost_per_episode": None}


def day_cost(env: dict, day: date) -> Optional[float]:
    """The day's spend at list price, from the repo's own records."""
    source = env.get("cost_source")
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
    except (OSError, json.JSONDecodeError):
        return None
    vals = [v for v in vals if isinstance(v, (int, float))]
    return round(sum(vals), 4) if vals else None


def load_grades(env: dict) -> Optional[list[dict]]:
    """Per-episode grades: the podcast's podcasts/grades.jsonl (local path or raw URL).
    None when the URL could not be read."""
    source = env.get("grades_source", "")
    if source.startswith("http"):
        return fetch_peer_ledger(source, skip_bad=True)
    return read_ledger(ROOT / source) if source else []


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


def propose_from_signals(index: list[dict], env: dict, values: dict[str, Any]) -> Optional[dict]:
    """The first mapped knob whose signal fired on 2+ of the last 7 nights, one step up."""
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
    found = propose_from_signals(index, env, current_values(env))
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
        if env["mode"] == "live":   # shadow validates the local branch: nothing to push
            git("push", "--force-with-lease", "-u", "origin", branch)
    finally:
        git("checkout", "main")
    return propose(branch, found["hypothesis"], found["metric"], today=today)


# ── Propose ──────────────────────────────────────────────────────────────────

def _direction(verdict: dict) -> int:
    try:
        return _direction_of(verdict.get("old"), verdict.get("new"))
    except (TypeError, ValueError, OverflowError):   # values the validator already rejected
        return 0


def _direction_of(old: Any, new: Any) -> int:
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
    reconcile(env, today)
    own = read_ledger(LEDGER_PATH)
    files, docs = branch_diff(branch, remote=env["mode"] == "live")
    verdict = validate_change(env, files, docs, projected_monthly_usd(env))
    direction = _direction(verdict)
    entry = {"id": new_entry_id(own, today, verdict.get("knob") or branch), "repo": repo, "mode": env["mode"],
             "knob": verdict.get("knob"), "old": verdict.get("old"), "new": verdict.get("new"),
             "direction": direction, "signal": verdict.get("signal") or "both", "hypothesis": hypothesis,
             "metric": metric, "expected_direction": metric, "branch": branch, "pr": None,
             "proposed_at": _now_iso(), "merged_at": None, "status": "closed", "outcome": None,
             "reason": None, "blocked_until": None, "reasons": verdict["reasons"]}
    history = [e for e in current_entries(own) if e.get("knob") == verdict.get("knob")]

    def finish(outcome: Optional[str], reason: str, status: str = "closed", **extra: Any) -> dict:
        entry.update(outcome=_labelled(entry, outcome), reason=reason, status=status, **extra)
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
    why = f"lock held by {holder['id']}" if holder else _open_auto_tune_pr(env)   # shadow too: as live would
    blocked = retry_blocked(own, entry["knob"], direction, today)
    if why or blocked is not None:
        delete_branch(repo, branch)
        return finish("skipped", why or f"retry blocked until {blocked.isoformat()}")

    if env["mode"] != "live":
        delete_branch(repo, branch)   # the change never reaches main in shadow mode
        return finish("merged", "inside the envelope; shadow mode records instead of merging",
                      status="measuring", merged_at=_now_iso())

    # Live: hold the lock before the PR's CI wait (audit #12). The workflow pushes this row
    # to main, then `merge-reserved` opens the PR, waits for CI, re-checks and merges.
    return finish(None, "reserved; merge-reserved runs CI and merges", status="merging")


def _open_auto_tune_pr(env: dict, ignore: Optional[int] = None) -> Optional[str]:
    """Why an open auto-tune PR in either repo (other than our own `ignore`) holds the lock
    (audit #13), or None. A failed query holds it too: an unseen PR may be mid-CI."""
    for repo in (env["repo"], env.get("peer_repo") or ""):
        try:
            prs = (gh("GET", f"repos/{repo}/pulls?state=open&per_page=100") or []) if repo else None
            if not isinstance(prs, list):
                raise ValueError(f"no PR list for {repo or 'the peer repo (peer_repo unset)'}")
        except INPUT_ERRORS as exc:
            return f"lock held: open PR query failed in {repo or 'peer repo'}: {str(exc)[:120]}"
        if any({l.get("name") for l in p.get("labels", [])} & MERGEABLE_LABELS
               for p in prs if not (repo == env["repo"] and p.get("number") == ignore)):
            return f"lock held: open auto-tune PR in {repo}"
    return None


def _lock_taken(env: dict, entry: dict) -> Optional[str]:
    """Re-read this repo's ledger on main and the peer's, past any cache, right before the
    merge (audit #12): who holds the lock now, or why it can't be told; None when free."""
    try:
        git("fetch", "--quiet", "origin", "main")
        own = [json.loads(line) for line in git("show", "origin/main:evolution/ledger.jsonl").splitlines()
               if line.strip()]
    except (GitError, ValueError) as exc:
        return f"own ledger unreadable: {str(exc)[:120]}"
    # The contents API, not raw: raw's CDN leaves the query string out of its cache key (review-fix5 I1).
    try:
        data = gh("GET", f"repos/{env.get('peer_repo')}/contents/evolution/ledger.jsonl?ref=main")
        peer = _parse_ledger(base64.b64decode(data["content"]).decode("utf-8"))
    except (*INPUT_ERRORS, TypeError) as exc:
        return f"peer ledger unreadable: {str(exc)[:120]}"
    if peer is None:
        return "peer ledger unreadable"
    others = [r for r in own if isinstance(r, dict) and r.get("id") != entry["id"]]
    holder = lock_holder(others, peer, entry.get("signal") or "both")
    return f"held by {holder.get('id')}" if holder else _open_auto_tune_pr(env, ignore=entry.get("pr"))


def merge_reserved() -> Optional[dict]:
    """Live, after the workflow pushed the reservation: open the PR, wait for CI, re-read both
    ledgers and merge. Every exit settles the `merging` row; a crash leaves it holding
    (reconcile settles it from the PR, and `evaluate` goes red once it is stale)."""
    env = load_envelope()
    repo = env["repo"]
    own = read_ledger(LEDGER_PATH)
    found = next((e for e in current_entries(own) if e.get("status") == "merging" and not e.get("pr")
                  and not _stale_merging(e)), None)
    if found is None:
        return None
    entry = dict(found)
    history = [e for e in current_entries(own) if e.get("knob") == entry.get("knob") and e.get("id") != entry["id"]]

    def finish(outcome: Optional[str], reason: str, status: str = "closed", **extra: Any) -> dict:
        entry.update(outcome=outcome, reason=reason, status=status, **extra)
        append_entry(entry, LEDGER_PATH)
        return entry

    if env["mode"] != "live":
        delete_branch(repo, entry["branch"])
        return finish("skipped", f"mode is {env['mode']}; the reservation is released")
    try:
        ensure_labels(repo)
        entry["pr"] = open_pr(repo, entry["branch"], f"auto-tune: {entry['knob']} {entry['old']} → {entry['new']}",
                              _pr_body(entry["hypothesis"], entry["metric"], entry, history) + _entry_marker(entry),
                              "auto-tune")
        ok, why, merge_sha = _ci_then_merge(repo, entry["pr"], entry["branch"], lambda: _lock_taken(env, entry))
    except Exception as exc:  # noqa: BLE001 -- every exit settles the row (R5.1); a bug re-raises below
        error = exc
        ok, why, merge_sha = False, f"merge step failed: {type(exc).__name__}: {str(exc)[:200]}", None
        if entry.get("pr"):
            try:
                pr = gh("GET", f"repos/{repo}/pulls/{entry['pr']}")
            except INPUT_ERRORS:   # state unknown: keep holding; reconcile settles it from the PR
                finish(None, why, status="merging")
                raise exc
            if pr.get("merged"):
                ok, merge_sha = True, pr.get("merge_commit_sha")
    else:
        error = None
    if ok:
        row = finish(None, "merged; measuring", status="measuring", merged_at=_now_iso(), merge_sha=merge_sha)
    else:
        if entry.get("pr"):
            try:
                close_pr(repo, entry["pr"], f"Not merged: {why}. Recorded in the evolution ledger as a proposal.")
            except INPUT_ERRORS:
                why += "; the PR could not be closed"
        row = finish("proposal", why)
    if error is not None and not isinstance(error, (*INPUT_ERRORS, GitError)):
        raise error   # a bug, not an I/O failure: the row is settled, the run goes red
    return row


# ── Evaluate ─────────────────────────────────────────────────────────────────

def _aggregate(grades: list[dict], health: list[dict]) -> dict:
    g = [r["overall"] for r in grades if _finite(r.get("overall"))]
    c = [r["cost_per_episode"] for r in health if _finite(r.get("cost_per_episode"))]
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
        try:
            git("revert", "--no-edit", entry["merge_sha"])
        except GitError:
            try:
                git("revert", "--abort")
            except GitError:
                pass
            raise
        git("push", "--force-with-lease", "-u", "origin", branch)
    finally:
        git("checkout", "main")   # the workflow's ledger commit pushes HEAD to main
    return open_pr(repo, branch, f"auto-tune-revert: {entry.get('knob')} back to {entry.get('old')}",
                   f"Reverts #{entry.get('pr')}: {entry.get('reason')}" + FOOTER + _entry_marker(entry),
                   "auto-tune-revert")


def _excluded_days(entries: list[dict], current_id: Optional[str], days: int) -> set[date]:
    """Every other change's window: merge day to its decision, or to the day-14 cap if undecided."""
    out: set[date] = set()
    for e in entries:
        if e.get("id") == current_id or not e.get("merged_at"):
            continue
        start = date.fromisoformat(str(e["merged_at"])[:10])
        stop = (date.fromisoformat(str(e["decided_at"])[:10]) if e.get("decided_at")
                else start + timedelta(days=max(days, MAX_WINDOW_DAYS)))
        out |= {start + timedelta(days=i) for i in range((stop - start).days + 1)}
    return out


BACKFILL_DAYS = 14    # evaluate recovers nights lost to failed runs, this far back
INPUT_ERRORS = (GhError, OSError, ValueError, KeyError)   # an API, network or payload failure


def evaluate(today: Optional[date] = None, errors: Optional[list[str]] = None) -> list[dict]:
    """Record every night since the last health row, then judge every change being measured.

    An input that fails (runs, reconcile, grades, confounders) goes into `errors` and the
    judging goes on with the rest; `main` turns any error red after the ledger is written.
    """
    today = today or date.today()
    errors = [] if errors is None else errors
    env = load_envelope()
    repo = env["repo"]
    yesterday = today - timedelta(days=1)
    health = read_ledger(HEALTH_PATH)
    recorded = sorted(str(r.get("date"))[:10] for r in health if str(r.get("date"))[:10] <= yesterday.isoformat())
    start = date.fromisoformat(recorded[-1]) + timedelta(days=1) if recorded else yesterday
    day = max(start, yesterday - timedelta(days=BACKFILL_DAYS - 1))
    health_failed = False
    if not env.get("health_workflow"):
        raise ValueError("evolution/tunables.yaml names no health_workflow")
    while day <= yesterday:
        try:
            row = collect_health(repo, day, env["health_workflow"])
        except INPUT_ERRORS as exc:   # stop: a later night recorded past this one would make it a gap
            errors.append(f"health for {day.isoformat()}: {exc}")
            health_failed = True
            break
        if row.get("cost_per_episode") is None:
            row["cost_per_episode"] = day_cost(env, day)
        append_entry(row, HEALTH_PATH)
        health.append(row)
        day += timedelta(days=1)
    try:
        reconcile(env, today)   # after the health rows: an API blip must not lose the night
    except INPUT_ERRORS as exc:
        errors.append(f"reconcile: {exc}")
    grades = load_grades(env)
    grades_failed = grades is None
    if grades is None:
        errors.append(f"grades could not be read from {env.get('grades_source')}")
        grades = []
    sd = grader_sd(grades)
    entries = current_entries(read_ledger(LEDGER_PATH))
    # The peer's changes move these nights too (feed audit E2): their windows leave the baseline.
    peer = fetch_peer_ledger(env.get("peer_ledger_url") or "")
    try:
        peer_days = _excluded_days(current_entries(peer or []), None, env["measurement_days"])
    except (ValueError, TypeError):   # a malformed peer date: as unreadable, never a crash
        peer, peer_days = None, set()
    if peer is None:   # red only when a change needs the baseline (or holds the lock) today
        if any(e.get("status") in ("measuring", "merging") for e in entries):
            errors.append("peer ledger could not be read: no baseline this run")
        else:
            print("::warning::evolution peer ledger could not be read; nothing is being measured")
    closed = []
    for entry in entries:
        if entry.get("status") != "measuring" or not entry.get("merged_at"):
            continue
        merged = date.fromisoformat(str(entry["merged_at"])[:10])
        try:
            conf: Optional[list[dict]] = collect_confounders(
                repo, datetime.combine(merged, datetime.min.time(), timezone.utc), env,
                exclude=tuple(x for x in (entry.get("merge_sha"),) if x))
        except INPUT_ERRORS as exc:
            errors.append(f"confounders for {entry.get('id')}: {exc}")
            conf = None
        excluded = _excluded_days(entries, entry["id"], env["measurement_days"]) | peer_days
        verdict, reason = decide(entry, grades, health, sd, today, conf or [], excluded, env["measurement_days"])
        if peer is None and verdict != "continue":   # no baseline: wait, until the day-14 cap is past
            if today <= merged + timedelta(days=max(env["measurement_days"], MAX_WINDOW_DAYS)):
                continue
            verdict, reason = "inconclusive", f"the peer ledger could not be read: no baseline ({reason})"
        # On a day an input it is measured on failed, only a regression may close it: never
        # keep blind, and a fetch failure is not "no data" (review-fix4 I2).
        blind = (conf is None or (grades_failed and entry.get("signal", "both") in GRADE_SIGNALS)
                 or (health_failed and entry.get("signal", "both") in ("run_health", "both")))
        if verdict == "continue" or (blind and (verdict != "revert" or reason.startswith("no data:"))):
            continue
        if verdict == "inconclusive":   # no keep without evidence: revert it like a regression
            verdict, reason = "revert", f"inconclusive: {reason}"
        days = env["measurement_days"]
        end = min(yesterday, merged + timedelta(days=max(days, MAX_WINDOW_DAYS)))   # what decide saw
        base_g, after_g = comparable_grades(grades, merged, end, excluded, days)
        base = _aggregate(base_g, baseline_window(health, merged, excluded, days, MIN_BASELINE_HEALTH))
        after = _aggregate(after_g, [r for r in health if merged < _day(r) <= end])
        row = dict(entry, baseline=base, after=after, confounders=conf, reason=reason,
                   decided_at=_now_iso(), status="closed")
        if verdict == "revert":
            row["blocked_until"] = (today + timedelta(days=env["retry_block_days"])).isoformat()
            if entry.get("mode") != "live":
                row["outcome"] = _labelled(entry, "reverted")
            elif env["mode"] != "live":   # merged live, now paused: never release the lock with it on main
                row.update(outcome="proposal", status="stuck",
                           reason=f"live change needs revert but mode is {env['mode']}: {reason}")
            else:
                try:
                    number = open_revert_pr(repo, dict(entry, reason=reason))
                    ok, why, _ = _ci_then_merge(repo, number, revert_branch(entry))
                except (GitError, GhError) as exc:
                    ok, why, number = False, str(exc)[:200], None
                if ok:
                    row.update(outcome="reverted", revert_pr=number)
                else:
                    row.update(outcome="proposal", status="stuck", revert_pr=number,
                               reason=f"revert failed ({why}); the change may still be live: {reason}")
        else:
            row["outcome"] = _labelled(entry, verdict)
        append_entry(row, LEDGER_PATH)
        closed.append(row)
    return closed


# ── Summary and CLI ──────────────────────────────────────────────────────────

SHADOW_START = "shadow_start"


def start_shadow(today: Optional[date] = None) -> dict:
    """Mark the start of the shadow report window (once per day). A closed row with an
    id, so it never holds the lock here or as a peer row."""
    today = today or date.today()
    row = {"id": f"{SHADOW_START}:{today.isoformat()}", "event": SHADOW_START, "status": "closed",
           "date": today.isoformat(), "reason": "the shadow report window starts here"}
    existing = next((r for r in read_ledger(LEDGER_PATH) if r.get("id") == row["id"]), None)
    if existing is not None:
        return existing
    append_entry(row, LEDGER_PATH)
    return row


def _tally(counts: Counter) -> str:
    return ", ".join(f"{n} {k}" for k, n in sorted(counts.items())) or "none"


def _backtest_line(env: dict, ledger: list[dict], start: date, today: date) -> str:
    """The false-revert estimate from local rows only (no API call): health.jsonl, the
    grades evaluate reads, this ledger's live windows left out (the peer's are not)."""
    grades = load_grades(env) or []
    signal = "both" if any(_day(r) >= start for r in grades if r.get("date")) else "run_health"
    live = [e for e in current_entries(ledger) if e.get("mode") == "live"]
    days = env.get("measurement_days", 7)
    c = false_revert_backtest(grades, read_ledger(HEALTH_PATH), start, today,
                              frozenset(_excluded_days(live, None, days)), days, signal, grader_sd(grades))
    closed = c["kept"] + c["regression"] + c["inconclusive"]
    if not closed:
        return f"False-revert backtest since {start}: no no-op window has closed yet ({c['open']} open)."
    reverted = c["regression"] + c["inconclusive"]
    return (f"False-revert backtest since {start} ({'grade and run health' if signal == 'both' else 'run health only'}"
            f", windows overlap, confounders not replayed): {reverted} of {closed} closed no-op windows would have reverted "
            f"({reverted / closed:.0%}), {c['regression']} on a regression ({c['regression'] / closed:.0%}); "
            f"{c['no data']} no-data windows left out, {c['open']} still open.")


def summary(days: int = 7, today: Optional[date] = None) -> str:
    """Markdown: what was proposed and decided (would_* in shadow), anything stuck, and a
    false-revert backtest, from the later of `days` ago and the last shadow_start marker."""
    today = today or date.today()
    ledger = read_ledger(LEDGER_PATH)
    starts = [str(r.get("date"))[:10] for r in ledger if r.get("event") == SHADOW_START]
    since = max([(today - timedelta(days=days)).isoformat()] + starts)
    current = [e for e in current_entries(ledger) if not e.get("event")]
    when = [(e, str(e.get("decided_at") or e.get("proposed_at") or "")[:10]) for e in current]
    rows = [e for e, w in when if w >= since or _holds(e)]
    env = load_envelope()
    lines = [f"### Evolution ledger: {env['repo']} ({env['mode']} mode), {since} to {today.isoformat()}"]
    if starts:
        lines.append(f"Shadow clock started {max(starts)}.")
    proposed = Counter(_labelled(e, "merged") if e.get("merged_at") else (e.get("outcome") or e.get("status"))
                       for e in current if str(e.get("proposed_at") or "")[:10] >= since)
    decided = Counter(f"{e['outcome']} ({revert_class(e.get('reason'))})"
                      if e.get("outcome") in ("reverted", "would_revert") else (e.get("outcome") or e.get("status"))
                      for e in current if e.get("decided_at") and str(e["decided_at"])[:10] >= since)
    lines.append(f"Proposed since {since}: {_tally(proposed)}. Decided since {since}: {_tally(decided)}.")
    try:
        lines.append(_backtest_line(env, ledger, date.fromisoformat(max(starts) if starts else since), today))
    except (*INPUT_ERRORS, TypeError) as exc:   # the report must not fail the job
        lines.append(f"False-revert backtest unavailable: {str(exc)[:120]}")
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
    sub.add_parser("merge-reserved")
    sub.add_parser("start-shadow")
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
    elif args.cmd == "merge-reserved":
        entry = merge_reserved()
        print("No reserved change." if entry is None
              else f"{entry['knob']}: {entry['outcome'] or entry['status']} ({entry['reason']})")
    elif args.cmd == "start-shadow":
        row = start_shadow()
        print(f"Shadow report window starts {row['date']}.")
    elif args.cmd == "evaluate":
        errors: list[str] = []
        for row in evaluate(errors=errors):
            print(f"{row['knob']}: {row['outcome']} ({row['reason']})")
        stuck = [e for e in current_entries(read_ledger(LEDGER_PATH))
                 if e.get("status") == "stuck" or _stale_merging(e)]
        for e in stuck:   # red run: the change may still be live (runbook: clear by hand)
            print(f"::error::evolution change {e.get('id')} is stuck: {e.get('reason')}")
        for err in errors:   # red run, after every entry is judged and the ledger written
            print(f"::error::evolution input failed: {err}")
        if stuck or errors:
            return 1
    else:
        print(summary(args.days))
    return 0


if __name__ == "__main__":
    sys.exit(main())
