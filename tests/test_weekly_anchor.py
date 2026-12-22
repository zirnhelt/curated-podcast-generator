"""Tests for the weekly anchor: the running case (selection, no-repetition, top-up, status beat) and the lens.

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
    select_anchor also fires a top-up, which is correct but would need a canned
    response. TestTopUp covers that path directly.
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
    def test_claude_call_turns_thinking_off(self, monkeypatch):
        """W33-W39 2026 all pinned with zero framings: Sonnet 5 thinks by default,
        thinking shares max_tokens, and 1,500 tokens of it left no JSON behind."""
        _write_citations("2026-08-14", deep=["https://a", "https://b"])
        client = FakeClient(_cases_json(("gen", "s-gen", [0, 1])))
        wa.top_up_pool(client, [], today=date(2026, 8, 17))
        assert client.last_kwargs.get("thinking") == {"type": "disabled"}

    def test_claude_call_on_sonnet_5_5_uses_between_tools(self, monkeypatch):
        """Sonnet 5.5 rejects {"type": "disabled"}; between_tools is its off switch."""
        monkeypatch.setattr(wa, "ANCHOR_MODEL", "claude-sonnet-5-5")
        _write_citations("2026-08-14", deep=["https://a", "https://b"])
        client = FakeClient(_cases_json(("gen", "s-gen", [0, 1])))
        wa.top_up_pool(client, [], today=date(2026, 8, 17))
        assert client.last_kwargs.get("thinking") == {"type": "between_tools"}

    def test_same_week_returns_same_anchor(self, pool):
        client = FakeClient()
        monday = wa.select_anchor(date(2026, 8, 17), client=client)
        thursday = wa.select_anchor(date(2026, 8, 20), client=client)
        sunday = wa.select_anchor(date(2026, 8, 23), client=client)
        assert monday["question"] == thursday["question"] == sunday["question"]
        # Picking from a healthy pool costs no API call on any day.
        assert client.calls == 0

    def test_next_week_gets_a_different_anchor(self, pool):
        first = wa.select_anchor(date(2026, 8, 17), client=FakeClient())
        second = wa.select_anchor(date(2026, 8, 24), client=FakeClient())
        assert first["question"] != second["question"]

    def test_rerun_after_state_reload_is_stable(self, pool):
        first = wa.select_anchor(date(2026, 8, 17), client=FakeClient())
        # A separate process (the render stage) reads the same pinned record.
        again = wa.select_anchor(date(2026, 8, 19), client=None)
        assert again["id"] == first["id"]

    def test_pin_week_wins_over_pool_order(self, monkeypatch):
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": [
            _case("ordinary"), _case("pinned", pin_week="2026-W34"),
        ]})
        anchor = wa.select_anchor(date(2026, 8, 17), client=FakeClient())
        assert anchor["id"] == "id-pinned"

    def test_the_producers_pin_wins_over_pool_order(self, monkeypatch):
        """2026-12-20: next week's case is floated on Friday and the approved one pinned."""
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {
            "pool": [_case("ordinary"), _case("chosen")],
            "pins": {"2026-W34": {"case": "id-chosen"}}})
        anchor = wa.select_anchor(date(2026, 8, 17), client=FakeClient())
        assert anchor["id"] == "id-chosen"
        assert not wa.drain_degradations()

    def test_an_ineligible_pin_degrades_and_the_automatic_pick_stands(self, monkeypatch):
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {
            "pool": [_case("ordinary"), _case("other")],
            "pins": {"2026-W34": {"case": "id-gone"}}})
        anchor = wa.select_anchor(date(2026, 8, 17), client=FakeClient())
        assert anchor["id"] in ("id-ordinary", "id-other")
        assert any("id-gone" in d for d in wa.drain_degradations())

    def test_candidates_for_next_week_follow_pick_order_and_write_nothing(self, monkeypatch, tmp_path):
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": [
            _case("old", date_="2026-08-01"), _case("new", date_="2026-08-12"),
            _case("later", pin_week="2026-W40")]})
        state_file = tmp_path / "weekly_anchor_state.json"
        monkeypatch.setattr(wa, "ANCHOR_STATE_FILE", state_file)
        ids = [c["id"] for c in wa.candidates_for_week(date(2026, 8, 17), 3)]
        assert ids == ["id-new", "id-old"]  # freshest first; a future pin waits its week
        assert not state_file.exists()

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

