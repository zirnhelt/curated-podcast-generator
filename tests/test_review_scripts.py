"""The weekly script review must fail loudly rather than save an empty report.

From 2026-07-04 the review ran on Sonnet 5, which thinks when `thinking` is
omitted; thinking shares max_tokens with the report, and every review from
2026-07-12 to 2026-09-20 was committed as a 132-byte header with nothing under it.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import review_scripts as rs


class _FakeClient:
    def __init__(self, text, stop_reason):
        self.kwargs = {}
        self.messages = self
        self._text, self._stop = text, stop_reason

    def create(self, **kwargs):
        self.kwargs = kwargs
        blocks = [SimpleNamespace(type="thinking", thinking="")]
        if self._text:
            blocks.append(SimpleNamespace(type="text", text=self._text))
        return SimpleNamespace(content=blocks, stop_reason=self._stop)


@pytest.fixture
def review_env(monkeypatch):
    monkeypatch.setattr(rs, "find_recent_scripts", lambda days: [("podcast_script_x.txt", "RILEY: hi")])
    monkeypatch.setattr(rs, "summarize_recent_changes", lambda days: "")
    monkeypatch.setattr(rs, "build_review_prompt", lambda *a, **k: "prompt")

    def install(text, stop_reason):
        client = _FakeClient(text, stop_reason)
        monkeypatch.setattr(rs.anthropic, "Anthropic", lambda *a, **k: client, raising=False)
        return client
    return install


def test_thinking_is_off_and_the_budget_fits_a_report(review_env):
    client = review_env("## Review\nFine.", "end_turn")
    assert rs.run_review(7).startswith("## Review")
    assert client.kwargs["thinking"] == {"type": "disabled"}
    assert client.kwargs["max_tokens"] >= 16000


def test_empty_report_fails_instead_of_saving_a_header(review_env):
    review_env("", "max_tokens")
    with pytest.raises(SystemExit):
        rs.run_review(7)


def test_truncated_report_says_so(review_env):
    review_env("## Review\nPartial", "max_tokens")
    assert "truncated" in rs.run_review(7)


def test_sonnet_5_5_gets_between_tools_not_disabled(review_env, monkeypatch):
    """Sonnet 5.5 answers thinking={"type": "disabled"} with a 400."""
    monkeypatch.setattr(rs, "REVIEW_MODEL", "claude-sonnet-5-5")
    client = review_env("## Review\nFine.", "end_turn")
    rs.run_review(7)
    assert client.kwargs["model"] == "claude-sonnet-5-5"
    assert client.kwargs["thinking"] == {"type": "between_tools"}


# ── The reader's own episode verdicts, by polish arm ──────────────────────────
#
# review.html's "How was the episode?" card saves rating 'episode' rows into the feed repo's
# feedback files. The polish never changes which stories air, so the story-choice ratings cannot
# grade the writing; this table can, once each episode's polish outcome is on record.

import json
from datetime import date

import requests


def _resp(status=200, body=None):
    return SimpleNamespace(
        status_code=status, json=lambda: body,
        raise_for_status=lambda: (_ for _ in ()).throw(requests.HTTPError(str(status))) if status >= 400 else None)


def _article_row():
    return {"url": "https://x.test/a", "rating": "good"}


def _episode(when, verdict, reasons=(), rated="2026-10-14T10:00:00Z"):
    return {"rating": "episode", "episode_date": when, "episode_verdict": verdict,
            "episode_reasons": list(reasons), "rated_at": rated}


TODAY = date(2026, 10, 20)


class TestFetchEpisodeVerdicts:
    def _get(self, files, calls=None):
        def get(url, headers=None, timeout=None):
            day = url.rsplit("/", 1)[1].removesuffix(".json")
            if calls is not None:
                calls.append(day)
            if day in files:
                return files[day] if isinstance(files[day], SimpleNamespace) else _resp(200, {"ratings": files[day]})
            return _resp(404)
        return get

    def test_reads_episode_rows_only_and_skips_days_without_a_file(self):
        files = {
            "2026-10-19": [_episode("2026-10-18", "keep", ["Writing"]),
                           {"url": "https://x.test/a", "rating": "good"},       # an article row
                           {"rating": "episode", "episode_date": "2026-10-17", "episode_verdict": "great"},  # bad value
                           "not a dict"],
        }
        verdicts, problem = rs.fetch_episode_verdicts(TODAY, get=self._get(files))
        assert problem is None
        assert list(verdicts) == ["2026-10-18"]

    def test_the_latest_answer_for_an_episode_wins_across_files(self):
        files = {"2026-10-19": [_episode("2026-10-18", "keep", rated="2026-10-19T08:00:00Z")],
                 "2026-10-20": [_episode("2026-10-18", "meh", rated="2026-10-20T08:00:00Z")]}
        verdicts, _ = rs.fetch_episode_verdicts(TODAY, get=self._get(files))
        assert verdicts["2026-10-18"]["episode_verdict"] == "meh"
        # And the other way round: an older file read later must not overwrite a newer answer.
        files = {"2026-10-19": [_episode("2026-10-18", "meh", rated="2026-10-19T08:00:00Z")],
                 "2026-10-20": [_episode("2026-10-18", "skip", rated="2026-10-20T08:00:00Z")],
                 "2026-10-18": [_episode("2026-10-18", "keep", rated="2026-10-18T20:00:00Z")]}
        verdicts, _ = rs.fetch_episode_verdicts(TODAY, get=self._get(files))
        assert verdicts["2026-10-18"]["episode_verdict"] == "skip"

    def test_reads_the_window_and_no_further(self):
        calls = []
        rs.fetch_episode_verdicts(TODAY, days=3, get=self._get({}, calls))
        assert calls == ["2026-10-20", "2026-10-19", "2026-10-18", "2026-10-17"]

    def test_a_failed_read_is_counted_and_does_not_discard_the_other_days(self):
        files = {"2026-10-20": [_episode("2026-10-19", "keep")], "2026-10-19": _resp(403),
                 "2026-10-15": [_episode("2026-10-14", "meh")]}
        verdicts, problem = rs.fetch_episode_verdicts(TODAY, get=self._get(files))
        assert sorted(verdicts) == ["2026-10-14", "2026-10-19"]
        assert problem.startswith("1 of 29 reads failed") and "HTTPError" in problem and "2026-10-19" in problem

    def test_no_file_in_the_whole_window_is_a_problem_not_a_quiet_fortnight(self):
        """The reader reviews articles most days, so 29 straight 404s mean the repo, the path or
        the token changed, not that nobody rated."""
        verdicts, problem = rs.fetch_episode_verdicts(TODAY, get=self._get({}))
        assert verdicts == {} and "no feedback file found in the last 29 days" in problem

    def test_files_with_no_episode_rows_are_not_a_problem(self):
        _, problem = rs.fetch_episode_verdicts(TODAY, get=self._get({"2026-10-20": [_article_row()]}))
        assert problem is None

    def test_a_tie_goes_to_the_newer_file(self):
        """Files are read newest first; with equal (or missing) timestamps the newer file's row stays."""
        files = {"2026-10-20": [_episode("2026-10-18", "skip", rated="")],
                 "2026-10-19": [_episode("2026-10-18", "keep", rated="")]}
        verdicts, _ = rs.fetch_episode_verdicts(TODAY, get=self._get(files))
        assert verdicts["2026-10-18"]["episode_verdict"] == "skip"

    def test_a_network_error_is_a_problem_not_a_crash(self):
        def get(*a, **k):
            raise requests.ConnectionError("down")
        verdicts, problem = rs.fetch_episode_verdicts(TODAY, get=get)
        assert verdicts == {} and "29 of 29 reads failed" in problem and "ConnectionError" in problem

    def test_a_malformed_file_is_a_problem_not_a_crash(self):
        files = {"2026-10-20": SimpleNamespace(status_code=200, raise_for_status=lambda: None,
                                               json=lambda: (_ for _ in ()).throw(ValueError("bad json")))}
        _, problem = rs.fetch_episode_verdicts(TODAY, get=self._get(files))
        assert "ValueError" in problem

    def test_sends_the_token_when_there_is_one(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "tok")
        monkeypatch.delenv("GH_TOKEN", raising=False)
        seen = {}

        def get(url, headers=None, timeout=None):
            seen.update(headers)
            return _resp(404)
        rs.fetch_episode_verdicts(TODAY, days=0, get=get)
        assert seen["Authorization"] == "Bearer tok"


