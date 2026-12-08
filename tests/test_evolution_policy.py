"""Evolution policy, podcast side. The module is a verbatim copy of super-rss-feed's
evolution_policy.py, where its full suite lives; these tests pin this repo's envelope,
the copy's version, and the podcast-only wiring (signals in the review index)."""
import json
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

import evolution_policy as ev

ROOT = Path(__file__).resolve().parent.parent
# Bump together with super-rss-feed's copy; a mismatch means the copies diverged.
SHARED_MODULE_VERSION = "1.2.0"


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


# ── Ledger integrity (fix pair 1: audits X1, X2, X3, #10, feed E4) ───────────
# Identical block in both repos: a synthetic envelope and a fake GitHub, so the
# shared module's ledger behaviour is pinned wherever the module ships.

LEDGER_DAY = date(2026, 12, 8)
LEDGER_ENV = {"repo": "o/r", "mode": "shadow", "peer_ledger_url": "", "measurement_days": 7,
              "retry_block_days": 14, "health_workflow": "daily.yml"}
LEDGER_VERDICT = {"auto_ok": True, "knob": "runtime.k", "old": 1, "new": 2, "signal": "run_health",
                  "reasons": []}


class _Hub:
    """A fake GitHub that remembers PRs: opened, labelled, CI green, merged."""

    def __init__(self):
        self.prs = {}

    def _view(self, n):
        pr = self.prs[n]
        return dict(pr, head={"sha": f"h{n}", "ref": pr.get("head_ref", "")}, labels=[{"name": x} for x in pr["labels"]],
                    user={"login": pr.get("author", "github-actions[bot]")})

    def __call__(self, method, path, body=None):
        m = re.match(r"repos/o/r/(pulls|issues)/(\d+)(/merge|/labels)?$", path)
        if method == "POST" and path == "repos/o/r/pulls":
            n = len(self.prs) + 1
            self.prs[n] = {"number": n, "body": body["body"], "draft": body["draft"], "labels": [],
                           "head_ref": body["head"],
                           "merged_at": None, "merge_commit_sha": None}
            return {"number": n}
        if m and m.group(3) == "/labels":
            self.prs[int(m.group(2))]["labels"] += body["labels"]
            return {}
        if m and m.group(3) == "/merge":
            n = int(m.group(2))
            self.prs[n].update(merged_at=f"{LEDGER_DAY.isoformat()}T12:00:00Z", merge_commit_sha=f"m{n}")
            return {"merged": True, "sha": f"m{n}"}
        if method == "GET" and m:
            return self._view(int(m.group(2)))
        if method == "GET" and "/check-runs" in path:
            return {"check_runs": [{"name": "pytest", "status": "completed", "conclusion": "success"}]}
        if method == "GET" and path.startswith("repos/o/r/pulls?state=closed"):
            return [self._view(n) for n in self.prs if self.prs[n]["merged_at"]]
        if method == "GET" and path.startswith("repos/o/r/pulls?"):
            return []
        return {}


@pytest.fixture
def ledger_world(monkeypatch, tmp_path):
    state = {"env": dict(LEDGER_ENV), "git": []}
    monkeypatch.setattr(ev, "LEDGER_PATH", tmp_path / "ledger.jsonl")
    monkeypatch.setattr(ev, "HEALTH_PATH", tmp_path / "health.jsonl")
    monkeypatch.setattr(ev, "load_envelope", lambda path=None: state["env"])
    monkeypatch.setattr(ev, "branch_diff", lambda branch: ([], {}))
    monkeypatch.setattr(ev, "projected_monthly_usd", lambda env: 0.0)
    monkeypatch.setattr(ev, "validate_change", lambda *a: dict(LEDGER_VERDICT))
    monkeypatch.setattr(ev, "fetch_peer_ledger", lambda url, timeout=10: [])
    monkeypatch.setattr(ev, "git", lambda *a: state["git"].append(a) or "")
    monkeypatch.setattr(ev, "gh", lambda *a, **k: {})
    monkeypatch.setattr(ev, "_sleep", lambda s: None)
    monkeypatch.setattr(ev, "collect_health", lambda repo, day, wf: {
        "date": day.isoformat(), "failed": False, "repair_minutes": None, "cost_per_episode": 1.0})
    monkeypatch.setattr(ev, "load_grades", lambda env: [])
    monkeypatch.setattr(ev, "collect_confounders", lambda *a, **k: [])
    monkeypatch.setattr(ev, "decide", lambda *a, **k: ("continue", ""))
    return state


