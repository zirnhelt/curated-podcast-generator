"""evolve.yml shape (merge gating, order, mode default) and the Sunday summary hook in
episode_review.py. The workflow is parsed, never run."""
from pathlib import Path

import pytest
import yaml

import episode_review

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "evolve.yml"
MODE_EXPR = "${{ vars.EVOLUTION_MODE == 'live' && 'live' || 'shadow' }}"
PUBLISHING = ("gh pr merge", "gh pr create", "git push")


@pytest.fixture(scope="module")
def wf() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _steps(wf: dict, job: str) -> list[dict]:
    return wf["jobs"][job]["steps"]


def _all_steps(wf: dict) -> list[dict]:
    return [s for job in wf["jobs"].values() for s in job["steps"]]


def _index(steps: list[dict], needle: str, key: str = "run") -> int:
    return next(i for i, s in enumerate(steps) if needle in str(s.get(key, "")))


def _live_gated(step: dict) -> bool:
    return "env.MODE == 'live'" in str(step.get("if", ""))


def test_merge_steps_gated_on_live(wf):
    merges = [s for s in _all_steps(wf) if "gh pr merge" in s.get("run", "")]
    assert len(merges) == 2  # the auto-tune PR and the revert PR
    assert all(_live_gated(s) for s in merges)


def test_shadow_never_pushes_or_opens_prs(wf):
    for s in _all_steps(wf):
        if any(p in s.get("run", "") for p in PUBLISHING):
            assert _live_gated(s), s.get("name")
    assert not any("--draft" in s.get("run", "") for s in _all_steps(wf))


def test_default_mode_is_shadow(wf):
    for name, job in wf["jobs"].items():
        assert job["env"]["MODE"] == MODE_EXPR, name
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.count("vars.EVOLUTION_MODE") == len(wf["jobs"])


def test_tests_run_before_merge(wf):
    for job in ("propose", "evaluate"):
        steps = _steps(wf, job)
        assert _index(steps, "python -m pytest tests/ -q") < _index(steps, "gh pr merge")


def test_check_runs_before_merge(wf):
    p = _steps(wf, "propose")
    assert _index(p, "evolution.evolve check --base origin/main") < _index(p, "gh pr merge")
    e = _steps(wf, "evaluate")
    assert _index(e, "evolution.evolve check-revert") < _index(e, "gh pr merge")


def test_concurrency_group_evolve(wf):
    assert wf["concurrency"] == {"group": "evolve", "cancel-in-progress": False}


def test_permissions_exactly_two(wf):
    assert wf["permissions"] == {"contents": "write", "pull-requests": "write"}
    assert all("permissions" not in job for job in wf["jobs"].values())


def test_triggers(wf):
    on = wf.get("on", wf.get(True))
    assert [c["cron"] for c in on["schedule"]] == ["0 15 * * 2", "40 13 * * *"]
    assert "command" in on["workflow_dispatch"]["inputs"]


def test_guard_and_open_prs_precede_propose(wf):
    p = _steps(wf, "propose")
    at = _index(p, "evolution.evolve propose")
    guard = _index(p, "git diff --quiet HEAD")
    assert guard == at - 1
    assert _index(p, "search/issues") < guard
    assert "--open-prs" in p[at]["run"]
    assert "dirty tree" in p[at]["run"]


def test_ledger_commit_precedes_branch_checkout(wf):
    p = _steps(wf, "propose")
    commit = _index(p, "./.github/actions/commit-push", key="uses")
    assert commit > _index(p, "evolution.evolve propose")
    assert commit < _index(p, 'git checkout "$BRANCH"')


def test_secrets_only_anthropic_in_propose(wf):
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.count("secrets.") == 1
    assert "secrets.ANTHROPIC_API_KEY" in str(_steps(wf, "propose")[_index(
        _steps(wf, "propose"), "evolution.evolve propose")].get("env"))


def test_no_shallow_fetch(wf):
    for s in _all_steps(wf):
        assert "--depth" not in s.get("run", "")
        if "actions/checkout" in s.get("uses", ""):
            assert s["with"]["fetch-depth"] == 0


# --- Sunday summary in the nightly review ------------------------------------

def test_sunday_review_appends_escaped_summary(monkeypatch):
    from evolution import evolve
    monkeypatch.setattr(evolve, "summary_text", lambda root, days, today=None: "# S\n<b>x</b>")
    html = episode_review.evolution_summary("2026-12-06")  # a Sunday
    assert "Evolution summary" in html and "&lt;b&gt;x&lt;/b&gt;" in html
    _t, content, page = episode_review.build_review("2026-12-06", [], {}, "", evolution=html)
    assert html in content and html in page


def test_weekday_review_has_no_summary(monkeypatch):
    from evolution import evolve
    called = []
    monkeypatch.setattr(evolve, "summary_text", lambda *a, **k: called.append(1) or "x")
    assert episode_review.evolution_summary("2026-12-07") == ""
    assert called == []


def test_summary_failure_never_breaks_review(monkeypatch, capsys):
    from evolution import evolve

    def boom(*a, **k):
        raise OSError("ledger unreadable")
    monkeypatch.setattr(evolve, "summary_text", boom)
    assert episode_review.evolution_summary("2026-12-06") == ""
    assert "ledger unreadable" in capsys.readouterr().out
