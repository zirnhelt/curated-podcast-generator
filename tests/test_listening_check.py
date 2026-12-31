"""The listening check: what the voice was sent against what a transcriber heard."""

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import episode_review as er
import listening_check as lc
import podcast_generator as pg

ALIASES = {"B.C.'s": "BC's", "Quesnel": "Kwenell", "Cariboo": "caribou",
           "Tatla Lake": "Tatla Lake", "Secwépemc": "Sekwepem"}

SCRIPT = """# Cariboo Signals Podcast Script - 2026-12-31
**COLD OPEN**
**CASEY:** Snow's settling in across the Cariboo this morning. Stick around.

**WELCOME**

**CASEY:** Welcome to Cariboo Signals, I'm Casey.

**RILEY:** [pause:1000] And I'm Riley. Out at Horsefly Lake it's overcast and around minus three, with a high of three.

**CASEY:** Starting with the news.

**NEWS ROUNDUP**

**CASEY:** [pause:1200] Quiet news out here today.

**DEEP DIVE**

**RILEY:** Who decides?
"""

TURNS = [
    {"speaker": "casey", "section": "preamble", "start_ms": 575, "dur_ms": 5000},
    {"speaker": "casey", "section": "welcome", "start_ms": 19000, "dur_ms": 3000},
    {"speaker": "riley", "section": "welcome", "start_ms": 23000, "dur_ms": 9000},
    {"speaker": "casey", "section": "welcome", "start_ms": 32400, "dur_ms": 1500},
    {"speaker": "casey", "section": "news", "start_ms": 35000, "dur_ms": 2000},
    {"speaker": "riley", "section": "deep", "start_ms": 40000, "dur_ms": 1000},
]


def diffs(said, heard):
    return lc.compare(said, heard, ALIASES)["differences"]


class TestCompare:
    def test_a_clean_read_has_no_differences(self):
        said = "Snow's settling in across the caribou this morning, so grab a coffee."
        assert lc.compare(said, "Snow's settling in across the Cariboo this morning so grab a coffee",
                          ALIASES) == {"differences": [], "spellings": []}

    def test_dropped_words_are_missing_with_their_place(self):
        [d] = diffs("Watch for slight snow showers if you're heading into town.",
                    "Watch for slight snow if you're heading into town.")
        assert (d["kind"], d["script"], d["heard"], d["after"]) == (
            "missing", "showers", "", "for slight snow")

    def test_a_doubled_phrase_is_repeated(self):
        [d] = diffs("Out at the lake it is foggy.", "Out at the lake at the lake it is foggy.")
        assert (d["kind"], d["heard"]) == ("repeated", "at the lake")

    def test_words_the_script_never_had_are_extra(self):
        [d] = diffs("Stick around.", "Stick around thank you for watching.")
        assert (d["kind"], d["heard"]) == ("extra", "thank you for watching")

    def test_a_garbled_word_is_changed(self):
        [d] = diffs("Prairie bison herds", "Prairie bicycle herds")
        assert (d["kind"], d["script"], d["heard"]) == ("changed", "bison", "bicycle")

    def test_a_wrong_number_is_changed_even_when_it_sounds_close(self):
        [d] = diffs("a high of thirteen today", "a high of thirty today")
        assert d["kind"] == "changed" and d["number"] is True

    def test_a_lost_minus_is_a_number_difference(self):
        [d] = diffs("around minus three in fog", "around three in fog")
        assert (d["kind"], d["script"], d["number"]) == ("missing", "minus", True)

    def test_negative_and_minus_are_the_same_reading(self):
        assert diffs("around negative three", "around minus three") == []

    def test_respelled_names_are_compared_as_their_real_spelling(self):
        assert diffs("Kwenell and the Sekwepem", "Quesnel and the Secwepemc") == []

    def test_a_close_name_is_a_spelling_not_a_difference(self):
        result = lc.compare("Mayor Surinderpal Rathor called it", "Mayor Surrinderpal Rather called it", ALIASES)
        assert result["differences"] == []
        assert result["spellings"] == [{"script": "surinderpal rathor", "heard": "surrinderpal rather"}]

    def test_split_and_joined_words_match(self):
        assert lc.compare("a top up for the data centre", "a topup for the datacentre", ALIASES) == {
            "differences": [], "spellings": []}

    def test_the_first_chirp_misread_would_show(self):
        # 2026-12-31: "B.C.'s" aired as "B C ess" (docs/decisions/chirp-tts.md).
        assert diffs("across B.C.'s ranches", "across BC's ranches") == []
        [d] = diffs("across BC's ranches", "across BC S ranches")
        assert d["kind"] == "changed"

    def test_initialisms_match_however_they_are_punctuated(self):
        assert diffs("at five p m in B.C. today", "at five p.m. in BC today") == []

    def test_per_cent_is_one_word_or_two(self):
        assert diffs("twelve per cent chance", "twelve percent chance") == []

    # These need the real spoken-numbers package, which CI installs.
    @pytest.mark.parametrize("said, heard", [
        ("around minus 3, with a high of 3", "around -3, with a high of three"),
        ("a $4.5 million top-up", "a 4.5 million dollar top-up"),
        ("One Hundred Mile House is around minus 2", "100 Mile House is around minus two"),
        ("a 12 percent chance", "a 12% chance"),
        ("It's December 31st, 2026", "It's December 31st, 2026"),
        ("$26.6 billion for communities", "about $27 billion for communities"),
    ])
    def test_digits_and_words_are_the_same_reading(self, said, heard):
        assert diffs(pg.speak_numbers(said), heard) == []


