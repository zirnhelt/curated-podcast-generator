"""Tests for the evolution proposer and CLI. Every file lives in tmp_path; network and
Anthropic are fakes."""
import json
import subprocess
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from evolution import evolve as ev

TODAY = date(2026, 12, 5)
TUNABLES_YAML = """tunables:
  - {id: retries, file: config/podcast.json, path: [tunables, retries], type: int, min: 2, max: 5,
     max_step: 1, max_drift: 2, anchor: 3, direction: both, cost_when_raised: none}
  - {id: searches, file: config/podcast.json, path: [tunables, searches], type: int, min: 4, max: 20,
     max_step: 4, max_drift: 8, anchor: 12, direction: both, cost_when_raised: up}
"""


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout


def make_index(first: str = "2026-11-01", last: str = "2026-12-04", cost: float = 0.5) -> list[dict]:
    out, d = [], date.fromisoformat(first)
    while d <= date.fromisoformat(last):
        out.append({"date": d.isoformat(), "metrics": {"cost_usd": cost}, "summary": {"level": "ok"}})
        d += timedelta(days=1)
    return out


def make_grades(first: str, last: str, grade: float = 4.0, overrides: dict | None = None) -> str:
    rows, d = [], date.fromisoformat(first)
    while d <= date.fromisoformat(last):
        g = (overrides or {}).get(d.isoformat(), grade)
        rows.append(json.dumps({"date": d.isoformat(), "grade": g, "grader": "h", "rubric_hash": "r",
                                "source": "nightly"}))
        d += timedelta(days=1)
    return "\n".join(rows) + "\n"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    (root / "evolution").mkdir()
    (root / "podcasts" / "reviews").mkdir(parents=True)
    (root / "config" / "podcast.json").write_text(
        json.dumps({"x": 1, "tunables": {"retries": 3, "searches": 12}}, indent=2) + "\n")
    (root / "evolution" / "tunables.yaml").write_text(TUNABLES_YAML)
    (root / "evolution" / "ledger.jsonl").write_text("")
    (root / "evolution" / "grades.jsonl").write_text(make_grades("2026-11-01", "2026-12-04"))
    (root / "podcasts" / "reviews" / "index.json").write_text(json.dumps(make_index()))
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@t")
    git(root, "config", "user.name", "t")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    monkeypatch.setattr(ev, "fetch_text", lambda url, timeout=15.0: "")  # 404 everywhere
    return root


def good_client(tunable_id="retries", new=4, note=None):
    reply = {"tunable_id": tunable_id, "new": new, "hypothesis": "h", "target_metric": "grade",
             "expected_direction": "up", "sibling_note": note}

    class C:
        calls: list = []
        messages = SimpleNamespace(create=lambda **kw: (C.calls.append(kw), SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(reply))],
            usage=SimpleNamespace(input_tokens=100, output_tokens=20,
                                  cache_read_input_tokens=0, cache_creation_input_tokens=0)))[1])
    C.calls = []
    return C


def tunables():
    return [
        {"id": "a", "file": "c.json", "path": ["t", "a"], "type": "int", "min": 2, "max": 5,
         "max_step": 1, "max_drift": 1, "anchor": 3, "direction": "both", "cost_when_raised": "none"},
    ]


def ledger(root: Path) -> list[dict]:
    return ev.read_ledger((root / "evolution" / "ledger.jsonl").read_text())


def test_legal_moves_respects_drift_and_direction():
    t = tunables()
    mv = ev.legal_moves(t, {"a": 3}, [], ev.Spend(10.0), TODAY)
    assert {m["new"] for m in mv} == {2, 4}
    mv = ev.legal_moves(t, {"a": 4}, [], ev.Spend(10.0), TODAY)  # 5 drifts past 1 from anchor
    assert {m["new"] for m in mv} == {3}
    t[0]["direction"] = "up_only"
    assert {m["new"] for m in ev.legal_moves(t, {"a": 3}, [], ev.Spend(10.0), TODAY)} == {4}


def test_legal_moves_blocks_cost_up_over_target():
    t = [{**tunables()[0], "cost_when_raised": "up", "max_drift": 2}]
    mv = ev.legal_moves(t, {"a": 3}, [], ev.Spend(30.0), TODAY)
    assert {m["new"] for m in mv} == {2}


def test_ask_proposer_rejects_illegal_move():
    moves = [{"tunable_id": "retries", "old": 3, "new": 4}]
    assert ev.ask_proposer(moves, [], [], good_client("retries", 9)) is None
    assert ev.ask_proposer(moves, [], [], good_client("other", 4)) is None
    pick = ev.ask_proposer(moves, [], [], good_client("retries", 4))
    assert pick and pick["new"] == 4 and pick["old"] == 3