MODELS = {
    "2026-10-15": {"review": "claude-sonnet-5-5", "polish": "batch"},
    "2026-10-16": {"review": "claude-sonnet-5-5", "polish": "original"},
    "2026-10-17": {"review": "claude-sonnet-5-5", "polish": "original"},
    "2026-10-18": {"review": "claude-haiku-5-5", "polish": "realtime"},
    "2026-10-12": {"review": "claude-sonnet-5-5"},     # before the outcome was logged
}


class TestVerdictTable:
    def _table(self, verdicts, models=MODELS, **kw):
        return rs.verdict_table(verdicts, models, TODAY, **kw)

    def test_groups_by_review_model_and_polish_outcome(self):
        verdicts = {
            "2026-10-15": _episode("2026-10-15", "keep", ["Writing", "Stories"]),
            "2026-10-16": _episode("2026-10-16", "skip", ["Writing"]),
            "2026-10-17": _episode("2026-10-17", "meh", ["Writing", "Repetitive"]),
            "2026-10-18": _episode("2026-10-18", "keep"),
        }
        out = self._table(verdicts)
        assert "| claude-sonnet-5-5 | batch | 1 | 1 | 1 | 0 | 0 | 100% | Writing ×1, Stories ×1 |" in out
        assert "| claude-haiku-5-5 | realtime | 1 | 1 | 1 | 0 | 0 | 100% | — |" in out
        # Two `original` episodes, one meh and one skip: the keep rate is 0%, reasons are tallied.
        assert "| claude-sonnet-5-5 | original | 2 | 2 | 0 | 1 | 1 | 0% | Writing ×2, Repetitive ×1 |" in out

    def test_an_episode_without_a_logged_outcome_is_its_own_row(self):
        out = self._table({"2026-10-12": _episode("2026-10-12", "keep")})
        assert "| claude-sonnet-5-5 | not recorded | 1 | 1 | 1 | 0 | 0 | 100% | — |" in out

    def test_unrated_episodes_count_and_unmatched_verdicts_are_named(self):
        out = self._table({"2026-10-15": _episode("2026-10-15", "keep"),
                           "2026-09-01": _episode("2026-09-01", "meh")})
        assert "Rated 1 of 5 episodes with citations in the window." in out
        assert "2026-09-01" in out.split("not in the table")[1].splitlines()[0]
        # An arm with nothing rated still appears, so a missing rating is visible.
        assert "| claude-sonnet-5-5 | original | 2 | 0 | 0 | 0 | 0 | — | — |" in out

    def test_arms_are_ordered_batch_realtime_skipped_original_then_unrecorded(self):
        verdicts = {d: _episode(d, "keep") for d in MODELS}
        rows = [l.split("|")[2].strip() for l in self._table(verdicts).splitlines()
                if l.startswith("| claude-")]
        assert rows == ["batch", "realtime", "original", "not recorded"]

    def test_no_verdicts_says_so_and_where_to_rate(self):
        out = self._table({})
        assert "No episode verdicts in the last 28 days" in out and "review.html" in out
        assert "|" not in out

    def test_a_partial_read_says_it_is_partial(self):
        out = self._table({"2026-10-15": _episode("2026-10-15", "keep")}, problem="HTTPError reading feedback/2026-10-10.json")
        assert "could not be read in full" in out and "partial" in out

    def test_the_small_sample_caveat_matches_the_arithmetic(self):
        """Two-sided Fisher exact, keeps out of n rated in each arm."""
        from math import comb

        def fisher(a, b, n):
            k, total = a + b, 2 * n

            def p(x):
                return comb(n, x) * comb(n, k - x) / comb(total, k)
            return sum(p(x) for x in range(max(0, k - n), min(n, k) + 1) if p(x) <= p(a) + 1e-12)
        # "at 7 rated per arm ... 1 against 6, or 2 against 7" shows; one fewer does not
        assert fisher(1, 6, 7) < 0.05 and fisher(2, 7, 7) < 0.05
        assert fisher(1, 5, 7) >= 0.05 and fisher(2, 6, 7) >= 0.05
        # "at 14 per arm ... 6 against 12 is p = 0.046, 7 against 11 is not"
        assert round(fisher(6, 12, 14), 3) == 0.046 and fisher(7, 11, 14) > 0.2
        out = self._table({"2026-10-15": _episode("2026-10-15", "keep")})
        assert "at 7 rated per arm only about a 5-keep gap shows (1 against 6, or 2 against 7)" in out
        assert "6 against 12 is p = 0.046, 7 against 11 is not" in out
        assert "Count the Rated column, not Episodes" in out

    def test_the_keep_rate_is_of_rated_episodes_not_of_all_episodes(self):
        """Two original-arm episodes, one rated keep: 100%, not 50%."""
        out = self._table({"2026-10-16": _episode("2026-10-16", "keep")})
        assert "| claude-sonnet-5-5 | original | 2 | 1 | 1 | 0 | 0 | 100% | — |" in out

    def test_every_ticked_reason_is_shown_not_just_the_top_three(self):
        """The caption asks for Writing against Stories; a top-three cut can hide one of them."""
        reasons = ["Too long", "Repetitive", "Hosts", "Writing", "Stories"]
        verdicts = {d: _episode(d, "meh", reasons) for d in ("2026-10-16", "2026-10-17")}
        row = next(l for l in self._table(verdicts).splitlines() if "| original |" in l)
        assert "Writing ×2" in row and "Stories ×2" in row

    def test_a_window_with_more_than_one_script_model_says_the_rows_may_mix_writers(self):
        mixed = {d: {**m, "script": "claude-haiku-5-5"} for d, m in MODELS.items()}
        mixed["2026-10-14"] = {"review": "claude-sonnet-5-5", "polish": "batch", "script": "claude-sonnet-5"}
        out = self._table({"2026-10-15": _episode("2026-10-15", "keep")}, models=mixed)
        assert "More than one script model in this window (claude-haiku-5-5, claude-sonnet-5)" in out
        assert "More than one script model" not in self._table({"2026-10-15": _episode("2026-10-15", "keep")})


