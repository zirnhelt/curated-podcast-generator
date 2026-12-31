"""The outside grader: a second set of scores beside Haiku's, shown and never acted on."""
import json
import re
from types import SimpleNamespace

import pytest

import episode_review as er
import evolution_policy as ev
import outside_grader as og

DATE = "2027-01-05"
SCRIPT = ("**RILEY:** The mill reopens Monday, and that's “huge” for Quesnel.\n"
          "**CASEY:** Totally agree. The grant covers all forty jobs.\n")
DIMS = {"mission": 4, "source_fidelity": 2, "theme_adherence": 5, "rural_lens": 4,
        "host_differentiation": 3, "show_values": 4}
LOW = [{"dimension": "source_fidelity", "quote": "The grant covers all forty jobs.",
        "reason": "The source says thirty."},
       {"dimension": "host_differentiation", "quote": "Totally agree.", "reason": "Casey only <b>agrees</b>."}]


def reply(dims=None, low=None):
    return json.dumps({"scores": dims or DIMS, "low": LOW if low is None else low})


class FakeOpenAI:
    """Stands in for the OpenAI client: records the one call's options and arguments."""

    def __init__(self, text):
        self.text, self.options, self.calls = text, {}, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def with_options(self, **kwargs):
        self.options = kwargs
        return self

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.text, Exception):
            raise self.text
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.text))],
                               usage=SimpleNamespace(prompt_tokens=40000, completion_tokens=1000))


# ── The rubric and the call ──────────────────────────────────────────────────

def test_the_rubric_is_haikus():
    """Same six dimensions; same wording for all but source_fidelity, which has sources here."""
    assert tuple(og.DIMENSIONS) == er.GRADE_DIMENSIONS
    for line in er._GRADER_RUBRIC.splitlines():
        if re.match(r"(\w+): ", line) and not line.startswith("source_fidelity"):
            assert line in og._PROMPT, line


def test_the_call_carries_script_sources_and_a_strict_schema():
    client = FakeOpenAI(reply())
    text, tokens = og.ask(SCRIPT, "Working Lands", "Tribune: Mill reopens\nThirty jobs.", client)
    assert json.loads(text)["scores"] == DIMS and tokens == {"input": 40000, "output": 1000}
    assert client.options == {"timeout": og.OUTSIDE_TIMEOUT_S, "max_retries": 0}
    call = client.calls[0]
    assert call["model"] == "gpt-6-luna"
    assert call["response_format"]["json_schema"]["strict"] is True
    user = call["messages"][1]["content"]
    assert "<sources>\nTribune: Mill reopens\nThirty jobs.\n</sources>" in user and SCRIPT in user


def test_a_night_costs_well_under_a_cent():
    assert og.usd({"input": 40000, "output": 1000}) == pytest.approx(0.0045)


# ── Reading the reply ────────────────────────────────────────────────────────

def test_parse_keeps_the_scores_and_the_quoted_lines():
    got = og.parse_grade(reply(), SCRIPT)
    assert got["dims"] == DIMS
    assert [r["quote"] for r in got["low"]] == ["The grant covers all forty jobs.", "Totally agree."]


def test_a_quote_matches_through_markup_and_curly_quotes():
    got = og.parse_grade(reply({**DIMS, "mission": 3}, [
        {"dimension": "mission", "quote": 'that\'s "huge" for Quesnel', "reason": "r"}]), SCRIPT)
    assert got["low"][0]["quote"] == 'that\'s "huge" for Quesnel'


def test_an_invented_quote_is_blanked():
    got = og.parse_grade(reply(low=[{"dimension": "source_fidelity", "quote": "The mayor quit.", "reason": "r"}]),
                         SCRIPT)
    assert got["low"] == [{"dim": "source_fidelity", "quote": "", "reason": "r"}]


def test_a_quote_for_a_good_score_is_dropped():
    assert og.parse_grade(reply(low=[{"dimension": "mission", "quote": "Totally agree.", "reason": "r"}]),
                          SCRIPT)["low"] == []


@pytest.mark.parametrize("text", ["", "not json", reply({**DIMS, "mission": 7}),
                                  json.dumps({"scores": {"mission": 4}, "low": []})])
def test_an_unusable_reply_raises(text):
    with pytest.raises(ValueError):
        og.parse_grade(text, SCRIPT)


# ── What is written, and where ───────────────────────────────────────────────