class TestClips:
    def test_the_cold_open_and_the_weather_turn_are_picked(self):
        clips, missing = pg._listening_clips(SCRIPT, TURNS)
        assert [(c["part"], c["speaker"], c["start_ms"], c["dur_ms"]) for c in clips] == [
            ("Cold open", "casey", 575, 5000), ("Weather", "riley", 23000, 9000)]
        assert "Horsefly Lake" in clips[1]["text"] and missing == []

    def test_a_turn_cut_from_the_audio_is_not_compared_with_the_wrong_clip(self):
        clips, missing = pg._listening_clips(SCRIPT, [t for t in TURNS if t["start_ms"] != 19000])
        assert [c["part"] for c in clips] == ["Cold open"]
        assert missing == ["Weather: the timeline does not match the script turn for turn"]

    def test_a_night_without_weather_says_so(self):
        script = SCRIPT.replace("Out at Horsefly Lake it's overcast and around minus three, with a high of three.", "Hello.")
        clips, missing = pg._listening_clips(script, TURNS)
        assert [c["part"] for c in clips] == ["Cold open"] and missing == ["Weather: not in the script"]

    def test_weather_split_between_the_hosts_is_two_clips(self):
        script = SCRIPT.replace("Starting with the news.", "Quesnel is overcast and near minus two degrees.")
        clips, _ = pg._listening_clips(script, TURNS)
        assert [(c["part"], c["speaker"]) for c in clips[1:]] == [("Weather", "riley"), ("Weather", "casey")]

    @pytest.mark.parametrize("text, weather", [
        # Real welcome turns: 2026-07-21, 2026-12-31, 2026-12-21, 2026-12-26.
        ("Across the rest of the region, 100 Mile House sitting at 13, Williams Lake at 14, Quesnel at 12.", True),
        ("Out at Horsefly Lake this morning it's overcast and around minus 3.", True),
        ("The news is next, and it starts with a holiday light display in 100 Mile House.", False),
        ("On to the news.", False),
    ])
    def test_the_weather_turn_is_known_by_its_words(self, text, weather):
        assert pg._is_weather_turn(text) is weather

    def test_a_perfect_read_of_november_reports_nothing(self, capsys):
        """The scripts' own text, read back word for word, against what the voice was sent."""
        checked = 0
        for path in sorted((Path(__file__).parent.parent / "podcasts").glob("podcast_script_2026-11-*.txt")):
            for turn in pg.parse_script_into_segments(path.read_text(encoding="utf-8"))["welcome"]:
                if pg._is_weather_turn(turn["text"]):
                    found = lc.compare(pg._voice_text(turn["text"]), turn["text"], pg.load_pronunciations())
                    assert found == {"differences": [], "spellings": []}, path.name
                    checked += 1
        assert checked >= 25

    def test_the_text_is_what_the_voice_was_sent(self):
        assert pg._voice_text("Snow in B.C.'s north. [warmly]") == pg.speak_numbers("Snow in BC's north.")

    @pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
    def test_the_clip_is_cut_to_the_turn(self, tmp_path):
        src, out = tmp_path / "ep.mp3", tmp_path / "clip.mp3"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=20",
                        "-b:a", "128k", str(src)], check=True)
        out.write_bytes(pg._cut_clip(str(src), 5000, 3000))
        seconds = float(subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
            check=True, capture_output=True, text=True).stdout)
        assert 3.0 <= seconds <= 3.5