class TestRanking:
    def test_local_case_beats_a_fresher_far_off_one(self):
        """W50 aired a northwest-BC mine ahead of the Quesnel mill on list order."""
        far = _case("ksm", date_="2026-08-14")
        far["sources"][0]["title"] = "KSM mine decision sent back"
        near = _case("mill", date_="2026-08-01")
        near["sources"][0]["title"] = "Quesnel pulp mill halts"
        assert wa._pick([far, near], [], "2026-W34")["id"] == "id-mill"

    def test_freshest_wins_between_two_local_cases(self):
        older = _case("a", date_="2026-08-01")
        newer = _case("b", date_="2026-08-12")
        for c in (older, newer):
            c["sources"][0]["title"] = "Williams Lake council vote"
        assert wa._pick([older, newer], [], "2026-W34")["id"] == "id-b"

    def test_pin_still_beats_ranking(self):
        local = _case("local")
        local["sources"][0]["title"] = "Horsefly bridge"
        pinned = _case("pinned", pin_week="2026-W34")
        assert wa._pick([local, pinned], [], "2026-W34")["id"] == "id-pinned"


class TestRefreshSources:
    def _mill(self):
        case = _case("mill", subject="quesnel-pulp-mill-curtailment", date_="2026-07-20")
        case["sources"][0]["title"] = "Quesnel pulp mill halts"
        return case

    def _cite(self, day, title, url):
        _write_citations(day, deep=[url])
        path = next(wa.PODCASTS_DIR.glob(f"citations_{day}_*.json"))
        body = json.loads(path.read_text())
        body["segments"]["deep_dive"]["articles"][0]["title"] = title
        path.write_text(json.dumps(body))

    def test_newer_coverage_of_the_subject_joins_newest_first(self):
        self._cite("2026-08-14", "Quesnel asks province for help after pulp mill closure", "https://new")
        sources = wa._refresh_sources(self._mill(), date(2026, 8, 17))
        assert [s["url"] for s in sources] == ["https://new", "https://x.test/mill"]

    def test_lower_roundup_stories_are_scanned_too(self):
        """The $50K Quesnel story sat past the top-up digest's two leads on Dec 8."""
        _write_citations("2026-08-14", roundup=[("https://r0", True), ("https://r1", True),
                                                ("https://deep-in-roundup", True)])
        path = next(wa.PODCASTS_DIR.glob("citations_2026-08-14_*.json"))
        body = json.loads(path.read_text())
        body["segments"]["news_roundup"]["articles"][2]["title"] = "Council backs funding amid pulp mill curtailment"
        body["segments"]["news_roundup"]["articles"][2]["summary"] = "Quesnel council voted."
        path.write_text(json.dumps(body))
        urls = [s["url"] for s in wa._refresh_sources(self._mill(), date(2026, 8, 17))]
        assert "https://deep-in-roundup" in urls

    def test_mid_week_coverage_reaches_later_days(self, monkeypatch):
        mill = self._mill()
        mill["sources"][0]["date"] = "2026-08-10"
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": [mill, _case(1), _case(2)]})
        monday = wa.select_anchor(date(2026, 8, 17), client=None)
        self._cite("2026-08-18", "Quesnel pulp mill buyer named", "https://tuesday")
        thursday = wa.select_anchor(date(2026, 8, 20), client=None)
        assert monday["id"] == thursday["id"]
        assert thursday["sources"][0]["url"] == "https://tuesday"
        # Not written back: the pinned record stays what Monday chose.
        assert "https://tuesday" not in str(wa.load_anchor_state()["assigned"])

    def test_shared_place_name_alone_does_not_match(self):
        """'Williams Lake' must not pull council news into an airport case."""
        case = _case("air", subject="williams-lake-airport-fuel-upgrade")
        self._cite("2026-08-14", "Williams Lake council approves budget", "https://council")
        assert wa._refresh_sources(case, date(2026, 8, 17)) == case["sources"]

    def test_refresh_keeps_own_sources_and_caps_additions(self):
        for i, day in enumerate(["2026-08-10", "2026-08-11", "2026-08-12", "2026-08-13", "2026-08-14"]):
            self._cite(day, f"Quesnel pulp mill update {i}", f"https://u{i}")
        urls = [s["url"] for s in wa._refresh_sources(self._mill(), date(2026, 8, 17))]
        assert urls == ["https://u4", "https://u3", "https://x.test/mill"]

    def test_refresh_skips_coverage_older_than_the_case(self):
        mill = self._mill()
        mill["sources"][0]["date"] = "2026-08-12"
        self._cite("2026-08-10", "Quesnel pulp mill curtailment announced", "https://older")
        self._cite("2026-08-14", "Quesnel pulp mill buyer named", "https://newer")
        urls = [s["url"] for s in wa._refresh_sources(mill, date(2026, 8, 17))]
        assert urls == ["https://newer", "https://x.test/mill"]

    def test_failed_ledger_save_still_returns_the_case(self, monkeypatch):
        mill = self._mill()
        mill["sources"][0]["date"] = "2026-08-10"
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": [mill, _case(1), _case(2)]})
        wa.select_anchor(date(2026, 8, 17), client=None)
        self._cite("2026-08-18", "Quesnel pulp mill buyer named", "https://tuesday")

        def _boom(state):
            raise OSError("disk full")

        monkeypatch.setattr(wa, "save_anchor_state", _boom)
        anchor = wa.select_anchor(date(2026, 8, 20), client=None)
        assert anchor["id"] == "id-mill"
        assert anchor["sources"][0]["url"] == "https://tuesday"
        assert any("refreshed source URLs" in d for d in wa.drain_degradations())

    def test_refresh_skips_other_cases_stories(self):
        self._cite("2026-08-14", "Quesnel pulp mill buyer named", "https://used-elsewhere")
        sources = wa._refresh_sources(self._mill(), date(2026, 8, 17),
                                      exclude_urls={"https://used-elsewhere"})
        assert "https://used-elsewhere" not in [s["url"] for s in sources]

    def test_selection_excludes_stories_used_by_earlier_cases(self, monkeypatch):
        mill = self._mill()
        mill["sources"][0]["date"] = "2026-08-10"
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": [mill, _case(1), _case(2)]})
        state = wa.load_anchor_state()
        state["used"].append({"id": "old", "subject": "old", "urls": ["https://taken"], "week": "2026-W30"})
        wa.save_anchor_state(state)
        self._cite("2026-08-14", "Quesnel pulp mill buyer named", "https://taken")
        anchor = wa.select_anchor(date(2026, 8, 17), client=None)
        assert "https://taken" not in [s["url"] for s in anchor["sources"]]

    def test_mid_week_additions_reach_the_no_repeat_ledger(self, monkeypatch):
        mill = self._mill()
        mill["sources"][0]["date"] = "2026-08-10"
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": [mill, _case(1), _case(2)]})
        wa.select_anchor(date(2026, 8, 17), client=None)
        self._cite("2026-08-18", "Quesnel pulp mill buyer named", "https://tuesday")
        wa.select_anchor(date(2026, 8, 20), client=None)
        assert "https://tuesday" in wa.load_anchor_state()["used"][-1]["urls"]

    def test_selected_record_carries_refreshed_sources(self, monkeypatch):
        mill = self._mill()
        mill["sources"][0]["date"] = "2026-08-01"
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": [mill, _case(1), _case(2)]})
        self._cite("2026-08-14", "Quesnel pulp mill transition letter", "https://new")
        anchor = wa.select_anchor(date(2026, 8, 17), client=None)
        assert anchor["sources"][0]["url"] == "https://new"
        assert "https://new" in wa.load_anchor_state()["used"][-1]["urls"]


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

    def test_digest_skips_undiscussed_deep_dive_articles(self):
        _write_citations("2026-08-14", deep=["https://kept", "https://cut"])
        path = next(wa.PODCASTS_DIR.glob("citations_*.json"))
        body = json.loads(path.read_text())
        body["segments"]["deep_dive"]["articles"][1]["discussed"] = False
        path.write_text(json.dumps(body))
        assert [a["url"] for a in wa.citation_digest(date(2026, 8, 17))] == ["https://kept"]

    def test_missing_publication_date_is_not_replaced_by_the_episode_date(self):
        """The dated status line credits `date` to the outlet."""
        _write_citations("2026-08-14", deep=["https://a"])
        path = next(wa.PODCASTS_DIR.glob("citations_*.json"))
        body = json.loads(path.read_text())
        body["segments"]["deep_dive"]["articles"][0]["date_published"] = ""
        path.write_text(json.dumps(body))
        art = wa.citation_digest(date(2026, 8, 17))[0]
        assert art["date"] == "" and art["cited"] == "2026-08-14"
        block = wa.format_case_status_for_prompt({"question": "Q", "sources": [art]},
                                                 date(2026, 8, 17))
        assert "publication date unknown" in block

    def test_undated_source_still_counts_as_fresh_by_cited_date(self):
        case = _case("u", date_="")
        case["sources"][0]["cited"] = "2026-08-14"
        assert wa._newest_source(case) == date(2026, 8, 14)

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
        client = FakeClient(_cases_json(("gen", "s-gen", [0, 1])))
        anchor = wa.select_anchor(date(2026, 8, 17), client=client)
        # Still serves from the seeded pool this week — the refill is for later.
        assert anchor["id"] == "id-t0"
        assert "gen" in {e["id"] for e in wa.load_anchor_state()["generated"]}

    def test_healthy_pool_makes_no_top_up_call(self, pool):
        client = FakeClient()
        wa.select_anchor(date(2026, 8, 17), client=client)
        assert client.calls == 0

    def test_exhausted_pool_triggers_generation(self, monkeypatch):
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"pool": []})
        _write_citations("2026-08-14", deep=["https://a", "https://b"])
        client = FakeClient(_cases_json(("gen-1", "s1", [0, 1])))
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

    def test_boolean_source_index_is_rejected(self):
        _write_citations("2026-08-14", deep=["https://a", "https://b", "https://c"])
        body = json.dumps({"cases": [{"id": "g", "subject": "s", "question": "Q", "premise": "",
                                      "source_indexes": [True, 2, 0]}]})
        fresh = wa.top_up_pool(FakeClient(body), used=[], today=date(2026, 8, 17))
        assert [s["url"] for s in fresh[0]["sources"]] == ["https://c", "https://a"]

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
# The lens: the deep dives' shared way of looking, picked by date
# ---------------------------------------------------------------------------

