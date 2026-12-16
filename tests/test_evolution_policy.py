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
SHARED_MODULE_VERSION = "1.0.5"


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
    assert real["cost_source"] == "billed" and real["estimate_source"] == "review_index"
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


# ── Validator holes (gap PR 3: audits #8, #1/f1, #2/f2, #24/f24) ─────────────
# Identical block in both repos: a synthetic envelope, so the shared validator is
# pinned wherever the module ships.

VAL_ENV = {
    "spend_cap_usd": 35.0,
    "forbidden_paths": ["CLAUDE.md", ".github/**", "*.py"],
    "knobs": {
        "c.n": {"file": "c.json", "path": ["n"], "type": "int", "min": 0, "max": 1000, "max_step": 60,
                "baseline": 300, "drift_budget": 120, "signal": "run_health"},
        "c.f": {"file": "c.json", "path": ["f"], "type": "float", "min": 0.0, "max": 1.0, "max_step": 0.1,
                "baseline": 0.5, "drift_budget": 0.2, "signal": "grade"},
        "c.cost": {"file": "c.json", "path": ["cost"], "type": "int", "min": 0, "max": 20, "max_step": 2,
                   "baseline": 10, "drift_budget": 4, "signal": "grade", "cost_bearing": True,
                   "cost_per_unit_usd_month": 0.5},
    },
    "groups": {
        "w": {"file": "w.json", "path": ["w"], "max_step": 0.1, "drift_budget": 0.2, "floors": {},
              "sum": 1.0, "signal": "grade",
              "members": {"a": {"min": 0.0, "max": 1.0, "baseline": 0.5},
                          "b": {"min": 0.0, "max": 1.0, "baseline": 0.5}}},
    },
}
VAL_DOC = {"n": 300, "f": 0.5, "cost": 10}


def _val(new, path="c.json", old=None, projected=0.0):
    old = VAL_DOC if old is None else old
    return ev.validate_change(VAL_ENV, [path], {path: (old, new)}, projected)


def _git(cwd, *args):
    import subprocess
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def test_rename_of_a_hard_stop_file_is_rejected(tmp_path, monkeypatch):
    import os
    for key, value in {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                       "GIT_COMMITTER_EMAIL": "t@t"}.items():
        monkeypatch.setenv(key, value)
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    _git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "init", "--quiet", "-b", "main", str(work))
    (work / "CLAUDE.md").write_text("# Rules every session needs\n" * 20)
    (work / "bad.json").write_text("{}")
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "base")
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "--quiet", "origin", "main")
    _git(work, "checkout", "--quiet", "-b", "auto-tune/x")
    _git(work, "mv", "CLAUDE.md", "notes.json")
    (work / "bad.json").write_bytes(b'{"n": "\xff"}')   # not UTF-8: unparseable, never a crash
    _git(work, "commit", "--quiet", "-am", "rename")
    _git(work, "push", "--quiet", "origin", "auto-tune/x")
    monkeypatch.setattr(ev, "ROOT", work)
    files, docs = ev.branch_diff("auto-tune/x")
    assert "CLAUDE.md" in files and "notes.json" in files
    v = ev.validate_change(VAL_ENV, files, docs, 0.0)
    assert not v["auto_ok"]
    assert "forbidden path: CLAUDE.md" in v["reasons"]
    assert "not valid JSON: notes.json" in v["reasons"]
    assert "not valid JSON: bad.json" in v["reasons"]


def test_unparseable_json_is_a_reason():
    v = ev.validate_change(VAL_ENV, ["c.json"], {"c.json": (VAL_DOC, ev.UNPARSEABLE)}, 0.0)
    assert not v["auto_ok"] and v["reasons"] == ["not valid JSON: c.json"]


@pytest.mark.parametrize("new", [dict(VAL_DOC), {"cost": 10, "f": 0.5, "n": 300}])
def test_reformat_only_is_no_tunable_changed(new):
    v = _val(new)
    assert not v["auto_ok"] and v["knob"] is None
    assert v["reasons"] == ["no tunable changed"]


