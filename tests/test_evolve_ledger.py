"""Ledger, cross-repo lock. Tests use tmp_path only."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from evolution import evolve
from evolution.evolve import (
    EVENTS, LEDGER_KEYS, append_event, live_change, lock_held, read_ledger,
)

GOLDEN = Path(__file__).parent / "fixtures" / "evolution_ledger_golden.jsonl"


def _ev(cid: str, event: str) -> dict:
    return {"change_id": cid, "event": event}


def test_golden_ledger_schema() -> None:
    rows = read_ledger(GOLDEN.read_text(encoding="utf-8"))
    assert [r["event"] for r in rows] == list(EVENTS)
    for r in rows:
        assert tuple(r) == LEDGER_KEYS


def test_append_rejects_unknown_event(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        append_event(tmp_path / "l.jsonl", {"change_id": "a", "event": "bogus"})
    with pytest.raises(ValueError):
        append_event(tmp_path / "l.jsonl", {"change_id": "a", "event": "merged", "zzz": 1})


def test_append_is_atomic_rewrite(tmp_path: Path) -> None:
    p = tmp_path / "l.jsonl"
    first = append_event(p, _ev("a", "proposed"))
    second = append_event(p, _ev("a", "merged"))
    rows = read_ledger(p.read_text(encoding="utf-8"))
    assert rows == [first, second]
    assert tuple(second) == LEDGER_KEYS and second["at"].endswith("+00:00")
    assert second["pr"] is None
    assert not list(tmp_path.glob("*.tmp"))


def test_read_ledger_skips_blank_raises_on_bad() -> None:
    assert read_ledger('\n{"a": 1}\n\n') == [{"a": 1}]
    with pytest.raises(ValueError):
        read_ledger("{nope")


def test_live_change_open_until_closed() -> None:
    evs = [_ev("a", "proposed"), _ev("a", "merged")]
    assert live_change(evs)["change_id"] == "a"
    for closer in ("kept", "reverted", "shadow-closed"):
        assert live_change(evs + [_ev("a", closer)]) is None
    assert live_change([]) is None


def test_shadow_counts_as_live() -> None:
    assert live_change([_ev("s", "shadow")])["event"] == "shadow"


def test_lock_sibling_404_is_free() -> None:
    assert lock_held([], "", 0) == (False, "")


def test_lock_sibling_error_is_held() -> None:
    held, why = lock_held([], None, 0)
    assert held and "sibling" in why


def test_lock_open_pr_is_held() -> None:
    assert lock_held([], "", 1)[0]


def test_lock_own_live_is_held() -> None:
    assert lock_held([_ev("a", "merged")], "", 0)[0]


def test_lock_sibling_live_is_held() -> None:
    text = json.dumps(_ev("x", "shadow")) + "\n"
    assert lock_held([], text, 0)[0]
    closed = text + json.dumps(_ev("x", "kept")) + "\n"
    assert lock_held([], closed, 0) == (False, "")


def test_lock_sibling_unparseable_is_held() -> None:
    held, why = lock_held([], "{broken", 0)
    assert held and "sibling" in why


def test_fetch_text(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error
    import urllib.request

    def boom(code):
        def f(*a, **k):
            raise urllib.error.HTTPError("u", code, "m", {}, None)
        return f

    monkeypatch.setattr(urllib.request, "urlopen", boom(404))
    assert evolve.fetch_text("http://x") == ""
    monkeypatch.setattr(urllib.request, "urlopen", boom(500))
    assert evolve.fetch_text("http://x") is None

    def raises(*a, **k):
        raise TimeoutError()
    monkeypatch.setattr(urllib.request, "urlopen", raises)
    assert evolve.fetch_text("http://x") is None


def test_missing_change_id_stays_live() -> None:
    evs = [{"event": "merged", "tunable": "x"}, {"event": "reverted", "tunable": "y"}]
    assert live_change(evs) is not None
    sib = json.dumps({"event": "shadow"}) + "\n" + json.dumps({"event": "kept", "change_id": None}) + "\n"
    assert lock_held([], sib, 0)[0]


def test_append_requires_change_id(tmp_path: Path) -> None:
    for bad in ({"event": "merged"}, {"event": "merged", "change_id": ""}):
        with pytest.raises(ValueError):
            append_event(tmp_path / "l.jsonl", bad)


def test_lock_sibling_unknown_event_is_held() -> None:
    text = json.dumps({"change_id": "x", "event": "Merged"}) + "\n"
    held, why = lock_held([], text, 0)
    assert held and "Merged" in why