LENSES = [{"id": f"l{i}", "question": f"Lens {i}?", "gloss": f"g{i}"} for i in range(3)]


class TestLens:
    @pytest.fixture(autouse=True)
    def _lenses(self, monkeypatch):
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"lenses": LENSES})

    def test_whole_week_shares_one_lens(self):
        monday = wa.LENS_EPOCH
        assert all(wa.lens_for_week(monday + timedelta(days=i))["id"] == "l0" for i in range(7))

    def test_consecutive_weeks_rotate_through_every_lens_before_repeating(self):
        ids = [wa.lens_for_week(wa.LENS_EPOCH + timedelta(weeks=w))["id"] for w in range(4)]
        assert ids == ["l0", "l1", "l2", "l0"]

    def test_weeks_before_the_epoch_still_rotate(self):
        assert wa.lens_for_week(wa.LENS_EPOCH - timedelta(weeks=1))["id"] == "l2"

    def test_a_pinned_lens_replaces_the_rotation_for_its_week(self, monkeypatch):
        lenses = [{"id": "upkeep", "question": "Who keeps it running?"},
                  {"id": "money", "question": "Who pays?"}]
        monday = date(2026, 12, 28)
        week = wa.iso_week_key(monday)
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {"lenses": lenses, "pins": {}})
        rotated = wa.lens_for_week(monday)["id"]
        other = "money" if rotated == "upkeep" else "upkeep"
        monkeypatch.setattr(wa, "load_weekly_anchors_config",
                            lambda: {"lenses": lenses, "pins": {week: {"lens": other}}})
        assert wa.lens_for_week(monday + timedelta(days=3))["id"] == other

    def test_no_lenses_means_no_lens(self, monkeypatch):
        monkeypatch.setattr(wa, "load_weekly_anchors_config", lambda: {})
        assert wa.lens_for_week(date(2026, 12, 21)) is None
        assert wa.format_lens_for_prompt(None) == ""

    def test_lens_block_carries_question_and_gloss_padded(self):
        block = wa.format_lens_for_prompt({"id": "x", "question": "Who keeps it running?",
                                           "gloss": "The upkeep."})
        assert "THIS WEEK'S LENS: Who keeps it running?" in block and "The upkeep." in block
        assert block.startswith("\n") and block.endswith("\n")

    def test_lens_block_lets_a_day_drop_it_and_bars_bridges(self):
        """2026-12-20: the old block made a science deep dive open on a pulp mill."""
        block = wa.format_lens_for_prompt(LENSES[0])
        assert "leave it out" in block
        assert "Never bring in another story, place or case to make it fit" in block
        assert "Never label it" in block

    def test_shipped_lenses_are_complete_and_unique(self):
        from pathlib import Path
        path = Path(wa.__file__).parent / "config" / "weekly_anchors.json"
        lenses = json.loads(path.read_text(encoding="utf-8"))["lenses"]
        assert len(lenses) >= 7
        assert len({l["id"] for l in lenses}) == len(lenses)
        assert all(l["question"].endswith("?") and l["gloss"] for l in lenses)
        assert all(len(l["question"].split()) <= 6 for l in lenses)


