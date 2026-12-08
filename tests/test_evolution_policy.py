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
SHARED_MODULE_VERSION = "1.0.3"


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


# ── Ledger integrity (gap PR 1: audits X1, #10/f10, X3, rf5-I2) ──────────────
# Identical block in both repos: a synthetic envelope, no network, so the shared
# module's ledger behaviour is pinned wherever the module ships.

LEDGER_DAY = date(2026, 12, 8)
LEDGER_ENV = {"repo": "o/r", "mode": "shadow", "peer_ledger_url": "", "measurement_days": 7,
              "retry_block_days": 14, "health_workflow": "w"}
LEDGER_VERDICT = {"auto_ok": True, "knob": "runtime.k", "old": 1, "new": 2, "signal": "run_health",
                  "reasons": []}


@pytest.fixture
def ledger_world(monkeypatch, tmp_path):
    state = {"env": dict(LEDGER_ENV)}
    monkeypatch.setattr(ev, "LEDGER_PATH", tmp_path / "ledger.jsonl")
    monkeypatch.setattr(ev, "HEALTH_PATH", tmp_path / "health.jsonl")
    monkeypatch.setattr(ev, "load_envelope", lambda path=None: state["env"])
    monkeypatch.setattr(ev, "branch_diff", lambda branch: ([], {}))
    monkeypatch.setattr(ev, "projected_monthly_usd", lambda env: 0.0)
    monkeypatch.setattr(ev, "validate_change", lambda *a: dict(LEDGER_VERDICT))
    monkeypatch.setattr(ev, "fetch_peer_ledger", lambda url, timeout=10: [])
    monkeypatch.setattr(ev, "git", lambda *a: "")
    monkeypatch.setattr(ev, "gh", lambda *a, **k: {})
    monkeypatch.setattr(ev, "collect_health", lambda repo, day, wf: {
        "date": day.isoformat(), "failed": False, "repair_minutes": None, "cost_per_episode": 1.0})
    monkeypatch.setattr(ev, "load_grades", lambda env: [])
    monkeypatch.setattr(ev, "collect_confounders", lambda *a, **k: [])
    monkeypatch.setattr(ev, "decide", lambda *a, **k: ("continue", ""))
    return state


def test_same_day_rerun_never_masks_a_measuring_change(ledger_world):
    # X1: the second run's `skipped` row used to share the id and release the lock.
    first = ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)
    second = ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)
    assert first["status"] == "measuring" and second["outcome"] == "skipped"
    assert second["id"] != first["id"]
    assert ev.lock_holder(ev.read_ledger(ev.LEDGER_PATH), [], "run_health")["id"] == first["id"]


def test_every_proposal_gets_its_own_id(ledger_world):
    ids = [ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)["id"] for _ in range(3)]
    assert ids == ["2026-12-08:runtime.k:1", "2026-12-08:runtime.k:2", "2026-12-08:runtime.k:3"]


def test_a_stray_row_never_frees_a_holding_id():
    # A pre-1.0.3 ledger can already hold a `skipped` row under a measuring change's id.
    rows = [{"id": "d:k", "status": "measuring"}, {"id": "d:k", "status": "closed", "outcome": "skipped"}]
    assert [e["status"] for e in ev.current_entries(rows)] == ["measuring"]
    assert ev.lock_holder(rows, [], "run_health")["id"] == "d:k"
    decided = rows + [{"id": "d:k", "status": "closed", "outcome": "kept", "decided_at": "2026-12-15T00:00:00Z"}]
    assert ev.current_entries(decided)[0]["outcome"] == "kept"
    assert ev.lock_holder(decided, [], "run_health") is None


@pytest.mark.parametrize("own", [
    [{"status": "closed"}],                                   # no id
    [{"status": "measuring"}, {"status": "closed"}],          # id-less rows never collapse
    [{"id": "a", "status": "merging"}],                       # unknown status
    [{"id": "a"}],                                            # no status
])
def test_lock_fails_closed_on_own_rows(own):
    assert ev.lock_holder(own, [], "run_health") is not None


