"""Tests for episode_review.py, against a slice of the real 2026-08-19 job log.

The parser reads the pipeline's own stdout, which moves whenever a print
statement does. These tests pin the extractions that the review's prose depends
on, and — more importantly — pin the two behaviours that protect it from
publishing something false: echoed workflow source must never be read as an
emitted warning, and a missing line must never raise.
"""

import re
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import episode_review

FIXTURE = Path(__file__).parent / "fixtures" / "run_2026-08-19.log"


@pytest.fixture(scope="module")
def facts():
    return episode_review.scan_log(FIXTURE.read_text("utf-8"))


class TestScanLog:
    def test_theme_override_keeps_both_names(self, facts):
        # The feed can rename the day; the review needs to be able to say so.
        assert facts["theme_configured"] == "Gear, Gadgets & Practical Tech"
        assert facts["theme_feed"] == "Repair Culture & Practical Tech"

    def test_focus_and_fallback(self, facts):
        assert facts["focus"] == [1, 4, "Maker & Repair"]
        assert "only 1 article(s) matched focus" in facts["focus_fallback"]

    def test_curation_numbers(self, facts):
        assert facts["articles_loaded"] == 83
        assert facts["dedup_filtered"] == 77
        assert facts["focus_routing"] == [2, 15]
        assert facts["roundup_pool"][0] == 15
        assert facts["roundup_dropped"] == 46

    def test_script_and_quality(self, facts):
        assert facts["short_script"] == [3092, 3400]
        assert facts["quality"] == [1, 1.16, 3068]
        assert facts["citation_alignment"] == [5, 15, 3, 3]

    def test_degradation_is_captured_with_its_reason(self, facts):
        name, reason = facts["degradations"][0]
        assert name == "render/gemini-canary"
        assert "OpenAI" in reason

    def test_repeated_warnings_collapse_to_a_count(self, facts):
        # Nine short segments is one observation, not nine paragraphs.
        assert facts["tts_short_segments"] == 9
        assert facts["tts_retry_failed"] == 9

    def test_multi_extractions(self, facts):
        assert len(facts["canary_failures"]) == 2
        assert len(facts["brave_failures"]) == 3
        assert len(facts["clusters"]) == 3

    def test_answers_failure_with_the_payload_keys_still_matches(self):
        """The print gained "[keys]" between the query and the error; the pattern
        matched nothing for as long as it did not allow for it."""
        log = "  Brave Answers API failed for 'meshtastic 2.8' [model,stream]: 400 Client Error\n"
        facts = episode_review.scan_log(log)
        assert facts["brave_failures"] == [["meshtastic 2.8", "400 Client Error"]]


class TestFalsehoodGuards:
    def test_echoed_workflow_source_is_not_a_warning(self, facts):
        """The runner prints each step's script before running it, and that
        source contains warning strings for failures that never happened."""
        blob = json.dumps(facts)
        assert "Anthropic usage limit reached" not in blob
        assert "Upstream feed had no usable articles" not in blob
        assert facts["other_warnings"] == []

    def test_unrecognised_warning_still_reaches_the_review(self):
        # A new failure mode has no regex until it has happened once.
        log = "⚠️  R2 bucket credential missing — site not synced\n"
        assert episode_review.scan_log(log)["other_warnings"] == [
            "⚠️  R2 bucket credential missing — site not synced"]

    def test_empty_log_does_not_raise(self):
        assert episode_review.scan_log("")["other_warnings"] == []

    def test_partial_log_yields_partial_facts(self):
        facts = episode_review.scan_log("✅ Loaded 40 articles from podcast feed\n")
        assert facts["articles_loaded"] == 40
        assert "quality" not in facts


class TestTriggerLabels:
    @pytest.mark.parametrize("created,event,expected,late", [
        # The Worker's ladder: dispatches on the minute.
        ("2026-09-23T08:05:09Z", "workflow_dispatch",
         "Primary (1:05 AM Pacific) — Cloudflare scheduler", 0),
        ("2026-09-23T10:06:40Z", "workflow_dispatch",
         "Fallback 2 (3:05 AM Pacific) — Cloudflare scheduler", 1),
        # The GitHub backstop, fired late — 2026-09-03's "291 minutes late".
        ("2026-09-03T15:56:00Z", "schedule", "Backstop (4:05 AM Pacific) — GitHub cron", 291),
        ("2026-09-03T11:05:00Z", "schedule", "Backstop (4:05 AM Pacific) — GitHub cron", 0),
        # Fired the next UTC day: 2026-12-08's review showed this as 0 minutes late
        # ("created 5:25 PM Pacific"). It is the 12-07 11:05Z tick, 13h20m late.
        ("2026-12-08T00:25:41Z", "schedule", "Backstop (4:05 AM Pacific) — GitHub cron", 800),
        # Before 11:05Z the tick it answers is the previous day's, not an early one.
        ("2026-12-02T08:42:02Z", "schedule", "Backstop (4:05 AM Pacific) — GitHub cron", 1297),
        # A person, with no schedule to be late for.
        ("2026-09-23T14:42:00Z", "workflow_dispatch", "Manual (workflow_dispatch)", None),
        ("2026-09-23T08:48:00Z", "workflow_dispatch", "Manual (workflow_dispatch)", None),
    ])
    def test_run_is_matched_to_its_trigger_with_drift(self, created, event, expected, late):
        label, minutes = episode_review._trigger_label(episode_review._parse(created), event)
        assert (label, minutes) == (expected, late)

    def test_the_review_s_own_run_is_not_an_unfinished_trigger(self, monkeypatch):
        """Every review to 2026-09-23 ended on its own run, "in_progress"."""
        monkeypatch.setenv("GITHUB_RUN_ID", "42")
        runs = episode_review.summarize_runs([
            {"id": 41, "event": "workflow_dispatch", "created_at": "2026-09-23T08:05:05Z",
             "status": "completed", "conclusion": "success"},
            {"id": 42, "event": "schedule", "created_at": "2026-09-23T11:40:00Z",
             "status": "in_progress", "conclusion": None},
        ])
        assert runs[0]["status"] == "completed"
        assert runs[1]["status"] == "running this review"
        assert runs[1]["trigger"].endswith("this review's own run")

    def test_run_times_reach_the_facts_as_pacific(self, monkeypatch):
        """2026-09-28 read a raw 10:05Z as "10:05 AM Pacific"."""
        monkeypatch.setenv("GITHUB_RUN_ID", "43")
        runs = episode_review.summarize_runs([
            {"id": 41, "event": "workflow_dispatch", "created_at": "2026-09-28T08:05:38Z",
             "updated_at": "2026-09-28T08:32:40Z", "status": "completed", "conclusion": "success"},
            {"id": 43, "event": "workflow_dispatch", "created_at": "2026-09-28T10:05:35Z",
             "updated_at": "2026-09-28T10:05:50Z", "status": "in_progress", "conclusion": None},
        ])
        assert (runs[0]["created"], runs[0]["finished"]) == ("1:05 AM Pacific", "1:32 AM Pacific")
        assert (runs[1]["created"], runs[1]["finished"]) == ("3:05 AM Pacific", None)
        assert "Z" not in json.dumps(runs)
        assert "3:05 AM Pacific" in episode_review.render_run_table(runs)


class TestRunWindow:
    def test_the_run_query_spans_the_pacific_day_not_the_utc_day(self):
        """`created=2026-12-08` is a UTC day: 5 PM Dec 7 to 5 PM Dec 8 Pacific, so the
        review of the 8th listed the 7th's evening run and missed the 8th's own."""
        seen = {}

        class Resp:
            def raise_for_status(self): pass
            def json(self): return {"workflow_runs": []}

        class Session:
            def get(self, url, params=None, timeout=None):
                seen.update(params)
                return Resp()

        episode_review.fetch_runs(Session(), "2026-12-08")
        assert seen["created"] == "2026-12-08T07:00:00Z..2026-12-09T06:59:59Z"


class TestRendering:
    def test_numbers_table_omits_absent_facts(self):
        html = episode_review.render_numbers_table({"articles_loaded": 83})
        assert "83" in html
        assert "Citations matched" not in html

    def test_numbers_table_splits_tokens_from_api_calls(self):
        html = episode_review.render_numbers_table({
            "spend": ["62,663", "{'brave-search': 48, 'claude': 11, 'brave-answers': 4}"]})
        assert "Anthropic input tokens</td><td>62,663" in html
        assert "63 total: brave-search 48 · claude 11 · brave-answers 4" in html
        assert "Anthropic spend" not in html

    def test_spend_lines_from_every_stage_are_summed(self):
        log = ('💰 Spend by service: {"input_tokens": 100, "calls": {"claude": 2, "kagi-extract": 10},'
               ' "usd": {"anthropic": 0.5, "kagi-extract": 0.04}}\n'
               '💰 Spend by service: {"input_tokens": 0, "calls": {"openai-tts": 40},'
               ' "usd": {"openai-tts": 0.06}}\n')
        facts = episode_review.scan_log(log)
        assert facts["spend"][0] == "100"
        assert facts["spend_usd"] == "0.50"
        html = episode_review.render_numbers_table(facts)
        assert "$0.60 at list price: Anthropic $0.500 · OpenAI TTS $0.060 · Kagi Extract $0.040" in html

    def test_numbers_table_is_empty_without_facts(self):
        assert episode_review.render_numbers_table({}) == ""

    def test_run_table_omitted_when_no_runs(self):
        assert episode_review.render_run_table([]) == ""

    def test_feed_is_valid_rss(self, tmp_path):
        index = [{
            "date": "2026-08-19",
            "title": "Episode Review — Cariboo Signals, August 19, 2026",
            "url": "https://example.invalid/podcasts/reviews/episode-review-2026-08-19.html",
            "content_html": "<p>Body &amp; more</p>",
            "published": "2026-08-19T13:48:21+00:00",
        }]
        root = ET.fromstring(episode_review.build_feed(index))
        items = root.findall(".//item")
        assert len(items) == 1
        assert items[0].find("title").text.startswith("Episode Review")
        assert items[0].find("pubDate").text == "Wed, 19 Aug 2026 13:48:21 +0000"

    def test_page_escapes_the_title(self):
        _title, _content, page = episode_review.build_review(
            "2026-08-19", [], {"theme_feed": "Repair & Practical Tech"}, "")
        assert "Repair &amp; Practical Tech" in page
        assert "<h1>Episode Review — Repair &amp; Practical Tech, August 19, 2026</h1>" in page

    def test_title_names_the_theme(self):
        title, _content, _page = episode_review.build_review(
            "2026-08-19", [], {"theme_feed": "Wild Spaces & Outdoor Life"}, "")
        assert title == "Episode Review — Wild Spaces & Outdoor Life, August 19, 2026"

    def test_title_falls_back_without_a_theme(self):
        title, _content, _page = episode_review.build_review("2026-08-19", [], {}, "")
        assert title == "Episode Review — Cariboo Signals, August 19, 2026"


class TestIndex:
    def test_rerun_replaces_the_same_date(self, tmp_path, monkeypatch):
        # A re-render must not append a second review for one day.
        monkeypatch.setattr(episode_review, "REVIEWS_DIR", tmp_path)
        monkeypatch.setattr(episode_review, "INDEX_FILE", tmp_path / "index.json")
        episode_review.update_index("2026-08-19", "First", "<p>one</p>")
        index = episode_review.update_index("2026-08-19", "Second", "<p>two</p>")
        assert len(index) == 1
        assert index[0]["title"] == "Second"

    def test_index_is_capped_and_newest_first(self, tmp_path, monkeypatch):
        monkeypatch.setattr(episode_review, "REVIEWS_DIR", tmp_path)
        monkeypatch.setattr(episode_review, "INDEX_FILE", tmp_path / "index.json")
        monkeypatch.setattr(episode_review, "FEED_LIMIT", 3)
        for day in range(1, 6):
            index = episode_review.update_index(f"2026-08-0{day}", f"Day {day}", "<p></p>")
        assert [e["date"] for e in index] == ["2026-08-05", "2026-08-04", "2026-08-03"]


class TestLabelFacts:
    """The model only ever sees these labels — a bare positional list is a
    guessing game it lost three days running (5/15 news, 1/3 deep-dive
    published as four scores out of ten or a hundred)."""

    def test_positional_groups_are_named(self, facts):
        labelled = episode_review.label_facts(facts)
        assert labelled["citation_alignment"] == {
            "roundup_citations_matched": facts["citation_alignment"][0],
            "roundup_citations_total": facts["citation_alignment"][1],
            "deep_dive_citations_matched": facts["citation_alignment"][2],
            "deep_dive_citations_total": facts["citation_alignment"][3],
        }

    def test_repeating_facts_are_named_per_item(self):
        labelled = episode_review.label_facts(
            {"brave_failures": [["meshtastic 2.8", "400 Client Error"]]})
        assert labelled["brave_failures"] == [
            {"query": "meshtastic 2.8", "error": "400 Client Error"}]

    def test_counts_carry_what_they_mean(self):
        labelled = episode_review.label_facts({"tts_retry_failed": 8})
        assert labelled["tts_retry_failed"]["value"] == 8
        # The count says nothing was dropped; the review said the opposite.
        assert "nothing is dropped" in labelled["tts_retry_failed"]["means"]

    def test_single_group_and_unknown_facts_pass_through(self):
        facts = {"audio_minutes": 20.2, "other_warnings": ["⚠️ something new"]}
        assert episode_review.label_facts(facts) == facts

    def test_every_multi_group_extraction_has_names(self):
        """A new capture group without a name is a new guess for the model."""
        import re

        patterns = {k: v[0] for k, v in episode_review._SINGLE.items()}
        patterns.update(episode_review._MULTI)
        for key, pattern in patterns.items():
            groups = re.compile(pattern).groups
            names = episode_review._FIELDS.get(key)
            if groups > 1:
                assert names and len(names) == groups, f"{key} has {groups} unnamed groups"
            else:
                assert names is None, f"{key} takes one group but names {names}"


