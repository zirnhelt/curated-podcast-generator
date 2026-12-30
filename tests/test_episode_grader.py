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
    # The rubric alone is under Haiku 5.5's 512-token cache minimum: no mark on it, and a
    # single pass marks nothing.
    assert call["system"] == er._GRADER_RUBRIC
    assert "cache_control" not in call["messages"][0]["content"][0]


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


# ── Grader fidelity: the source list and the grade series ────────────────────

CITATIONS = {
    "segments": {
        "news_roundup": {"articles": [
            {"title": "[Williams Lake Tribune] Cattle lost in collisions", "source": "Williams Lake Tribune",
             "url": "https://wltribune.com/a", "summary": "BODY TEXT NOT SENT", "discussed": True},
            {"title": "[Elsewhere] Not aired", "source": "Elsewhere", "discussed": False},
            {"title": "Older file\nwith no discussed flag", "source": "Old Outlet"}]},
        "deep_dive": {"articles": [
            {"title": "[mining.com] Chile spill not contained", "source": "mining.com", "discussed": True}]},
    },
    "research": {"block": "PRE-RESEARCHED\n\nRESEARCH QUESTION: Is the spill still active?\nFindings: ..."},
    "claims": {"checked": 258, "matched": 251, "cleared": 1, "fixed": 1, "cut": 5, "left": 0,
               "score": 97.7, "rows": []},
}


@pytest.fixture
def citations(tmp_path, monkeypatch):
    monkeypatch.setattr(er, "CITATIONS_GLOB", str(tmp_path / "citations_{date}_*.json"))

    def write(data, date="2026-12-29"):
        (tmp_path / f"citations_{date}_working_lands.json").write_text(json.dumps(data))
    return write


def test_grader_sources_lists_aired_outlets_and_the_claim_check(citations):
    citations(CITATIONS)
    block = er.grader_sources("2026-12-29")
    roundup, deep = block.split("Deep dive:")
    assert "- Williams Lake Tribune: Cattle lost in collisions" in roundup
    assert "- Old Outlet: Older file with no discussed flag" in roundup   # no flag: assume aired
    assert "Not aired" not in block
    assert "- mining.com: Chile spill not contained" in deep
    assert "- Is the spill still active?" in deep
    assert "258 claims checked, 251 matched" in block and "0 aired without support" in block
    assert "https://" not in block and "BODY TEXT" not in block


def test_grader_sources_is_capped(citations, monkeypatch):
    monkeypatch.setattr(er, "GRADER_SOURCES_CHARS", 120)
    many = [{"title": f"[Outlet] Story number {i} about the Cariboo", "source": "Outlet"} for i in range(40)]
    citations({"segments": {"news_roundup": {"articles": many}}, "claims": CITATIONS["claims"]})
    block = er.grader_sources("2026-12-29")
    listed = [l for l in block.splitlines() if l.startswith("- Outlet")]
    assert 0 < len(listed) < 40 and sum(len(l) + 1 for l in listed) <= 120
    assert f"({40 - len(listed)} more not listed)" in block
    assert "Claim check: 258" in block   # outside the cap


def test_grader_sources_empty_without_citations(citations):
    assert er.grader_sources("2026-12-29") == ""
    citations({"segments": {}})
    assert er.grader_sources("2026-12-29") == ""


def test_grader_sees_the_source_block_and_the_rubric_points_at_it():
    client = FakeClient(json.dumps(GOOD))
    er.grade_episode("RILEY: hi", "t", client, sources="Roundup:\n- A: B")
    text = client.calls[0]["messages"][0]["content"][0]["text"]
    assert "<sources>\nRoundup:\n- A: B\n</sources>" in text
    assert text.index("<sources>") < text.index("<script>")
    assert "<sources>" in er._GRADER_RUBRIC and "claim check" in er._GRADER_RUBRIC


def test_grader_says_when_there_is_no_source_list():
    client = FakeClient(json.dumps(GOOD))
    er.grade_episode("RILEY: hi", "t", client)
    assert "No source list was available tonight." in client.calls[0]["messages"][0]["content"][0]["text"]


def test_shadow_pair_caches_the_whole_prompt(tmp_path, monkeypatch, citations):
    citations(CITATIONS, date="2026-12-04")
    monkeypatch.setattr(er, "GRADES_FILE", tmp_path / "grades.jsonl")
    monkeypatch.setattr(er, "evolution_mode", lambda: "shadow")
    client = FakeClient(json.dumps(GOOD), json.dumps(GOOD))
    er.grade_and_record("2026-12-04", "Wild Spaces", "RILEY: hi", client)
    blocks = [c["messages"][0]["content"][0] for c in client.calls]
    assert all(b["cache_control"] == {"type": "ephemeral"} for b in blocks)
    assert blocks[0]["text"] == blocks[1]["text"] and "Williams Lake Tribune" in blocks[0]["text"]


def test_rows_carry_the_grader_version(tmp_path):
    path = tmp_path / "grades.jsonl"
    row = er.record_grade("2026-12-04", "t", [dict(GOOD, overall=4.0)], path)
    assert row["grader_version"] == er.GRADER_VERSION == 2
    assert json.loads(path.read_text())["grader_version"] == 2


def _g(day, overall, version=None, pair=None):
    row = {"date": f"2026-12-{day:02d}", "overall": overall}
    if version is not None:
        row["grader_version"] = version
    if pair is not None:
        row["pair_diff"] = pair
    return row


def test_rows_without_a_version_are_series_one():
    import evolution_policy as ev
    assert ev.grade_series({"overall": 3}) == "1"
    assert ev.grade_series({"grader_version": 2}) == "2"


def test_same_series_follows_the_newest_row_after_the_merge():
    import evolution_policy as ev
    rows = [_g(1, 3.5), _g(2, 3.5), _g(9, 4.2, 2), _g(10, 4.2, 2)]
    kept = ev.same_series(rows, date(2026, 12, 8), date(2026, 12, 10))
    assert [r["date"][-2:] for r in kept] == ["09", "10"]
    # Nothing graded since the merge: the series is the one before it.
    assert ev.same_series(rows[:2], date(2026, 12, 8), date(2026, 12, 10)) == rows[:2]


def test_a_new_grader_series_is_never_read_as_a_drop():
    import evolution_policy as ev
    entry = {"merged_at": "2026-12-08T12:00:00Z", "signal": "grade"}
    baseline = [_g(d, 4.5) for d in range(1, 8)]
    after = [_g(d, 3.0, 2) for d in range(9, 16)]   # a stricter rubric, not a worse show
    verdict, reason = ev.decide(entry, baseline + after, [], 0.1, date(2026, 12, 18), [])
    assert verdict == "inconclusive" and "baseline" in reason
    # The same numbers on one series are a regression.
    same = [_g(d, 3.0) for d in range(9, 16)]
    assert ev.decide(entry, baseline + same, [], 0.1, date(2026, 12, 18), [])[0] == "revert"


def test_a_new_grader_series_is_never_read_as_a_jump():
    import evolution_policy as ev
    entry = {"merged_at": "2026-12-08T12:00:00Z", "signal": "grade"}
    baseline = [_g(d, 3.0, 2) for d in range(1, 8)]
    # Older-series 5s interleaved with series-2 drops: read together, no 3-night run falls
    # far enough; read as one series, every series-2 night is a full point down.
    after = [_g(d, 2.0, 2) if d % 2 else _g(d, 5.0) for d in range(9, 16)]
    assert ev.grade_regressed(baseline, after, 0.1) is None
    assert ev.decide(entry, baseline + after, [], 0.1, date(2026, 12, 18), [])[0] == "revert"