def test_ask_proposer_failure_is_none():
    bad = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: 1 / 0))
    assert ev.ask_proposer([{"tunable_id": "r", "old": 1, "new": 2}], [], [], bad) is None


def test_ask_proposer_call_shape_and_schema():
    c = good_client()
    ev.ask_proposer([{"tunable_id": "retries", "old": 3, "new": 4}], [], [], c)
    kw = c.calls[0]
    assert kw["thinking"] == ev.thinking_off(ev.HAIKU_MODEL)
    assert kw["system"][0]["cache_control"]

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for v in node.values():
                walk(v)
    walk(ev.PROPOSER_SCHEMA)


def test_trailing_spend_unknown_sibling_uses_15():
    idx = make_index("2026-11-20", "2026-12-04", cost=1.0)  # 15 rows, all within 30 days
    assert ev.trailing_spend(idx, None, TODAY) == pytest.approx(30.0)
    assert ev.trailing_spend(idx, 5.0, TODAY) == pytest.approx(20.0)
    old = make_index("2026-09-01", "2026-09-10", cost=1.0)  # nothing in the window: unknown
    assert ev.trailing_spend(old, 0.0, TODAY) == ev.UNKNOWN_PODCAST_COST_USD


def test_trailing_spend_imputes_missing_nightly_cost():
    idx = make_index("2026-11-20", "2026-12-04", cost=1.0)  # 15 rows in the window
    for e in idx[:5]:
        del e["metrics"]["cost_usd"]
    assert ev.trailing_spend(idx, 0.0, TODAY) == pytest.approx(15.0)  # 5 imputed at the mean, not $0
    for e in idx[:9]:
        e["metrics"].pop("cost_usd", None)
    assert ev.trailing_spend(idx, 0.0, TODAY) == ev.UNKNOWN_PODCAST_COST_USD  # 6 carrying < 7
    assert ev.index_cost_30d(idx, TODAY) is None
    assert ev.index_cost_30d(make_index("2026-11-28", "2026-12-04", cost=2.0), TODAY) == pytest.approx(14.0)


def test_effective_from_is_next_pacific_day():
    assert ev.effective_from(datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)) == "2026-12-06"
    # 03:00 UTC Dec 6 is still Dec 5 evening in Pacific
    assert ev.effective_from(datetime(2026, 12, 6, 3, 0, tzinfo=timezone.utc)) == "2026-12-06"


def test_propose_writes_blocked_when_locked(repo, monkeypatch):
    sib = json.dumps({"change_id": "feed-1", "event": "merged", "at": "2026-12-01T00:00:00+00:00"})
    monkeypatch.setattr(ev, "fetch_text", lambda url, timeout=15.0: sib if "ledger" in url else "")
    assert ev.propose("live", repo, good_client(), today=TODAY) == 0
    rows = ledger(repo)
    assert rows[-1]["event"] == "blocked" and "feed-1" in rows[-1]["reason"]
    assert git(repo, "branch", "--list", "auto-tune/*").strip() == ""


def test_propose_blocked_when_sibling_unreachable(repo, monkeypatch, capsys):
    monkeypatch.setattr(ev, "fetch_text", lambda url, timeout=15.0: None)
    ev.propose("live", repo, good_client(), today=TODAY)
    assert ledger(repo)[-1]["event"] == "blocked"
    assert capsys.readouterr().out.strip().splitlines()[-1] == "NONE"


def test_propose_shadow_writes_shadow_row_and_config_only_branch(repo, capsys):
    ev.propose("shadow", repo, good_client("retries", 4, note="try it in the feed"), today=TODAY)
    out = capsys.readouterr().out.strip().splitlines()
    assert out[-1] == "auto-tune/retries-2026-12-05"
    row = ledger(repo)[-1]
    assert row["event"] == "shadow" and row["change_id"] == "retries-2026-12-05"
    assert row["effective_from"] == "2026-12-06" and row["baseline"]["grade_mean"] == 4.0
    assert git(repo, "diff", "--name-only", "main...auto-tune/retries-2026-12-05").split() == [
        "config/podcast.json"]
    assert json.loads(git(repo, "show", "auto-tune/retries-2026-12-05:config/podcast.json"))[
        "tunables"]["retries"] == 4
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert json.loads((repo / "config" / "podcast.json").read_text())["tunables"]["retries"] == 3
    cross = json.loads((repo / "evolution" / "cross_repo.json").read_text())
    assert cross == [{"date": "2026-12-05", "note": "try it in the feed",
                      "evidence_change_id": "retries-2026-12-05"}]
    body = git(repo, "log", "-1", "--format=%b", "auto-tune/retries-2026-12-05")
    assert "EVOLUTION_MODE: shadow" in body and "Hypothesis: h" in body
    # the shadow row holds the lock
    assert ev.lock_held(ledger(repo), "", 0)[0] is True