class TestLoadEpisodeModels:
    def test_reads_models_from_the_citations_in_the_window(self, tmp_path, monkeypatch):
        def write(name, when, models):
            (tmp_path / name).write_text(json.dumps({"episode": {"date": when, "models": models}}))
        write("citations_2026-10-19_x.json", "2026-10-19", {"review": "m", "polish": "batch"})
        write("citations_2026-08-01_old.json", "2026-08-01", {"review": "m"})          # outside the window
        (tmp_path / "citations_2026-10-18_bad.json").write_text("{not json")             # skipped, not fatal
        monkeypatch.setattr(rs, "SCRIPTS_DIR", tmp_path)

        assert rs.load_episode_models(TODAY) == {"2026-10-19": {"review": "m", "polish": "batch"}}

    def test_the_window_includes_its_first_day_and_excludes_the_one_before(self, tmp_path, monkeypatch):
        for when in ("2026-09-21", "2026-09-22"):          # TODAY (2026-10-20) minus 28 days is 09-22
            (tmp_path / f"citations_{when}_x.json").write_text(json.dumps({"episode": {"date": when, "models": {"review": "m"}}}))
        monkeypatch.setattr(rs, "SCRIPTS_DIR", tmp_path)
        assert list(rs.load_episode_models(TODAY)) == ["2026-09-22"]