def test_the_doubted_claim_never_reaches_the_public_row(tmp_path):
    """The producer's rule for the claim check (2026-12-29) holds here too."""
    path = tmp_path / "outside.jsonl"
    graded = og.parse_grade(reply(), SCRIPT)
    og.record(DATE, "t", graded, path)
    og.record(DATE, "t", graded, path)   # a re-run replaces its own night
    text = path.read_text()
    assert len(text.splitlines()) == 1
    row = json.loads(text)
    assert row["dims"] == DIMS and row["overall"] == pytest.approx(3.667) and row["version"] == og.OUTSIDE_VERSION
    assert "forty jobs" not in text and "thirty" not in text
    assert {"dim": "source_fidelity", "private": True} in row["low"] and "Totally agree." in text
    assert [r["quote"] for r in og.split_private(graded)[1]] == ["The grant covers all forty jobs."]


@pytest.fixture
def pg(monkeypatch, tmp_path):
    import podcast_generator as pg
    monkeypatch.setattr(og, "OUTSIDE_FILE", tmp_path / "outside.jsonl")
    monkeypatch.setattr(pg, "_api_cost_by_service", {})
    monkeypatch.setattr(pg, "_api_call_counts", {})
    monkeypatch.setattr(pg, "_RUN_SEGMENTS", [])
    monkeypatch.setenv("CURATOR_DATA_DIR", str(tmp_path))
    return pg


ARTICLE = {"title": "[Tribune] Mill reopens", "source": "Tribune", "summary": "Thirty jobs.",
           "_page_text": "The mill reopens Monday with thirty jobs, the company said.", "url": "https://t.test/a"}


def test_the_script_stage_grades_on_the_writers_text(pg, monkeypatch, tmp_path):
    client = FakeOpenAI(reply())
    monkeypatch.setattr(pg, "get_openai_client", lambda: client)
    row = pg.grade_outside(SCRIPT, DATE, "Working Lands", [ARTICLE], "Research: the grant is provincial.")
    assert row["dims"] == DIMS
    user = client.calls[0]["messages"][1]["content"]
    assert "with thirty jobs, the company said" in user and "the grant is provincial" in user
    assert pg._api_cost_by_service == {"openai-grader": pytest.approx(0.0045)}
    assert pg._api_call_counts == {"openai-grader": 1}
    private = json.loads((tmp_path / og.PRIVATE_FILE).read_text())
    assert private[DATE][0]["quote"] == "The grant covers all forty jobs."
    assert pg._RUN_SEGMENTS == []


def test_listener_mail_is_not_sent_to_a_second_company(pg):
    import inspect
    src = inspect.getsource(pg.run_script_stage)
    call = src[src.index('segment("script/outside-grade"'):]
    assert "grade_outside(" in call and "additional_research" in call
    assert "email_" not in call and "thought_seeds" not in call


@pytest.mark.parametrize("client", [None, FakeOpenAI("not json"),
                                    FakeOpenAI(RuntimeError("Error code: 429 - insufficient_quota"))])
def test_a_failure_degrades_and_never_stops_the_episode(pg, monkeypatch, client):
    """Out of credits included: the script is saved, so no exit code and no exception."""
    monkeypatch.setattr(pg, "get_openai_client", lambda: client)
    assert pg.grade_outside(SCRIPT, DATE, "t", [ARTICLE]) is None
    assert [(r["name"], r["status"]) for r in pg._RUN_SEGMENTS] == [("script/outside-grade", "degraded")]
    assert not og.OUTSIDE_FILE.exists()


def test_an_unreadable_reply_is_still_metered(pg, monkeypatch):
    monkeypatch.setattr(pg, "get_openai_client", lambda: FakeOpenAI("not json"))
    pg.grade_outside(SCRIPT, DATE, "t", [ARTICLE])
    assert pg._api_cost_by_service["openai-grader"] > 0


def test_a_missed_night_is_a_minor_note_on_the_review():
    level, _ = er.verdict({"audio_minutes": 20}, {"degraded:script/outside-grade": "x"})
    assert level == "minor"


# ── Never part of the evolution policy's series ──────────────────────────────

def test_the_evolution_policy_reads_only_haikus_file():
    assert og.OUTSIDE_FILE != er.GRADES_FILE
    source = ev.load_envelope()["grades_source"]
    assert source.endswith("grades.jsonl") and "outside" not in source


# ── The two side by side ─────────────────────────────────────────────────────