def test_propose_live_writes_proposed(repo):
    ev.propose("live", repo, good_client("retries", 2), today=TODAY)
    assert ledger(repo)[-1]["event"] == "proposed"


def test_propose_no_proposal_is_blocked(repo, capsys):
    ev.propose("live", repo, good_client("retries", 99), today=TODAY)
    assert ledger(repo)[-1]["event"] == "blocked"
    assert capsys.readouterr().out.strip().splitlines()[-1] == "NONE"


def test_record_merge_freezes_baseline(repo, capsys):
    ev.propose("live", repo, good_client(), today=TODAY)
    merged = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    assert ev.record_merge(repo, "retries-2026-12-05", "abc123", merged, today=TODAY) == 0
    row = ledger(repo)[-1]
    assert row["event"] == "merged" and row["sha"] == "abc123"
    assert row["effective_from"] == "2026-12-06"
    assert row["baseline"]["dates"][-1] == "2026-12-04" and row["baseline"]["grade_mean"] == 4.0
    assert ev.record_merge(repo, "nope", "x", merged, today=TODAY) == 1


def _merged_row(root: Path, eff="2026-11-20", event="merged", baseline=True):
    b = ev.build_baseline(ev.nights_from(
        ev._read_grades(root), ev._read_index(root), "2026-11-10", "2026-11-19"), eff)
    ev.append_event(root / "evolution" / "ledger.jsonl", {
        "change_id": "retries-x", "repo": "podcast", "event": event, "tunable": "retries",
        "old": 3, "new": 4, "sha": "deadbeef", "effective_from": eff,
        "baseline": asdict(b) if baseline else None})


def test_evaluate_shadow_closes_after_window(repo, capsys):
    _merged_row(repo, eff="2026-11-27", event="shadow")  # 8 nights elapsed by yesterday
    (repo / "evolution" / "grades.jsonl").write_text(
        make_grades("2026-11-01", "2026-12-04", overrides={"2026-11-28": 4.0}))
    ev.evaluate_cmd("shadow", repo, today=TODAY)
    closed = [r for r in ledger(repo) if r["event"] == "shadow-closed"]
    assert len(closed) == 1 and closed[0]["outcome"] in ("would_keep", "would_revert")
    assert ev.live_change(ledger(repo)) is None


def test_evaluate_never_uses_today_as_end(repo, monkeypatch):
    _merged_row(repo, eff="2026-11-20")
    seen = {}
    real = ev.nights_from

    def spy(grades, index, start, end, source_pref="nightly"):
        seen.setdefault("ends", []).append(end)
        return real(grades, index, start, end, source_pref)
    monkeypatch.setattr(ev, "nights_from", spy)
    ev.evaluate_cmd("live", repo, today=TODAY)
    assert seen["ends"] and all(e < TODAY.isoformat() for e in seen["ends"])


def test_live_revert_prints_revert_line(repo, capsys):
    _merged_row(repo, eff="2026-11-20")
    bad = {f"2026-11-{d}": 1.0 for d in (20, 21, 22, 23)}
    (repo / "evolution" / "grades.jsonl").write_text(make_grades("2026-11-01", "2026-12-04", overrides=bad))
    ev.evaluate_cmd("live", repo, today=TODAY)
    assert capsys.readouterr().out.strip().splitlines()[-1] == "REVERT retries-x deadbeef"
    assert ledger(repo)[-1]["event"] == "reverted" and ledger(repo)[-1]["outcome"] == "revert"
    assert ev.live_change(ledger(repo)) is None


def test_live_keep_and_inconclusive(repo, capsys):
    _merged_row(repo, eff="2026-11-20")
    ev.evaluate_cmd("live", repo, today=TODAY)
    assert ledger(repo)[-1]["event"] == "kept"
    assert capsys.readouterr().out.strip().splitlines()[-1] == "OK"


