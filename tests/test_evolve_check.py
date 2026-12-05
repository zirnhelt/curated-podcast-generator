"""Envelope + check_change: the gate deciding whether an auto-tune PR stays in bounds."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from evolution import evolve
from evolution.evolve import (
    CheckResult, Spend, check_change, check_revert, load_tunables, retry_blocked,
)

TODAY = date(2026, 12, 4)
PODCAST = "config/podcast.json"


def _entry(key: str, **over) -> dict:
    e = {
        "id": key, "file": PODCAST, "path": ["tunables", key], "type": "int",
        "min": 6, "max": 16, "max_step": 2, "max_drift": 4, "anchor": 12,
        "direction": "both", "cost_when_raised": "up", "reason": "test",
    }
    e.update(over)
    return e


def _write(tmp_path: Path, entries: list[dict]) -> list[dict]:
    p = tmp_path / "tunables.yaml"
    p.write_text(yaml.safe_dump({"tunables": entries}))
    return load_tunables(p)


@pytest.fixture
def tun(tmp_path: Path) -> list[dict]:
    return _write(tmp_path, [
        _entry("brave_search_call_limit"),
        _entry("other_limit", cost_when_raised="none"),
        _entry("roundup_min_story_words", min=60, max=100, max_step=10, max_drift=20,
               anchor=70, direction="up_only", cost_when_raised="none"),
    ])


def _doc(**vals: int) -> str:
    base = {"brave_search_call_limit": 12, "other_limit": 12, "roundup_min_story_words": 70}
    base.update(vals)
    return json.dumps({"name": "x", "tunables": base}, indent=2)


def _chg(old: str, new: str, path: str = PODCAST) -> dict:
    return {path: (old, new)}


def test_load_rejects_anchor_outside_bounds(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _write(tmp_path, [_entry("a", anchor=20)])


def test_load_rejects_drift_below_step(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _write(tmp_path, [_entry("a", max_drift=1)])


def test_load_rejects_missing_key_and_bad_enums(tmp_path: Path) -> None:
    e = _entry("a")
    del e["anchor"]
    with pytest.raises(ValueError):
        _write(tmp_path, [e])
    with pytest.raises(ValueError):
        _write(tmp_path, [_entry("a", direction="sideways")])
    with pytest.raises(ValueError):
        _write(tmp_path, [_entry("a", cost_when_raised="maybe")])
    with pytest.raises(ValueError):
        _write(tmp_path, [_entry("a", type="str")])


def test_float_type_supported(tmp_path: Path) -> None:
    t = _write(tmp_path, [_entry("f", type="float", min=0.1, max=0.9, max_step=0.1,
                                 max_drift=0.2, anchor=0.5, cost_when_raised="none")])
    old = json.dumps({"tunables": {"f": 0.5}})
    new = json.dumps({"tunables": {"f": 0.6}})
    assert check_change(_chg(old, new), t, [], Spend(0.0), TODAY).ok


def test_reformat_only_is_no_change(tun: list[dict]) -> None:
    old = _doc()
    d = json.loads(old)
    new = json.dumps({"tunables": dict(reversed(list(d["tunables"].items()))), "name": "x"})
    r = check_change(_chg(old, new), tun, [], Spend(0.0), TODAY)
    assert not r.ok and any("no tunable changed" in x for x in r.reasons)


def test_one_step_within_bounds_passes(tun: list[dict]) -> None:
    r = check_change(_chg(_doc(), _doc(brave_search_call_limit=14)), tun, [], Spend(20.0), TODAY)
    assert r.ok and r.cost_up and r.tunable_id == "brave_search_call_limit"
    assert (r.old, r.new) == (12, 14)


def test_cost_up_blocked_above_target(tun: list[dict]) -> None:
    r = check_change(_chg(_doc(), _doc(brave_search_call_limit=14)), tun, [], Spend(31.0), TODAY)
    assert not r.ok


def test_projected_over_cap_blocked(tun: list[dict]) -> None:
    r = check_change(_chg(_doc(), _doc(brave_search_call_limit=10)), tun, [], Spend(34.0, 2.0), TODAY)
    assert not r.ok


def test_step_too_large(tun: list[dict]) -> None:
    r = check_change(_chg(_doc(), _doc(brave_search_call_limit=16)), tun, [], Spend(0.0), TODAY)
    assert not r.ok


def test_drift_cap_blocks_walk(tun: list[dict]) -> None:
    old = _doc(brave_search_call_limit=16)
    assert not check_change(_chg(old, _doc(brave_search_call_limit=18)), tun, [], Spend(0.0), TODAY).ok
    # 16 -> 14 is a cost reduction and back toward the anchor
    assert check_change(_chg(old, _doc(brave_search_call_limit=14)), tun, [], Spend(0.0), TODAY).ok


def test_drift_cap_blocks_walk_past_drift_but_inside_bounds(tmp_path: Path) -> None:
    t = _write(tmp_path, [_entry("k", max_drift=2, cost_when_raised="none")])
    old = json.dumps({"tunables": {"k": 14}})
    assert not check_change(_chg(old, json.dumps({"tunables": {"k": 16}})), t, [], Spend(0.0), TODAY).ok


def test_outside_bounds_may_move_back(tun: list[dict]) -> None:
    old = _doc(brave_search_call_limit=18)
    assert check_change(_chg(old, _doc(brave_search_call_limit=16)), tun, [], Spend(0.0), TODAY).ok
    assert not check_change(_chg(old, _doc(brave_search_call_limit=20)), tun, [], Spend(0.0), TODAY).ok


def test_outside_bounds_cannot_overshoot_anchor(tmp_path: Path) -> None:
    t = _write(tmp_path, [_entry("k", max_step=20, max_drift=20, cost_when_raised="none")])
    old = json.dumps({"tunables": {"k": 18}})
    assert not check_change(_chg(old, json.dumps({"tunables": {"k": 2}})), t, [], Spend(0.0), TODAY).ok


def test_direction_up_only(tun: list[dict]) -> None:
    r = check_change(_chg(_doc(), _doc(roundup_min_story_words=60)), tun, [], Spend(0.0), TODAY)
    assert not r.ok
    r = check_change(_chg(_doc(), _doc(roundup_min_story_words=80)), tun, [], Spend(0.0), TODAY)
    assert r.ok


def test_two_tunables_rejected(tun: list[dict]) -> None:
    new = _doc(brave_search_call_limit=10, other_limit=10)
    assert not check_change(_chg(_doc(), new), tun, [], Spend(0.0), TODAY).ok


def test_unlisted_key_rejected(tun: list[dict]) -> None:
    d = json.loads(_doc())
    d["tunables"]["new_knob"] = 3
    r = check_change(_chg(_doc(), json.dumps(d)), tun, [], Spend(0.0), TODAY)
    assert not r.ok


def test_unlisted_key_alongside_valid_change_rejected(tun: list[dict]) -> None:
    d = json.loads(_doc(brave_search_call_limit=10))
    d["name"] = "sneaky"
    assert not check_change(_chg(_doc(), json.dumps(d)), tun, [], Spend(0.0), TODAY).ok


def test_non_numeric_and_bool_rejected(tun: list[dict]) -> None:
    for bad in ("11", True, None):
        d = json.loads(_doc())
        d["tunables"]["brave_search_call_limit"] = bad
        assert not check_change(_chg(_doc(), json.dumps(d)), tun, [], Spend(0.0), TODAY).ok


@pytest.mark.parametrize("path", [
    "config/prompts.json", "evolution/tunables.yaml", ".github/workflows/evolve.yml",
    "podcast_generator.py", "requirements.txt",
])
def test_protected_path_rejected(tun: list[dict], path: str) -> None:
    r = check_change({path: ("a", "b")}, tun, [], Spend(0.0), TODAY)
    assert not r.ok


def test_protected_alongside_valid_change_rejected(tun: list[dict]) -> None:
    ch = _chg(_doc(), _doc(brave_search_call_limit=14))
    ch["podcast_generator.py"] = ("a", "b")
    assert not check_change(ch, tun, [], Spend(0.0), TODAY).ok


def test_unknown_file_and_missing_side_rejected(tun: list[dict]) -> None:
    assert not check_change({"config/other.json": ("{}", "{}")}, tun, [], Spend(0.0), TODAY).ok
    assert not check_change({PODCAST: (None, _doc())}, tun, [], Spend(0.0), TODAY).ok
    assert not check_change({PODCAST: (_doc(), "{not json")}, tun, [], Spend(0.0), TODAY).ok


def test_empty_change_rejected(tun: list[dict]) -> None:
    assert not check_change({}, tun, [], Spend(0.0), TODAY).ok


def _ev(days_ago: int, tunable: str = "brave_search_call_limit", event: str = "reverted") -> dict:
    from datetime import datetime, timedelta, timezone
    at = datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc) - timedelta(days=days_ago)
    return {"event": event, "tunable": tunable, "at": at.isoformat()}


def test_retry_blocked_at_13_days_free_at_15() -> None:
    assert retry_blocked([_ev(13)], "brave_search_call_limit", TODAY)
    assert not retry_blocked([_ev(15)], "brave_search_call_limit", TODAY)
    assert not retry_blocked([_ev(1, tunable="other")], "brave_search_call_limit", TODAY)
    assert not retry_blocked([_ev(1, event="kept")], "brave_search_call_limit", TODAY)


def test_check_change_honours_retry_block(tun: list[dict]) -> None:
    ch = _chg(_doc(), _doc(brave_search_call_limit=10))
    assert not check_change(ch, tun, [_ev(13)], Spend(0.0), TODAY).ok
    assert check_change(ch, tun, [_ev(15)], Spend(0.0), TODAY).ok


def test_json_leaf_changes_markers() -> None:
    ch = evolve.json_leaf_changes({"a": 1, "b": [1, 2], "c": {"d": 1}}, {"a": 1, "b": [1, 3], "e": 2})
    got = {p: (o, n) for p, o, n in ch}
    assert got[("b",)] == ([1, 2], [1, 3])
    assert got[("c",)][1] is evolve.MISSING or got[("c", "d")][1] is evolve.MISSING
    assert got[("e",)][0] is evolve.MISSING


def test_revert_must_be_exact_inverse() -> None:
    rec = {PODCAST: ("OLD", "NEW")}
    assert check_revert({PODCAST: ("NEW", "OLD")}, rec).ok
    assert not check_revert({PODCAST: ("NEW", "OLD"), "README.md": ("a", "b")}, rec).ok
    assert not check_revert({PODCAST: ("NEW", "OTHER")}, rec).ok
    assert not check_revert({}, rec).ok


def test_shipped_tunables_yaml_loads() -> None:
    from config_loader import load_tunable_values
    t = load_tunables()
    vals = load_tunable_values()
    assert len(t) == 14
    assert {e["id"]: e["anchor"] for e in t} == vals
    assert all(e["path"] == ["tunables", e["id"]] and e["file"] == PODCAST for e in t)
    assert isinstance(CheckResult(True, []), CheckResult)


def test_type_flip_same_value_is_no_change(tmp_path: Path) -> None:
    t = _write(tmp_path, [_entry("f", type="float", min=0.0, max=5.0, max_step=1.0,
                                 max_drift=2.0, anchor=1.0, cost_when_raised="none")])
    r = check_change(_chg('{"tunables": {"f": 1}}', '{"tunables": {"f": 1.0}}'), t, [], Spend(0.0), TODAY)
    assert not r.ok and any("no tunable changed" in x for x in r.reasons)


def test_nonfinite_spend_rejected(tun: list[dict]) -> None:
    ch = _chg(_doc(), _doc(brave_search_call_limit=14))
    for bad in (float("nan"), float("inf")):
        assert not check_change(ch, tun, [], Spend(bad), TODAY).ok
        assert not check_change(ch, tun, [], Spend(1.0, bad), TODAY).ok


def test_nonfinite_value_rejected(tmp_path: Path) -> None:
    t = _write(tmp_path, [_entry("f", type="float", min=0.0, max=5.0, max_step=1.0,
                                 max_drift=2.0, anchor=1.0, cost_when_raised="none")])
    for old, new in (("NaN", "1.5"), ("1.0", "NaN"), ("Infinity", "1.5")):
        ch = _chg('{"tunables": {"f": %s}}' % old, '{"tunables": {"f": %s}}' % new)
        assert not check_change(ch, t, [], Spend(0.0), TODAY).ok


# --- Shared core (identical in both repos): fitting_only and opml_add -------------

_OPML_OLD = """<?xml version='1.0' encoding='utf-8'?>
<opml version="2.0">
  <head><title>t</title></head>
  <body>
    <outline type="rss" text="A" title="A" xmlUrl="https://a.example/feed" htmlUrl="" />
    <outline text="Folder" title="Folder"><outline type="rss" text="B" title="B" xmlUrl="https://b.example/feed" /></outline>
  </body>