def test_int_to_float_with_the_same_value_is_rejected():
    v = _val(dict(VAL_DOC, n=300.0))
    assert not v["auto_ok"] and v["knob"] == "c.n"
    assert "expected int, got 300.0" in v["reasons"]
    assert any(r.startswith("no change") for r in v["reasons"])


def test_int_knob_given_a_float_step_is_rejected():
    v = _val(dict(VAL_DOC, n=330.0))
    assert not v["auto_ok"] and "expected int, got 330.0" in v["reasons"]


def test_float_knob_type_flip_is_no_change():
    v = _val(dict(VAL_DOC, f=1.0), old=dict(VAL_DOC, f=1))
    assert not v["auto_ok"] and "no change: c.f keeps 1" in v["reasons"]


_REAL_VALIDATE = ev.validate_change


def test_shadow_never_records_would_merge_for_a_no_op(ledger_world, monkeypatch):
    monkeypatch.setattr(ev, "validate_change", _REAL_VALIDATE)
    monkeypatch.setattr(ev, "load_envelope", lambda path=None: dict(VAL_ENV, **LEDGER_ENV))
    monkeypatch.setattr(ev, "branch_diff", lambda branch: (["c.json"], {"c.json": (VAL_DOC, dict(VAL_DOC))}))
    entry = ev.propose("auto-tune/x", "h", "grade", today=LEDGER_DAY)
    assert entry["outcome"] == "proposal" and entry["status"] == "closed"
    assert entry["reasons"] == ["no tunable changed"]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), 10 ** 400],
                         ids=["nan", "inf", "-inf", "huge-int"])
def test_non_finite_knob_value_is_rejected(bad):
    v = _val(dict(VAL_DOC, f=bad))
    assert not v["auto_ok"]
    assert any("finite" in r for r in v["reasons"]), v["reasons"]


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_non_finite_group_member_is_rejected(bad):
    old = {"w": {"a": 0.5, "b": 0.5}}
    v = ev.validate_change(VAL_ENV, ["w.json"], {"w.json": (old, {"w": {"a": bad, "b": 0.5}})}, 0.0)
    assert not v["auto_ok"]
    assert any("a not a finite number" in r for r in v["reasons"]), v["reasons"]


@pytest.mark.parametrize("projected", [None, float("nan"), float("inf")])
def test_unknown_or_non_finite_spend_blocks_a_cost_raise(projected):
    v = _val(dict(VAL_DOC, cost=12), projected=projected)
    assert not v["auto_ok"]
    assert v["reasons"] == ["cost-bearing change with no spend projection"]
    assert _val(dict(VAL_DOC, cost=8), projected=projected)["auto_ok"]   # cutting cost needs no projection


def test_spend_needs_seven_finite_cost_rows():
    rows = [{"cost_per_episode": 1.0}] * 6
    assert ev._costs(rows) is None
    assert ev._costs(rows + [{"cost_per_episode": float("nan")}, {"cost_per_episode": None}]) is None
    assert ev._costs(rows + [{"cost_per_episode": 2.0}, {"cost_per_episode": float("inf")}]) == pytest.approx(8 / 7)


def test_spend_projection_is_none_with_a_thin_peer(monkeypatch, tmp_path):
    monkeypatch.setattr(ev, "HEALTH_PATH", tmp_path / "health.jsonl")
    (tmp_path / "health.jsonl").write_text("".join(json.dumps({"cost_per_episode": 0.5}) + "\n" for _ in range(10)))
    monkeypatch.setattr(ev, "fetch_peer_ledger", lambda url, timeout=10: [{"cost_per_episode": 0.1}] * 3)
    env = {"peer_ledger_url": "https://x/evolution/ledger.jsonl"}
    assert ev.projected_monthly_usd(env) is None
    monkeypatch.setattr(ev, "fetch_peer_ledger", lambda url, timeout=10: [{"cost_per_episode": 0.1}] * 7)
    assert ev.projected_monthly_usd(env) == pytest.approx(18.0)


def test_huge_int_on_a_cost_knob_is_rejected_not_a_crash():
    v = _val(dict(VAL_DOC, cost=10 ** 400))
    assert not v["auto_ok"] and v["reasons"] == [f"not a finite number: {10 ** 400!r}"]