def test_live_missing_baseline_reverts(repo, capsys):
    _merged_row(repo, eff="2026-11-20", baseline=False)
    ev.evaluate_cmd("live", repo, today=TODAY)
    assert ledger(repo)[-1]["outcome"] == "inconclusive"
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("REVERT retries-x")


def test_live_pending_written_once_per_day(repo):
    _merged_row(repo, eff="2026-12-02")
    ev.evaluate_cmd("live", repo, today=TODAY)
    ev.evaluate_cmd("live", repo, today=TODAY)
    ev_rows = [r for r in ledger(repo) if r["event"] == "evaluated"]
    assert len(ev_rows) == 1 and ev_rows[0]["outcome"] == "pending"


def test_noise_rows_use_evaluated_and_never_hold_lock(repo):
    ev.evaluate_cmd("shadow", repo, today=TODAY)
    ev.evaluate_cmd("shadow", repo, today=TODAY)
    rows = ledger(repo)
    assert [r["change_id"] for r in rows] == ["noise-2026-12-05"]
    assert rows[0]["event"] == "evaluated" and rows[0]["effective_from"] == "2026-11-28"
    assert rows[0]["outcome"] in ("would_keep", "would_revert", "would_pending")
    assert ev.live_change(rows) is None
    assert ev.lock_held(rows, "", 0)[0] is False


def test_noise_baseline_never_before_index_start(repo):
    (repo / "podcasts" / "reviews" / "index.json").write_text(json.dumps(make_index("2026-11-27")))
    ev.evaluate_cmd("shadow", repo, today=TODAY)
    assert ledger(repo)[-1]["outcome"] == "inconclusive"  # < 5 baseline nights exist


def _branch_with(repo: Path, value: int, name="feat") -> None:
    git(repo, "checkout", "-q", "-b", name)
    cfg = json.loads((repo / "config" / "podcast.json").read_text())
    cfg["tunables"]["retries"] = value
    (repo / "config" / "podcast.json").write_text(json.dumps(cfg, indent=2) + "\n")
    git(repo, "commit", "-qam", "change")


def test_check_exit_codes(repo, capsys):
    _branch_with(repo, 4)
    assert ev.check_cmd(repo, "main", today=TODAY) == 0
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-q", "-D", "feat")
    _branch_with(repo, 5)  # step of 2 > max_step
    assert ev.check_cmd(repo, "main", today=TODAY) == 1
    assert "max_step" in capsys.readouterr().out


def test_check_fails_on_empty_diff_and_protected(repo, capsys):
    git(repo, "checkout", "-q", "-b", "feat")
    (repo / "evolution" / "tunables.yaml").write_text(TUNABLES_YAML + "# x\n")
    git(repo, "commit", "-qam", "touch")
    assert ev.check_cmd(repo, "main", today=TODAY) == 1
    assert "protected" in capsys.readouterr().out


def test_check_revert_exact_inverse(repo, capsys):
    _branch_with(repo, 4)
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--ff-only", "feat")
    sha = git(repo, "rev-parse", "HEAD").strip()
    ev.append_event(repo / "evolution" / "ledger.jsonl", {
        "change_id": "retries-x", "repo": "podcast", "event": "merged", "sha": sha})
    git(repo, "checkout", "-q", "-b", "rev")
    git(repo, "revert", "--no-edit", "HEAD")
    assert ev.check_revert_cmd(repo, "retries-x", "main") == 0
    # a different edit is not the inverse
    git(repo, "reset", "-q", "--hard", "main")
    cfg = json.loads((repo / "config" / "podcast.json").read_text())
    cfg["tunables"]["retries"] = 2
    (repo / "config" / "podcast.json").write_text(json.dumps(cfg, indent=2) + "\n")
    git(repo, "commit", "-qam", "other")
    assert ev.check_revert_cmd(repo, "retries-x", "main") == 1


def test_summary_mentions_target_and_cap(repo, monkeypatch, capsys):
    ev.evaluate_cmd("shadow", repo, today=TODAY)
    capsys.readouterr()
    monkeypatch.setattr(ev, "fetch_text", lambda url, timeout=15.0: None)
    assert ev.summary_cmd(repo, 7, today=TODAY) == 0
    out = capsys.readouterr().out
    assert "$25" in out and "$35" in out and "unreachable" in out and "would_keep" in out


def test_main_dispatch(repo, monkeypatch, capsys):
    monkeypatch.setattr(ev, "_make_client", lambda: good_client())
    assert ev.main(["summary", "--days", "3"], root=repo) == 0
    assert "Evolution summary" in capsys.readouterr().out


