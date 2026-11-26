"""Tests for the weekly anchor running case — selection, no-repetition, top-up from citations, framing.

State isolation comes from the autouse _isolate_anchor_state fixture in
conftest.py: select_anchor() writes on the first call of any week, so every test
here would otherwise rewrite live production state.
"""

from datetime import date, timedelta

import pytest

import weekly_anchor as wa


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class _FakeUsage:
    input_tokens = 10
    output_tokens = 20


class _FakeBlock:
    type = "text"

    def __init__(self, text):
        self.text = text


class _FakeResponse:
    def __init__(self, text):
        self.content = [_FakeBlock(text)]
        self.usage = _FakeUsage()


class FakeClient:
    """Anthropic stand-in returning canned bodies in order; counts calls."""

    def __init__(self, *bodies):
        self._bodies = list(bodies)
        self.calls = 0
        self.last_kwargs = {}
        self.messages = self

    def create(self, **kwargs):
        self.calls += 1
        self.last_kwargs = kwargs
        if not self._bodies:
            raise RuntimeError("no canned response left")
        body = self._bodies.pop(0)
        if isinstance(body, Exception):
            raise body
        return _FakeResponse(body)


FRAMINGS_JSON = '{"0":"a","1":"b","2":"c","3":"d","4":"e","5":"f","6":"g"}'


import json


def _case(i, *, date_="2026-08-10", **kw):
    """A running-case pool entry with one dated source."""
    entry = {
        "id": f"id-{i}", "subject": f"subj-{i}", "question": f"Case {i}", "premise": f"p{i}",
        "sources": [{"title": f"T{i}", "source": "Tribune", "url": f"https://x.test/{i}",
                     "date": date_, "summary": f"s{i}"}],
    }
    entry.update(kw)
    return entry


@pytest.fixture
def pool(monkeypatch):
    """A deterministic pool replacing config/weekly_anchors.json.

    Deliberately larger than MIN_POOL_REMAINING: at or below that threshold
    select_anchor also fires a top-up, which is correct but would consume the
    fake client's canned framing response. TestTopUp covers that path directly.
    """
    entries = [_case(i) for i in range(wa.MIN_POOL_REMAINING + 3)]
    monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": entries})
    return entries


def _write_citations(day, deep=(), roundup=()):
    """A citations_{day}_x.json in the (tmp) PODCASTS_DIR. roundup: (url, discussed)."""
    def art(url, discussed=True):
        return {"title": f"Title {url}", "url": url, "source": "Tribune",
                "date_published": f"{day}T10:00:00+00:00", "summary": f"About {url}",
                "discussed": discussed}
    body = {"segments": {
        "deep_dive": {"articles": [art(u) for u in deep]},
        "news_roundup": {"articles": [art(u, d) for u, d in roundup]},
    }}
    wa.PODCASTS_DIR.mkdir(parents=True, exist_ok=True)
    (wa.PODCASTS_DIR / f"citations_{day}_theme.json").write_text(json.dumps(body))


def _cases_json(*cases):
    return json.dumps({"cases": [
        {"id": c[0], "subject": c[1], "question": f"Case {c[0]}", "premise": "p",
         "source_indexes": c[2]} for c in cases
    ]})


# ---------------------------------------------------------------------------
# ISO week arithmetic
# ---------------------------------------------------------------------------

class TestWeekKeys:
    def test_monday_and_sunday_share_a_key(self):
        assert wa.iso_week_key(date(2026, 8, 17)) == wa.iso_week_key(date(2026, 8, 23))

    def test_next_monday_is_a_new_key(self):
        assert wa.iso_week_key(date(2026, 8, 24)) != wa.iso_week_key(date(2026, 8, 17))

    def test_seeded_pin_week_matches_the_target_monday(self):
        assert wa.iso_week_key(date(2026, 8, 17)) == "2026-W34"

    def test_weeks_between_counts_whole_weeks(self):
        assert wa._weeks_between("2026-W34", "2026-W38") == 4
        assert wa._weeks_between("2026-W34", "2026-W34") == 0

    def test_week_key_round_trips_across_a_year_boundary(self):
        for d in (date(2026, 1, 1), date(2026, 12, 31), date(2027, 1, 4)):
            key = wa.iso_week_key(d)
            assert wa.iso_week_key(wa._week_start(key)) == key