# Review minors on gap PR 3 (review-gap3.md M1-M7).

def test_non_finite_old_value_is_rejected():   # M1
    v = _val(dict(VAL_DOC, n=310), old=dict(VAL_DOC, n=float("nan")))
    assert not v["auto_ok"] and any(r.startswith("old value not a finite number") for r in v["reasons"]), v["reasons"]
    v = _val(dict(VAL_DOC, cost=12), old=dict(VAL_DOC, cost=float("nan")), projected=None)
    assert not v["auto_ok"] and any(r.startswith("old value not a finite number") for r in v["reasons"]), v["reasons"]


def test_absent_old_value_without_a_baseline_is_rejected():   # M1
    env = {**VAL_ENV, "knobs": dict(VAL_ENV["knobs"], **{"c.nb": {
        "file": "c.json", "path": ["nb"], "type": "int", "min": 0, "max": 20, "max_step": 2,
        "drift_budget": 4, "signal": "grade", "cost_bearing": True, "cost_per_unit_usd_month": 0.5}})}
    v = ev.validate_change(env, ["c.json"], {"c.json": (VAL_DOC, dict(VAL_DOC, nb=20))}, None)
    assert not v["auto_ok"] and "old value not a finite number: None" in v["reasons"], v["reasons"]


def test_a_knob_without_a_baseline_is_refused_but_the_envelope_still_loads(tmp_path):   # M1
    # Refused per knob, never a crash: the evaluator loads this envelope too, and a
    # producer's config slip must not block the rollback of a live change.
    path = tmp_path / "tunables.yaml"
    path.write_text("knobs:\n  a.b:\n    file: c.json\n    path: [b]\n    type: int\n"
                    "    min: 0\n    max: 9\n    max_step: 1\n")
    knob = ev.load_envelope(path)["knobs"]["a.b"]
    assert ev.check_knob(knob, 1, 2) == ["knob a.b has no finite baseline"]
    path.write_text("knobs:\n  a.b:\n    file: c.json\n    proposal_only: true\n")
    assert ev.load_envelope(path)["knobs"]["a.b"]["proposal_only"]
    assert ev.load_envelope()["knobs"]   # this repo's real tunables.yaml still loads


def _branch_repo(tmp_path, monkeypatch, base: dict) -> Path:
    import os
    for key, value in {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                       "GIT_COMMITTER_EMAIL": "t@t"}.items():
        monkeypatch.setenv(key, value)
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    _git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "init", "--quiet", "-b", "main", str(work))
    for name, doc in base.items():
        (work / name).write_text(json.dumps(doc))
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "base")
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "--quiet", "origin", "main")
    _git(work, "checkout", "--quiet", "-b", "auto-tune/x")
    monkeypatch.setattr(ev, "ROOT", work)
    return work


def _push_branch(work: Path) -> dict:
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "change")
    _git(work, "push", "--quiet", "origin", "auto-tune/x")
    files, docs = ev.branch_diff("auto-tune/x")
    return ev.validate_change(VAL_ENV, files, docs, 0.0)


def test_a_symlink_in_place_of_a_json_file_is_rejected(tmp_path, monkeypatch):   # M2
    import os
    work = _branch_repo(tmp_path, monkeypatch, {"c.json": VAL_DOC})
    (work / "c.json").unlink()
    os.symlink(json.dumps(dict(VAL_DOC, n=330)), work / "c.json")   # git show prints the target text
    v = _push_branch(work)
    assert not v["auto_ok"] and "file mode 120000: c.json" in v["reasons"], v["reasons"]


def test_a_mode_change_riding_with_a_knob_change_is_rejected(tmp_path, monkeypatch):   # M2
    work = _branch_repo(tmp_path, monkeypatch, {"c.json": VAL_DOC})
    (work / "c.json").write_text(json.dumps(dict(VAL_DOC, n=330)))
    (work / "c.json").chmod(0o755)
    v = _push_branch(work)
    assert not v["auto_ok"] and "file mode 100755: c.json" in v["reasons"], v["reasons"]