def _hub(world, monkeypatch):
    world["env"]["mode"] = "live"
    hub = _Hub()
    monkeypatch.setattr(ev, "gh", hub)
    return hub


def test_same_day_rerun_never_masks_a_measuring_change(ledger_world):
    # X1: the second run's `skipped` row used to share the id and release the lock.
    first = ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)
    second = ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)
    assert first["status"] == "measuring" and second["outcome"] == "skipped"
    assert second["id"] != first["id"]
    assert ev.lock_holder(ev.read_ledger(ev.LEDGER_PATH), [], "run_health")["id"] == first["id"]


def test_every_proposal_gets_its_own_id(ledger_world):
    ids = {ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)["id"] for _ in range(3)}
    assert len(ids) == 3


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
    own = [{"id": "a", "status": "measuring"}, {"id": "a", "status": "closed", "outcome": "kept"}]
    peer = [{"id": "p", "status": "measuring", "signal": "run_health"}, {"id": "q", "status": "closed"}]
    assert ev.lock_holder(own, peer, "both") is None


def test_unreadable_peer_ledger_holds_grade_changes(monkeypatch):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"id": "p", "status": "closed"}\nnot json\n'
    monkeypatch.setattr(ev.urllib.request, "urlopen", lambda *a, **k: Resp())
    assert ev.fetch_peer_ledger("https://example.invalid/ledger.jsonl") is None
    assert ev.lock_holder([], None, "both") is not None


def test_x2_merged_change_survives_a_lost_ledger_commit(ledger_world, monkeypatch):
    # X2 / E4: live merge, then the workflow's commit step fails, so main never gets
    # the row. The next run rebuilds it from the merged PR and the lock holds.
    hub = _hub(ledger_world, monkeypatch)
    entry = ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)
    assert entry["status"] == "measuring" and hub.prs[entry["pr"]]["merged_at"]
    ev.LEDGER_PATH.unlink()
    ev.evaluate(today=LEDGER_DAY)
    rows = ev.current_entries(ev.read_ledger(ev.LEDGER_PATH))
    assert [(r["id"], r["status"], r["merge_sha"]) for r in rows] == [(entry["id"], "measuring", "m1")]
    assert ev.lock_holder(ev.read_ledger(ev.LEDGER_PATH), [], "run_health")["id"] == entry["id"]
    again = ev.propose("auto-tune/b", "h", "m", today=LEDGER_DAY)
    assert again["outcome"] == "skipped" and again["id"] != entry["id"]
    assert len(hub.prs) == 1


def test_x2_merged_revert_survives_a_lost_ledger_commit(ledger_world, monkeypatch):
    # The revert merged, its row was lost: the next run records `reverted` and does
    # not try to revert a second time (which would fail and leave the row stuck).
    hub = _hub(ledger_world, monkeypatch)
    ev.append_entry({"id": "chg", "mode": "live", "knob": "runtime.k", "old": 1, "new": 2, "direction": 1,
                     "signal": "run_health", "status": "measuring", "outcome": None, "pr": 0,
                     "merged_at": "2026-12-01T12:00:00Z", "merge_sha": "m0"}, ev.LEDGER_PATH)
    before = ev.LEDGER_PATH.read_text()
    monkeypatch.setattr(ev, "decide", lambda *a, **k: ("revert", "health regressed"))
    assert ev.evaluate(today=LEDGER_DAY)[0]["outcome"] == "reverted"
    ev.LEDGER_PATH.write_text(before)
    ledger_world["git"].clear()
    ev.evaluate(today=LEDGER_DAY)
    row = ev.current_entries(ev.read_ledger(ev.LEDGER_PATH))[-1]
    assert (row["id"], row["status"], row["outcome"], row["revert_pr"]) == ("chg", "closed", "reverted", 1)
    assert row["blocked_until"] == "2026-12-22"
    assert not [c for c in ledger_world["git"] if c[0] == "revert"] and len(hub.prs) == 1


