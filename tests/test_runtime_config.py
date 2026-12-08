"""Reliability knobs live in config/podcast.json -> runtime (the evolution envelope's
podcast-side knobs). Precedence: environment variable > runtime block > code default."""
import json
from pathlib import Path

import pytest

import config_loader
import evolution_policy as ev

ROOT = Path(__file__).resolve().parent.parent
ENV = ev.load_envelope()
# Constant names, per runtime key. The values are whatever the live block holds: a legal
# auto-tune changes them, so no test here pins them (audit #4; fix pair 6, R6.1).
CONSTANTS = {
    "expand_max_passes": "EXPAND_MAX_PASSES",
    "brave_search_call_limit": "BRAVE_SEARCH_CALL_LIMIT",
    "brave_deep_dive_call_limit": "BRAVE_DEEP_DIVE_CALL_LIMIT",
    "brave_event_call_limit": "BRAVE_EVENT_CALL_LIMIT",
    "brave_answers_call_limit": "BRAVE_ANSWERS_CALL_LIMIT",
    "batch_poll_timeout_s": "BATCH_POLL_TIMEOUT",
    "storyboard_batch_timeout_s": "STORYBOARD_BATCH_TIMEOUT",
}


def _runtime() -> dict:
    return json.loads((ROOT / "config" / "podcast.json").read_text())["runtime"]


def test_runtime_block_is_inside_the_envelope():
    runtime = _runtime()
    assert set(runtime) == set(CONSTANTS)
    for name, knob in ENV["knobs"].items():
        assert ev.check_knob(knob, runtime[knob["path"][1]], runtime[knob["path"][1]]) == [], name


def test_runtime_constants_read_the_block():
    import podcast_generator as pg
    for key, const in CONSTANTS.items():
        assert getattr(pg, const) == _runtime()[key], const


def _legal_steps() -> list[tuple[str, int, int]]:
    """Every one-step move the validator would pass from today's values, both directions."""
    runtime = _runtime()
    out = []
    for name, knob in ENV["knobs"].items():
        old = runtime[knob["path"][1]]
        out += [(name, old, new) for new in (old - knob["max_step"], old + knob["max_step"])
                if not ev.check_knob(knob, old, new)]
    return out


def _guards_hold(runtime: dict) -> None:
    """The invariants podcast_generator assumes between a tunable and a fixed constant."""
    import podcast_generator as pg
    # The event sweep draws on the deep-dive meter; fact resolution needs 4 calls left (audit #6).
    assert runtime["brave_deep_dive_call_limit"] >= pg.EVENT_RESEARCH_SEARCH_LIMIT + 4
    assert runtime["brave_answers_call_limit"] >= pg.SCRIPT_QUESTION_LIMIT


@pytest.mark.parametrize("name,old,new", _legal_steps(), ids=lambda v: str(v))
def test_a_legal_step_keeps_the_guards(name, old, new, tmp_path, monkeypatch):
    # Fix pair 6 (R6.2): a tune the validator passes must never break main.
    knob = ENV["knobs"][name]
    (tmp_path / "podcast.json").write_text((ROOT / "config" / "podcast.json").read_text())
    ev.apply_knob_text(tmp_path / "podcast.json", list(knob["path"]), new)
    monkeypatch.setattr(config_loader, "CONFIG_DIR", tmp_path)
    runtime = config_loader.load_runtime()
    assert runtime[knob["path"][1]] == new
    _guards_hold(runtime)


def test_no_reachable_value_breaks_a_guard():
    # The envelope's floor and ceiling (bounds and drift), not just one step from today.
    for side in (min, max):
        runtime = {}
        for knob in ENV["knobs"].values():
            lo = max(knob["min"], knob["baseline"] - knob["drift_budget"])
            hi = min(knob["max"], knob["baseline"] + knob["drift_budget"])
            runtime[knob["path"][1]] = side(lo, hi)
        _guards_hold(runtime)


def test_env_overrides_runtime(monkeypatch):
    monkeypatch.setattr(config_loader, "load_runtime", lambda: {"batch_poll_timeout_s": 900})
    monkeypatch.setenv("PODCAST_BATCH_TIMEOUT", "600")
    assert config_loader.runtime_int("batch_poll_timeout_s", "PODCAST_BATCH_TIMEOUT", 1200) == 600


def test_runtime_overrides_default(monkeypatch):
    monkeypatch.setattr(config_loader, "load_runtime", lambda: {"batch_poll_timeout_s": 900})
    monkeypatch.delenv("PODCAST_BATCH_TIMEOUT", raising=False)
    assert config_loader.runtime_int("batch_poll_timeout_s", "PODCAST_BATCH_TIMEOUT", 1200) == 900


def test_missing_runtime_falls_back_to_default(monkeypatch):
    monkeypatch.setattr(config_loader, "load_runtime", lambda: {})
    monkeypatch.delenv("PODCAST_BATCH_TIMEOUT", raising=False)
    assert config_loader.runtime_int("batch_poll_timeout_s", "PODCAST_BATCH_TIMEOUT", 1200) == 1200


def test_load_runtime_survives_a_missing_block(tmp_path, monkeypatch):
    (tmp_path / "podcast.json").write_text(json.dumps({"title": "x"}))
    monkeypatch.setattr(config_loader, "CONFIG_DIR", tmp_path)
    assert config_loader.load_runtime() == {}