def test_an_added_json_file_outside_the_envelope_is_rejected(tmp_path, monkeypatch):   # M3
    work = _branch_repo(tmp_path, monkeypatch, {"c.json": VAL_DOC, "w.json": {"w": {"a": 0.5, "b": 0.5}}})
    (work / "c.json").write_text(json.dumps(dict(VAL_DOC, n=330)))
    (work / "x.json").write_text("{}")
    v = _push_branch(work)
    assert not v["auto_ok"] and v["reasons"] == ["JSON file added or removed outside the envelope: x.json"]


@pytest.mark.parametrize("docs", [{"x.json": ({}, "ABSENT")}, {"x.json": ("ABSENT", {})},
                                  {"x.json": ("ABSENT", None)}], ids=["deleted", "added", "added-null"])
def test_a_json_file_appearing_or_disappearing_is_rejected(docs):   # M3
    docs = {p: tuple(ev.ABSENT if side == "ABSENT" else side for side in sides) for p, sides in docs.items()}
    docs["c.json"] = (VAL_DOC, dict(VAL_DOC, n=330))
    v = ev.validate_change(VAL_ENV, list(docs), docs, 0.0)
    assert not v["auto_ok"] and v["reasons"] == ["JSON file added or removed outside the envelope: x.json"]


def test_an_envelope_file_may_appear_or_disappear():   # M3: the knob checks judge it
    v = ev.validate_change(VAL_ENV, ["c.json"], {"c.json": (VAL_DOC, ev.ABSENT)}, 0.0)
    assert not v["auto_ok"] and not any("added or removed" in r for r in v["reasons"])
    assert any(r.startswith("more than one envelope entry") for r in v["reasons"]), v["reasons"]


def test_huge_group_members_never_crash():   # M4
    out = ev.check_group(VAL_ENV["groups"]["w"], {"a": 0.5, "b": 0.5}, {"a": 10 ** 308, "b": 10 ** 308})
    assert any("a not a finite number" in r for r in out), out


def test_huge_cost_rows_never_crash():   # M4
    assert ev._costs([{"cost_per_episode": 10 ** 308}] * 6 + [{"cost_per_episode": 1.0}]) is None


def test_deeply_nested_json_is_unparseable(monkeypatch):   # M4
    monkeypatch.setattr(ev, "git", lambda *a: "[" * 100000)
    assert ev._parsed("origin/main", "c.json") is ev.UNPARSEABLE


@pytest.mark.parametrize("old,new", [([1], [1.0]), ([True], [1]), ([{"k": 1}], [{"k": 1.0}])],
                         ids=["int-float", "bool-int", "nested"])
def test_type_flips_inside_lists_are_changes(old, new):   # M5
    assert ev.json_changes({"l": old}, {"l": new}) == [(["l"], old, new)]
    v = _val(dict(VAL_DOC, n=330, l=new), old=dict(VAL_DOC, l=old))
    assert not v["auto_ok"] and "key not in the envelope: c.json:l" in v["reasons"], v["reasons"]


def test_group_total_counts_only_finite_members():   # M6
    out = ev.check_group(VAL_ENV["groups"]["w"], {"a": 0.5, "b": 0.5}, {"a": float("nan"), "b": 0.5})
    assert "members sum to 0.5, not 1.0" in out, out


def test_negative_cost_rows_are_not_spend():   # M7
    good = [{"cost_per_episode": 1.0}] * 7
    assert ev._costs(good + [{"cost_per_episode": -1.0}] * 3) == pytest.approx(1.0)
    assert ev._costs(good[:6] + [{"cost_per_episode": -1.0}]) is None
    assert ev._costs([{"cost_per_episode": 0.0}] * 7) == 0.0


def test_a_negative_projection_blocks_a_cost_raise():   # M7
    v = _val(dict(VAL_DOC, cost=12), projected=-1e9)
    assert not v["auto_ok"] and v["reasons"] == ["cost-bearing change with no spend projection"]