def test_reconcile_ignores_a_marker_in_a_human_pr(ledger_world, monkeypatch):
    # A PR body is editable text: only the workflow bot's merged PRs rebuild rows,
    # so a hand-made PR carrying a marker can neither add a row nor close a live one.
    hub = _hub(ledger_world, monkeypatch)
    entry = ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)
    hub.prs[entry["pr"]]["author"] = "someone"
    ev.LEDGER_PATH.unlink()
    assert ev.reconcile(ledger_world["env"], LEDGER_DAY) == []
    assert ev.read_ledger(ev.LEDGER_PATH) == []


def test_reconcile_ignores_an_edited_bot_revert_pr(ledger_world, monkeypatch):
    # An edited body on a genuine bot PR: its marker now names a live change, but the
    # PR's head ref (immutable once merged) belongs to another id, so nothing closes.
    hub = _hub(ledger_world, monkeypatch)
    live = {"id": "live", "mode": "live", "knob": "runtime.k", "old": 1, "new": 2, "direction": 1,
            "signal": "run_health", "status": "measuring", "outcome": None, "pr": 0,
            "merged_at": "2026-12-07T12:00:00Z", "merge_sha": "m0"}
    ev.append_entry(live, ev.LEDGER_PATH)
    hub.prs[1] = {"number": 1, "body": "Reverts #9" + ev._entry_marker(live), "draft": False,
                  "labels": ["auto-tune-revert"], "head_ref": "auto-tune-revert/2026-11-01-old-1",
                  "merged_at": "2026-12-07T13:00:00Z", "merge_commit_sha": "r1"}
    assert ev.reconcile(ledger_world["env"], LEDGER_DAY) == []
    assert ev.current_entries(ev.read_ledger(ev.LEDGER_PATH))[0]["status"] == "measuring"


def test_reconcile_reads_the_last_marker_not_one_in_model_text(ledger_world, monkeypatch):
    # The hypothesis (model-written) sits before the real marker; a marker inside it loses.
    hub = _hub(ledger_world, monkeypatch)
    entry = ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)
    fake = dict(entry, id="phantom", knob="runtime.other")
    pr = hub.prs[entry["pr"]]
    pr["body"] = ev._entry_marker(fake) + pr["body"]
    ev.LEDGER_PATH.unlink()
    rows = ev.reconcile(ledger_world["env"], LEDGER_DAY)
    assert [r["id"] for r in rows] == [entry["id"]]


def test_reconcile_does_not_resurrect_old_merges(ledger_world, monkeypatch):
    hub = _hub(ledger_world, monkeypatch)
    entry = ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)
    hub.prs[entry["pr"]]["merged_at"] = "2026-11-01T12:00:00Z"
    ev.LEDGER_PATH.unlink()
    assert ev.reconcile(ledger_world["env"], LEDGER_DAY) == []


def test_reconcile_adds_no_phantom_beside_a_recorded_merge(ledger_world, monkeypatch):
    # An edited marker with a new id on a merge the ledger already records adds nothing.
    hub = _hub(ledger_world, monkeypatch)
    entry = ev.propose("auto-tune/a", "h", "m", today=LEDGER_DAY)
    pr = hub.prs[entry["pr"]]
    pr["body"] = pr["body"].replace(entry["id"], "phantom")
    assert ev.reconcile(ledger_world["env"], LEDGER_DAY) == []


def test_non_utf8_json_is_unparseable_not_a_crash(monkeypatch):
    def bad_git(*args):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
    monkeypatch.setattr(ev, "git", bad_git)
    assert ev._parsed("HEAD", "config/x.json") is ev.UNPARSEABLE


@pytest.mark.parametrize("bad", [10 ** 400, "high", None])
def test_direction_never_crashes_on_rejected_group_values(bad):
    # Against a float baseline a huge int overflows; a string or None has no order.
    assert ev._direction({"old": {"a": 0.5}, "new": {"a": bad}}) == 0