# ---------------------------------------------------------------------------
# Selection and idempotency
# ---------------------------------------------------------------------------

class TestSelectAnchor:
    def test_framings_call_turns_thinking_off(self, pool):
        """W33-W39 2026 all pinned with zero framings: Sonnet 5 thinks by default,
        thinking shares max_tokens, and 1,500 tokens of it left no JSON behind."""
        client = FakeClient(FRAMINGS_JSON)
        anchor = wa.select_anchor(date(2026, 8, 17), client=client)
        assert client.last_kwargs.get("thinking") == {"type": "disabled"}
        assert len(anchor["framings"]) == 7

    def test_framings_on_sonnet_5_5_use_between_tools(self, pool, monkeypatch):
        """Sonnet 5.5 rejects {"type": "disabled"}; between_tools is its off switch."""
        monkeypatch.setattr(wa, "ANCHOR_MODEL", "claude-sonnet-5-5")
        client = FakeClient(FRAMINGS_JSON)
        wa.select_anchor(date(2026, 8, 17), client=client)
        assert client.last_kwargs.get("thinking") == {"type": "between_tools"}

    def test_same_week_returns_same_anchor(self, pool):
        client = FakeClient(FRAMINGS_JSON)
        monday = wa.select_anchor(date(2026, 8, 17), client=client)
        thursday = wa.select_anchor(date(2026, 8, 20), client=client)
        sunday = wa.select_anchor(date(2026, 8, 23), client=client)
        assert monday["question"] == thursday["question"] == sunday["question"]
        # The whole point: later days in the week cost no API call at all.
        assert client.calls == 1

    def test_next_week_gets_a_different_anchor(self, pool):
        first = wa.select_anchor(date(2026, 8, 17), client=FakeClient(FRAMINGS_JSON))
        second = wa.select_anchor(date(2026, 8, 24), client=FakeClient(FRAMINGS_JSON))
        assert first["question"] != second["question"]

    def test_rerun_after_state_reload_is_stable(self, pool):
        first = wa.select_anchor(date(2026, 8, 17), client=FakeClient(FRAMINGS_JSON))
        # A separate process (the render stage) reads the same pinned record.
        again = wa.select_anchor(date(2026, 8, 19), client=None)
        assert again["id"] == first["id"]

    def test_pin_week_wins_over_pool_order(self, monkeypatch):
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": [
            _case("ordinary"), _case("pinned", pin_week="2026-W34"),
        ]})
        anchor = wa.select_anchor(date(2026, 8, 17), client=FakeClient(FRAMINGS_JSON))
        assert anchor["id"] == "id-pinned"

    def test_seeded_config_pool_is_empty_since_the_case_format(self):
        """The W33-W48 abstract questions retired; cases come from citations."""
        from config_loader import load_weekly_anchors_config
        assert load_weekly_anchors_config()["pool"] == []

    def test_future_pin_is_not_taken_early(self, pool, monkeypatch):
        """Pinning is a statement about a week — pool order must not pre-empt it."""
        entries = list(pool) + [_case("later", pin_week="2026-W40", date_="2026-09-28")]
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": entries})
        # Even when it is the only entry left, a future pin waits its week.
        used = [{"id": e["id"], "subject": e["subject"], "week": "2026-W20"} for e in pool]
        assert wa._pick(entries, used, "2026-W34") is None
        assert wa._pick(entries, used, "2026-W40")["id"] == "id-later"

    def test_overdue_pin_still_runs(self, monkeypatch):
        """Shipping a week late must not bury the question that was pinned."""
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": [
            _case("overdue", pin_week="2026-W34"), _case("next"),
        ]})
        anchor = wa.select_anchor(date(2026, 8, 24), client=None)
        assert anchor["id"] == "id-overdue"

    def test_empty_pool_returns_none_rather_than_raising(self, monkeypatch):
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": []})
        assert wa.select_anchor(date(2026, 8, 17), client=None) is None
        assert any("no eligible running case" in d for d in wa.drain_degradations())


# ---------------------------------------------------------------------------
# No repetition — the guard that keeps this from getting stale
# ---------------------------------------------------------------------------