def test_a_json_file_too_deep_to_compare_is_refused():   # CodeRabbit on #431: never a crash
    deep: dict = {}
    for _ in range(5000):
        deep = {"x": deep}
    v = ev.validate_change(VAL_ENV, ["c.json"], {"c.json": (VAL_DOC, dict(VAL_DOC, deep=deep))}, 0.0)
    assert not v["auto_ok"] and "JSON too deeply nested to compare: c.json" in v["reasons"], v["reasons"]


def test_modes_are_checked_at_the_refs_the_json_is_read_from(tmp_path, monkeypatch):   # CodeRabbit on #431
    work = _branch_repo(tmp_path, monkeypatch, {"c.json": VAL_DOC})
    _git(work, "checkout", "--quiet", "main")   # main turns c.json executable after the branch point
    (work / "c.json").chmod(0o755)
    _git(work, "commit", "--quiet", "-am", "chmod on main")
    _git(work, "push", "--quiet", "origin", "main")
    _git(work, "checkout", "--quiet", "auto-tune/x")
    (work / "c.json").write_text(json.dumps(dict(VAL_DOC, n=330)))
    v = _push_branch(work)
    assert not v["auto_ok"] and "file mode 100755: c.json" in v["reasons"], v["reasons"]


def test_a_path_that_is_not_utf8_is_refused_not_a_crash(tmp_path, monkeypatch):   # CodeRabbit on #431
    import os
    work = _branch_repo(tmp_path, monkeypatch, {"c.json": VAL_DOC})
    (work / os.fsdecode(b"x\xff.json")).write_text("{}")
    v = _push_branch(work)
    assert not v["auto_ok"] and "a changed path is not UTF-8" in v["reasons"], v["reasons"]


def test_a_json_filename_with_pathspec_magic_is_read_literally(tmp_path, monkeypatch):   # CodeRabbit on #431
    work = _branch_repo(tmp_path, monkeypatch, {"c.json": VAL_DOC})
    (work / ":(bad.json").write_text("{}")
    v = _push_branch(work)
    assert not v["auto_ok"] and "JSON file added or removed outside the envelope: :(bad.json" in v["reasons"], v["reasons"]


def test_a_carriage_return_in_a_json_filename_is_kept_not_folded(tmp_path, monkeypatch):   # CodeRabbit on #431
    # Text-mode capture turned "x\r.json" into "x\n.json": an unchanged file by that
    # name was read in its place, and the added file rode along with a tunable change.
    work = _branch_repo(tmp_path, monkeypatch, {"c.json": VAL_DOC, "x\n.json": {}})
    (work / "c.json").write_text(json.dumps(dict(VAL_DOC, n=310)))
    (work / "x\r.json").write_text("{}")
    v = _push_branch(work)
    assert not v["auto_ok"] and "JSON file added or removed outside the envelope: x\r.json" in v["reasons"], v["reasons"]


# --- billed-first cost (policy 1.0.5) -------------------------------------------------

BILLED_ENV = {"repo": "zirnhelt/curated-podcast-generator", "cost_source": "billed",
              "estimate_source": "review_index"}
DAY = date(2026, 12, 10)


@pytest.fixture
def cost_world(monkeypatch, tmp_path):
    """A fake repo root with a review index, and a curator-data checkout with costs/."""
    root, data = tmp_path / "repo", tmp_path / "data"
    (root / "podcasts" / "reviews").mkdir(parents=True)
    (data / "costs").mkdir(parents=True)
    monkeypatch.setattr(ev, "ROOT", root)
    monkeypatch.setattr(ev, "HEALTH_PATH", tmp_path / "health.jsonl")
    monkeypatch.setenv("CURATOR_DATA_DIR", str(data))

    def write(index=None, billed=None, calibration=None):
        if index is not None:
            (root / "podcasts/reviews/index.json").write_text(json.dumps(index))
        if billed is not None:
            (data / "costs/billed_daily.json").write_text(json.dumps(billed))
        if calibration is not None:
            (data / "costs/calibration.json").write_text(json.dumps(calibration))
    return write


