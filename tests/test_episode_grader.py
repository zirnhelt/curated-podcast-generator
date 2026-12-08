"""The per-episode grade the evolution policy measures, and the ledger summary."""
import json
from datetime import date
from types import SimpleNamespace

import pytest

import episode_review as er

GOOD = {"mission": 4, "source_fidelity": 5, "theme_adherence": 3, "rural_lens": 4,
        "host_differentiation": 4, "show_values": 4}


class FakeClient:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        text = self.replies.pop(0)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)],
                               usage=SimpleNamespace(input_tokens=8000, output_tokens=120))


def test_grader_model_is_pinned():
    assert er.GRADER_MODEL == "claude-haiku-5-5"


def test_grade_parses_json():
    client = FakeClient(json.dumps(GOOD))
    out = er.grade_episode("RILEY: hello", "Wild Spaces", client)
    assert out["mission"] == 4
    assert out["overall"] == pytest.approx(sum(GOOD.values()) / 6)
    call = client.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["max_tokens"] == 600
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}


def test_grade_refusal_returns_none():
    assert er.grade_episode("x", "t", FakeClient("")) is None
    assert er.grade_episode("x", "t", FakeClient("not json")) is None


def test_grade_out_of_range_returns_none():
    assert er.grade_episode("x", "t", FakeClient(json.dumps(dict(GOOD, mission=7)))) is None


def test_no_script_no_call():
    client = FakeClient()
    assert er.grade_episode("", "t", client) is None
    assert client.calls == []


def test_record_grade_single(tmp_path):
    path = tmp_path / "grades.jsonl"
    er.record_grade("2026-12-04", "Wild Spaces", [dict(GOOD, overall=4.0)], path)
    row = json.loads(path.read_text())
    assert row["date"] == "2026-12-04" and row["weekday"] == "Friday"
    assert row["model"] == "claude-haiku-5-5" and row["n"] == 1
    assert "pair_diff" not in row


def test_grade_row_carries_the_rubric_hash(tmp_path):
    # Fix pair 3 (audit #16): grades compare only within one grader model and rubric.
    import hashlib
    row = er.record_grade("2026-12-04", "t", [dict(GOOD, overall=4.0)], tmp_path / "grades.jsonl")
    assert row["rubric"] == hashlib.sha256(er._GRADER_RUBRIC.encode("utf-8")).hexdigest()[:12]
    assert json.loads((tmp_path / "grades.jsonl").read_text())["rubric"] == row["rubric"]


def test_shadow_grades_twice_and_records_the_pair(tmp_path, monkeypatch):
    monkeypatch.setattr(er, "GRADES_FILE", tmp_path / "grades.jsonl")
    monkeypatch.setattr(er, "evolution_mode", lambda: "shadow")
    client = FakeClient(json.dumps(GOOD), json.dumps(dict(GOOD, mission=3)))
    er.grade_and_record("2026-12-04", "Wild Spaces", "RILEY: hi", client)
    row = json.loads((tmp_path / "grades.jsonl").read_text())
    assert row["n"] == 2 and len(client.calls) == 2
    assert row["pair_diff"] == pytest.approx(1 / 6, abs=1e-4)


def test_live_grades_once(tmp_path, monkeypatch):
    monkeypatch.setattr(er, "GRADES_FILE", tmp_path / "grades.jsonl")
    monkeypatch.setattr(er, "evolution_mode", lambda: "live")
    client = FakeClient(json.dumps(GOOD))
    er.grade_and_record("2026-12-04", "Wild Spaces", "RILEY: hi", client)
    assert len(client.calls) == 1