class TestBuildVerdictSection:
    def test_a_failure_becomes_a_line_not_an_exception(self, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("x")
        monkeypatch.setattr(rs, "fetch_episode_verdicts", boom)
        out = rs.build_verdict_section(TODAY)
        assert "could not be built (RuntimeError)" in out

    def test_main_keeps_the_table_out_of_the_public_report(self, tmp_path, monkeypatch, capsys):
        """The table is the producer's ratings: it goes to curator-data, never to reviews/,
        the public issue or the public Actions log."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("CURATOR_DATA_DIR", str(tmp_path / "_data"))
        (tmp_path / "_data").mkdir()
        monkeypatch.setattr(rs, "fetch_verdicts_safely", lambda today: ({}, None))
        monkeypatch.setattr(rs, "run_review", lambda days, notes: "MODEL REPORT")
        monkeypatch.setattr(rs, "build_verdict_section",
                            lambda today, fetched: "## Listener verdicts by polish arm\n\nTABLE\n")
        monkeypatch.setattr(sys, "argv", ["review_scripts.py", "--output", "both"])
        rs.main()
        public = next((tmp_path / "reviews").glob("review_*.md")).read_text()
        private = next((tmp_path / "_data" / "reviews").glob("verdicts_*.md")).read_text()
        assert "MODEL REPORT" in public and "TABLE" not in public
        assert "TABLE" in private and "MODEL REPORT" not in private
        assert "TABLE" not in capsys.readouterr().out


def _commented(when, verdict, segments=None, note=None, reasons=()):
    row = _episode(when, verdict, reasons)
    if segments is not None:
        row["episode_segments"] = segments
    if note is not None:
        row["episode_note"] = note
    return row


class TestEpisodeCommentary:
    def test_segment_thumbs_are_tallied_in_airing_order(self):
        verdicts = {
            "2026-10-15": _commented("2026-10-15", "keep", {"roundup": "up", "deep_dive": "down"}),
            "2026-10-16": _commented("2026-10-16", "meh", {"deep_dive": "down", "bogus": "up"}),
        }
        out = rs.verdict_table(verdicts, MODELS, TODAY)
        assert "| Cold open | 0 | 0 |\n| News roundup | 1 | 0 |\n| Deep dive | 0 | 2 |" in out

    def test_verdicts_from_before_the_segments_add_no_segment_table(self):
        out = rs.verdict_table({"2026-10-15": _episode("2026-10-15", "keep")}, MODELS, TODAY)
        assert "| Segment |" not in out and "Your notes" not in out

    def test_notes_are_listed_newest_first_with_their_thumbs(self):
        verdicts = {
            "2026-10-15": _commented("2026-10-15", "keep", note="Loved the  mill\nstory."),
            "2026-10-17": _commented("2026-10-17", "skip", {"deep_dive": "down"}, "Deep dive dragged."),
        }
        out = rs.verdict_table(verdicts, MODELS, TODAY)
        assert out.index("2026-10-17") < out.index("2026-10-15**")
        assert "- **2026-10-17** (skip; Deep dive 👎): “Deep dive dragged.”" in out
        assert "“Loved the mill story.”" in out          # whitespace collapsed

    def test_the_prompt_block_covers_the_review_window_only(self):
        verdicts = {
            "2026-10-10": _commented("2026-10-10", "keep", note="old"),
            "2026-10-18": _commented("2026-10-18", "meh", {"roundup": "up"}, "Too many election stories.",
                                     ["Repetitive"]),
        }
        block = rs.listener_notes_block(verdicts, TODAY, days=7)
        assert "2026-10-10" not in block
        assert ('- 2026-10-18: verdict: meh; segments: News roundup 👍; reasons: Repetitive; '
                'note: "Too many election stories."') in block

    def test_no_verdicts_in_the_window_adds_nothing_to_the_prompt(self):
        assert rs.listener_notes_block({}, TODAY, days=7) == ""

    def test_a_long_note_is_capped(self):
        row = _commented("2026-10-18", "keep", note="q" * 5000)
        block = rs.listener_notes_block({"2026-10-18": row}, TODAY, days=7)
        assert "q" * rs.EPISODE_NOTE_MAX + "\"" in block

    def test_main_reads_the_verdicts_once_and_hands_them_to_both(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("CURATOR_DATA_DIR", str(tmp_path / "_data"))
        (tmp_path / "_data").mkdir()
        reads = []
        # main() reads the real clock: a pinned date aged out of the 7-day window on 2026-10-26.
        yesterday = (rs.datetime.utcnow().date() - rs.timedelta(days=1)).isoformat()
        verdicts = {yesterday: _commented(yesterday, "skip", note="Wrong mayor named.")}
        monkeypatch.setattr(rs, "fetch_verdicts_safely", lambda today: reads.append(today) or (verdicts, None))
        seen = {}
        monkeypatch.setattr(rs, "run_review", lambda days, notes: seen.setdefault("notes", notes) and "REPORT")
        monkeypatch.setattr(rs, "load_episode_models", lambda today: {})
        monkeypatch.setattr(sys, "argv", ["review_scripts.py", "--output", "file"])
        rs.main()
        assert len(reads) == 1
        assert "Wrong mayor named." in seen["notes"]
        private = next((tmp_path / "_data" / "reviews").glob("verdicts_*.md")).read_text()
        assert "“Wrong mayor named.”" in private

    def test_a_note_the_model_quotes_is_scrubbed_from_the_public_report(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("CURATOR_DATA_DIR", str(tmp_path / "_data"))
        (tmp_path / "_data").mkdir()
        yesterday = (rs.datetime.utcnow().date() - rs.timedelta(days=1)).isoformat()
        verdicts = {yesterday: _commented(yesterday, "skip", note="Wrong  mayor\nnamed.")}
        monkeypatch.setattr(rs, "fetch_verdicts_safely", lambda today: (verdicts, None))
        monkeypatch.setattr(rs, "run_review", lambda days, notes: 'They said "Wrong mayor named." twice.')
        monkeypatch.setattr(rs, "load_episode_models", lambda today: {})
        monkeypatch.setattr(sys, "argv", ["review_scripts.py", "--output", "both"])
        rs.main()
        public = next((tmp_path / "reviews").glob("review_*.md")).read_text()
        assert "Wrong mayor named" not in public
        assert "Wrong mayor named" not in capsys.readouterr().out

    def test_the_prompt_tells_the_reviewer_the_report_is_public(self):
        block = rs.listener_notes_block({"2026-10-18": _commented("2026-10-18", "keep", note="n")},
                                        TODAY, days=7)
        assert "published" in block and "never quote" in block.lower()

    def test_a_failed_read_still_lets_the_review_run(self, monkeypatch):
        def boom(today):
            raise RuntimeError("x")
        monkeypatch.setattr(rs, "fetch_episode_verdicts", boom)
        assert rs.fetch_verdicts_safely(TODAY) == ({}, "the read failed (RuntimeError)")


def test_the_review_scores_hosts_against_their_voice_cards():
    config = rs.load_config()
    criteria = rs.REVIEW_CRITERIA.format(**config)
    for host in ("riley", "casey"):
        for line in rs.json.load(open(rs.CONFIG_DIR / "hosts.json"))[host].get("voice_style", []):
            assert f"  - {line}" in criteria
    assert "voice card above" in criteria


def test_a_host_without_a_card_renders_no_card_header():
    assert rs._format_voice_card({"full_bio": "x"}) == ""


def test_the_flow_thumb_is_read_with_the_segments():
    """review.html's episode card gained a whole-episode "Flow" thumb (2026-11-03)."""
    import review_scripts as rs
    row = {"episode_verdict": "keep", "episode_segments": {"roundup": "up", "flow": "down"}}
    assert rs._segments(row) == {"roundup": "up", "flow": "down"}
    assert "Flow 👎" in rs._segment_summary(row)
    assert "| Flow | 0 | 1 |" in "\n".join(rs.segment_lines({"2026-11-03": row}))


def test_cut_calls_are_tallied_and_misses_listed():
    """review.html's agree / disagree on the articles the run passed over (2026-11-06)."""
    import review_scripts as rs
    from datetime import date
    row = {"episode_date": "2026-11-06", "episode_verdict": "meh", "episode_cuts": [
        {"kind": "deep_dive", "url": "https://a", "title": "Caribou herd count", "call": "disagree"},
        {"kind": "roundup", "url": "https://b", "title": "GPU teardown", "call": "agree"},
        {"kind": "roundup", "url": "https://c", "title": "x", "call": "maybe"},   # dropped
        "junk"]}
    out = "\n".join(rs.cut_lines({"2026-11-06": row}))
    assert "| Passed over for the deep dive | 0 | 1 |" in out
    assert "| Cut from the roundup | 1 | 0 |" in out
    assert "Caribou herd count" in out and "GPU teardown" not in out
    block = rs.listener_notes_block({"2026-11-06": row}, date(2026, 11, 7), 7)
    assert 'cut but should have aired: "Caribou herd count"' in block
    assert rs.cut_lines({"2026-11-06": {"episode_verdict": "keep"}}) == []


# --- grade series -------------------------------------------------------------------------
SHAPE_A = """## 2026-11-22 — Science (Sunday)

| Dimension | Score | Rationale |
|---|---|---|
| 1 Mission Alignment | 3 | x |
| 2 Voice Differentiation | 5 | y |
| 7 Land Acknowledgement | N/A | omitted |
"""
SHAPE_B = """## 2026-10-18 (Sunday: Science)

| Dimension | Score | Rationale |
|---|---|---|
| 1 | Mission Alignment | 4 | x |
| 5 | Evidence Honesty | 2 | y |
"""


def test_parse_review_scores_both_row_shapes():
    a, b = rs.parse_review_scores(SHAPE_A + "\n" + SHAPE_B)
    assert a["date"] == "2026-11-22" and a["dims"] == {rs.DIMENSIONS[0]: 3, rs.DIMENSIONS[1]: 5}
    assert a["grade"] == 4.0
    assert b["dims"] == {rs.DIMENSIONS[0]: 4, rs.DIMENSIONS[4]: 2} and b["grade"] == 3.0


def test_parse_review_skips_sections_without_table():
    md = "## 2026-11-01 — Flags\n\nJust prose.\n\n" + SHAPE_A
    assert [r["date"] for r in rs.parse_review_scores(md)] == ["2026-11-22"]


class _FakeMessages:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def create(self, **kw):
        self.calls.append(kw)
        usage = SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(self.reply))], usage=usage)