def _cal(as_of, ratio=1.1, applied=True):
    return {"as_of": as_of.isoformat(), "window_days": 28,
            "providers": {"podcast": {"all": {"ratio": ratio, "applied": applied, "days": 9}}}}


def _billed(day, usd, repo="podcast", provider="openai"):
    return {"date": day.isoformat(), "repo": repo, "provider": provider, "billed_usd": usd, "estimated_usd": None}


def test_day_cost_prefers_billed(cost_world):
    cost_world(index=[{"date": DAY.isoformat(), "metrics": {"cost_usd": 0.64}}],
               billed=[_billed(DAY, 0.40), _billed(DAY, 0.30, provider="anthropic"),
                       _billed(DAY, 9.0, repo="curator")],
               calibration=_cal(DAY))
    assert ev.day_cost_basis(BILLED_ENV, DAY) == (pytest.approx(0.70), "billed")
    assert ev.day_cost(BILLED_ENV, DAY) == pytest.approx(0.70)


def test_day_cost_calibrates_recent_day(cost_world):
    later = DAY + timedelta(days=3)
    cost_world(index=[{"date": later.isoformat(), "metrics": {"cost_usd": 0.60}}],
               billed=[_billed(DAY, 0.70)], calibration=_cal(DAY, ratio=1.05))
    assert ev.day_cost_basis(BILLED_ENV, later) == (pytest.approx(0.63), "calibrated")


def test_unapplied_ratio_leaves_the_estimate(cost_world):
    later = DAY + timedelta(days=3)
    cost_world(index=[{"date": later.isoformat(), "metrics": {"cost_usd": 0.60}}],
               billed=[], calibration=_cal(DAY, ratio=6.0, applied=False))
    assert ev.day_cost_basis(BILLED_ENV, later) == (pytest.approx(0.60), "estimate")


def test_day_cost_falls_back_without_data_dir(cost_world, monkeypatch):
    cost_world(index=[{"date": DAY.isoformat(), "metrics": {"cost_usd": 0.64}}])
    monkeypatch.delenv("CURATOR_DATA_DIR")
    assert ev.day_cost_basis(BILLED_ENV, DAY) == (pytest.approx(0.64), "estimate")


def test_malformed_costs_fall_back(cost_world, tmp_path):
    cost_world(index=[{"date": DAY.isoformat(), "metrics": {"cost_usd": 0.64}}])
    (tmp_path / "data/costs/billed_daily.json").write_text("{not json")
    (tmp_path / "data/costs/calibration.json").write_text("[]")
    assert ev.day_cost_basis(BILLED_ENV, DAY) == (pytest.approx(0.64), "estimate")


def test_stale_calibration_is_ignored(cost_world):
    later = DAY + timedelta(days=22)
    cost_world(index=[{"date": later.isoformat(), "metrics": {"cost_usd": 0.60}}],
               billed=[], calibration=_cal(DAY))
    assert ev.day_cost_basis(BILLED_ENV, later) == (pytest.approx(0.60), "estimate")


def test_billed_day_without_an_estimate_still_counts(cost_world):
    cost_world(index=[], billed=[_billed(DAY, 0.5)], calibration=_cal(DAY))
    assert ev.day_cost_basis(BILLED_ENV, DAY) == (pytest.approx(0.5), "billed")


def test_no_data_at_all_is_none(cost_world):
    cost_world(index=[])
    assert ev.day_cost_basis(BILLED_ENV, DAY) == (None, "none")


def test_old_cost_sources_still_work(cost_world):
    cost_world(index=[{"date": DAY.isoformat(), "metrics": {"cost_usd": 0.64}}], billed=[_billed(DAY, 0.7)])
    env = {"repo": BILLED_ENV["repo"], "cost_source": "review_index"}
    assert ev.day_cost(env, DAY) == pytest.approx(0.64)


def test_refresh_costs_rewrites_past_rows(cost_world):
    cost_world(index=[{"date": DAY.isoformat(), "metrics": {"cost_usd": 0.64}}],
               billed=[_billed(DAY, 0.70)], calibration=_cal(DAY))
    health = [{"date": DAY.isoformat(), "cost_per_episode": 0.64}]
    assert ev.refresh_costs(BILLED_ENV, health, DAY + timedelta(days=5)) is True
    assert health[0]["cost_per_episode"] == pytest.approx(0.70) and health[0]["cost_basis"] == "billed"
    assert ev.refresh_costs(BILLED_ENV, health, DAY + timedelta(days=5)) is False