@pytest.mark.parametrize("peer", [
    [{"id": "p", "status": "measuring"}],                     # no signal
    [{"id": "p", "status": "measuring", "signal": "typo"}],   # unknown signal
    [{"id": "p", "status": "merging", "signal": "grade"}],    # unknown status
    [{"status": "closed", "signal": "run_health"}],           # no id
])
def test_lock_fails_closed_on_peer_rows(peer):
    assert ev.lock_holder([], peer, "both") is not None


def test_lock_free_only_on_known_closed_rows():
    own = [{"id": "a", "status": "measuring"},
           {"id": "a", "status": "closed", "outcome": "kept", "decided_at": "2026-12-08T00:00:00Z"}]
    peer = [{"id": "p", "status": "measuring", "signal": "run_health"}, {"id": "q", "status": "closed"}]
    assert ev.lock_holder(own, peer, "both") is None


def test_evaluate_exits_nonzero_while_a_revert_is_stuck(ledger_world, capsys):
    # X3: a stuck revert used to leave the job green for up to six days.
    assert ev.main(["evaluate"]) == 0
    ev.append_entry({"id": "s", "knob": "runtime.k", "status": "stuck", "outcome": "proposal",
                     "reason": "revert failed (CI failure)", "decided_at": "2026-12-08T00:00:00Z"},
                    ev.LEDGER_PATH)
    assert ev.main(["evaluate"]) == ev.EXIT_STUCK == 3   # 1 is a crash: nothing published
    assert "::error::evolution change s is stuck" in capsys.readouterr().out
    # The producer clears it with a closed copy of the row (runbook): green again.
    ev.append_entry({"id": "s", "knob": "runtime.k", "status": "closed", "outcome": "reverted",
                     "decided_at": "2026-12-08T00:00:00Z"}, ev.LEDGER_PATH)
    assert ev.main(["evaluate"]) == 0


def test_pr_body_survives_rows_never_merged():
    # rf5-I2: an earlier skipped/proposal row has merged_at None.
    history = [{"merged_at": None, "old": 1, "new": 2, "outcome": "skipped"},
               {"old": 1, "new": 2, "outcome": "proposal"},
               {"merged_at": "2026-12-01T12:00:00Z", "old": 1, "new": 2, "outcome": "kept"}]
    body = ev._pr_body("h", "m", dict(LEDGER_VERDICT), history)
    assert "- 2026-12-01 1 → 2: kept" in body and "skipped" in body


@pytest.mark.parametrize("own, peer", [
    ([{"status": "measuring"}], []),                          # own row with no id
    ([], [{"status": "closed", "signal": "grade"}]),          # peer row with no id
])
def test_an_id_less_holder_skips_without_crashing(ledger_world, monkeypatch, own, peer):
    # Review I2: `holder['id']` raised KeyError, so the caller's commit step never ran.
    for row in own:
        ev.append_entry(row, ev.LEDGER_PATH)
    monkeypatch.setattr(ev, "fetch_peer_ledger", lambda url, timeout=10: peer)
    monkeypatch.setattr(ev, "validate_change", lambda *a: dict(LEDGER_VERDICT, signal="both"))
    entry = ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)
    assert entry["outcome"] == "skipped" and "no id" in entry["reason"]


@pytest.mark.parametrize("row", [{"id": "x", "status": "Closed"}, {"status": "closed"}])
def test_evaluate_warns_about_a_row_that_holds_silently(ledger_world, capsys, row):
    # A hand-row typo holds the lock forever while the run stays green: name it.
    ev.append_entry(row, ev.LEDGER_PATH)
    assert ev.main(["evaluate"]) == 0
    assert "::warning::" in capsys.readouterr().out


def test_an_empty_row_holds_the_lock_without_crashing(ledger_world):
    # CodeRabbit on #634: `{}` is falsy, so it fell into the retry-blocked branch.
    ev.append_entry({}, ev.LEDGER_PATH)
    entry = ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)
    assert entry["outcome"] == "skipped" and "no id" in entry["reason"]