</opml>
"""
_CANDS = [
    {"xmlUrl": "https://c1.example/feed", "title": "C1", "score": 80, "htmlUrl": ""},
    {"xmlUrl": "https://c2.example/feed", "title": "C2", "score": 70, "htmlUrl": ""},
    {"xmlUrl": "https://c3.example/feed", "title": "C3", "score": 66, "htmlUrl": ""},
    {"xmlUrl": "https://low.example/feed", "title": "Low", "score": 60, "htmlUrl": ""},
]
_SOURCES_ADD = {
    "id": "sources.add", "file": "feeds.opml", "path": ["outline"], "type": "opml_add",
    "min": 0, "max": 2, "max_step": 2, "max_drift": 2, "anchor": 0,
    "direction": "up_only", "cost_when_raised": "up",
}
_WEIGHT = {
    "id": "scoring_weights.general.w_quality", "file": "config/scoring_weights.json",
    "path": ["general", "w_quality"], "type": "float", "min": 0.1, "max": 0.3,
    "max_step": 0.05, "max_drift": 0.1, "anchor": 0.2, "direction": "both",
    "cost_when_raised": "none", "fitting_only": True,
}


def _shared_load(tmp_path: Path, entries: list[dict], extra: dict | None = None) -> list[dict]:
    p = tmp_path / "shared_tunables.yaml"
    p.write_text(yaml.safe_dump({"tunables": entries, **(extra or {})}))
    return load_tunables(p)


def _opml_with(*urls: str, base: str = _OPML_OLD) -> str:
    rows = "".join(f'    <outline type="rss" text="{u}" title="{u}" xmlUrl="{u}" htmlUrl="" />\n'
                   for u in urls)
    return base.replace("  </body>", rows + "  </body>")


def _opml_check(tmp_path: Path, new: str, cands: list[dict] | None = _CANDS,
                spend: float = 0.0) -> CheckResult:
    t = _shared_load(tmp_path, [_SOURCES_ADD])
    return check_change({"feeds.opml": (_OPML_OLD, new)}, t, [], Spend(spend), TODAY,
                        source_candidates=cands)


def test_fitting_only_rejected_always(tmp_path: Path) -> None:
    t = _shared_load(tmp_path, [_WEIGHT])
    old = json.dumps({"general": {"w_quality": 0.2}})
    new = json.dumps({"general": {"w_quality": 0.25}})
    r = check_change({"config/scoring_weights.json": (old, new)}, t, [], Spend(0.0), TODAY)
    assert not r.ok
    assert any("fitting_only: no fitter (fit_ref unsupported)" in x for x in r.reasons)


def test_load_rejects_non_bool_fitting_only(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _shared_load(tmp_path, [{**_WEIGHT, "fitting_only": "yes"}])


def test_load_accepts_opml_add_and_ignores_calibration_block(tmp_path: Path) -> None:
    t = _shared_load(tmp_path, [_SOURCES_ADD, _WEIGHT],
                     {"calibration": {"forbidden": ["x"], "global_caps": {"a": 1}}})
    assert [e["id"] for e in t] == ["sources.add", "scoring_weights.general.w_quality"]


def test_opml_add_two_candidates_ok(tmp_path: Path) -> None:
    r = _opml_check(tmp_path, _opml_with("https://c1.example/feed", "https://c2.example/feed"))
    assert r.ok, r.reasons
    assert r.tunable_id == "sources.add" and r.cost_up
    assert (r.old, r.new) == (3, 5)  # outline counts before and after


def test_opml_add_three_fails(tmp_path: Path) -> None:
    new = _opml_with("https://c1.example/feed", "https://c2.example/feed", "https://c3.example/feed")
    assert not _opml_check(tmp_path, new).ok


def test_opml_removal_fails(tmp_path: Path) -> None:
    new = _OPML_OLD.replace(
        '    <outline type="rss" text="A" title="A" xmlUrl="https://a.example/feed" htmlUrl="" />\n', "")
    assert not _opml_check(tmp_path, new).ok
    assert not _opml_check(tmp_path, _opml_with("https://c1.example/feed", base=new)).ok


def test_opml_attribute_change_fails(tmp_path: Path) -> None:
    changed = _OPML_OLD.replace('text="A" title="A"', 'text="A" title="A2"')
    assert not _opml_check(tmp_path, _opml_with("https://c1.example/feed", base=changed)).ok
    retired = _OPML_OLD.replace('type="rss" text="A"', 'type="retired" text="A"')
    assert not _opml_check(tmp_path, retired).ok
    moved = _OPML_OLD.replace("https://a.example/feed", "https://c1.example/feed")
    assert not _opml_check(tmp_path, moved).ok


def test_opml_unlisted_or_low_score_fails(tmp_path: Path) -> None:
    assert not _opml_check(tmp_path, _opml_with("https://nope.example/feed")).ok
    assert not _opml_check(tmp_path, _opml_with("https://low.example/feed")).ok
    assert not _opml_check(tmp_path, _opml_with("https://c1.example/feed"), cands=None).ok


def test_opml_garbage_fails(tmp_path: Path) -> None:
    assert not _opml_check(tmp_path, "<opml><body><outline").ok
    dtd = ('<?xml version="1.0"?><!DOCTYPE opml [<!ENTITY x "y">]>'
           + _OPML_OLD.split("?>", 1)[1])
    assert not _opml_check(tmp_path, dtd).ok


def test_opml_duplicate_or_nested_addition_fails(tmp_path: Path) -> None:
    dup = _opml_with("https://c1.example/feed", "https://c1.example/feed")
    assert not _opml_check(tmp_path, dup).ok
    nested = _OPML_OLD.replace("  </body>", '    <outline type="rss" text="C" xmlUrl="https://c1.example/feed">'
                               '<outline type="rss" text="D" xmlUrl="https://c2.example/feed" /></outline>\n  </body>')
    assert not _opml_check(tmp_path, nested).ok


def test_opml_no_change_is_no_tunable_changed(tmp_path: Path) -> None:
    r = _opml_check(tmp_path, _OPML_OLD.replace("  <body>", "  <body>\n"))
    assert not r.ok and any("no tunable changed" in x for x in r.reasons)


def test_opml_add_cost_up_blocked_over_target(tmp_path: Path) -> None:
    assert not _opml_check(tmp_path, _opml_with("https://c1.example/feed"), spend=30.0).ok


def test_opml_add_never_reaches_numeric_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: object, **k: object) -> None:
        raise AssertionError("numeric leaf logic ran on an opml_add tunable")
    monkeypatch.setattr(evolve, "_check_value", boom)
    monkeypatch.setattr(evolve, "json_leaf_changes", boom)
    assert _opml_check(tmp_path, _opml_with("https://c1.example/feed")).ok