def _client(reply):
    return SimpleNamespace(messages=_FakeMessages(reply))


def test_grade_episode_uses_full_script_and_haiku():
    script = "line\n" * 5000 + "THE LAST LINE"
    client = _client({d: 4 for d in rs.DIMENSIONS})
    row = rs.grade_episode(script, "2026-12-01", client, rs.load_config())
    call = client.messages.calls[0]
    assert call["model"] == rs.HAIKU_MODEL and call["thinking"] == rs.thinking_off(rs.HAIKU_MODEL)
    assert "THE LAST LINE" in call["messages"][0]["content"] and len(call["messages"][0]["content"]) > 8000
    assert call["system"][1]["cache_control"] == {"type": "ephemeral"}
    assert row["grade"] == 4.0 and row["source"] == "nightly" and row["rubric_hash"] == rs.RUBRIC_HASH


@pytest.mark.parametrize("bad", ["missing", "range"])
def test_grade_episode_rejects_bad_reply(bad):
    reply = {d: 4 for d in rs.DIMENSIONS}
    if bad == "missing":
        reply.pop(rs.DIMENSIONS[0])
    else:
        reply[rs.DIMENSIONS[0]] = 6
    with pytest.raises(ValueError):
        rs.grade_episode("s", "2026-12-01", _client(reply), rs.load_config())