@pytest.fixture
def episode(tmp_path, monkeypatch):
    """A rendered episode in a tmp podcasts dir, with a transcriber that hears `heard`."""
    slug = "2026-12-31_indigenous_lands_and_innovation"
    monkeypatch.setattr(pg, "PODCASTS_DIR", tmp_path)
    monkeypatch.setattr(pg, "_RUN_SEGMENTS", [])
    monkeypatch.setattr(pg, "_api_call_counts", {})
    monkeypatch.setattr(pg, "_api_cost_by_service", {})
    (tmp_path / f"podcast_script_{slug}.txt").write_text(SCRIPT)
    (tmp_path / f"podcast_audio_{slug}.mp3").write_bytes(b"mp3")
    (tmp_path / f"video_timeline_{slug}.json").write_text(json.dumps({"turns": TURNS}))
    citations = tmp_path / f"citations_{slug}.json"
    citations.write_text(json.dumps({"episode": {"date": "2026-12-31"}}))
    heard = {575: "Snow's settling in across the Cariboo this morning. Stick around.",
             23000: "And I'm Riley. Out at Horsefly Lake it's overcast and around three, with a high of three."}
    sent = []

    def create(model, file):
        sent.append((model, file))
        return SimpleNamespace(text=heard[int(file[1])])

    client = SimpleNamespace(audio=SimpleNamespace(transcriptions=SimpleNamespace(create=create)))
    monkeypatch.setattr(pg, "get_openai_client", lambda: client)
    monkeypatch.setattr(pg, "_cut_clip", lambda path, start, dur: str(start).encode())
    return SimpleNamespace(citations=citations, sent=sent, heard=heard, client=client, dir=tmp_path, slug=slug)


class TestListenStage:
    def test_the_result_lands_in_the_citations(self, episode):
        pg.run_listen_stage(date_str="2026-12-31")
        data = json.loads(episode.citations.read_text())
        assert data["episode"] == {"date": "2026-12-31"}
        cold, weather = data["listening"]["clips"]
        assert cold["part"] == "Cold open" and cold["differences"] == []
        assert weather["differences"][0]["script"] == "minus"
        assert weather["heard"].startswith("And I'm Riley")

    def test_the_transcriber_gets_no_hint_of_the_names(self, episode):
        # A name it was told to expect is a name it would write however it was read.
        pg.run_listen_stage(date_str="2026-12-31")
        assert [model for model, _ in episode.sent] == ["gpt-transcribe"] * 2  # create() takes no prompt

    def test_the_spend_is_metered_by_the_minute(self, episode):
        pg.run_listen_stage(date_str="2026-12-31")
        assert pg._api_call_counts["openai-stt"] == 2
        assert pg._api_cost_by_service["openai-stt"] == pytest.approx(16 / 60 * 0.0045)

    @pytest.mark.parametrize("error", [RuntimeError("insufficient_quota"), RuntimeError("bad request")])
    def test_a_failure_is_a_degraded_row_and_never_an_exit(self, episode, error):
        def create(**_):
            raise error
        episode.client.audio.transcriptions.create = create
        pg.main(["--stage", "listen", "--date", "2026-12-31"])
        [row] = [r for r in pg._RUN_SEGMENTS if r["name"] == "listen/check"]
        assert row["status"] == "degraded" and str(error) in row["error"]
        assert "listening" not in json.loads(episode.citations.read_text())

    def test_no_audio_is_a_degraded_row(self, episode):
        (episode.dir / f"podcast_audio_{episode.slug}.mp3").unlink()
        pg.run_listen_stage(date_str="2026-12-31")
        assert pg._RUN_SEGMENTS[-1]["status"] == "degraded" and not episode.sent

    def test_no_key_is_a_degraded_row(self, episode, monkeypatch):
        monkeypatch.setattr(pg, "get_openai_client", lambda: None)
        pg.run_listen_stage(date_str="2026-12-31")
        assert "OPENAI_API_KEY" in pg._RUN_SEGMENTS[-1]["error"]