def test_refresh_costs_keeps_rows_outside_the_window(cost_world):
    cost_world(index=[], billed=[_billed(DAY, 0.70)], calibration=_cal(DAY))
    health = [{"date": DAY.isoformat(), "cost_per_episode": 0.64}]
    assert ev.refresh_costs(BILLED_ENV, health, DAY + timedelta(days=36)) is False
    assert health[0] == {"date": DAY.isoformat(), "cost_per_episode": 0.64}


def test_refresh_costs_is_off_for_estimate_sources(cost_world):
    cost_world(index=[], billed=[_billed(DAY, 0.70)])
    health = [{"date": DAY.isoformat(), "cost_per_episode": 0.64}]
    assert ev.refresh_costs({"repo": BILLED_ENV["repo"], "cost_source": "review_index"}, health,
                            DAY + timedelta(days=2)) is False


def test_evaluate_rewrites_health_when_billed_arrives(cost_world, monkeypatch):
    cost_world(index=[], billed=[_billed(DAY, 0.70)], calibration=_cal(DAY))
    ev.HEALTH_PATH.write_text(json.dumps({"date": DAY.isoformat(), "cost_per_episode": 0.64}) + "\n")
    env = dict(LEDGER_ENV, **BILLED_ENV, health_workflow="daily-podcast.yml", measurement_days=7)
    monkeypatch.setattr(ev, "load_envelope", lambda path=None: env)
    monkeypatch.setattr(ev, "collect_health", lambda repo, day, wf: {"date": day.isoformat(), "failed": False,
                                                                     "repair_minutes": None, "cost_per_episode": None})
    monkeypatch.setattr(ev, "load_grades", lambda env: [])
    monkeypatch.setattr(ev, "LEDGER_PATH", ev.HEALTH_PATH.parent / "ledger.jsonl")
    ev.evaluate(today=DAY + timedelta(days=5))
    rows = ev.read_ledger(ev.HEALTH_PATH)
    first = [r for r in rows if r["date"] == DAY.isoformat()][0]
    assert first["cost_per_episode"] == pytest.approx(0.70) and first["cost_basis"] == "billed"
    assert [r["date"] for r in rows].count((DAY + timedelta(days=4)).isoformat()) == 1


def _rows(start, n, cost, basis):
    return [{"date": (start + timedelta(days=i)).isoformat(), "failed": False, "repair_minutes": None,
             "cost_per_episode": cost, **({"cost_basis": basis} if basis else {})} for i in range(n)]


def test_mixed_basis_window_skips_cost_rollback():
    baseline = _rows(DAY, 7, 0.6, None)
    after = _rows(DAY + timedelta(days=7), 3, 1.8, "billed")
    assert ev.health_regressed(baseline, after) is None


def test_same_basis_window_still_judges_cost():
    baseline = _rows(DAY, 7, 0.6, "billed")
    after = _rows(DAY + timedelta(days=7), 3, 1.8, "billed")
    assert "cost per episode" in (ev.health_regressed(baseline, after) or "")


def test_calibrated_rows_compare_with_either_basis():
    baseline = _rows(DAY, 7, 0.6, "billed")
    after = _rows(DAY + timedelta(days=7), 3, 1.8, "calibrated")
    assert "cost per episode" in (ev.health_regressed(baseline, after) or "")


def test_envelope_carries_estimate_source(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text("cost_source: billed\nestimate_source: review_index\n")
    env = ev.load_envelope(path)
    assert env["cost_source"] == "billed" and env["estimate_source"] == "review_index"


def test_this_repos_envelope_is_billed_first():
    env = ev.load_envelope(ev.ENVELOPE_PATH)
    assert env["cost_source"] == "billed" and env["estimate_source"] in ("review_index", "calibration_stats")