def test_backfill_is_idempotent_and_nightly_skips_existing(tmp_path):
    rev = tmp_path / "reviews"
    rev.mkdir()
    (rev / "review_2026-11-29.md").write_text(SHAPE_A)
    out = tmp_path / "g.jsonl"
    assert rs.backfill_grades(path=out, reviews_dir=rev) == 1
    assert rs.backfill_grades(path=out, reviews_dir=rev) == 0
    assert rs.backfill_grades(since="2026-12-01", path=out, reviews_dir=rev) == 0
    sd = tmp_path / "podcasts"
    sd.mkdir()
    (sd / "podcast_script_2026-12-01_x.txt").write_text("hi")
    client = _client({d: 3 for d in rs.DIMENSIONS})
    rs.run_nightly("2026-12-01", client, out, sd)
    rs.run_nightly("2026-12-01", client, out, sd)
    assert len(client.messages.calls) == 1
    assert [r["source"] for r in rs.load_grades(out)] == ["weekly", "nightly"]


MULTI = """# Review

## Script 5, 2026-10-08, Indigenous
| Dimension | Score | Rationale |
|---|---|---|
| 1. Mission Alignment | 2 | x |
| 2. Host Voice | 2 | x |

## Episode 1 \u2014 2026-10-09 (Friday)
| Dimension | Score | Rationale |
|---|---|---|
| 1 | Mission Alignment | 4 | x |
| 12 | Theme Adherence | N/A | trailer |

## Cross-Episode Synthesis
| Dimension | Score | Rationale |
|---|---|---|
| 1. Mission Alignment | 1 | avg |
"""


