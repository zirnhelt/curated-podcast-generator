"""Evolution policy, podcast side. The module is a verbatim copy of super-rss-feed's
evolution_policy.py, where its full suite lives; these tests pin this repo's envelope,
the copy's version, and the podcast-only wiring (signals in the review index)."""
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

import evolution_policy as ev

ROOT = Path(__file__).resolve().parent.parent
# Bump together with super-rss-feed's copy; a mismatch means the copies diverged.
SHARED_MODULE_VERSION = "1.0.2"


@pytest.fixture
def env():
    return ev.load_envelope()


def test_module_copy_version():
    assert ev.__version__ == SHARED_MODULE_VERSION


def test_shadow_by_default(env):
    assert env["mode"] == "shadow"
    assert env["repo"] == "zirnhelt/curated-podcast-generator"
    assert env["peer_ledger_url"].endswith("/super-rss-feed/main/evolution/ledger.jsonl")


def test_knob_baselines_match_runtime_block(env):
    runtime = json.loads((ROOT / "config" / "podcast.json").read_text())["runtime"]
    for name, knob in env["knobs"].items():
        assert knob["path"][0] == "runtime", name
        assert runtime[knob["path"][1]] == knob["baseline"], name
        assert knob["min"] <= knob["baseline"] <= knob["max"], name


def test_every_config_file_but_podcast_json_is_forbidden(env):
    for path in (ROOT / "config").iterdir():
        rel = f"config/{path.name}"
        if path.name == "podcast.json":
            assert not ev._matches_any(rel, env["forbidden_paths"])
        else:
            assert ev._matches_any(rel, env["forbidden_paths"]), rel


def test_trace_and_hosts_cannot_auto_merge(env):
    doc = json.loads((ROOT / "config" / "podcast.json").read_text())
    trace = json.loads(json.dumps(doc))
    trace["trace"]["verdict"] = "Adequate"
    v = ev.validate_change(env, ["config/podcast.json"], {"config/podcast.json": (doc, trace)}, 20.0)
    assert not v["auto_ok"]
    v = ev.validate_change(env, ["config/hosts.json"], {"config/hosts.json": ({}, {"x": 1})}, 20.0)
    assert not v["auto_ok"]


def test_runtime_timeout_step_auto_ok(env):
    doc = json.loads((ROOT / "config" / "podcast.json").read_text())
    new = json.loads(json.dumps(doc))
    new["runtime"]["storyboard_batch_timeout_s"] = 420
    v = ev.validate_change(env, ["config/podcast.json"], {"config/podcast.json": (doc, new)}, None)
    assert v["auto_ok"], v["reasons"]
    assert v["signal"] == "run_health"


def test_brave_raise_needs_a_spend_projection(env):
    doc = json.loads((ROOT / "config" / "podcast.json").read_text())
    new = json.loads(json.dumps(doc))
    new["runtime"]["brave_search_call_limit"] = 14
    assert not ev.validate_change(env, ["config/podcast.json"], {"config/podcast.json": (doc, new)}, None)["auto_ok"]
    assert ev.validate_change(env, ["config/podcast.json"], {"config/podcast.json": (doc, new)}, 30.0)["auto_ok"]
    assert not ev.validate_change(env, ["config/podcast.json"], {"config/podcast.json": (doc, new)}, 34.8)["auto_ok"]


def test_only_timeouts_have_an_automatic_proposer(env):
    raisers = [n for n, k in env["knobs"].items() if k.get("raise_on")]
    assert raisers == ["runtime.storyboard_batch_timeout_s"]


def test_storyboard_degrade_text_matches_the_rule(env):
    # The rule's evidence must match the degrade() detail podcast_generator writes.
    source = (ROOT / "podcast_generator.py").read_text()
    rule = env["knobs"]["runtime.storyboard_batch_timeout_s"]["raise_on"]
    assert 'degrade("script/storyboard-batch",' in source
    assert rule["evidence"] in source


def test_signals_proposer_reads_the_review_index_shape(env):
    nights = [{"date": (date(2026, 12, 4) - timedelta(days=i)).isoformat(),
               "signals": {"degraded:script/storyboard-batch": "degrade() row: batch not finished in 300s"}}
              for i in range(2)]
    out = ev.propose_from_signals(nights, env, ev.current_values(env))
    assert out["knob"] == "runtime.storyboard_batch_timeout_s" and out["new"] == 420


def test_index_entry_keeps_run_signals(tmp_path, monkeypatch):
    import episode_review as er
    monkeypatch.setattr(er, "INDEX_FILE", tmp_path / "index.json")
    er.update_index("2026-12-04", "t", "<p>x</p>", signals={"degraded:script/storyboard-batch": "batch not finished"})
    entry = json.loads((tmp_path / "index.json").read_text())[0]
    assert entry["signals"] == {"degraded:script/storyboard-batch": "batch not finished"}


def test_real_envelope_keeps_its_signal_sources():
    """The evaluator's inputs must survive load_envelope (2026-12-05: they were dropped and
    the evaluator 404'd every night on the curator's generate-feed.yml)."""
    real = ev.load_envelope(ev.ENVELOPE_PATH)
    assert real["health_workflow"] == "daily-podcast.yml"
    assert (ev.ROOT / ".github" / "workflows" / real["health_workflow"]).exists()
    assert real["cost_source"] == "review_index"
    assert real["grades_source"] == "podcasts/grades.jsonl"
    assert real["signals_index"] == "podcasts/reviews/index.json"


def test_month_old_signals_cannot_raise_a_timeout(env):
    # Reviews stopped for a month: the newest index entries fired, but they are stale.
    nights = [{"date": (date(2026, 11, 1) - timedelta(days=i)).isoformat(),
               "signals": {"degraded:script/storyboard-batch": "degrade() row: batch not finished in 300s"}}
              for i in range(2)]
    assert ev.propose_from_signals(nights, env, ev.current_values(env), today=date(2026, 12, 4)) is None


def test_evaluation_is_committed_before_the_proposer_runs():
    # A failed signal proposal must not cost the night's health row (CodeRabbit on #629).
    import yaml
    steps = yaml.safe_load((ROOT / ".github/workflows/evolution.yml").read_text())["jobs"]["evaluate"]["steps"]
    names = [s.get("name", "") for s in steps]
    commit = next(i for i, n in enumerate(names) if "Commit the evaluation" in n)
    propose = next(i for i, n in enumerate(names) if "propose" in n.lower() and "Commit" not in n)
    assert commit < propose
    assert "evolution_policy.py evaluate" not in steps[propose].get("run", "")


def test_rollback_does_not_wait_on_the_suite_but_the_proposer_does():
    # A red suite on main must not stop a revert (CodeRabbit on #631); it gates the proposer only.
    import yaml
    steps = yaml.safe_load((ROOT / ".github/workflows/evolution.yml").read_text())["jobs"]["evaluate"]["steps"]
    names = [s.get("name", "") for s in steps]
    order = [names.index(n) for n in ("Evaluate measured changes", "Commit the evaluation",
                                      "Validate before proposing", "Propose from run signals")]
    assert order == sorted(order)
    assert steps[names.index("Commit the evaluation")]["with"]["fatal"] == "true"
    assert "git pull" not in steps[names.index("Propose from run signals")]["run"]