HAIKU = {"mission": 4, "source_fidelity": 4, "theme_adherence": 5, "rural_lens": 4,
         "host_differentiation": 4, "show_values": 4}


@pytest.fixture
def files(tmp_path):
    haiku, outside = tmp_path / "grades.jsonl", tmp_path / "outside.jsonl"

    def write(nights, version=2, haiku_dims=HAIKU):
        rows = []
        for d in nights:
            og.record(d, "t", og.parse_grade(reply(), SCRIPT), outside)
            rows.append({"date": d, "overall": sum(haiku_dims.values()) / 6, "dims": haiku_dims,
                         **({"grader_version": version} if version else {})})
        haiku.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return haiku, outside
    return write


def test_the_biggest_disagreement_comes_first(files):
    html = og.render(DATE, *files([DATE]))
    table = html.split("</table>")[0]
    order = re.findall(r"<tr><th>([^<]+)</th><td>", table)
    assert order[:2] == ["Source fidelity", "Host differences"] and len(order) == 6
    assert "Haiku gave 4.2 of 5, the outside grader 3.7." in html
    assert "differ most on source fidelity (Haiku 4, outside 2)" in html


def test_model_text_is_escaped_and_the_doubted_claim_stays_off_the_page(files):
    html = og.render(DATE, *files([DATE]))
    assert "“Totally agree.” Casey only &lt;b&gt;agrees&lt;/b&gt;." in html
    assert "forty jobs" not in html and "private data repo" in html


def test_a_low_score_with_no_line_says_so():
    row = {"dims": {**DIMS, "mission": 3}, "low": []}
    assert og._why(row, "mission") == "It gave no line." and og._why(row, "rural_lens") == ""


def test_agreement_is_said_plainly(files):
    assert "They agree on all six." in og.render(DATE, *files([DATE], haiku_dims=DIMS))


def test_the_count_waits_until_haiku_sees_the_sources(files):
    """Before PR 707 Haiku's rows carry no `grader_version`: both scores show, no night counts."""
    html = og.render(DATE, *files([DATE], version=None))
    assert "Haiku gave 4.2" in html and "comparison starts on the first night" in html
    assert "Night 1 of 14 in the comparison." in og.render(DATE, *files([DATE], version=2))


def test_two_weeks_in_it_says_so_and_averages_both(files):
    nights = [f"2027-01-{d:02d}" for d in range(5, 20)]   # fifteen; the first fourteen count
    html = og.render(nights[-1], *files(nights))
    assert "14 nights are in: time to pick a grader." in html
    assert "<tr><th>Source fidelity</th><td>4.0</td><td>2.0</td><td>14 of 14</td></tr>" in html
    assert "Night 3 of 14" in og.render(nights[2], *files(nights))   # a past night's page counts to its date


def test_nights_without_one_side(files, tmp_path):
    haiku, outside = files([DATE])
    assert og.render(DATE, haiku, tmp_path / "none.jsonl") == ""      # never graded: no section
    missed = og.render("2027-01-06", haiku, outside)
    assert "No outside score tonight." in missed
    alone = og.render(DATE, tmp_path / "none.jsonl", outside)
    assert "Haiku has no score tonight" in alone and "<table>" in alone


def test_the_rss_copy_is_the_opening_lines_only(files):
    html = og.render(DATE, *files([DATE]), detail=False)
    assert "differ most" in html and "<table" not in html and "Totally agree" not in html


def test_the_review_shows_it_on_the_page_and_in_the_feed(files, monkeypatch):
    haiku, outside = files([DATE])
    monkeypatch.setattr(er, "GRADES_FILE", haiku)
    monkeypatch.setattr(og, "OUTSIDE_FILE", outside)
    _, content, page = er.build_review(DATE, [], {}, "")
    assert "<h2>Two graders</h2>" in content and "<h2>Two graders</h2>" in page
    assert "Why the outside score is low" in page and "Why the outside score is low" not in content


# ── The prepaid balance ──────────────────────────────────────────────────────

def test_the_grader_comes_off_the_balance(tmp_path):
    p = tmp_path / "balance.json"
    p.write_text(json.dumps({"start_usd": 5.0, "start_date": "2027-01-01", "spend": {}}))
    spend = {"spend_by_service": {"openai-grader": 0.02, "openai-tts": 0.48, "anthropic": 0.3}}
    assert er.openai_balance(DATE, spend, p) == [4.5, 9]
    assert er.openai_balance(DATE, spend, p) == [4.5, 9]   # a re-run counts it once