def test_an_id_less_measuring_row_never_aborts_evaluate(ledger_world, monkeypatch):
    # CodeRabbit on #634: `entry["id"]` raised KeyError and blocked every other verdict.
    merged = "2026-12-01T12:00:00Z"
    ev.append_entry({"status": "measuring", "merged_at": merged, "signal": "run_health"}, ev.LEDGER_PATH)
    ev.append_entry({"id": "chg", "mode": "shadow", "knob": "runtime.k", "direction": 1, "signal": "run_health",
                     "status": "measuring", "merged_at": merged}, ev.LEDGER_PATH)
    monkeypatch.setattr(ev, "decide", lambda *a, **k: ("kept", "no regression"))
    assert [(r["id"], r["outcome"]) for r in ev.evaluate(today=LEDGER_DAY)] == [("chg", "kept")]
    assert ev.lock_holder(ev.read_ledger(ev.LEDGER_PATH), [], "run_health") is not None   # still holds



def test_a_stuck_night_still_commits_its_evaluation():
    # Review I1 on gap PR 1: `evaluate` exits 1 while a row is stuck. The night's ledger
    # and health rows must still reach main; the suite and the proposer must not run.
    import yaml
    steps = yaml.safe_load((ROOT / ".github/workflows/evolution.yml").read_text())["jobs"]["evaluate"]["steps"]
    by_name = {s.get("name", ""): s for s in steps}
    run = by_name["Evaluate measured changes"]["run"]
    assert "evaluate || rc=$?" in run and run.index("|| rc=$?") < run.index("git checkout main") < run.index("exit")
    assert "!cancelled()" in by_name["Commit the evaluation"]["if"]
    for name in ("Validate before proposing", "Propose from run signals", "Commit the proposal record"):
        assert "if" not in by_name[name], name   # default success(): skipped after a red evaluate


def test_the_evaluation_is_committed_only_from_main():
    # CodeRabbit on #634: if `git checkout main` fails (left on a revert branch), the
    # commit must not push that branch's revert commit to main past its pytest gate.
    import yaml
    steps = yaml.safe_load((ROOT / ".github/workflows/evolution.yml").read_text())["jobs"]["evaluate"]["steps"]
    by_name = {s.get("name", ""): s for s in steps}
    evaluate = by_name["Evaluate measured changes"]
    run = evaluate["run"]
    # CodeRabbit on #430: a failed checkout fails the step; it never exits with evaluate's 0.
    assert 'git checkout main || { echo "::error::' in run and "exit 1; }" in run
    assert run.index("git checkout main ||") < run.index('echo "on_main=true"') < run.index('exit "$rc"')
    # A crash (exit 1) publishes nothing; a finished night (0) or a stuck one (3) does.
    assert 'case "$rc" in 0|3) echo "completed=true"' in run
    guard = by_name["Refuse to push commits main does not have"]
    assert guard["if"] == ("${{ !cancelled() && steps." + evaluate["id"] + ".outputs.on_main == 'true'"
                           " && steps." + evaluate["id"] + ".outputs.completed == 'true' }}")
    assert 'test -z "$(git rev-list origin/main..HEAD)"' in guard["run"]
    assert "for i in 1 2 3 4; do git fetch --quiet origin main && break" in guard["run"]   # CodeRabbit: a transient fetch   # only ledger files leave
    assert by_name["Commit the evaluation"]["if"] == "${{ !cancelled() && steps." + guard["id"] + ".outcome == 'success' }}"
    names = [s.get("name", "") for s in steps]
    assert names.index("Refuse to push commits main does not have") + 1 == names.index("Commit the evaluation")


def test_an_id_less_row_never_shrinks_another_changes_baseline():
    # CodeRabbit on #634: id-less rows no longer collapse, so an old one with a merge
    # date must not cut days out of a real change's baseline window.
    from datetime import date
    rows = [{"knob": "runtime.k", "status": "closed", "merged_at": "2026-12-01T00:00:00Z"},
            {"id": "a", "knob": "runtime.j", "status": "measuring", "merged_at": "2026-12-05T00:00:00Z"}]
    assert ev._excluded_days(rows, "a", 7) == set()
    rows.append({"id": "b", "knob": "runtime.m", "status": "closed", "merged_at": "2026-12-01T00:00:00Z"})
    assert date(2026, 12, 1) in ev._excluded_days(rows, "a", 7)