class TestNoRepetition:
    def test_used_id_is_never_reselected(self, pool):
        used = [{"id": "id-0", "subject": "unrelated", "week": "2020-W01"}]
        eligible = wa._eligible(pool, used, "2026-W34")
        assert "id-0" not in [c["id"] for c in eligible]

    def test_used_subject_is_never_reselected(self, pool):
        """Keyed on the real-world thing, so a re-slugged case can't slip back."""
        used = [{"id": "other-id", "subject": "subj-1", "week": "2020-W01"}]
        assert "id-1" not in [c["id"] for c in wa._eligible(pool, used, "2026-W34")]

    def test_source_url_overlap_blocks_a_case(self, pool):
        """W42 'leave or stay' came back as W48 'staying put' under a new label."""
        used = [{"id": "x", "subject": "x", "urls": ["https://x.test/2"], "week": "2026-W30"}]
        assert "id-2" not in [c["id"] for c in wa._eligible(pool, used, "2026-W34")]

    def test_case_with_stale_sources_is_ineligible(self):
        stale = _case("stale", date_="2026-06-01")  # 11 weeks before W34
        assert wa._eligible([stale], [], "2026-W34") == []

    def test_case_older_than_pool_age_is_ineligible(self):
        old = _case("old", generated_at="2026-07-01")
        assert wa._eligible([old], [], "2026-W34") == []

    def test_unparseable_source_date_falls_back_to_generated_at(self):
        fine = _case("fine", date_="", generated_at="2026-08-10")
        assert [c["id"] for c in wa._eligible([fine], [], "2026-W34")] == ["id-fine"]

    def test_legacy_question_without_sources_is_ineligible(self):
        legacy = {"id": "q", "question": "Is staying put a virtue?", "dimension": "d"}
        assert wa._eligible([legacy], [], "2026-W34") == []

    def test_consecutive_weeks_never_repeat_a_case(self, monkeypatch):
        entries = [_case(i, date_="2026-09-01") for i in range(5)]
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": entries})
        seen = set()
        for i in range(3):
            anchor = wa.select_anchor(date(2026, 9, 7) + timedelta(weeks=i), client=None)
            assert anchor["subject"] not in seen
            seen.add(anchor["subject"])
        assert {u["subject"] for u in wa.load_anchor_state()["used"]} == seen


# ---------------------------------------------------------------------------
# Citation digest and pool top-up
# ---------------------------------------------------------------------------

class TestDigest:
    def test_digest_reads_recent_citations_only(self):
        _write_citations("2026-08-14", deep=["https://a"], roundup=[("https://b", True)])
        _write_citations("2026-05-01", deep=["https://ancient"])
        _write_citations("2026-08-30", deep=["https://future"])
        urls = [a["url"] for a in wa.citation_digest(date(2026, 8, 17))]
        assert urls == ["https://a", "https://b"]

    def test_digest_skips_undiscussed_roundup_and_dedupes(self):
        _write_citations("2026-08-14", deep=["https://a"],
                         roundup=[("https://a", True), ("https://skip", False)])
        assert [a["url"] for a in wa.citation_digest(date(2026, 8, 17))] == ["https://a"]

    def test_digest_takes_only_the_leading_roundup_stories(self):
        _write_citations("2026-08-14", roundup=[(f"https://r{i}", True) for i in range(6)])
        assert len(wa.citation_digest(date(2026, 8, 17))) == wa.DIGEST_ROUNDUP_PER_DAY

    def test_digest_titles_are_plain_text_without_outlet_prefix(self):
        _write_citations("2026-08-14", deep=["https://a"])
        path = next(wa.PODCASTS_DIR.glob("citations_*.json"))
        body = json.loads(path.read_text())
        body["segments"]["deep_dive"]["articles"][0]["title"] = "[Vancouver Sun] B.C.&#039;s mine"
        path.write_text(json.dumps(body))
        assert wa.citation_digest(date(2026, 8, 17))[0]["title"] == "B.C.'s mine"

    def test_digest_skips_malformed_files(self):
        wa.PODCASTS_DIR.mkdir(parents=True, exist_ok=True)
        (wa.PODCASTS_DIR / "citations_2026-08-13_bad.json").write_text("{not json")
        (wa.PODCASTS_DIR / "citations_2026-08-12_list.json").write_text("[]")
        _write_citations("2026-08-14", deep=["https://a"])
        assert [a["url"] for a in wa.citation_digest(date(2026, 8, 17))] == ["https://a"]