class TestNarrativeScrub:
    """The narrative is injected as raw HTML into a published page."""

    @pytest.mark.parametrize("dangerous", [
        "<p>ok</p><script>alert(1)</script>",
        "<p onclick=\"steal()\">ok</p>",
        "<iframe src='evil'></iframe><p>ok</p>",
        "<object data='x'></object><p>ok</p>",
    ])
    def test_executable_content_is_removed(self, dangerous):
        cleaned = episode_review._scrub_html(dangerous)
        assert "<p>ok</p>" in cleaned
        for token in ("script", "onclick", "iframe", "object"):
            assert token not in cleaned.lower()

    def test_prose_markup_survives(self):
        fragment = "<h3>Head</h3>\n<p>Body <em>with</em> <code>code</code></p>"
        assert episode_review._scrub_html(fragment) == fragment


# ---------------------------------------------------------------------------
# Roadmap distillation
# ---------------------------------------------------------------------------

BEGIN, END = episode_review.SECTION_BEGIN, episode_review.SECTION_END

ROADMAP = f"""# Roadmap

## From the daily reviews

Prose a human wrote, outside the markers.

{BEGIN}

- [ ] **The first thing is broken.** Some evidence about it, and what would
      close it.
- [x] **The second thing was broken.** Evidence, since fixed.

{END}

## Short-term
- [ ] Something else entirely
"""


@pytest.fixture
def roadmap(tmp_path):
    """ROADMAP.md in the tmp dir the autouse fixture already points at."""
    episode_review.ROADMAP_FILE.write_text(ROADMAP, encoding="utf-8")
    return episode_review.ROADMAP_FILE


# Longer than ROADMAP_WRAP, as four of the six open items were on 2026-10-09.
LONG_TITLE = ("Two sentences with unsupported Indigenous nation references remained in the "
              "script after territory-check rewrites failed.")


def _finding(id_="thing-is-broken", title="A third thing is broken.", detail="Evidence.",
             signal="other"):
    return {"id": id_, "title": title, "detail": detail, "signal": signal}


def _ledger(*findings, dates=("2026-08-20",)):
    ledger = {"items": []}
    for date in dates:
        episode_review.merge_findings(ledger, list(findings), date)
    return ledger


class TestParseSection:
    def test_items_and_their_checkboxes(self, roadmap):
        items = episode_review.parse_section(roadmap.read_text("utf-8"))
        assert [i["title"] for i in items] == ["The first thing is broken.",
                                              "The second thing was broken."]
        assert [i["done"] for i in items] == [False, True]

    def test_wrapped_detail_is_rejoined(self, roadmap):
        first = episode_review.parse_section(roadmap.read_text("utf-8"))[0]
        assert first["detail"] == "Some evidence about it, and what would close it."

    def test_text_outside_the_markers_is_not_an_item(self, roadmap):
        titles = [i["title"] for i in episode_review.parse_section(roadmap.read_text("utf-8"))]
        assert "Something else entirely" not in " ".join(titles)

    def test_no_markers_is_no_items_rather_than_an_error(self):
        assert episode_review.parse_section("# Roadmap\n- [ ] **A.** B\n") == []

    def test_a_title_the_render_wrapped_is_read_back_whole(self):
        """The render wraps at ROADMAP_WRAP, so a long title's closing ** sits on
        a continuation line. Four of six open items on 2026-10-09 never parsed."""
        ledger = _ledger(_finding(title=LONG_TITLE), dates=("2026-08-20", "2026-08-21"))
        section = episode_review.render_section(ledger["items"])
        assert LONG_TITLE not in section  # the render really did wrap it
        assert [i["title"] for i in episode_review.parse_section(section)] == [LONG_TITLE]

    def test_a_wrapped_title_does_not_leak_into_the_item_above(self):
        ledger = _ledger(_finding(), _finding(id_="long", title=LONG_TITLE),
                         dates=("2026-08-20", "2026-08-21"))
        first = episode_review.parse_section(episode_review.render_section(ledger["items"]))[0]
        assert first["detail"].startswith("Evidence.")
        assert "territory" not in first["detail"]


class TestApplySection:
    def test_only_the_managed_block_moves(self, roadmap):
        text = roadmap.read_text("utf-8")
        out = episode_review.apply_section(text, f"{BEGIN}\nreplaced\n{END}")
        assert "Prose a human wrote, outside the markers." in out
        assert "## Short-term" in out and "Something else entirely" in out
        assert "The first thing is broken" not in out

    def test_a_file_without_markers_is_left_alone(self):
        text = "# Roadmap\n\n- [ ] Untouched\n"
        assert episode_review.apply_section(text, "anything") == text


class TestSeedLedger:
    """The section was hand-written before this existed. Adopting it is what
    makes the first automated run an edit rather than a replacement."""

    def test_hand_written_items_are_adopted_in_file_order(self, roadmap):
        ledger = episode_review.seed_ledger({"items": []}, roadmap.read_text("utf-8"), "2026-08-23")
        assert [i["title"] for i in ledger["items"]] == ["The first thing is broken.",
                                                        "The second thing was broken."]
        assert all(i["source"] == "manual" for i in ledger["items"])

    def test_a_checked_hand_written_item_is_adopted_closed(self, roadmap):
        ledger = episode_review.seed_ledger({"items": []}, roadmap.read_text("utf-8"), "2026-08-23")
        assert ledger["items"][1]["status"] == "done"

    def test_seeding_twice_does_not_duplicate(self, roadmap):
        text = roadmap.read_text("utf-8")
        ledger = episode_review.seed_ledger({"items": []}, text, "2026-08-23")
        episode_review.seed_ledger(ledger, text, "2026-08-24")
        assert len(ledger["items"]) == 2

    def test_the_render_reproduces_what_it_adopted(self, roadmap):
        """Round trip: seeding then rendering must not rewrite a human's item."""
        text = roadmap.read_text("utf-8")
        ledger = episode_review.seed_ledger({"items": []}, text, "2026-08-23")
        out = episode_review.apply_section(
            text, episode_review.render_section(ledger["items"]))
        again = episode_review.parse_section(out)
        assert [i["title"] for i in again] == ["The first thing is broken."]
        assert again[0]["detail"] == "Some evidence about it, and what would close it."


class TestMergeFindings:
    """One bad night is an incident; the same bad night twice is a roadmap item."""

    def test_a_first_sighting_is_not_written_down(self):
        ledger = _ledger(_finding())
        assert ledger["items"][0]["status"] == "pending"
        assert "third thing" not in episode_review.render_section(ledger["items"])

    def test_the_threshold_sighting_promotes_it(self):
        ledger = _ledger(_finding(), dates=("2026-08-20", "2026-08-21"))
        item = ledger["items"][0]
        assert item["status"] == "open" and item["occurrences"] == 2
        assert "A third thing is broken." in episode_review.render_section(
            ledger["items"])

    def test_rerunning_one_date_is_not_a_recurrence(self):
        """--date re-runs a past review; that must not count as it happening twice."""
        ledger = _ledger(_finding(), dates=("2026-08-20", "2026-08-20"))
        assert ledger["items"][0]["occurrences"] == 1
        assert ledger["items"][0]["status"] == "pending"

    def test_a_drifted_id_is_matched_on_its_title(self):
        """The id is the model's, so it drifts; a close title is the same finding."""
        ledger = _ledger(_finding())
        episode_review.merge_findings(
            ledger, [_finding(id_="the-third-thing-broke")], "2026-08-21")
        assert len(ledger["items"]) == 1
        assert ledger["items"][0]["occurrences"] == 2

    def test_an_unrelated_finding_gets_its_own_item(self):
        ledger = _ledger(_finding())
        episode_review.merge_findings(
            ledger, [_finding(id_="tts-silence", title="Silent takes reach the mix.")],
            "2026-08-21")
        assert len(ledger["items"]) == 2

    def test_the_first_wording_is_kept(self):
        """A detail rewritten nightly is a daily diff on a file nobody asked to change."""
        ledger = _ledger(_finding(detail="The original evidence."))
        episode_review.merge_findings(ledger, [_finding(detail="Reworded overnight.")],
                                      "2026-08-21")
        assert ledger["items"][0]["detail"] == "The original evidence."

    def test_the_findings_per_run_are_capped(self):
        ledger = {"items": []}
        episode_review.merge_findings(
            ledger, [_finding(id_=f"f{n}", title=t) for n, t in enumerate(
                ["Silent takes reach the mix.", "The canary pins OpenAI too early.",
                 "Brave returns two payload shapes.", "Citations do not match the script.",
                 "Held articles never release.", "The roundup cap ignores bonus picks."])],
            "2026-08-20")
        assert len(ledger["items"]) == episode_review.ROADMAP_MAX_FINDINGS


class TestHarvestChecked:
    """The file is where a human answers, so it is read before it is written."""

    def test_a_checked_box_closes_the_item(self, roadmap):
        text = roadmap.read_text("utf-8")
        ledger = episode_review.seed_ledger({"items": []}, text, "2026-08-23")
        ledger["items"][1]["status"] = "open"
        assert episode_review.harvest_checked(ledger, text) == ["The second thing was broken."]
        assert ledger["items"][1]["status"] == "done"

    def test_checking_a_wrapped_title_closes_it(self):
        ledger = _ledger(_finding(title=LONG_TITLE), dates=("2026-08-20", "2026-08-21"))
        text = episode_review.render_section(ledger["items"]).replace("- [ ] **", "- [x] **")
        assert episode_review.harvest_checked(ledger, text) == [LONG_TITLE]
        assert ledger["items"][0]["status"] == "done"

    def test_a_wrapped_title_with_odd_whitespace_is_still_the_same_item(self):
        """The wrap folds a double space at the break into one; matching the
        ledger exactly would seed a duplicate manual item that never retires."""
        title = LONG_TITLE.replace("script after", "script  after")
        ledger = _ledger(_finding(title=title), dates=("2026-08-20", "2026-08-21"))
        text = episode_review.render_section(ledger["items"])
        assert [i["title"] for i in episode_review.parse_section(text)] != [title]
        assert len(episode_review.seed_ledger(ledger, text, "2026-08-22")["items"]) == 1
        checked = text.replace("- [ ] **", "- [x] **")
        assert episode_review.harvest_checked(ledger, checked) == [title]

    def test_a_closed_item_leaves_the_section(self, roadmap):
        text = roadmap.read_text("utf-8")
        ledger = episode_review.seed_ledger({"items": []}, text, "2026-08-23")
        rendered = episode_review.render_section(ledger["items"])
        assert "The second thing was broken." not in rendered

    def test_tomorrow_s_review_cannot_reopen_it_on_one_mention(self):
        ledger = _ledger(_finding(), dates=("2026-08-20", "2026-08-21"))
        ledger["items"][0]["status"], ledger["items"][0]["occurrences"] = "done", 0
        episode_review.merge_findings(ledger, [_finding()], "2026-08-22")
        assert ledger["items"][0]["status"] == "done"

    def test_but_a_problem_that_is_genuinely_back_returns(self):
        ledger = _ledger(_finding(), dates=("2026-08-20", "2026-08-21"))
        ledger["items"][0]["status"], ledger["items"][0]["occurrences"] = "done", 0
        episode_review.merge_findings(ledger, [_finding()], "2026-08-22")
        episode_review.merge_findings(ledger, [_finding()], "2026-08-23")
        assert ledger["items"][0]["status"] == "open"


class TestRetireStale:
    def test_a_tool_item_the_reviews_dropped_retires(self):
        ledger = _ledger(_finding(), dates=("2026-08-01", "2026-08-02"))
        assert episode_review.retire_stale(ledger, "2026-08-24") == ["A third thing is broken."]
        assert "A third thing" not in episode_review.render_section(ledger["items"])

    def test_a_quiet_week_is_not_a_fix(self):
        ledger = _ledger(_finding(), dates=("2026-08-16", "2026-08-17"))
        assert episode_review.retire_stale(ledger, "2026-08-24") == []

    def test_a_human_s_item_is_never_retired(self, roadmap):
        """Only a human closes what a human wrote."""
        ledger = episode_review.seed_ledger({"items": []}, roadmap.read_text("utf-8"), "2026-01-01")
        assert episode_review.retire_stale(ledger, "2026-08-24", {}) == []
        assert ledger["items"][0]["status"] == "open"

    def test_a_single_sighting_does_not_wait_for_ever(self):
        """Twenty pending items from August were still in the prompt in late September."""
        ledger = _ledger(_finding(), dates=("2026-08-01",))
        assert episode_review.retire_stale(ledger, "2026-08-24") == ["A third thing is broken."]

    def test_a_retired_item_needs_the_full_count_to_return(self):
        ledger = _ledger(_finding(), dates=("2026-08-01", "2026-08-02"))
        episode_review.retire_stale(ledger, "2026-08-24")
        episode_review.merge_findings(ledger, [_finding()], "2026-08-25")
        assert ledger["items"][0]["status"] == "retired"
        episode_review.merge_findings(ledger, [_finding()], "2026-08-26")
        assert ledger["items"][0]["status"] == "open"