def test_evaluate_exits_nonzero_while_a_revert_is_stuck(ledger_world, capsys):
    # X3: a stuck revert used to leave the job green for up to six days.
    assert ev.main(["evaluate"]) == 0
    ev.append_entry({"id": "s", "knob": "runtime.k", "status": "stuck", "outcome": "proposal",
                     "reason": "revert failed (CI failure)"}, ev.LEDGER_PATH)
    assert ev.main(["evaluate"]) != 0
    assert "::error::" in capsys.readouterr().out


def test_failed_revert_push_returns_to_main(ledger_world, monkeypatch):
    # The workflow's always() commit pushes HEAD to main: HEAD must never be the revert branch.
    def git(*args):
        ledger_world["git"].append(args)
        if args[0] == "push":
            raise ev.GitError("rejected")
        return ""
    monkeypatch.setattr(ev, "git", git)
    with pytest.raises(ev.GitError):
        ev.open_revert_pr("o/r", {"id": "x", "merge_sha": "m"})
    assert ledger_world["git"][-1] == ("checkout", "main")


# ── evolution.yml shape (fix pair 1, audit X2): hard stop 4, the producer merges ─

def _evolution_steps():
    import yaml
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "evolution.yml").read_text())
    return wf["jobs"]["evaluate"]["steps"]


@pytest.mark.parametrize("command", ["evolution_policy.py evaluate", "evolution_policy.py propose-signals"])
def test_each_command_commits_its_ledger_rows_even_when_it_fails(command):
    steps = _evolution_steps()
    i = next(i for i, s in enumerate(steps) if command in s.get("run", ""))
    assert "trap 'git checkout --quiet main; git reset --quiet' EXIT" in steps[i]["run"]
    commit = steps[i + 1]
    assert commit.get("if") == "always()"
    assert commit["uses"] == "./.github/actions/commit-push"
    assert "evolution/ledger.jsonl" in commit["with"]["paths"]
    if "evaluate" in command:   # evaluate also records the night's run health
        assert "evolution/health.jsonl" in commit["with"]["paths"]
    assert commit["with"]["branch"] == "main" and commit["with"]["fatal"] == "true"


def test_one_evolution_command_per_step():
    for step in _evolution_steps():
        run = step.get("run", "")
        assert sum(c in run for c in ("policy.py evaluate", "policy.py propose-signals")) <= 1, step["name"]


def test_no_pytest_before_the_ledger_is_pushed():
    steps = _evolution_steps()
    last_commit = max(i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/commit-push")
    assert not any("python -m pytest" in s.get("run", "") for s in steps[:last_commit])


# ── Validator holes (fix pair 2: podcast audit #8, #1, #2, #24; feed audit 1, 2) ─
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
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "base")
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "--quiet", "origin", "main")
    _git(work, "checkout", "--quiet", "-b", "auto-tune/x")
    _git(work, "mv", "CLAUDE.md", "notes.json")
    _git(work, "commit", "--quiet", "-m", "rename")
    _git(work, "push", "--quiet", "origin", "auto-tune/x")
    monkeypatch.setattr(ev, "ROOT", work)
    files, docs = ev.branch_diff("auto-tune/x")
    assert "CLAUDE.md" in files and "notes.json" in files
    v = ev.validate_change(VAL_ENV, files, docs, 0.0)
    assert not v["auto_ok"]
    assert "forbidden path: CLAUDE.md" in v["reasons"]
    assert "not valid JSON: notes.json" in v["reasons"]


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
def test_real_envelope_keeps_its_signal_sources():
    """The evaluator's inputs must survive load_envelope (2026-12-05: they were dropped and
    the evaluator 404'd every night on the curator's generate-feed.yml)."""
    real = ev.load_envelope(ev.ENVELOPE_PATH)
    assert real["health_workflow"] == "daily-podcast.yml"
    assert (ev.ROOT / ".github" / "workflows" / real["health_workflow"]).exists()
    assert real["cost_source"] == "review_index"
    assert real["grades_source"] == "podcasts/grades.jsonl"
    assert real["signals_index"] == "podcasts/reviews/index.json"