# ---------------------------------------------------------------------------
# The case's status beat — on air only when there is something new
# ---------------------------------------------------------------------------

class TestCaseStatus:
    ANCHOR = {
        "id": "miracle",
        "subject": "miracle-copper-gold-project",
        "question": "the Miracle copper-gold project",
        "premise": "Osiris Copper has an option on the property east of Williams Lake.",
        "sources": [
            {"title": "Osiris Copper drills Miracle", "source": "Williams Lake Tribune",
             "url": "https://x.test/2", "date": "2026-11-27", "summary": "Drilling starts."},
            {"title": "Osiris Copper to target Miracle", "source": "My Cariboo Now",
             "url": "https://x.test/1", "date": "2026-11-23",
             "summary": "Osiris Copper has entered an agreement."},
        ],
        "status_aired": {},
    }
    MONDAY = date(2026, 11, 30)

    def _pin(self, anchor=None):
        anchor = dict(anchor or self.ANCHOR)
        state = wa.load_anchor_state()
        state["assigned"][wa.iso_week_key(self.MONDAY)] = anchor
        wa.save_anchor_state(state)
        return anchor

    def _stored(self):
        return wa.load_anchor_state()["assigned"][wa.iso_week_key(self.MONDAY)]

    def test_no_anchor_renders_nothing(self):
        assert wa.format_case_status_for_prompt(None, self.MONDAY) == ""
        assert wa.format_case_status_for_prompt({}, self.MONDAY) == ""

    def test_first_day_introduces_the_case_with_background_and_dated_sources(self):
        block = wa.format_case_status_for_prompt(self.ANCHOR, self.MONDAY)
        assert "the Miracle copper-gold project" in block
        assert "BACKGROUND: Osiris Copper" in block
        assert "Osiris Copper to target Miracle (My Cariboo Now, 2026-11-23)" in block
        assert "first mention this week" in block
        assert block.startswith("\n") and block.endswith("\n")

    def test_beat_names_at_most_the_newest_unaired_stories(self):
        many = dict(self.ANCHOR, sources=[
            {"title": f"T{i}", "source": "X", "url": f"https://x.test/m{i}",
             "date": f"2026-11-2{i}", "summary": ""} for i in range(4)])
        block = wa.format_case_status_for_prompt(many, self.MONDAY)
        assert block.count("- T") == wa.STATUS_MAX_SOURCES

    def test_aired_coverage_keeps_the_case_off_air_the_next_day(self):
        """The beat reports news, never a reminder that the case exists."""
        anchor = self._pin()
        script = "**CASEY:** As of November 27th, the Tribune reported the Miracle copper-gold project..."
        wa.record_case_status(self.MONDAY, anchor, script)
        tuesday = dict(anchor, status_aired=self._stored()["status_aired"])
        assert wa.format_case_status_for_prompt(tuesday, self.MONDAY + timedelta(days=1)) == ""

    def test_new_coverage_airs_later_without_reintroducing(self):
        anchor = self._pin(dict(self.ANCHOR, status_aired={
            "2026-11-30": ["https://x.test/1", "https://x.test/2"]}))
        anchor["sources"] = [{"title": "Miracle permit filed", "source": "CFJC",
                              "url": "https://x.test/3", "date": "2026-12-02",
                              "summary": ""}] + anchor["sources"]
        block = wa.format_case_status_for_prompt(anchor, date(2026, 12, 3))
        assert "Miracle permit filed" in block and "Osiris Copper drills" not in block
        assert "BACKGROUND" not in block and "earlier this week" in block

    def test_rerun_of_the_same_day_sees_the_same_beat(self):
        """Keyed by air date: today's own record never hides today's beat."""
        anchor = self._pin()
        wa.record_case_status(self.MONDAY, anchor, "the Miracle copper-gold project")
        again = dict(anchor, status_aired=self._stored()["status_aired"])
        assert wa.format_case_status_for_prompt(again, self.MONDAY) != ""

    def test_beat_the_script_dropped_is_offered_again(self):
        anchor = self._pin()
        assert wa.record_case_status(self.MONDAY, anchor, "**RILEY:** Nothing on it.") == []
        assert self._stored()["status_aired"] == {}

    def test_roundup_story_on_the_case_counts_as_aired(self):
        """Tomorrow's beat must not repeat what today's roundup already told."""
        anchor = self._pin()
        story = {"url": "https://x.test/r", "title": "Miracle copper-gold project drill results",
                 "summary": "Osiris Copper reports assays."}
        other = {"url": "https://x.test/o", "title": "Williams Lake council budget", "summary": ""}
        urls = wa.record_case_status(self.MONDAY, anchor, "", [story, other])
        assert urls == ["https://x.test/r"]

    def test_a_different_weeks_case_is_never_written(self):
        self._pin(dict(self.ANCHOR, id="other"))
        assert wa.record_case_status(self.MONDAY, self.ANCHOR, "the Miracle copper-gold project") == []

    def test_beat_forbids_present_tense_status_from_aged_sources(self):
        """W50 said 'still open' six days running off one Nov 24 story."""
        block = wa.format_case_status_for_prompt(self.ANCHOR, self.MONDAY)
        assert "Never say the case is still open" in block
        assert "unless one of today's articles says so" in block

    def test_beat_stays_out_of_the_deep_dive_and_before_the_kicker(self):
        """2026-12-20 opened a science deep dive on the pulp mill."""
        block = wa.format_case_status_for_prompt(self.ANCHOR, self.MONDAY)
        assert "Not in the Deep Dive" in block
        assert "right after the last CLOSE TO HOME story" in block
        assert "Never after the closing story" in block

    def test_top_up_asks_for_a_short_on_air_name(self):
        from config_loader import load_prompts_config
        t = load_prompts_config()["weekly_anchor"]["pool_top_up"]["template"]
        assert "at most five words" in t

    def test_braces_in_generated_text_do_not_break_formatting(self):
        anchor = dict(self.ANCHOR, premise="a {curly} brace and a {0}",
                      sources=[dict(self.ANCHOR["sources"][0], summary="odd {x} text")])
        block = wa.format_case_status_for_prompt(anchor, self.MONDAY)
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