class TestTopUp:
    def test_refill_fires_before_the_pool_empties(self, monkeypatch):
        """The threshold exists so a failed top-up costs a warning, not the week."""
        thin = [_case(f"t{i}") for i in range(wa.MIN_POOL_REMAINING - 1)]
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": thin})
        _write_citations("2026-08-14", deep=["https://a", "https://b"])
        client = FakeClient(_cases_json(("gen", "s-gen", [0, 1])), FRAMINGS_JSON)
        anchor = wa.select_anchor(date(2026, 8, 17), client=client)
        # Still serves from the seeded pool this week — the refill is for later.
        assert anchor["id"] == "id-t0"
        assert "gen" in {e["id"] for e in wa.load_anchor_state()["generated"]}

    def test_healthy_pool_makes_no_top_up_call(self, pool):
        client = FakeClient(FRAMINGS_JSON)
        wa.select_anchor(date(2026, 8, 17), client=client)
        assert client.calls == 1  # framings only

    def test_exhausted_pool_triggers_generation(self, monkeypatch):
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": []})
        _write_citations("2026-08-14", deep=["https://a", "https://b"])
        client = FakeClient(_cases_json(("gen-1", "s1", [0, 1])), FRAMINGS_JSON)
        anchor = wa.select_anchor(date(2026, 8, 17), client=client)
        assert anchor["id"] == "gen-1"
        assert anchor["origin"] == "generated"
        assert [s["url"] for s in anchor["sources"]] == ["https://a", "https://b"]
        used = wa.load_anchor_state()["used"][-1]
        assert used["subject"] == "s1" and used["urls"] == ["https://a", "https://b"]

    def test_top_up_fills_sources_from_digest_indexes(self):
        _write_citations("2026-08-14", deep=["https://a", "https://b", "https://c"])
        fresh = wa.top_up_pool(FakeClient(_cases_json(("g", "s", [2, 0]))), used=[],
                               today=date(2026, 8, 17))
        assert [s["url"] for s in fresh[0]["sources"]] == ["https://c", "https://a"]
        assert fresh[0]["sources"][0]["summary"] == "About https://c"
        assert fresh[0]["generated_at"] == "2026-08-17"

    def test_invalid_indexes_dropped_and_thin_cases_discarded(self):
        _write_citations("2026-08-14", deep=["https://a", "https://b"])
        body = _cases_json(("thin", "s1", [0, 0, 99, -1]), ("ok", "s2", [1, 0, 7]))
        fresh = wa.top_up_pool(FakeClient(body), used=[], today=date(2026, 8, 17))
        assert [e["id"] for e in fresh] == ["ok"]
        assert len(fresh[0]["sources"]) == 2

    def test_malformed_generated_entries_are_dropped(self):
        _write_citations("2026-08-14", deep=["https://a", "https://b"])
        body = json.dumps({"cases": [
            {"question": "no id", "source_indexes": [0, 1]},
            {"id": "ok", "subject": "s", "question": "Q", "premise": "", "source_indexes": [0, 1]},
        ]})
        fresh = wa.top_up_pool(FakeClient(body), used=[], today=date(2026, 8, 17))
        assert [e["id"] for e in fresh] == ["ok"]

    def test_no_citations_degrades_without_a_call(self):
        client = FakeClient()
        assert wa.top_up_pool(client, used=[], today=date(2026, 8, 17)) == []
        assert client.calls == 0
        assert any("no recent citations" in d for d in wa.drain_degradations())

    def test_failed_top_up_degrades_instead_of_raising(self, monkeypatch):
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": []})
        _write_citations("2026-08-14", deep=["https://a", "https://b"])
        client = FakeClient(RuntimeError("api down"))
        assert wa.select_anchor(date(2026, 8, 17), client=client) is None
        assert any("top-up" in d for d in wa.drain_degradations())

    def test_top_up_prompt_carries_digest_and_used_subjects(self, monkeypatch):
        captured = {}

        def _fake_call(client, prompt, max_tokens, schema, log_usage=None):
            captured["prompt"] = prompt
            return {"cases": []}

        monkeypatch.setattr(wa, "_call_claude", _fake_call)
        _write_citations("2026-08-14", deep=["https://a"])
        wa.top_up_pool(object(), today=date(2026, 8, 17), used=[
            {"question": "Spent case", "subject": "spent-subject"},
            {"question": "Old abstract question?"},
        ])
        assert "[0] 2026-08-14 · Tribune · Title https://a — About https://a" in captured["prompt"]
        assert "Spent case" in captured["prompt"] and "spent-subject" in captured["prompt"]
        assert "Old abstract question?" in captured["prompt"]