def test_propose_dirty_tree_blocks_and_keeps_uncommitted_row(repo, capsys):
    p = repo / "evolution" / "ledger.jsonl"
    ev.append_event(p, {"change_id": "prior", "repo": "podcast", "event": "kept"})
    ev.propose("live", repo, good_client(), today=TODAY)
    rows = ledger(repo)
    assert rows[0]["change_id"] == "prior"
    assert rows[-1]["event"] == "blocked" and rows[-1]["reason"] == "dirty tree"
    assert capsys.readouterr().out.strip().splitlines()[-1] == "NONE"
    assert git(repo, "branch", "--list", "auto-tune/*").strip() == ""


def test_propose_rechecks_lock_after_proposer(repo, monkeypatch, capsys):
    calls = []
    live = json.dumps({"change_id": "feed-1", "event": "merged", "at": "2026-12-01T00:00:00+00:00"})

    def fetch(url, timeout=15.0):
        if url != ev.SIBLING_LEDGER_URL:
            return ""
        calls.append(url)
        return "" if len(calls) == 1 else live
    monkeypatch.setattr(ev, "fetch_text", fetch)
    ev.propose("live", repo, good_client(), today=TODAY)
    assert len(calls) == 2
    assert ledger(repo)[-1]["reason"] == "lock taken during proposal"
    assert capsys.readouterr().out.strip().splitlines()[-1] == "NONE"
    assert git(repo, "branch", "--list", "auto-tune/*").strip() == ""


def test_shadow_pending_at_day_seven_is_would_pending(repo):
    (repo / "evolution" / "grades.jsonl").write_text(make_grades("2026-11-01", "2026-12-01"))
    _merged_row(repo, eff="2026-11-28", event="shadow")
    ev.evaluate_cmd("live", repo, today=TODAY)
    closed = [r for r in ledger(repo) if r["event"] == "shadow-closed"]
    assert len(closed) == 1 and closed[0]["outcome"] == "would_pending"
    assert closed[0]["reason"]


def test_summary_counts_would_pending(repo, capsys):
    ev.append_event(repo / "evolution" / "ledger.jsonl", {
        "change_id": "noise-2026-12-04", "repo": "podcast", "event": "evaluated",
        "outcome": "would_pending", "at": "2026-12-04T12:00:00+00:00"})
    ev.summary_cmd(repo, 7, today=TODAY)
    assert "would_pending: 1" in capsys.readouterr().out


def test_noise_row_with_missing_ledger_file(repo):
    (repo / "evolution" / "ledger.jsonl").unlink()
    ev.evaluate_cmd("shadow", repo, today=TODAY)
    assert ledger(repo)[-1]["change_id"] == "noise-2026-12-05"


def test_propose_config_write_oserror_returns_to_main_and_blocks(repo, monkeypatch, capsys):
    real = ev.atomic_write_text

    def flaky(path, text):
        if Path(path).name == "podcast.json":
            raise OSError("disk full")
        return real(path, text)
    monkeypatch.setattr(ev, "atomic_write_text", flaky)
    assert ev.propose("live", repo, good_client(), today=TODAY) == 0
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    rows = ledger(repo)
    assert rows[-1]["event"] == "blocked" and "disk full" in rows[-1]["reason"]
    assert capsys.readouterr().out.strip().splitlines()[-1] == "NONE"
    assert json.loads((repo / "config" / "podcast.json").read_text())["tunables"]["retries"] == 3


def test_summary_counts_real_pending_noise_row(repo, capsys):
    # Two ungraded nights in the noise window: 5 graded by day 7 -> pending.
    grades = make_grades("2026-11-01", "2026-12-04")
    keep = [ln for ln in grades.splitlines()
            if '"2026-12-01"' not in ln and '"2026-12-02"' not in ln]
    (repo / "evolution" / "grades.jsonl").write_text("\n".join(keep) + "\n")
    ev.evaluate_cmd("shadow", repo, today=TODAY)
    assert ledger(repo)[-1]["change_id"] == "noise-2026-12-05"
    capsys.readouterr()
    ev.summary_cmd(repo, 7, today=TODAY)
    assert "would_pending: 1" in capsys.readouterr().out


def test_summary_counts_real_inconclusive_noise_row(repo, capsys):
    (repo / "podcasts" / "reviews" / "index.json").write_text(json.dumps(make_index("2026-11-27")))
    ev.evaluate_cmd("shadow", repo, today=TODAY)
    capsys.readouterr()
    ev.summary_cmd(repo, 7, today=TODAY)
    assert "inconclusive: 1" in capsys.readouterr().out