def listening(*differences, spellings=(), missing=()):
    return {"model": "gpt-transcribe", "missing": list(missing), "clips": [
        {"part": "Weather", "speaker": "riley", "seconds": 30.0, "words": 80,
         "heard": "Out at <Horsefly> Lake", "differences": list(differences), "spellings": list(spellings)}]}


MINUS = {"kind": "missing", "script": "minus", "heard": "", "after": "overcast and around", "number": True}
ONE_WORD = {"kind": "changed", "script": "bison", "heard": "bicycle", "after": "prairie", "number": False}


class TestReview:
    def test_the_page_lists_each_difference_and_what_was_heard(self):
        html = er.render_listening(listening(MINUS, spellings=[{"script": "rathor", "heard": "rather"}]))
        assert "Weather" in html and "minus" in html and "overcast and around" in html
        assert "rathor" in html and "&lt;Horsefly&gt;" in html and "<Horsefly>" not in html

    def test_a_clean_night_says_so(self):
        assert "matched" in er.render_listening(listening())

    def test_a_part_that_was_not_checked_is_named(self):
        assert "Weather: not in the script" in er.render_listening(
            listening(missing=["Weather: not in the script"]))

    @pytest.mark.parametrize("bad", [None, {}, {"clips": "x"}, {"clips": [3]}])
    def test_no_data_no_section(self, bad):
        assert er.render_listening(bad) == ""

    def test_a_wrong_number_is_a_signal(self):
        signals = er.run_signals({"listening": er.listening_fact(listening(MINUS))})
        assert "minus" in signals["listening-mismatch"]

    def test_one_odd_word_is_on_the_page_but_not_a_signal(self):
        assert "listening-mismatch" not in er.run_signals(
            {"listening": er.listening_fact(listening(ONE_WORD))})

    def test_it_never_makes_a_clean_night_need_attention(self):
        facts = {"audio_minutes": 19.0, "runs": []}
        for signal in ("listening-mismatch", "degraded:listen/check"):
            assert er.verdict(facts, {signal: "x"})[0] == "minor"

    def test_the_section_reaches_the_review_page(self, monkeypatch, tmp_path):
        (tmp_path / "citations_2026-12-31_x.json").write_text(json.dumps({"listening": listening(MINUS)}))
        monkeypatch.setattr(er, "CITATIONS_GLOB", str(tmp_path / "citations_{date}_*.json"))
        _, _, page = er.build_review("2026-12-31", [], {"date": "2026-12-31"}, "")
        assert "Listening check" in page

    def test_the_spend_comes_off_the_openai_balance(self, tmp_path):
        ledger = tmp_path / "bal.json"
        ledger.write_text(json.dumps({"start_usd": 4.0, "start_date": "2026-12-01", "spend": {}}))
        er.openai_balance("2026-12-31", {"spend_by_service": {"openai-tts": 0.3, "openai-stt": 0.0041}}, ledger)
        assert json.loads(ledger.read_text())["spend"] == {"2026-12-31": 0.3041}


class TestWorkflow:
    def test_nothing_ships_after_the_listening_check(self):
        """It runs once the episode, the site and the video are out, and can't fail the run."""
        import yaml
        wf = yaml.safe_load((Path(__file__).parent.parent / ".github/workflows/daily-podcast.yml").read_text())
        steps = wf["jobs"]["generate-podcast"]["steps"]
        names = [s.get("name") for s in steps]
        at = names.index("Listen back to the cold open and weather")
        for earlier in ("Publish episode", "Deploy to GitHub Pages", "Render video and upload to YouTube",
                        "Commit YouTube upload ledger"):
            assert names.index(earlier) < at
        assert steps[at]["continue-on-error"] is True
        assert "podcasts/citations_*.json" in steps[at + 1]["with"]["paths"]