# ---------------------------------------------------------------------------
# Framings
# ---------------------------------------------------------------------------

class TestFramings:
    def test_seven_framings_are_stored(self, pool):
        anchor = wa.select_anchor(date(2026, 8, 17), client=FakeClient(FRAMINGS_JSON))
        assert set(anchor["framings"]) == {"0", "1", "2", "3", "4", "5", "6"}

    def test_failed_framing_call_still_yields_an_anchor(self, pool):
        client = FakeClient(RuntimeError("api down"))
        anchor = wa.select_anchor(date(2026, 8, 17), client=client)
        assert anchor is not None and anchor["framings"] == {}
        assert any("framings" in d for d in wa.drain_degradations())

    def test_no_client_yields_an_anchor_without_framings(self, pool):
        anchor = wa.select_anchor(date(2026, 8, 17), client=None)
        assert anchor["question"] == "Case 0"
        assert anchor["framings"] == {}

    def test_out_of_range_weekday_keys_are_discarded(self, pool):
        client = FakeClient('{"0":"a","9":"nope","x":"nope"}')
        anchor = wa.select_anchor(date(2026, 8, 17), client=client)
        assert set(anchor["framings"]) == {"0"}

    def test_framings_call_constrains_the_reply_to_a_schema(self, pool):
        """No fence-stripping any more — the seven weekday keys are required."""
        client = FakeClient(FRAMINGS_JSON)
        wa.select_anchor(date(2026, 8, 17), client=client)
        schema = client.last_kwargs["output_config"]["format"]["schema"]
        assert schema["required"] == [str(wd) for wd in range(7)]
        assert schema["additionalProperties"] is False

    def test_framing_prompt_lists_all_seven_themes(self):
        block = wa._themes_block()
        assert block.count("\n") == 6
        assert "Monday" in block and "Sunday" in block


# ---------------------------------------------------------------------------
# The prompt surface — the inverse of the focus's never-announce rule
# ---------------------------------------------------------------------------

class TestPromptSurface:
    ANCHOR = {
        "question": "The Miracle copper-gold project",
        "premise": "Osiris Copper has an option on the property east of Williams Lake.",
        "framings": {"1": "What does exploration mean for ranchers near Mount Polley?"},
        "sources": [{"title": "Osiris Copper to target Miracle", "source": "My Cariboo Now",
                     "url": "https://x.test/1", "date": "2026-11-23",
                     "summary": "Osiris Copper has entered an agreement."}],
    }

    def test_no_anchor_renders_nothing(self):
        assert wa.format_anchor_for_prompt(None, 1, "Working Lands & Industry") == ""
        assert wa.format_anchor_for_prompt({}, 1, "Working Lands & Industry") == ""

    def test_block_carries_question_theme_premise_and_framing(self):
        block = wa.format_anchor_for_prompt(self.ANCHOR, 1, "Working Lands & Industry")
        assert "The Miracle copper-gold project" in block
        assert "Working Lands & Industry" in block
        assert "east of Williams Lake" in block
        assert "ranchers near Mount Polley" in block

    def test_missing_framing_omits_the_line_without_breaking(self):
        block = wa.format_anchor_for_prompt(self.ANCHOR, 5, "Cariboo Local Affairs")
        assert "TODAY'S ANGLE" not in block
        assert "The Miracle copper-gold project" in block

    def test_block_carries_case_sources_with_outlet_and_date(self):
        block = wa.format_anchor_for_prompt(self.ANCHOR, 1, "Working Lands & Industry")
        assert "SOURCES ON THE CASE" in block
        assert "Osiris Copper to target Miracle (My Cariboo Now, 2026-11-23)" in block

    def test_case_without_sources_omits_the_sources_block(self):
        anchor = {k: v for k, v in self.ANCHOR.items() if k != "sources"}
        assert "SOURCES ON THE CASE" not in wa.format_anchor_for_prompt(anchor, 1, "X")

    def test_block_requires_a_named_sourced_mention_every_day(self):
        """You couldn't tell W33-W48 had a theme: the old block hid it."""
        block = wa.format_anchor_for_prompt(self.ANCHOR, 1, "Working Lands & Industry")
        assert "same short name every day" in block
        assert "ONE sourced line" in block

    def test_block_keeps_the_no_manufactured_bridge_rule(self):
        block = wa.format_anchor_for_prompt(self.ANCHOR, 1, "Working Lands & Industry")
        assert "never build a speculative bridge" in block

    def test_block_is_padded_so_the_template_reads_the_same_either_way(self):
        block = wa.format_anchor_for_prompt(self.ANCHOR, 1, "Working Lands & Industry")
        assert block.startswith("\n") and block.endswith("\n")

    def test_braces_in_generated_text_do_not_break_formatting(self):
        anchor = dict(self.ANCHOR, framings={"1": "a {curly} brace and a {0}"},
                      sources=[dict(self.ANCHOR["sources"][0], summary="odd {x} text")])
        block = wa.format_anchor_for_prompt(anchor, 1, "Working Lands & Industry")
        assert "{curly}" in block and "odd {x} text" in block


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------