def test_parse_splits_at_every_heading_and_ignores_synthesis():
    rows = {r["date"]: r for r in rs.parse_review_scores(MULTI)}
    assert set(rows) == {"2026-10-08", "2026-10-09"}
    assert rows["2026-10-08"]["grade"] == 2.0
    assert rows["2026-10-09"]["dims"] == {rs.DIMENSIONS[0]: 4}


def test_parse_refuses_two_tables_or_repeated_dimension():
    two = SHAPE_A + "\n" + SHAPE_A.split("\n", 1)[1]
    assert rs.parse_review_scores(two) == []
    dup = SHAPE_A.replace("| 2 Voice Differentiation | 5 |", "| 1 Mission Alignment | 5 |")
    assert rs.parse_review_scores(dup) == []


def test_grader_schema_closed_and_nullable():
    client = _client({d: None for d in rs.DIMENSIONS} | {rs.DIMENSIONS[0]: 3})
    row = rs.grade_episode("s", "2026-12-01", client, rs.load_config())
    schema = client.messages.calls[0]["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False
    assert schema["properties"][rs.DIMENSIONS[0]]["type"] == ["integer", "null"]
    assert set(schema["required"]) == set(rs.DIMENSIONS)
    assert row["dims"] == {rs.DIMENSIONS[0]: 3} and row["grade"] == 3.0
    assert "does not apply" not in client.messages.calls[0]["messages"][0]["content"]


@pytest.mark.parametrize("reply", [{d: None for d in rs.DIMENSIONS}, {d: True for d in rs.DIMENSIONS}])
def test_grader_rejects_all_null_and_bool(reply):
    with pytest.raises(ValueError):
        rs.grade_episode("s", "2026-12-01", _client(reply), rs.load_config())


def test_missing_script_warns_and_backfill_is_legacy(tmp_path, capsys):
    out = tmp_path / "g.jsonl"
    rs.run_nightly("2026-12-01", _client({}), out, tmp_path)
    assert "::warning::" in capsys.readouterr().out
    rev = tmp_path / "r"
    rev.mkdir()
    (rev / "review_2026-11-29.md").write_text(SHAPE_A)
    rs.backfill_grades(path=out, reviews_dir=rev)
    assert rs.load_grades(out)[0]["rubric_hash"] == "legacy"
