"""Reliability knobs live in config/podcast.json -> runtime (the evolution envelope's
podcast-side knobs). Precedence: environment variable > runtime block > code default."""
import json
from pathlib import Path

import config_loader

ROOT = Path(__file__).resolve().parent.parent
DEFAULTS = {
    "expand_max_passes": 1,
    "brave_search_call_limit": 12,
    "brave_deep_dive_call_limit": 16,
    "brave_event_call_limit": 40,
    "brave_answers_call_limit": 8,
    "batch_poll_timeout_s": 1200,
    "storyboard_batch_timeout_s": 300,
}


def test_runtime_block_holds_todays_values():
    runtime = json.loads((ROOT / "config" / "podcast.json").read_text())["runtime"]
    assert runtime == DEFAULTS


def test_runtime_defaults_match_constants():
    import podcast_generator as pg
    assert pg.EXPAND_MAX_PASSES == 1
    assert pg.BRAVE_SEARCH_CALL_LIMIT == 12
    assert pg.BRAVE_DEEP_DIVE_CALL_LIMIT == 16
    assert pg.BRAVE_EVENT_CALL_LIMIT == 40
    assert pg.BRAVE_ANSWERS_CALL_LIMIT == 8
    assert pg.BATCH_POLL_TIMEOUT == 1200
    assert pg.STORYBOARD_BATCH_TIMEOUT == 300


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