def test_regrade_replaces_the_days_row(tmp_path):
    path = tmp_path / "grades.jsonl"
    er.record_grade("2026-12-04", "t", [dict(GOOD, overall=4.0)], path)
    er.record_grade("2026-12-04", "t", [dict(GOOD, overall=3.0)], path)
    rows = [json.loads(l) for l in path.read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["overall"] == 3.0


def test_failed_grade_records_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(er, "GRADES_FILE", tmp_path / "grades.jsonl")
    monkeypatch.setattr(er, "evolution_mode", lambda: "live")
    er.grade_and_record("2026-12-04", "t", "RILEY: hi", FakeClient("nope"))
    assert not (tmp_path / "grades.jsonl").exists()


LEDGER_ROW = {"id": "a", "repo": "zirnhelt/super-rss-feed", "mode": "shadow", "knob": "limits.min_claude_score",
              "old": 25, "new": 28, "status": "closed", "outcome": "would_revert",
              "reason": "grade fell 0.70 below baseline", "decided_at": "2026-12-03T17:50:00Z"}


def test_sunday_summary_in_feed():
    html = er.render_ledger_summary([], [LEDGER_ROW], "shadow", date(2026, 12, 6))   # a Sunday
    assert "Evolution ledger" in html and "limits.min_claude_score" in html and "would_revert" in html
    assert er.render_ledger_summary([], [LEDGER_ROW], "shadow", date(2026, 12, 5)) == ""   # Saturday


def test_summary_notes_an_unreachable_peer():
    assert "could not be read" in er.render_ledger_summary([], None, "shadow", date(2026, 12, 6))


def test_summary_has_no_private_fields():
    private = dict(LEDGER_ROW, id="b", knob="secret.knob", note="the producer said X", rating="bad")
    html = er.render_ledger_summary([], [LEDGER_ROW, private], "shadow", date(2026, 12, 6))
    assert "secret.knob" not in html and "the producer said" not in html


def test_summary_escapes_html():
    row = dict(LEDGER_ROW, reason="<script>alert(1)</script>")
    assert "<script>" not in er.render_ledger_summary([], [row], "shadow", date(2026, 12, 6))


def test_live_announcement_until_the_first_live_change():
    note = er.render_ledger_summary([], [LEDGER_ROW], "live", date(2026, 12, 8))   # a Tuesday
    assert "Auto-merge is on" in note
    live_row = dict(LEDGER_ROW, id="c", mode="live", outcome="kept")
    assert "Auto-merge is on" not in er.render_ledger_summary([live_row], [], "live", date(2026, 12, 8))


def test_grader_sd_from_pairs(tmp_path):
    from evolution_policy import grader_sd
    path = tmp_path / "grades.jsonl"
    rows = []
    for i, (a, b) in enumerate([(4.0, 3.5), (3.5, 4.0), (4.0, 3.5), (3.5, 4.0), (4.0, 3.5)]):
        rows.append(er.record_grade(f"2026-12-0{i + 1}", "t", [dict(GOOD, overall=a), dict(GOOD, overall=b)], path))
    assert grader_sd(rows) == pytest.approx(0.5 / 2 ** 0.5, abs=1e-3)


def test_evolution_section_never_breaks_the_review(monkeypatch):
    monkeypatch.setattr(er, "evolution_mode", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert er.evolution_section(date(2026, 12, 6)) == ""


def test_a_night_without_a_grade_is_a_degradation(monkeypatch, capsys):
    # Fix pair 4 (audit #19): a missing grade was a quiet print, so the grade signal
    # could vanish for a whole window. It now goes through the review's degrade() rows.
    facts = {}
    monkeypatch.setattr(er, "grade_and_record", lambda *a: None)
    assert er.grade_or_degrade("2026-12-07", "t", "RILEY: hi", object(), facts) is None
    assert "degraded:review/grade" in er.run_signals(facts)
    assert "::warning::Degraded 'review/grade'" in capsys.readouterr().out

    def boom(*a):
        raise RuntimeError("api down")
    monkeypatch.setattr(er, "grade_and_record", boom)
    facts = {}
    er.grade_or_degrade("2026-12-07", "t", "RILEY: hi", object(), facts)
    assert "api down" in er.run_signals(facts)["degraded:review/grade"]
    monkeypatch.setattr(er, "grade_and_record", lambda *a: {"overall": 4.0})
    facts = {}
    assert er.grade_or_degrade("2026-12-07", "t", "RILEY: hi", object(), facts) == {"overall": 4.0}
    assert facts == {}


def test_sunday_summary_starts_at_the_shadow_marker():
    # Review-fix4 M3: the Sunday summary honours the shadow_start marker.
    marker = {"id": "shadow_start:2026-12-04", "event": "shadow_start", "status": "closed", "date": "2026-12-04"}
    html = er.render_ledger_summary([marker], [LEDGER_ROW], "shadow", date(2026, 12, 6))
    assert "min_claude_score" not in html
    assert "min_claude_score" in er.render_ledger_summary([], [LEDGER_ROW], "shadow", date(2026, 12, 6))


def test_missing_grade_reason_names_the_cause(monkeypatch, capsys):
    # Review-fix4 M4: no script, or no client, is not "refusal, bad JSON or out of range".
    facts = {}
    er.grade_or_degrade("2026-12-07", "t", "", object(), facts)
    assert "no script" in facts["degradations"][0][1]
    facts = {}
    er.grade_or_degrade("2026-12-07", "t", "RILEY: hi", None, facts, client_error="no API key")
    assert "no API key" in facts["degradations"][0][1]