BODIES = "degraded:script/bodies"


class TestSignals:
    """The dedup key and the closing condition, both read off the facts."""

    def test_the_fixture_run_s_signals(self, facts):
        signals = episode_review.run_signals(facts)
        assert all(k.startswith(("degraded:", "short-script", "citations:", "ai-tells",
                                 "voice-ratio", "run-failed")) for k in signals)

    def test_each_kind_of_signal(self):
        signals = episode_review.run_signals({
            "degradations": [["script/bodies", "Brave body-backfill budget spent (12 calls)"],
                             ["script/bodies", "again"]],
            "short_script": [2192, 3400],
            "citation_alignment": [12, 15, 1, 3],
            "quality": [4, 1.4, 2700],
            "casey_deep_dive_word_pct": 70,
            "runs": [{"trigger": "Primary", "conclusion": "failure"}],
        })
        assert set(signals) == {BODIES, "short-script", "citations:deep-dive",
                                "ai-tells-shipped", "voice-ratio", "run-failed"}
        assert "12 calls" in signals[BODIES]

    def test_casey_s_shorter_turns_are_not_a_host_imbalance(self):
        # 2026-10-23: voice ratio 0.78 (Casey's turns shorter, as the persona
        # asks) with Casey on 42% of the deep dive's words. The ratio band
        # fired 11 nights in 60 on splits like this; none was lopsided.
        facts = {"quality": [1, 0.78, 3400], "casey_deep_dive_word_pct": 42}
        assert "voice-ratio" not in episode_review.run_signals(facts)
        facts["casey_deep_dive_word_pct"] = 30
        assert "voice-ratio" in episode_review.run_signals(facts)

    def test_the_share_is_read_off_the_run_log(self):
        facts = episode_review.scan_log(
            "   Total pattern hits: 1  |  Voice ratio Casey/Riley: 0.78  |  Words: 3400\n"
            "   Deep dive words Casey: 42%\n")
        assert facts["casey_deep_dive_word_pct"] == 42

    def test_short_draft_that_shipped_at_target_is_not_a_signal(self):
        # 2026-09-28: first draft 2,877, shipped 3,548. The expand pass did
        # its job; only a short *shipped* script keeps short-script open.
        assert "short-script" not in episode_review.run_signals(
            {"short_script": [2877, 3400], "quality": [0, 1.0, 3548]})
        signals = episode_review.run_signals(
            {"short_script": [2117, 3400], "quality": [0, 1.0, 2650]})
        assert signals["short-script"].startswith("shipped 2650 words")

    def test_a_thin_day_shipping_under_target_is_not_a_signal(self):
        # docs/MANIFESTO.md (2026-10-27): short and strong beats full and thin.
        # Under target but over SHORT_EPISODE_WORDS is the design, not a problem.
        assert "short-script" not in episode_review.run_signals(
            {"short_script": [2517, 3400], "quality": [0, 1.0, 3237]})

    def test_tell_hits_signal_only_above_the_escalation_threshold(self):
        # 2026-10-04 and 2026-10-11 each shipped one hit ("ecosystem"; "the headline
        # only answers one"): idiom the scan counts, not a failure. Hits at or under
        # the line that sends the polish to Opus are the pipeline working.
        import podcast_generator
        assert episode_review.AI_TELL_SIGNAL_ABOVE == podcast_generator.OPUS_QUALITY_HIT_THRESHOLD
        line = episode_review.AI_TELL_SIGNAL_ABOVE
        for hits in (0, 1, line):
            assert "ai-tells-shipped" not in episode_review.run_signals(
                {"quality": [hits, 1.0, 3300]})
        assert "ai-tells-shipped" in episode_review.run_signals(
            {"quality": [line + 1, 1.0, 3300]})

    def test_metrics_inside_their_lines_are_not_signals(self):
        signals = episode_review.run_signals({
            "citation_alignment": [12, 15, 2, 3], "quality": [0, 1.13, 3300]})
        assert signals == {}

    def test_differently_worded_findings_on_one_signal_are_one_item(self):
        """The ledger held three Brave-budget items on 2026-09-23, one per wording."""
        ledger = {"items": []}
        episode_review.merge_findings(ledger, [_finding(
            id_="brave-body-budget-hit-55-article-drop",
            title="Brave body-backfill exhaustion dropped 55 roundup articles.",
            signal=BODIES)], "2026-09-19")
        episode_review.merge_findings(ledger, [_finding(
            id_="brave-body-backfill-budget-exhaustion-pattern",
            title="Brave body-backfill budget exhaustion is recurring and requires intervention.",
            signal=BODIES)], "2026-09-20")
        assert len(ledger["items"]) == 1
        assert ledger["items"][0]["status"] == "open"
        assert ledger["items"][0]["signal"] == BODIES

    def test_a_close_title_under_another_signal_is_another_item(self):
        ledger = _ledger(_finding(signal=BODIES))
        episode_review.merge_findings(ledger, [_finding(signal="short-script")], "2026-08-21")
        assert [i["signal"] for i in ledger["items"]] == [BODIES, "short-script"]

    def test_an_item_from_before_signals_adopts_one(self):
        ledger = _ledger(_finding())
        episode_review.merge_findings(ledger, [_finding(signal=BODIES)], "2026-08-21")
        assert len(ledger["items"]) == 1 and ledger["items"][0]["signal"] == BODIES

    def test_a_finding_without_the_signal_is_not_a_sighting_of_it(self):
        """2026-10-27: no short-script signal, but a finding reusing the item's
        id logged a sighting, and the roadmap showed it as seen that night."""
        ledger = _ledger(_finding(signal="short-script"), dates=("2026-10-25", "2026-10-26"))
        episode_review.merge_findings(ledger, [_finding()], "2026-10-27")
        item = ledger["items"][0]
        assert len(ledger["items"]) == 1
        assert item["last_seen"] == "2026-10-26" and "2026-10-27" not in item["seen"]

    def test_an_item_closes_when_its_signal_goes_quiet(self):
        ledger = _ledger(_finding(signal=BODIES), dates=("2026-09-19", "2026-09-20"))
        assert episode_review.retire_stale(ledger, "2026-09-22", {}) == []
        assert episode_review.retire_stale(ledger, "2026-09-23", {}) == [
            "A third thing is broken."]

    def test_a_present_signal_keeps_its_item_open_without_a_finding(self):
        ledger = _ledger(_finding(signal=BODIES), dates=("2026-09-01", "2026-09-02"))
        for day in ("2026-09-10", "2026-09-20", "2026-09-30"):
            assert episode_review.retire_stale(ledger, day, {BODIES: "spent"}) == []
        assert ledger["items"][0]["status"] == "open"
        assert ledger["items"][0]["signal_seen"] == "2026-09-30"

    def test_no_log_is_not_evidence_of_a_fix(self):
        ledger = _ledger(_finding(signal=BODIES), dates=("2026-09-01", "2026-09-02"))
        assert episode_review.retire_stale(ledger, "2026-09-30", None) == []
        assert ledger["items"][0]["status"] == "open"