class TestPruning:
    def test_stale_assigned_weeks_are_dropped_but_used_survives(self):
        state = {
            "assigned": {"2026-W01": {"id": "old"}, "2026-W33": {"id": "recent"}},
            "used": [{"id": "old", "dimension": "d", "week": "2026-W01"}],
            "generated": [],
        }
        pruned = wa._prune(state, "2026-W34")
        assert "2026-W01" not in pruned["assigned"]
        assert "2026-W33" in pruned["assigned"]
        # The no-repeat ledger has a much longer memory than the pin cache.
        assert len(pruned["used"]) == 1

    def test_used_entries_past_two_years_are_dropped(self):
        state = {"assigned": {}, "generated": [],
                 "used": [{"id": "ancient", "dimension": "d", "week": "2023-W01"}]}
        assert wa._prune(state, "2026-W34")["used"] == []

    def test_prune_drops_legacy_and_stale_generated_entries(self):
        state = {"assigned": {}, "used": [], "generated": [
            {"id": "legacy", "question": "Is staying put a virtue?", "dimension": "d"},
            _case("stale", generated_at="2026-06-01"),
            _case("fresh", generated_at="2026-08-10"),
        ]}
        assert [g["id"] for g in wa._prune(state, "2026-W34")["generated"]] == ["id-fresh"]


# ---------------------------------------------------------------------------
# Script header round-trip across the stage boundary
# ---------------------------------------------------------------------------

class TestScriptHeader:
    def _write(self, tmp_path, monkeypatch, **kwargs):
        import podcast_generator as pg
        monkeypatch.setattr(pg, "PODCASTS_DIR", tmp_path)
        return pg.save_script_to_file("**WELCOME**\n**RILEY:** Hi.\n", "Test Theme", **kwargs)

    def test_anchor_round_trips(self, tmp_path, monkeypatch):
        import podcast_generator as pg
        path = self._write(tmp_path, monkeypatch,
                           anchor_question="Why is everyone in tech so sad?")
        meta = pg.read_script_metadata(path)
        assert meta["anchor"] == "Why is everyone in tech so sad?"
        assert meta["theme"] == "Test Theme"

    def test_script_without_anchor_reads_back_none(self, tmp_path, monkeypatch):
        import podcast_generator as pg
        path = self._write(tmp_path, monkeypatch)
        assert pg.read_script_metadata(path)["anchor"] is None

    def test_multiline_question_is_collapsed_to_one_header_line(self, tmp_path, monkeypatch):
        import podcast_generator as pg
        path = self._write(tmp_path, monkeypatch, anchor_question="Why is\neveryone sad?")
        assert pg.read_script_metadata(path)["anchor"] == "Why is everyone sad?"
        # A stray newline must not truncate the rest of the header.
        assert pg.read_script_metadata(path)["theme"] == "Test Theme"

    def test_question_containing_a_colon_survives(self, tmp_path, monkeypatch):
        import podcast_generator as pg
        path = self._write(tmp_path, monkeypatch, anchor_question="One question: why?")
        assert pg.read_script_metadata(path)["anchor"] == "One question: why?"