class TestDistillRoadmap:
    """A surface on top of the review; it must never cost the review."""

    def test_a_run_with_no_findings_leaves_the_file_alone(self, roadmap, monkeypatch):
        monkeypatch.setattr(episode_review, "propose_findings", lambda *a, **k: [])
        before = roadmap.read_text("utf-8")
        episode_review.distill_roadmap("2026-08-24", {}, "")
        # The seed pass rewrites the block once, in place; nothing is lost.
        after = roadmap.read_text("utf-8")
        assert "Prose a human wrote, outside the markers." in after
        assert "The first thing is broken." in after
        assert "Something else entirely" in before and "Something else entirely" in after

    def test_running_twice_settles(self, roadmap, monkeypatch):
        monkeypatch.setattr(episode_review, "propose_findings", lambda *a, **k: [])
        episode_review.distill_roadmap("2026-08-24", {}, "")
        settled = roadmap.read_text("utf-8")
        assert episode_review.distill_roadmap("2026-08-25", {}, "") is False
        assert roadmap.read_text("utf-8") == settled

    def test_a_file_without_markers_is_not_touched(self, monkeypatch):
        episode_review.ROADMAP_FILE.write_text("# Roadmap\n\n- [ ] Untouched\n", encoding="utf-8")
        monkeypatch.setattr(episode_review, "propose_findings", lambda *a, **k: [_finding()])
        assert episode_review.distill_roadmap("2026-08-24", {}, "") is False
        assert episode_review.ROADMAP_FILE.read_text("utf-8") == "# Roadmap\n\n- [ ] Untouched\n"

    def test_a_missing_roadmap_is_not_an_error(self):
        assert episode_review.distill_roadmap("2026-08-24", {}, "") is False

    def test_a_corrupt_ledger_does_not_stop_the_distillation(self, roadmap, monkeypatch):
        episode_review.LEDGER_FILE.write_text("{truncated", encoding="utf-8")
        monkeypatch.setattr(episode_review, "propose_findings", lambda *a, **k: [])
        assert episode_review.distill_roadmap("2026-08-24", {}, "") is True

    def test_a_failed_call_publishes_nothing_new(self, roadmap, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("no api key")

        monkeypatch.setattr(episode_review, "propose_findings", boom)
        with pytest.raises(RuntimeError):
            episode_review.distill_roadmap("2026-08-24", {}, "")
        # main() is where that is swallowed, and the review is already on disk.
        assert "The first thing is broken." in roadmap.read_text("utf-8")


class TestFindingSchema:
    def test_the_reply_is_constrained_server_side(self):
        """The strip-the-fences-and-hope pattern is what this replaced."""
        schema = episode_review._FINDING_SCHEMA
        item = schema["properties"]["findings"]["items"]
        assert set(item["required"]) == {"id", "title", "detail", "signal"}
        assert all(p.get("description") for p in item["properties"].values())

    def test_the_signal_is_pinned_to_today_s(self):
        schema = episode_review._finding_schema({BODIES: "x", "short-script": "y"})
        signal = schema["properties"]["findings"]["items"]["properties"]["signal"]
        assert signal["enum"] == [BODIES, "short-script", "other"]
        assert "enum" not in episode_review._FINDING_SCHEMA[
            "properties"]["findings"]["items"]["properties"]["signal"]

    def test_both_object_levels_close_themselves(self):
        """The API refuses an object schema that does not, and the refusal is a
        400 at the call site that `distill_roadmap` swallows as a warning: this
        schema shipped without the inner one on 2026-08-24 and every night's
        distillation returned zero findings while the run stayed green."""
        from config_loader import json_output_config

        schema = json_output_config(episode_review._FINDING_SCHEMA)["format"]["schema"]
        assert schema["additionalProperties"] is False
        assert schema["properties"]["findings"]["items"]["additionalProperties"] is False

    def test_the_prompt_asks_for_zero_findings_as_the_normal_answer(self):
        """Without this the model invents work every night, which is the whole
        failure mode a distillation has."""
        from config_loader import load_prompts_config

        template = load_prompts_config()["roadmap_distill"]["template"]
        assert "empty list" in template.lower()
        for field in ("facts_json", "narrative", "open_items", "closed_items", "planned_items",
                      "signals", "max_findings", "min_occurrences", "tell_block"):
            assert "{" + field + "}" in template


class TestSkipIfReviewed:
    """Rung 3 and the backstop both carry the review job; one review a day."""

    def test_an_existing_review_is_left_alone(self, tmp_path, monkeypatch):
        monkeypatch.setattr(episode_review, "REVIEWS_DIR", tmp_path)
        (tmp_path / "episode-review-2026-09-23.html").write_text("done", encoding="utf-8")
        monkeypatch.setattr(episode_review, "_session",
                            lambda: pytest.fail("reviewed the day twice"))
        monkeypatch.setattr("sys.argv", ["episode_review.py", "--date", "2026-09-23",
                                         "--skip-if-reviewed"])
        assert episode_review.main() == 0


class TestMaskedBraces:
    """The runner masks the multi-line Gemini SA key, whose first and last lines are `{` and `}`."""

    def test_masked_spend_line_still_parses(self):
        log = ('💰 Spend by service: ***"input_tokens": 100, "calls": ***"claude": 2***,'
               ' "usd": ***"anthropic": 0.5, "openai-tts": 0.25***, "x": *********\n'
               "Anthropic input tokens: 100 | API call counts: ***'claude': 2***\n")
        facts = episode_review.scan_log(log)
        assert facts["spend_by_service"] == {"anthropic": 0.5, "openai-tts": 0.25}
        assert "2 total: claude 2" in episode_review.render_numbers_table(facts)

    def test_folded_closing_braces_from_a_real_log(self):
        """2026-10-21: the masker folded the closing `}}` into one `***`."""
        log = ('2026-10-21T08:21:57.7785162Z 💰 Spend by service: ***"input_tokens": 64627, "calls": '
               '***"brave-search": 9, "claude": 11, "cohere": 5***, "usd": ***"anthropic": 0.1683, '
               '"brave-search": 0.045, "cohere": 0.003***\n'
               '2026-10-21T08:26:16.3728955Z 💰 Spend by service: ***"input_tokens": 0, "calls": '
               '***"openai-tts": 89***, "usd": ***"openai-tts": 0.2929***\n')
        facts = episode_review.scan_log(log)
        assert facts["spend_by_service"] == {"anthropic": 0.1683, "brave-search": 0.045,
                                             "cohere": 0.003, "openai-tts": 0.2929}
        assert facts["spend"][0] == "64,627"


class TestFailedRunCause:
    """2026-12-11: OpenAI's prepaid balance hit zero mid-render on all three
    rungs. The log said so; the review said the facts recorded no reason."""

    LOG = ("2026-12-11T09:07:30.1Z ❌ Error generating audio with music: Error code: 429 - "
           "***'error': ***'message': 'You have no credits remaining.', "
           "'type': 'insufficient_quota'***\n"
           "2026-12-11T09:07:30.2Z 💳 OpenAI billing quota exceeded — skipping audio generation\n"
           "2026-12-11T09:07:42.1Z ##[error]Process completed with exit code 79.\n")

    def test_the_exit_code_and_the_credit_wall_are_read(self):
        facts = episode_review.scan_log(self.LOG)
        assert facts["exit_code"] == 79
        assert facts["credit_wall"] == "OpenAI billing quota exceeded"

    RUNS = [{"trigger": "Primary (1:05 AM Pacific) — Cloudflare scheduler", "conclusion": "failure"},
            {"trigger": "Fallback 1 (2:05 AM Pacific) — Cloudflare scheduler", "conclusion": "failure"}]

    def test_run_failed_names_the_cause_for_the_run_it_read(self):
        """Only the newest failed run's log is read, so the cause names that run."""
        facts = dict(episode_review.scan_log(self.LOG), runs=self.RUNS,
                     log_trigger=self.RUNS[1]["trigger"])
        detail = episode_review.run_signals(facts)["run-failed"]
        assert detail.endswith("; Fallback 1 exited 79: a provider is out of credits; only a "
                               "top-up restores service (OpenAI billing quota exceeded)")

    def test_a_script_stage_wall_reported_as_exit_1_is_still_named(self):
        """The workflow turns the script stage's 79 into 1; its 🛑 line says why."""
        log = ("2026-12-11T08:06:01.1Z 🛑 OpenAI TTS: credit balance exhausted.\n"
               "2026-12-11T08:06:01.2Z    Skipping today's episode: no script, no Brave "
               "enrichment, no TTS spend.\n"
               "2026-12-11T08:06:02.0Z ##[error]Process completed with exit code 1.\n")
        facts = dict(episode_review.scan_log(log), runs=self.RUNS[:1],
                     log_trigger=self.RUNS[0]["trigger"])
        assert facts["budget_abort"] == "OpenAI TTS: credit balance exhausted"
        assert episode_review.run_signals(facts)["run-failed"].endswith(
            "; Primary stopped at a money wall (OpenAI TTS: credit balance exhausted)")
        assert "uncaught" not in episode_review._MEANS["exit_code"]

    def test_an_unknown_exit_adds_nothing(self):
        facts = {"exit_code": 1, "runs": [{"trigger": "Primary", "conclusion": "failure"}]}
        assert episode_review.run_signals(facts)["run-failed"] == "failed: Primary"

    def test_the_meanings_track_the_pipeline_codes(self):
        import podcast_generator as pg
        codes = {getattr(pg, n) for n in dir(pg) if n.startswith("EXIT_")
                 and isinstance(getattr(pg, n), int) and 75 <= getattr(pg, n) <= 79}
        assert set(episode_review.EXIT_MEANINGS) == codes


class TestVerdictAndActions:
    RUN_OK = {"trigger": "Primary", "conclusion": "success", "created": "1:05 AM Pacific"}

    def test_levels(self):
        v = episode_review.verdict
        assert v({"runs": [{"conclusion": "failure"}]}, {"run-failed": "x"})[0] == "bad"
        assert v({"runs": [self.RUN_OK]}, {"degraded:script/polish": "x"})[0] == "warn"
        assert v({"runs": [self.RUN_OK]}, {"ai-tells-shipped": "x"})[0] == "minor"
        assert v({"runs": [self.RUN_OK]}, {})[0] == "good"

    def test_actions_name_the_segment_and_the_recurrence(self):
        ledger = {"items": [{"signal": "degraded:script/bodies", "status": "open",
                             "seen": ["2026-10-18", "2026-10-19"]}]}
        html = episode_review.render_actions({"degraded:script/bodies": "budget <spent>"}, ledger)
        assert "<code>script/bodies</code>" in html
        assert "budget &lt;spent&gt;" in html
        assert "seen 2 nights" in html

    def test_no_signals_says_so(self):
        assert "Nothing" in episode_review.render_actions({})


class TestPageLayout:
    FACTS = {"quality": [0, 1.0, 3500], "short_script": [2900, 3400],
             "citation_alignment": [9, 12, 3, 4], "audio_minutes": 20.5,
             "spend_by_service": {"anthropic": 0.4}}

    def test_feed_content_has_no_charts_but_the_page_does(self):
        _t, content, page = episode_review.build_review("2026-10-20", [], self.FACTS, "<p>n</p>")
        assert "What to do" in content and "class=\"bars\"" not in content
        assert "class=\"bars\"" in page and "Script length" in page
        assert "<script" not in page

    def test_trends_need_three_nights(self):
        history = [{"date": "2026-10-18", "metrics": {"audio_minutes": 19.0}},
                   {"date": "2026-10-19", "metrics": {"audio_minutes": 21.0}}]
        assert "Episode length" in episode_review.render_trends(history, {"audio_minutes": 20.5}, "2026-10-20")
        assert episode_review.render_trends(history[:1], {"audio_minutes": 20.5}, "2026-10-20") == ""

    def test_index_keeps_metrics(self, tmp_path, monkeypatch):
        monkeypatch.setattr(episode_review, "INDEX_FILE", tmp_path / "index.json")
        index = episode_review.update_index("2026-10-20", "T", "<p></p>",
                                            episode_review.review_metrics(self.FACTS))
        assert index[0]["metrics"] == {"audio_minutes": 20.5, "script_words": 3500, "tell_hits": 0,
                                       "roundup_cite_pct": 75.0, "deep_dive_cite_pct": 75.0,
                                       "cost_usd": 0.4}


def test_roundup_shape_signals():
    import episode_review as er
    line = ("🧭 Roundup shape: local available 3, aired 0, opened local no; "
            "split subjects: iphone duo; deep dive Cariboo: no")
    shape = [3, 0, "no", "iphone duo", "no"]
    assert er.scan_log(line).get("roundup_shape") == shape
    signals = er.run_signals({"roundup_shape": shape})
    assert set(signals) >= {"no-local-roundup", "split-topic", "deep-dive-non-local"}
    clean = er.run_signals({"roundup_shape": [2, 2, "yes", "none", "yes"]})
    assert not {"no-local-roundup", "split-topic", "deep-dive-non-local"} & set(clean)


def test_theme_fit_signals():
    """2026-11-03 shipped as "Nothing. The run needs no follow-up" with four
    off-charter stories in the theme block and a one-source deep dive at p58."""
    import episode_review as er
    import podcast_generator as pg
    assert er.THEME_BLOCK_MIN_PCT == pg.THEME_BLOCK_MIN_PCT
    assert er.DEEP_DIVE_LEAD_MIN_PCT == pg.DEEP_DIVE_PICK_MIN_PCT
    line = ("🎯 Theme fit: theme block off-charter 2 (Reddit will force everyone to log in; "
            "Leaking secrets from air-gap computers); deep dive lead p58, sources 1, "
            "unused on-theme 3")
    fit = er.scan_log(line).get("theme_fit")
    assert fit == [2, "Reddit will force everyone to log in; Leaking secrets from air-gap computers",
                   "p58", 1, 3]
    signals = er.run_signals({"theme_fit": fit})
    assert set(signals) >= {"off-charter-theme-block", "off-theme-deep-dive", "thin-deep-dive"}
    assert "Reddit" in signals["off-charter-theme-block"]
    for clean in ("🎯 Theme fit: theme block off-charter 0 (); deep dive lead p91, sources 4, unused on-theme 2",
                  "🎯 Theme fit: theme block off-charter 0 (); deep dive lead local, sources 1, unused on-theme 3",
                  "🎯 Theme fit: theme block off-charter 0 (); deep dive lead ?, sources 1, unused on-theme 1"):
        got = er.run_signals({"theme_fit": er.scan_log(clean)["theme_fit"]})
        assert not {"off-charter-theme-block", "off-theme-deep-dive"} & set(got), clean
    assert "thin-deep-dive" in er.run_signals(
        {"theme_fit": er.scan_log("🎯 Theme fit: theme block off-charter 0 (); deep dive lead local, "
                                  "sources 1, unused on-theme 3")["theme_fit"]})


def test_theme_fit_signals_get_their_own_action_line():
    import episode_review as er
    html = er.render_actions({"off-charter-theme-block": "x", "off-theme-deep-dive": "y",
                              "thin-deep-dive": "z"})
    assert "Investigate." not in html
    assert "_annotate_roundup_blocks" in html


def test_storyboard_drift_signal():
    import episode_review as er
    drifted = er.scan_log("🧩 Storyboard flow: roundup in plan order 4/10, bridges named 1/17; "
                          "deep dive beats aired 2/5")["storyboard_flow"]
    assert drifted == [4, 10, 1, 17, 2, 5]
    detail = er.run_signals({"storyboard_flow": drifted})["storyboard-drift"]
    assert "2/5 planned deep-dive beats" in detail and "4/10 roundup pairs" in detail
    # 2026-11-03: 9/12 in order and every beat aired is the plan kept.
    kept = er.scan_log("🧩 Storyboard flow: roundup in plan order 9/12, bridges named 4/17; "
                       "deep dive beats aired 5/5")["storyboard_flow"]
    assert "storyboard-drift" not in er.run_signals({"storyboard_flow": kept})
    # Too few placed pairs to judge order; a choppy roundup (few named bridges) is never drift.
    few = er.scan_log("🧩 Storyboard flow: roundup in plan order 1/4, bridges named 0/17; "
                      "deep dive beats aired 4/4")["storyboard_flow"]
    assert "storyboard-drift" not in er.run_signals({"storyboard_flow": few})


def test_folded_report_counts_are_read_and_shown():
    import episode_review as er
    facts = er.scan_log("🧩 Storyboard flow: roundup in plan order 11/16, bridges named 5/14; "
                        "deep dive beats aired 5/5; folds kept 1/3")
    assert facts["storyboard_flow"] == [11, 16, 5, 14, 5, 5]
    assert facts["storyboard_folds"] == [1, 3]
    plan = {"roundup": {"stories": []}, "deep_dive": {}}
    assert "Folded reports: 1/3 aired with the story" in er.render_plan(plan, facts)
    # A log from before the count still reads its flow, and shows no fold line.
    old = er.scan_log("🧩 Storyboard flow: roundup in plan order 9/12, bridges named 4/17; "
                      "deep dive beats aired 5/5")
    assert old["storyboard_flow"] == [9, 12, 4, 17, 5, 5] and "storyboard_folds" not in old
    assert "Folded reports" not in er.render_plan(plan, old)


def test_the_review_page_shows_the_plan(tmp_path, monkeypatch):
    import episode_review as er
    plan = {"roundup": {"opening_frame": "Margins day", "handoff": "who carries the cost",
                        "stories": [{"bridge_to_next": "Mining: <one> to the next"},
                                    {"bridge_to_next": "clean pivot"}]},
            "deep_dive": {"central_question": "Does the ban move the risk?",
                          "riley_holds": "They coexist", "casey_holds": "Prove it",
                          "beats": [{"claim": "The ban is narrow", "leads_to_next": "so who pays"}],
                          "landing": "Who gets a seat"}}
    (tmp_path / "citations_2026-11-03_x.json").write_text(json.dumps({"storyboard": plan}))
    monkeypatch.setattr(er, "CITATIONS_GLOB", str(tmp_path / "citations_{date}_*.json"))
    html = er.render_plan(er.load_storyboard("2026-11-03"),
                          {"storyboard_flow": [9, 12, 4, 17, 5, 5]})
    assert "<h2>The plan</h2>" in html and "Does the ban move the risk?" in html
    assert "9/12 adjacent stories" in html and "&lt;one&gt;" in html
    assert "<li>clean pivot</li>" not in html  # only named bridges are listed
    # The deep dive is its question and the beats-aired count; the argument stays in the episode.
    assert "5/5 planned beats aired" in html
    for told in ("They coexist", "Prove it", "The ban is narrow", "so who pays", "Who gets a seat"):
        assert told not in html
    assert er.render_plan(er.load_storyboard("2026-10-01"), {}) == ""


class TestStoryboardFidelity:
    """The review judges the aired script against its storyboard (producer, 2026-11-25)."""

    JUDGED = {"verdict": "loosely kept", "summary": "Beat 3 argued <cost>, not policy.",
              "roundup": {"frame": "aired", "order": "held", "bridges": "partly used", "note": ""},
              "question": "asked", "stances": "held",
              "beats": [{"beat": 1, "status": "aired", "note": ""},
                        {"beat": 3, "status": "changed", "note": "argued cost & not law"}],
              "cariboo_beat": "dropped", "landing": "aired", "additions": ["a tariff aside"]}

    def test_the_script_is_read_without_its_header(self, tmp_path, monkeypatch):
        (tmp_path / "podcast_script_2026-11-25_x.txt").write_text(
            "# Theme: X\n# Brave: yes\n\n**COLD OPEN**\n**RILEY:** Hi.\n", encoding="utf-8")
        monkeypatch.setattr(episode_review, "SCRIPT_GLOB", str(tmp_path / "podcast_script_{date}_*.txt"))
        assert episode_review.load_script("2026-11-25") == "**COLD OPEN**\n**RILEY:** Hi."
        assert episode_review.load_script("2026-01-01") == ""

    def test_no_plan_or_no_script_spends_nothing(self, monkeypatch):
        monkeypatch.setattr(episode_review, "load_prompts_config",
                            lambda: pytest.fail("called the model without a plan"))
        assert episode_review.judge_storyboard_fidelity(None, "script") is None
        assert episode_review.judge_storyboard_fidelity({"roundup": {}}, "") is None

    def test_a_failed_call_is_none(self, monkeypatch):
        import anthropic

        def boom(**_):
            raise RuntimeError("no key")

        monkeypatch.setattr(anthropic, "Anthropic",
                            lambda **_: type("C", (), {"messages": type("M", (), {"create": staticmethod(boom)})})(),
                            raising=False)
        assert episode_review.judge_storyboard_fidelity({"deep_dive": {}}, "script") is None

    def test_the_reply_is_constrained_and_closed(self):
        from config_loader import json_output_config

        schema = json_output_config(episode_review._FIDELITY_SCHEMA)["format"]["schema"]
        assert schema["additionalProperties"] is False
        assert schema["properties"]["roundup"]["additionalProperties"] is False
        assert schema["properties"]["beats"]["items"]["additionalProperties"] is False

    def test_the_prompt_takes_its_fields(self):
        from config_loader import load_prompts_config

        template = load_prompts_config()["storyboard_fidelity"]["template"]
        for field in ("plan_json", "script", "tell_block"):
            assert "{" + field + "}" in template
        assert "clean pivot" in template  # a plain move-on is faithful, never a miss
        # 2026-12-31: it called the plan's second story "not in the plan". Code matches the stories.
        assert "never list a roundup story as an addition" in template

    def test_the_page_renders_it_escaped(self):
        html = episode_review.render_fidelity(self.JUDGED)
        assert "Did the script keep to the plan?" in html
        assert "loosely kept" in html and "&lt;cost&gt;" in html and "<cost>" not in html
        assert "Beat 3" in html and "argued cost &amp; not law" in html
        assert "a tariff aside" in html
        assert episode_review.render_fidelity(None) == ""

    def test_the_article_carries_the_verdict(self, monkeypatch):
        monkeypatch.setattr(episode_review, "load_research", lambda d: [])
        monkeypatch.setattr(episode_review, "load_storyboard",
                            lambda d: {"roundup": {"stories": [{"n": 1}]}, "deep_dive": {}})
        _, content, page = episode_review.build_review("2026-11-25", [], {}, "", fidelity=self.JUDGED)
        assert "loosely kept" in content
        assert "Did the script keep" not in content  # the table is the page's
        assert "Did the script keep to the plan?" in page and "<th>Beat 3</th>" in page

    def test_it_is_never_a_roadmap_signal(self):
        assert not any("fidelity" in k for k in episode_review.run_signals({"storyboard_flow": [9, 12, 4, 17, 5, 5]}))


def test_the_review_page_lists_research_spend_by_service(tmp_path, monkeypatch):
    """The producer, 2026-11-18: show what each Brave and Kagi lookup was spent on."""
    import episode_review as er
    log = [{"kind": "agent-search", "query": "Quesnel <mill> closure", "pass": "deep"},
           {"kind": "roll-call", "query": "Williams Lake mayor race", "results": 4},
           {"kind": "body-search", "story": "Fire hall vote", "result": "used (via wltribune.com)"},
           {"kind": "question", "query": "How many jobs at the mill?"},
           {"kind": "kagi-extract", "story": "Water plant", "result": "refused"},
           {"kind": "page", "url": "https://free.test/read"},
           {"kind": "cached", "researched": "2026-11-17"},
           "junk", {"kind": "body-search"}]
    (tmp_path / "citations_2026-11-18_x.json").write_text(
        json.dumps({"research": {"block": "", "log": log}}))
    monkeypatch.setattr(er, "CITATIONS_GLOB", str(tmp_path / "citations_{date}_*.json"))
    html = er.render_research(er.load_research("2026-11-18"))
    assert "<h2>Research spend</h2>" in html
    assert "<strong>Brave Search</strong> (3)" in html
    assert "<strong>Brave Answers</strong> (1)" in html
    assert "<strong>Kagi Extract</strong> (1)" in html
    assert "Quesnel &lt;mill&gt; closure" in html and "research pass (deep)" in html
    assert "4 results" in html and "used (via wltribune.com)" in html and "refused" in html
    assert "free.test" not in html and "2026-11-17" not in html  # free lookups stay off
    assert er.render_research(er.load_research("2026-10-01")) == ""


def test_the_summary_carries_the_cuts_cleaned(tmp_path, monkeypatch):
    import episode_review as er
    cuts = [{"kind": "deep_dive", "url": "https://a", "title": "Herd count", "source": "Tyee",
             "theme_pct": 94, "aired": True, "reason": "not picked for the deep dive"},
            {"kind": "roundup", "url": "javascript:alert(1)", "title": "bad"},
            {"kind": "other", "url": "https://b", "title": "bad kind"},
            {"kind": "roundup", "url": "https://c", "title": "GPU", "theme_pct": "high"}]
    (tmp_path / "citations_2026-11-06_x.json").write_text(json.dumps({"cuts": cuts}))
    monkeypatch.setattr(er, "CITATIONS_GLOB", str(tmp_path / "citations_{date}_*.json"))
    rows = er.load_cuts("2026-11-06")
    assert [r["url"] for r in rows] == ["https://a", "https://c"]
    assert rows[0]["aired"] is True and rows[1]["theme_pct"] is None
    assert rows[0]["reason"] == "not picked for the deep dive" and rows[1]["reason"] == ""
    assert er.load_cuts("2026-10-01") == []


def test_the_summary_carries_the_focus_the_run_used(tmp_path, monkeypatch):
    # 2026-11-22: the card showed the calendar's The Living World; the run used Sky & Cosmos.
    import episode_review as er
    ep = {"focus": {"name": "Sky & Cosmos", "moved_from": "The Living World", "centred": True}}
    (tmp_path / "citations_2026-11-22_x.json").write_text(json.dumps({"episode": ep}))
    (tmp_path / "citations_2026-11-23_x.json").write_text(json.dumps(
        {"episode": {"focus": {"name": "<b>" + "x" * 200, "centred": "yes", "moved_from": 3}}}))
    monkeypatch.setattr(er, "CITATIONS_GLOB", str(tmp_path / "citations_{date}_*.json"))
    assert er.load_focus("2026-11-22") == ep["focus"]
    odd = er.load_focus("2026-11-23")
    assert len(odd["name"]) == 80 and odd["centred"] is False and "moved_from" not in odd
    assert er.load_focus("2026-10-01") == {}


def test_the_review_header_names_the_focus_the_run_used():
    """2026-12-01: the header said Tourism while the deep dive ran on Agriculture &
    Ranching, and the producer read the episode against tourism."""
    import episode_review as er
    today = {"focus": "Tourism & the Outdoor Economy", "week": 4, "of": 4}
    assert er.focus_meta(today, {}) == "Focus: Tourism &amp; the Outdoor Economy (week 4 of 4)."
    moved = er.focus_meta(today, {"name": "Agriculture & Ranching", "centred": True,
                                  "moved_from": "Tourism & the Outdoor Economy"})
    assert moved == ("Focus: Agriculture &amp; Ranching (moved from Tourism &amp; the "
                     "Outdoor Economy, week 4 of 4).")
    assert er.focus_meta(today, {"name": "", "moved_from": "Tourism & the Outdoor Economy"}
                         ).startswith("Focus: none, the plain theme ran")


def test_load_deep_dive_plain_and_capped(tmp_path, monkeypatch):
    import episode_review as er
    seg = {"deep_dive": {
        "articles": [{"title": "[Tyee] Herd count", "url": "https://a", "discussed": True},
                     {"title": "bad", "url": "javascript:alert(1)"},
                     {"title": "unused", "url": "https://b", "discussed": False}],
        "discussion": {"central_question": "Q?" + "x" * 900, "riley_position": "R",
                       "casey_position": 7, "resolution": "",
                       "topics_covered": ["one", "", 3, "two"]}}}
    (tmp_path / "citations_2026-11-06_x.json").write_text(json.dumps({"segments": seg}))
    monkeypatch.setattr(er, "CITATIONS_GLOB", str(tmp_path / "citations_{date}_*.json"))
    dd = er.load_deep_dive("2026-11-06")
    assert dd["question"].startswith("Q?") and len(dd["question"]) == 400
    assert dd["riley"] == "R" and "casey" not in dd and "resolution" not in dd
    assert dd["topics"] == ["one", "two"]
    assert dd["sources"] == [{"title": "Herd count", "url": "https://a"}]
    assert er.load_deep_dive("2026-10-01") == {}


class TestCycleWeek:
    """The weekly rotation panel: calendar-derived, same lookups as the generator."""

    def test_seven_days_today_marked(self):
        rows = episode_review.cycle_week("2026-11-04")
        assert [r["day"] for r in rows] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        assert [r["today"] for r in rows].count(True) == 1 and rows[2]["today"]

    def test_matches_generator_focus(self):
        from datetime import date
        from config_loader import get_focus_for_day
        rows = episode_review.cycle_week("2026-11-04")
        focus = get_focus_for_day(2, date(2026, 11, 4))
        assert rows[2]["focus"] == focus["name"]
        assert (rows[2]["week"], rows[2]["of"]) == (focus["index"] + 1, focus["cycle_length"])
        assert rows[5]["focus"] is None  # Saturday runs the broad theme

    def test_event_window(self):
        sat = episode_review.cycle_week("2026-10-17")[5]
        assert sat["event"] and "election" in sat["event"].lower()
        assert episode_review.cycle_week("2026-11-07")[5]["event"] is None

    def test_render_highlights_today(self):
        html = episode_review.render_cycle(episode_review.cycle_week("2026-11-04"), "Q?")
        assert html.count('class="today"') == 1
        assert "week " in html and "Q?" in html


class TestReviewSummary:
    def test_summary_shape_and_plain_text(self, facts):
        s = episode_review.review_summary("2026-08-19", [], facts, {"items": []})
        assert s["level"] in ("good", "minor", "warn", "bad") and s["label"]
        assert len(s["cycle"]) == 7
        for a in s["actions"]:
            assert "<" not in a["todo"] and a["evidence"]
        json.dumps(s)  # index.json must serialize it

    def test_index_carries_summary(self, tmp_path, monkeypatch):
        monkeypatch.setattr(episode_review, "INDEX_FILE", tmp_path / "index.json")
        index = episode_review.update_index("2026-11-04", "T", "<p></p>", {}, {"level": "good"})
        assert index[0]["summary"] == {"level": "good"}


class TestFetchJobLog:
    """2026-11-13: the review printed "PÃ¢tur'ajuste" for the script's
    "Pâtur'ajuste"; the job log is UTF-8 served as text/plain, no charset."""

    def test_the_log_is_read_as_utf8(self):
        import requests

        def response(content: bytes, encoding: str | None = None, data=None):
            r = requests.Response()
            r.status_code = 200
            r._content = content
            r.encoding = encoding
            if data is not None:
                r._content = json.dumps(data).encode()
            return r

        line = "Degraded 'script/pronunciation': Pâtur'ajuste, Tŝilhqot'in, Kúkpi7"

        class Session:
            def get(self, url, **kw):
                if url.endswith("/jobs"):
                    return response(b"", data={"jobs": [
                        {"id": 7, "name": episode_review.GENERATING_JOB, "steps": []}]})
                # What requests sets for text/plain without a charset.
                return response(line.encode("utf-8"), encoding="ISO-8859-1")

        log, _ = episode_review.fetch_job_log(Session(), 1)
        assert log == line



class TestYouTubeStatus:
    """The upload step records success when YouTube returns an ID, before
    processing. The review asks YouTube afterwards."""

    LOG = ("⬆️  Uploading to YouTube (public): Cariboo Signals - Repair Culture\n"
           "  ⬆️  Upload 100%\n"
           "✅ Uploaded: https://www.youtube.com/watch?v=QZeo-qLfI4g\n")

    def test_the_log_gives_the_video_and_the_privacy_asked_for(self):
        facts = episode_review.scan_log(self.LOG)
        assert facts["youtube_video_id"] == "QZeo-qLfI4g"
        assert facts["youtube_privacy_requested"] == "public"

    def test_no_upload_no_check(self):
        assert episode_review.check_youtube({}) is None

    def test_without_credentials_the_row_says_so(self, monkeypatch):
        for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
            monkeypatch.delenv(k, raising=False)
        state, detail = episode_review.check_youtube({"youtube_video_id": "abc"})
        assert state == "unchecked" and "credentials" in detail

    def test_an_unreachable_api_is_a_row_not_a_crash(self, monkeypatch):
        import youtube_upload
        for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
            monkeypatch.setenv(k, "x")

        def boom():
            raise ConnectionError("no route")
        monkeypatch.setattr(youtube_upload, "get_service", boom)
        assert episode_review.check_youtube({"youtube_video_id": "abc"}) == [
            "unchecked", "ConnectionError: no route"]

    def test_the_status_comes_from_youtube_upload(self, monkeypatch):
        import youtube_upload
        for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
            monkeypatch.setenv(k, "x")
        monkeypatch.setattr(youtube_upload, "get_service", lambda: object())
        seen = {}

        def fake(service, video_id, requested):
            seen.update(video_id=video_id, requested=requested)
            return "ok", "processed, public"
        monkeypatch.setattr(youtube_upload, "video_status", fake)
        assert episode_review.check_youtube(
            {"youtube_video_id": "abc", "youtube_privacy_requested": "public"}) == [
                "ok", "processed, public"]
        assert seen == {"video_id": "abc", "requested": "public"}

    @pytest.mark.parametrize("state", ["failed", "missing"])
    def test_a_video_nobody_can_watch_is_a_signal(self, state):
        signals = episode_review.run_signals({"youtube_status": [state, "upload rejected: length"]})
        assert signals["youtube-failed"] == f"YouTube {state}: upload rejected: length"
        assert "youtube-failed" in episode_review._ACTIONS

    @pytest.mark.parametrize("state", ["ok", "processing", "unchecked"])
    def test_everything_else_is_not(self, state):
        assert "youtube-failed" not in episode_review.run_signals({"youtube_status": [state, "x"]})

    def test_the_row_reaches_the_numbers_table(self):
        table = episode_review.render_numbers_table(
            {"youtube_status": ["failed", "processing terminated: other"]})
        assert "<td>YouTube</td><td>failed — processing terminated: other</td>" in table

    def test_the_model_sees_named_fields_and_what_they_mean(self):
        labelled = episode_review.label_facts({"youtube_status": ["processing", "upload uploaded"]})
        assert labelled["youtube_status"]["value"] == {"state": "processing", "detail": "upload uploaded"}
        assert "not a fault" in labelled["youtube_status"]["means"]


def test_stories_chart_is_a_fallout():
    import episode_review as er
    html = er._fallout_chart({"articles_loaded": 78, "dedup_filtered": 54, "roundup_pool": [18, "x"],
                              "roundup_dropped": 29, "deep_dive_count": 1})
    assert "−24: dropped at dedup" in html
    assert "−35: 29 cut for airtime, 6 held, clustered or filtered" in html
    assert "19 (24%)" in html and "18 roundup + 1 deep dive" in html
    assert html.count('class="bar ghost"') == 2
    assert er._fallout_chart({"dedup_filtered": 54}) == ""  # one stage is not a fallout


def test_time_chart_is_one_stacked_bar():
    import episode_review as er
    html = er._stacked_bar([("Script <x>", 9.0), ("Render", 3.0)])
    assert html.count('class="stack"') == 1 and "Script &lt;x&gt;" in html
    assert "9.0 min (75%)" in html and "3.0 min (25%)" in html
    many = er._stacked_bar([(f"step {i}", 1.0) for i in range(11)])
    assert "Other" in many and 'class="s9"' not in many  # eight colours, never a ninth
    assert er._stacked_bar([]) == ""


def test_spend_chart_is_a_pie_coloured_by_service():
    import episode_review as er
    html = er._pie_chart({"openai-tts": 0.3, "anthropic": 0.2, "cohere": 0.001, "new <svc>": 0.05})
    assert html.count("<path") == 4 and "new &lt;svc&gt;" in html
    assert "Cohere" in html and "(&lt;1%)" in html
    # Anthropic keeps slot 1 whatever its rank tonight.
    assert '<i class="s1"></i>Anthropic' in html and '<i class="s2"></i>OpenAI TTS' in html
    assert "<circle" in er._pie_chart({"anthropic": 0.2})  # one service: a full disc, not a zero-length arc
    assert er._pie_chart({"anthropic": 0}) == ""


class TestAdherence:
    """Each night graded kept/loose/drift/none for the page's heatmap (never a signal)."""

    def test_adherence_cells_grade_a_clean_night(self):
        er = episode_review
        fid = {"roundup": {"frame": "aired", "order": "held", "bridges": "used"},
               "question": "asked", "stances": "held", "landing": "aired"}
        facts = {"storyboard_flow": [4, 4, 2, 4, 5, 5], "theme_fit": [0, "", "p80", 3, 0]}
        assert set(er.adherence_cells(facts, fid).values()) == {"kept"}

    def test_adherence_cells_grade_drift_and_loose(self):
        er = episode_review
        fid = {"roundup": {"frame": "dropped", "order": "mostly held", "bridges": "none planned"},
               "question": "reworded", "stances": "swapped", "landing": "changed"}
        facts = {"storyboard_flow": [1, 4, 0, 3, 2, 5], "theme_fit": [1, "x", "p40", 1, 2]}
        assert er.adherence_cells(facts, fid) == {
            "frame": "drift", "order": "loose", "bridges": "none", "question": "loose",
            "stances": "drift", "beats": "drift", "landing": "loose", "theme": "drift"}

    def test_adherence_cells_without_fidelity_keep_counted_columns(self):
        er = episode_review
        cells = er.adherence_cells({"storyboard_flow": [3, 4, 1, 3, 3, 5],
                                    "theme_fit": [1, "x", "p80", 2, 0]}, None)
        assert cells["beats"] == "loose" and cells["theme"] == "loose"
        assert all(cells[k] == "none"
                   for k in ("frame", "order", "bridges", "question", "stances", "landing"))

    def test_theme_fit_reads_like_the_signals_not_the_unused_count(self):
        """2026-11-28: the column read drift on 13 of 14 nights. "Unused on-theme" counts
        every on-charter story the four-source deep dive left to the 18-story roundup, so
        it was 7-18 on every night while the theme block and the lead were on charter."""
        er = episode_review
        theme = lambda fit: er.adherence_cells({"theme_fit": fit}, None)["theme"]
        assert theme([0, "", "p93", 4, 18]) == "kept"      # 2026-11-24's line
        assert theme([0, "", "local", 4, 7]) == "kept"
        assert theme([0, "", "?", 4, 18]) == "loose"       # 2026-11-27: an unscored lead
        assert theme([1, "x", "p99", 4, 0]) == "loose"
        assert theme([2, "x; y", "p99", 4, 0]) == "drift"
        assert theme([0, "", "p65", 4, 0]) == "drift"      # off-theme-deep-dive
        assert theme([0, "", "p90", 1, 2]) == "drift"      # thin-deep-dive
        assert theme([0, "", "p90", 1, 1]) == "kept"

    def test_adherence_cells_with_no_data(self):
        er = episode_review
        assert set(er.adherence_cells({}, None).values()) == {"none"}
        assert list(er.adherence_cells({}, None)) == [k for k, _ in er.ADHERENCE_COLUMNS]

    def test_update_index_stores_adherence(self, monkeypatch, tmp_path):
        er = episode_review
        monkeypatch.setattr(er, "INDEX_FILE", tmp_path / "index.json")
        er.update_index("2026-11-27", "t", "c", adherence={"frame": "kept"}, theme="Wild Spaces")
        entry = json.loads((tmp_path / "index.json").read_text())[0]
        assert entry["adherence"] == {"frame": "kept"} and entry["theme"] == "Wild Spaces"


class TestBackfillAdherence:
    """`--backfill-adherence` grades old index entries and touches nothing else."""

    def _setup(self, monkeypatch, tmp_path, entries):
        er = episode_review
        monkeypatch.setattr(er, "INDEX_FILE", tmp_path / "index.json")
        (tmp_path / "index.json").write_text(json.dumps(entries))
        monkeypatch.setattr(er, "_session", lambda: object())
        monkeypatch.setattr(er, "fetch_runs", lambda s, d: [{"id": 1, "conclusion": "success"}])
        monkeypatch.setattr(er, "summarize_runs",
                            lambda runs: [{"run_id": 1, "conclusion": "success"}])
        monkeypatch.setattr(er, "_job_ran", lambda s, rid: True)
        monkeypatch.setattr(er, "fetch_job_log", lambda s, rid: ("LOG", []))
        monkeypatch.setattr(er, "scan_log", lambda log: {"theme_feed": "Wild Spaces"})
        monkeypatch.setattr(er, "load_storyboard", lambda d: {"plan": 1})
        monkeypatch.setattr(er, "load_script", lambda d: "script")
        return er

    def test_fills_only_entries_without_cells(self, monkeypatch, tmp_path):
        done = {"date": "2026-11-28", "adherence": {"frame": "drift"}, "title": "t", "theme": "X"}
        old = {"date": "2026-11-27", "title": "old", "content_html": "<p>kept</p>"}
        er = self._setup(monkeypatch, tmp_path, [done, old])
        calls = []
        monkeypatch.setattr(er, "judge_storyboard_fidelity",
                            lambda plan, script: calls.append(1) or {
                                "roundup": {"frame": "aired", "order": "held", "bridges": "used"},
                                "question": "asked", "stances": "held", "landing": "aired"})
        assert er.backfill_adherence() == 0
        out = {e["date"]: e for e in json.loads((tmp_path / "index.json").read_text())}
        assert len(calls) == 1                                  # the graded night is skipped
        assert out["2026-11-28"] == done                        # untouched
        assert out["2026-11-27"]["adherence"]["frame"] == "kept"
        assert out["2026-11-27"]["theme"] == "Wild Spaces"
        assert out["2026-11-27"]["content_html"] == "<p>kept</p>"   # page text never rewritten

    def test_dry_run_spends_and_writes_nothing(self, monkeypatch, tmp_path):
        er = self._setup(monkeypatch, tmp_path, [{"date": "2026-11-27"}])
        before = (tmp_path / "index.json").read_text()
        monkeypatch.setattr(er, "judge_storyboard_fidelity",
                            lambda *a: pytest.fail("dry run must not call the model"))
        assert er.backfill_adherence(dry_run=True) == 0
        assert (tmp_path / "index.json").read_text() == before

    def test_graded_nights_get_their_counted_columns_recounted(self, monkeypatch, tmp_path):
        """A fix to how a counted column is graded reaches the past nights, with no model call."""
        graded = {"date": "2026-11-27", "title": "t", "theme": "Wild Spaces",
                  "adherence": {"frame": "kept", "order": "loose", "beats": "kept", "theme": "drift"}}
        er = self._setup(monkeypatch, tmp_path, [graded])
        monkeypatch.setattr(er, "scan_log", lambda log: {
            "theme_fit": [0, "", "p93", 4, 18], "storyboard_flow": [16, 17, 15, 17, 5, 5]})
        monkeypatch.setattr(er, "judge_storyboard_fidelity",
                            lambda *a: pytest.fail("a graded night needs no model call"))
        er.backfill_adherence(dry_run=True)
        assert json.loads((tmp_path / "index.json").read_text())[0]["adherence"]["theme"] == "drift"
        er.backfill_adherence()
        cells = json.loads((tmp_path / "index.json").read_text())[0]["adherence"]
        assert cells == {"frame": "kept", "order": "loose", "beats": "kept", "theme": "kept"}

    def test_a_night_whose_log_is_gone_keeps_its_cells(self, monkeypatch, tmp_path):
        graded = {"date": "2026-11-15", "adherence": {"frame": "kept", "theme": "drift"}}
        er = self._setup(monkeypatch, tmp_path, [graded])
        monkeypatch.setattr(er, "fetch_job_log", lambda s, rid: ("", []))
        er.backfill_adherence()
        assert json.loads((tmp_path / "index.json").read_text())[0]["adherence"]["theme"] == "drift"

    def test_night_with_nothing_to_grade_stays_blank(self, monkeypatch, tmp_path):
        er = self._setup(monkeypatch, tmp_path, [{"date": "2026-11-20"}])
        monkeypatch.setattr(er, "fetch_job_log", lambda s, rid: ("", []))
        monkeypatch.setattr(er, "load_storyboard", lambda d: None)
        monkeypatch.setattr(er, "load_script", lambda d: "")
        er.backfill_adherence()
        assert "adherence" not in json.loads((tmp_path / "index.json").read_text())[0]


class TestAdherenceHeatmap:
    def test_heatmap_rows_newest_first_with_old_entries_blank(self):
        er = episode_review
        history = [{"date": "2026-11-26", "theme": "Indigenous Lands", "adherence": {"order": "drift"}},
                   {"date": "2026-11-25", "theme": "Gear"}]  # an entry from before the heatmap
        html = er.render_adherence_heatmap(history, {"order": "kept"}, "2026-11-27", "Wild <Spaces>")
        assert html.index("11-27") < html.index("11-26") < html.index("11-25")
        assert "Wild &lt;Spaces&gt;" in html and "adh-drift" in html and "·" in html

    def test_heatmap_skips_a_stale_copy_of_today(self):
        er = episode_review
        history = [{"date": "2026-11-27", "adherence": {"order": "drift"}}]
        html = er.render_adherence_heatmap(history, {"order": "kept"}, "2026-11-27", "")
        assert html.count("11-27") == 1 and "adh-drift" not in html

    def test_heatmap_caps_at_fourteen_nights(self):
        er = episode_review
        history = [{"date": f"2026-11-{d:02d}", "adherence": {"order": "kept"}} for d in range(1, 27)]
        html = er.render_adherence_heatmap(history, {"order": "kept"}, "2026-11-27", "")
        assert html.count("<tr") == er.HEATMAP_NIGHTS + 1  # plus the header row

    def test_heatmap_empty_when_no_data(self):
        er = episode_review
        none = {k: "none" for k, _ in er.ADHERENCE_COLUMNS}
        assert er.render_adherence_heatmap([], none, "2026-11-27", "") == ""

    def test_heatmap_is_page_only(self):
        _title, content, page = episode_review.build_review(
            "2026-08-19", [], {}, "", adherence={"order": "kept"})
        assert "Plan and theme, night by night" in page
        assert "Plan and theme, night by night" not in content


class TestPlanDiagram:
    def test_one_story_pulled_late_is_one_move(self):
        aired = {"roundup": [{"title": t, "turn": turn, "merged": False}
                             for t, turn in (("A", 9), ("B", 1), ("C", 2), ("D", 3))], "beats": []}
        svg = episode_review.render_plan_diagram({"roundup": {}}, aired, None)
        assert svg.count('class="link moved"') == 1 and svg.count('class="link ok"') == 3


    AIRED = {"roundup": [{"title": "[CBC] Wildfire <update>", "turn": 0, "merged": False},
                         {"title": "[Tribune] Broadband & towers", "turn": 4, "merged": False},
                         {"title": "[Observer] Broadband too", "turn": 3, "merged": True},
                         {"title": "[CBC] Clinic hours", "turn": 2, "merged": False},
                         {"title": "[CBC] Mill closes", "turn": None, "merged": False}],
             "beats": [True, False]}
    PLAN = {"roundup": {"stories": [{"bridge_to_next": "fire to towers"},
                                    {"bridge_to_next": "clean pivot"},
                                    {"bridge_to_next": "clean pivot"},
                                    {"bridge_to_next": "handoff"}]},
            "deep_dive": {"beats": [{}, {}]}}

    def test_diagram_escapes_and_draws_one_chip_per_lead(self):
        svg = episode_review.render_plan_diagram(self.PLAN, self.AIRED, None)
        assert "<update>" not in svg and "Wildfire &lt;update&gt;" in svg
        assert "Broadband too" not in svg
        assert svg.count('class="chip') == 2 * 4

    def test_diagram_marks_unaired_and_reordered(self):
        svg = episode_review.render_plan_diagram(self.PLAN, self.AIRED, None)
        assert svg.count('class="link miss"') == 1
        # Broadband and Clinic swapped: one of them moved, not both.
        assert svg.count('class="link moved"') == 1
        assert svg.count('class="link ok"') == 2

    def test_diagram_marks_the_named_bridge(self):
        svg = episode_review.render_plan_diagram(self.PLAN, self.AIRED, None)
        assert svg.count('class="bridge') == 1

    def test_diagram_beats_fall_back_to_counted(self):
        svg = episode_review.render_plan_diagram(self.PLAN, self.AIRED, None)
        assert svg.count('class="pip aired"') == 1 and svg.count('class="pip dropped"') == 1
        assert "Question" not in svg

    def test_diagram_uses_fidelity_when_present(self):
        fid = {"beats": [{"beat": 1, "status": "changed", "note": ""},
                         {"beat": 2, "status": "aired", "note": ""}],
               "question": "asked", "stances": "blurred", "landing": "aired",
               "roundup": {"bridges": "used"}}
        svg = episode_review.render_plan_diagram(self.PLAN, self.AIRED, fid)
        assert 'class="pip changed"' in svg and "Stances" in svg
        assert 'class="bridge adh-kept"' in svg

    def test_diagram_empty_for_old_nights(self):
        assert episode_review.render_plan_diagram(self.PLAN, None, None) == ""
        assert episode_review.render_plan_diagram(None, self.AIRED, None) == ""
        assert episode_review.render_plan_diagram(self.PLAN, {"roundup": [], "beats": []}, None) == ""

    def test_load_storyboard_aired_reads_citations(self, monkeypatch, tmp_path):
        monkeypatch.setattr(episode_review, "CITATIONS_GLOB", str(tmp_path / "citations_{date}_*.json"))
        (tmp_path / "citations_2026-11-27_x.json").write_text(json.dumps({"storyboard_aired": self.AIRED}))
        assert episode_review.load_storyboard_aired("2026-11-27") == self.AIRED


class TestStoryboardSummary:
    """2026-12-31: the page scored the storyboard 9/9 in order and "loosely kept" while 14 of
    its 16 links were clean pivots and three planned stories never aired. One summary now
    says what the plan was, what reached air, and how the roundup led into the deep dive."""

    @staticmethod
    def night(turns, bridges, **roundup):
        """A plan of len(turns) stories: story k is n=k+1, titled "[Outlet] Story k+1"."""
        plan = {"roundup": {"stories": [{"n": i + 1, "merge_with": [], "bridge_to_next": b}
                                        for i, b in enumerate([*bridges, "handoff"])], **roundup},
                "deep_dive": {"beats": [{}, {}]}}
        aired = {"roundup": [{"title": f"[Outlet] Story {i + 1}", "turn": t, "merged": False}
                             for i, t in enumerate(turns)], "beats": [True, True]}
        return plan, aired

    @staticmethod
    def text(html):
        import html as h
        return re.sub(r"\s+", " ", h.unescape(re.sub(r"<[^>]+>", " ", html))).strip()

    def render(self, plan, aired, facts=None, fidelity=None, **kw):
        return self.text(episode_review.render_storyboard_summary(plan, aired, facts or {}, fidelity, **kw))

    def test_a_list_of_pivots_is_called_a_list(self):
        plan, aired = self.night([0, 1, 2, 3, 4, 5], ["clean pivot"] * 4 + ["both about water"])
        out = self.render(plan, aired)
        assert "The plan was mostly a list of separate stories" in out
        assert "1 of 5 links names something the two stories share; the other 4 are clean pivots" in out

    def test_a_linked_plan_is_called_linked(self):
        plan, aired = self.night([0, 1, 2, 3], ["a", "b", "clean pivot"])
        assert "The plan linked most of its stories" in self.render(plan, aired)

    def test_one_pivot_reads_as_one(self):
        plan, aired = self.night([0, 1, 2], ["a", "clean pivot"])
        assert "1 of 2 links names something the two stories share; the other is a clean pivot." in self.render(plan, aired)

    def test_a_partly_linked_plan(self):
        plan, aired = self.night([0, 1, 2, 3], ["a", "clean pivot", "clean pivot"])
        assert "The plan linked some of its stories" in self.render(plan, aired)

    def test_a_link_to_a_story_that_never_aired_is_not_heard(self):
        plan, aired = self.night([0, None, 2, 3], ["a", "clean pivot", "c"])
        out = self.render(plan, aired)
        assert "both stories aired back to back for 1 of the 2 named" in out

    def test_stories_left_out_are_named(self):
        plan, aired = self.night([0, None, 2, None], ["clean pivot"] * 3)
        out = self.render(plan, aired)
        assert "the script left out 2 of its 4 stories" in out
        assert "“Story 2”" in out and "“Story 4”" in out and "[Outlet]" not in out
        assert "The 2 that aired kept the plan's order" in out

    def test_a_moved_story_is_named(self):
        plan, aired = self.night([9, 1, 2, 3], ["clean pivot"] * 3)
        out = self.render(plan, aired)
        assert "All 4 planned stories aired" in out
        assert "1 came up out of the plan's order: “Story 1”" in out
        assert "the script moved 1 of its 4 stories" in out

    def test_a_kept_plan_says_so(self):
        plan, aired = self.night([0, 1, 2], ["a", "b"])
        assert "and the script aired all 3 stories in order" in self.render(plan, aired)

    def test_a_folded_report_rides_with_its_lead(self):
        plan, aired = self.night([0, 1], ["a"])
        aired["roundup"].insert(1, {"title": "[Two] Same thing", "turn": None, "merged": True})
        out = self.render(plan, aired)
        assert "aired all 2 stories in order" in out and "Same thing" not in out

    def test_the_lead_in_closed_the_roundup(self):
        plan, aired = self.night([0, 1, 2], ["a", "b"], closes_on=3)
        assert ("The roundup closed on “Story 3”, the story the plan chose to lead into it"
                in self.render(plan, aired))

    def test_the_lead_in_aired_early(self):
        plan, aired = self.night([0, 1, 2, 3], ["a", "b", "c"], closes_on=2)
        assert ("The plan chose “Story 2” to lead into it, but 2 stories followed it "
                "and the roundup closed on “Story 4”") in self.render(plan, aired)

    def test_the_lead_in_never_aired(self):
        plan, aired = self.night([0, 1, None], ["a", "b"], closes_on=3)
        assert ("The plan chose “Story 3” to lead into it, but that story never aired; "
                "the roundup closed on “Story 2”") in self.render(plan, aired)

    def test_a_folded_lead_in_counts_as_its_story(self):
        plan, aired = self.night([0, 1], ["a"], closes_on=7)
        plan["roundup"]["stories"][1]["merge_with"] = [7]
        aired["roundup"].append({"title": "[Two] Same thing", "turn": None, "merged": True})
        assert "The roundup closed on “Story 2”, the story the plan chose" in self.render(plan, aired)

    def test_a_plan_from_before_the_lead_in_rule(self):
        plan, aired = self.night([0, 1, 2], ["a", "b"])
        assert ("The roundup closed on “Story 3”. This plan doesn't say which story should lead into it"
                in self.render(plan, aired))

    def test_where_the_deep_dive_opens(self):
        plan, aired = self.night([0, 1], ["a"])
        facts = episode_review.scan_log(
            "🍁 Deep dive opens on: [APTN News] In the line (of) wildfire (Canada); "
            "2 Canadian or local source(s) in the material")
        assert facts["deep_dive_opener"] == ["[APTN News] In the line (of) wildfire", "Canada", 2]
        assert "Planned to open on “In the line (of) wildfire” (Canada)" in self.render(plan, aired, facts)
        assert "Planned to open" not in self.render(plan, aired)

    def test_the_beats_and_the_models_reading(self):
        plan, aired = self.night([0, 1], ["a"])
        fid = {"verdict": "loosely kept", "summary": "adds a <dog> story",
               "beats": [{"beat": 1, "status": "aired"}, {"beat": 2, "status": "changed"}],
               "question": "asked", "stances": "held", "cariboo_beat": "changed", "landing": "dropped"}
        out = self.render(plan, aired, fidelity=fid)
        assert "2 of 2 planned beats reached the script" in out
        assert ("A model's reading, loosely kept: 1 beat as planned, 1 changed; question asked, "
                "stances held, Cariboo beat changed, landing dropped") in out
        assert "dog" not in out  # its prose can be wrong about the roundup; the counts are not
        assert "model" not in self.render(plan, aired)

    def test_a_fallback_is_the_first_thing_said(self):
        facts = {"degradations": [["script/curate", "x"],
                                  ["script/storyboard", "no storyboard; the script was <written> unplanned"]]}
        out = episode_review.render_storyboard_summary(None, None, facts, None)
        assert "There was no storyboard" in out and "&lt;written&gt;" in out

    def test_a_rejected_order(self):
        plan, _ = self.night([0, 1], ["a"])
        facts = {"degradations": [["script/storyboard", "roundup order not applied: a local story moved"]],
                 "storyboard_flow": [9, 12, 1, 1, 2, 2]}
        out = self.render(plan, None, facts)
        assert "The storyboard's roundup order was not used" in out and "a local story moved" in out
        assert "2 of 2 planned beats reached the script" in out  # the flow line still counted them

    def test_a_partial_fallback_is_shown_beside_what_aired(self):
        plan, aired = self.night([0, 1], ["a"])
        out = self.render(plan, aired, {"degradations": [["script/storyboard", "deep dive plan has 1 beat(s)"]]})
        assert "Fell back: deep dive plan has 1 beat(s)." in out and "all 2 stories in order" in out

    def test_an_older_night_without_airing_data(self):
        plan, _ = self.night([0, 1], ["a"])
        out = self.render(plan, None, {"storyboard_flow": [9, 12, 1, 1, 1, 2]})
        assert "1 of 1 links names" in out and "not recorded" in out
        assert "1 of 2 planned beats reached the script" in out

    def test_nothing_to_say(self):
        assert episode_review.render_storyboard_summary(None, None, {}, None) == ""
        assert episode_review.render_storyboard_summary({"roundup": {"stories": []}}, None, {}, None) == ""

    def test_everything_third_party_is_escaped(self):
        plan, aired = self.night([0, None], ["a"])
        aired["roundup"][1]["title"] = "[X] <script>alert(1)</script>"
        assert "<script>" not in episode_review.render_storyboard_summary(plan, aired, {}, None)

    def test_it_leads_the_page_and_the_article(self, monkeypatch):
        plan, aired = self.night([0, None, 2], ["a", "clean pivot"])
        monkeypatch.setattr(episode_review, "load_storyboard", lambda d: plan)
        monkeypatch.setattr(episode_review, "load_storyboard_aired", lambda d: aired)
        monkeypatch.setattr(episode_review, "load_research", lambda d: [])
        _, content, page = episode_review.build_review(
            "2026-12-31", [], {}, "<p>Narrative.</p>", adherence={"order": "kept"},
            fidelity=TestStoryboardFidelity.JUDGED)
        assert "The storyboard in short" in content and "The storyboard in short" in page
        assert "#storyboard" in page and "#storyboard" not in content  # the feed copy has no such anchor
        # The detail sits together below it, in one place.
        order = [page.index(h) for h in ("The storyboard in short", "This week's rotation",
                                         "What happened", 'id="storyboard"', "Plan vs. aired", "The plan</h2>",
                                         "Did the script keep to the plan?", "Plan and theme, night by night")]
        assert order == sorted(order)

    def test_it_is_never_a_signal(self):
        assert not any("summary" in k or "opener" in k for k in episode_review.run_signals(
            {"deep_dive_opener": ["x", "outside Canada", 0], "storyboard_flow": [9, 12, 0, 17, 5, 5]}))


class TestLookupCounts:
    """The research list says how many paid lookups it covers, and what the run didn't pay for."""

    ROWS = [{"kind": "agent-search", "query": "mill closure", "pass": "deep"},
            {"kind": "question", "query": "How many jobs?"}]

    def test_reused_lookups_are_read_and_shown(self):
        facts = episode_review.scan_log("💰 Lookups reused, not paid for: brave-answers 2, kagi-extract 8")
        assert facts["lookups_reused"] == "brave-answers 2, kagi-extract 8"
        html = episode_review.render_research(self.ROWS, facts)
        assert "Not paid for" in html and "Brave Answers 2, Kagi Extract 8" in html
        assert "Not paid for" not in episode_review.render_research(self.ROWS, {})

    def test_reused_lookups_show_on_a_night_with_no_paid_ones(self):
        assert "Kagi Extract 3" in episode_review.render_research([], {"lookups_reused": "kagi-extract 3"})

    def test_calls_missing_from_the_list_are_counted(self):
        facts = {"calls_by_service": {"brave-search": 13, "brave-answers": 1}}
        html = episode_review.render_research(self.ROWS, facts)
        assert "<strong>Brave Search</strong> (13 calls, 1 listed)" in html
        assert "12 are not in the run's lookup log" in html
        assert "<strong>Brave Answers</strong> (1)" in html

    def test_a_service_with_calls_and_no_rows_is_still_shown(self):
        html = episode_review.render_research([], {"calls_by_service": {"kagi-extract": 2}})
        assert "<strong>Kagi Extract</strong> (2 calls, 0 listed)" in html

    def test_a_stand_in_search_for_an_unreadable_page_is_listed(self):
        html = episode_review.render_research(
            [{"kind": "page-search", "query": "https://x.test/a", "story": "Lost page", "result": "nothing longer"}])
        assert "<strong>Brave Search</strong> (1)" in html
        assert "https://x.test/a" in html and "stand-in for a thin page" in html


class TestOpenAIBalance:
    def _ledger(self, tmp_path, spend=None):
        p = tmp_path / "openai_balance.json"
        p.write_text(json.dumps({"start_usd": 9.99, "start_date": "2026-12-11", "spend": spend or {}}))
        return p

    def test_no_ledger_is_silent(self, tmp_path):
        assert episode_review.openai_balance("2026-12-11", {}, tmp_path / "none.json") is None

    def test_records_spend_and_counts_episodes_left(self, tmp_path):
        p = self._ledger(tmp_path, {"2026-12-11": 0.5})
        out = episode_review.openai_balance(
            "2026-12-12", {"spend_by_service": {"openai-tts": 0.5}}, p)
        assert out == [8.99, 17]
        assert json.loads(p.read_text())["spend"]["2026-12-12"] == 0.5

    def test_failed_render_is_not_a_free_episode(self, tmp_path):
        p = self._ledger(tmp_path, {"2026-12-11": 0.5})
        out = episode_review.openai_balance("2026-12-12", {"spend_by_service": {"anthropic": 0.2}}, p)
        assert out == [9.49, 18]
        assert "2026-12-12" not in json.loads(p.read_text())["spend"]

    def test_low_balance_raises_the_signal(self):
        sig = episode_review.run_signals({"openai_balance": [1.2, 2]})
        assert "openai-balance-low" in sig
        assert "openai-balance-low" not in episode_review.run_signals({"openai_balance": [8.0, 16]})

    def test_tile_on_the_report(self):
        tiles = episode_review.kpi_tiles({"openai_balance": [9.68, 31]}, [])
        assert ("OpenAI credit left", "~31 episodes", "$9.68 estimated") in tiles


class TestPublishedItemHygiene:
    """The review item's stats table showed a stray `}` in API calls, and the
    in-progress "running this review" row reached the published item."""

    @staticmethod
    def _cell(facts):
        html = episode_review.render_numbers_table(facts)
        return re.search(r"<td>API calls</td><td>(.*?)</td>", html).group(1)

    @pytest.mark.parametrize("spend, expected", [
        (["100", "{'claude': 2, 'brave-search': 3}"], "5 total: brave-search 3 · claude 2"),
        (["100", "{'claude': 2}}"], "2 total: claude 2"),   # stray brace from log masking
        (["100", "{}"], "0"),                                # zero count
        (["100", ""], "0"),
    ])
    def test_api_calls_cell_has_no_brace(self, spend, expected):
        cell = self._cell({"spend": spend})
        assert cell == expected and "}" not in cell

    def test_missing_count_renders_zero(self):
        cell = self._cell({"articles_loaded": 12})
        assert cell == "0"

    def test_finalized_item_never_carries_the_running_row(self, monkeypatch):
        monkeypatch.setenv("GITHUB_RUN_ID", "42")
        runs = episode_review.summarize_runs([
            {"id": 41, "event": "workflow_dispatch", "created_at": "2026-09-23T08:05:05Z",
             "status": "completed", "conclusion": "success"},
            {"id": 42, "event": "schedule", "created_at": "2026-09-23T11:40:00Z",
             "status": "in_progress", "conclusion": None},
        ])
        assert runs[1]["status"] == "running this review"  # the live view keeps it
        _, content, page = episode_review.build_review(
            "2026-09-23", runs, {"spend": ["1", "{'claude': 1}"]}, "")
        for html in (content, page):
            assert "running this review" not in html
            assert "this review's own run" not in html
            assert "<td>API calls</td><td>1 total: claude 1</td>" in html


class TestBilledCost:
    """The billed-cost feed (API-cost-manager) reads per-service cost and calls off the index."""

    LOG = ('💰 Spend by service: {"input_tokens": 10, "calls": {"claude": 2, "brave-search": 3}, '
           '"usd": {"anthropic": 0.5, "brave-search": 0.015}}\n')

    def test_metrics_keep_cost_by_service(self, tmp_path, monkeypatch):
        monkeypatch.setattr(episode_review, "INDEX_FILE", tmp_path / "index.json")
        facts = episode_review.scan_log(self.LOG)
        index = episode_review.update_index("2026-10-20", "T", "<p></p>",
                                            episode_review.index_metrics(facts))
        m = index[0]["metrics"]
        assert m["cost_by_service"] == {"anthropic": 0.5, "brave-search": 0.015}
        assert m["calls_by_service"] == {"claude": 2, "brave-search": 3}
        assert m["cost_usd"] == 0.515

    CAL = {"as_of": "2026-12-13", "window_days": 28, "providers": {
        "podcast": {
            "openai": {"ratio": 1.4, "billed_usd": 1.4, "estimated_usd": 1.0, "days": 20,
                       "status": "ok", "drift": True, "applied": True},
            "all": {"ratio": 1.02, "billed_usd": 5.1, "estimated_usd": 5.0, "days": 20,
                    "status": "ok", "drift": False, "applied": True}},
        "curator": {
            "kagi<x>": {"ratio": 0.5, "billed_usd": 0.1, "estimated_usd": 0.2, "days": 9,
                        "status": "ok", "drift": True, "applied": True}}}}

    def _write(self, tmp_path, monkeypatch, cal):
        monkeypatch.setenv("CURATOR_DATA_DIR", str(tmp_path))
        if cal is not None:
            (tmp_path / "costs").mkdir()
            (tmp_path / "costs" / "calibration.json").write_text(json.dumps(cal))

    def test_cost_section_sunday_lists_drift(self, tmp_path, monkeypatch):
        from datetime import date
        self._write(tmp_path, monkeypatch, self.CAL)
        html = episode_review.cost_section(date(2026, 12, 13))
        assert "<h2>Billed vs estimated</h2>" in html
        assert "_OPENAI_STT_USD_PER_MINUTE" in html
        assert "FLAT_COST_PER_CALL" in html
        assert "kagi&lt;x&gt;" in html and "kagi<x>" not in html
        assert html.count("<li>") == 3

    def test_cost_section_weekday_is_empty(self, tmp_path, monkeypatch):
        from datetime import date
        self._write(tmp_path, monkeypatch, self.CAL)
        assert episode_review.cost_section(date(2026, 12, 14)) == ""

    def test_cost_section_missing_file_says_no_data(self, tmp_path, monkeypatch):
        from datetime import date
        self._write(tmp_path, monkeypatch, None)
        assert "No billed data yet" in episode_review.cost_section(date(2026, 12, 13))


class TestGeneratingRun:
    """2026-12-27: the episode shipped, then a late check turned its run red. The
    review read the next, green no-op run and lost the night's cost and quality."""

    @staticmethod
    def _session(jobs: dict[int, str | None]):
        class Resp:
            def __init__(self, conclusion):
                self.conclusion = conclusion

            def raise_for_status(self):
                pass

            def json(self):
                return {"jobs": [{"name": "check-episode", "conclusion": "success"},
                                 {"name": episode_review.GENERATING_JOB,
                                  "conclusion": self.conclusion}]}

        class Session:
            def get(self, url, **kwargs):
                return Resp(jobs[int(url.split("/runs/")[1].split("/")[0])])
        return Session()

    @staticmethod
    def _runs(*conclusions):
        return [{"run_id": i, "conclusion": c, "trigger": f"Rung {i} (x)", "url": f"https://x/{i}",
                 "finished": f"{i}:30 AM Pacific", "created": "x"}
                for i, c in enumerate(conclusions, 1)]

    def test_red_run_that_shipped_beats_a_green_noop(self):
        runs = self._runs("failure", "success")
        got = episode_review._generating_run(self._session({1: "failure", 2: "skipped"}), runs)
        assert got["run_id"] == 1

    def test_a_later_rung_that_generated_beats_the_failed_one(self):
        runs = self._runs("failure", "success")
        got = episode_review._generating_run(self._session({1: "failure", 2: "success"}), runs)
        assert got["run_id"] == 2

    def test_newest_failure_when_nothing_succeeded(self):
        runs = self._runs("failure", "failure", None)
        got = episode_review._generating_run(self._session({1: "failure", 2: "failure"}), runs)
        assert got["run_id"] == 2

    def test_every_run_says_whether_it_built_or_stood_down(self):
        # 2026-12-29: three green rungs, one build; the narrative counted three.
        runs = self._runs("success", "success", "success", None)
        episode_review._generating_run(
            self._session({1: "success", 2: "skipped", 3: "skipped"}), runs)
        assert [r["generated"] for r in runs] == [True, False, False, False]
        assert [r.get("stood_down") for r in runs] == [None, True, True, None]
        table = episode_review.render_run_table(runs)
        assert table.count("stood down") == 2
        labelled = episode_review.label_facts({"runs": runs})["runs"]
        assert labelled["value"] is runs
        assert "stood_down" in labelled["means"] and "by design" in labelled["means"]

    def test_a_second_real_build_is_not_called_standing_down(self):
        runs = self._runs("success", "success")
        episode_review._generating_run(self._session({1: "success", 2: "success"}), runs)
        assert runs[1] == {**runs[1], "generated": False, "stood_down": False}
        assert "stood down" not in episode_review.render_run_table(runs)

    def test_page_credits_the_run_that_made_the_episode(self):
        runs = self._runs("failure", "success")
        episode_review._generating_run(self._session({1: "failure", 2: "skipped"}), runs)
        tiles = dict((k, (v, c)) for k, v, c in
                     episode_review.kpi_tiles({"audio_minutes": 20.1}, runs))
        assert tiles["Done at"] == ("1:30 AM", "Rung 1 rung")
        # The same red run with no audio finished nothing.
        assert "Done at" not in dict((k, v) for k, v, _ in episode_review.kpi_tiles({}, runs))
