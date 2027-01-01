"""Tests for the music→speech overlap primitive (_append_with_gap).

Uses a fake AudioSegment that mimics pydub's length semantics — in
particular, overlay() never extends the base segment — so the tests
verify the canvas-extension math that makes negative gaps (overlaps)
produce the right episode length.
"""

import json

import pytest

import podcast_generator


class FakeSegment:
    """Length-only stand-in for pydub.AudioSegment."""

    def __init__(self, length=0):
        self.length = length

    def __len__(self):
        return self.length

    def __add__(self, other):
        return FakeSegment(self.length + len(other))

    def overlay(self, other, position=0):
        # pydub semantics: overlay never extends the base segment
        return FakeSegment(self.length)

    @staticmethod
    def silent(duration=0):
        return FakeSegment(duration)


@pytest.fixture
def append_with_gap(monkeypatch):
    monkeypatch.setattr(podcast_generator, "AudioSegment", FakeSegment)
    return podcast_generator._append_with_gap


class TestAppendWithGap:
    def test_positive_gap_inserts_silence(self, append_with_gap):
        combined = append_with_gap(FakeSegment(1000), FakeSegment(300), 400)
        assert len(combined) == 1700

    def test_zero_gap_butt_joins(self, append_with_gap):
        combined = append_with_gap(FakeSegment(1000), FakeSegment(300), 0)
        assert len(combined) == 1300

    def test_negative_gap_overlaps_music_tail(self, append_with_gap):
        # Speech starts 500ms before the music ends; nothing is truncated.
        combined = append_with_gap(FakeSegment(2000), FakeSegment(3000), -500)
        assert len(combined) == 2000 - 500 + 3000

    def test_negative_gap_shorter_speech_keeps_tail(self, append_with_gap):
        # Speech fits entirely within the overlap window — length unchanged.
        combined = append_with_gap(FakeSegment(2000), FakeSegment(300), -500)
        assert len(combined) == 2000

    def test_negative_gap_clamps_to_start(self, append_with_gap):
        # Overlap larger than the existing audio starts at position 0.
        combined = append_with_gap(FakeSegment(200), FakeSegment(3000), -500)
        assert len(combined) == 3000


def test_interval_fade_covers_the_speech_overlap():
    # Interval chime fade window covers the whole speech overlap
    assert podcast_generator.INTERVAL_FADE_OUT_MS >= podcast_generator.MUSIC_SPEECH_OVERLAP_MS


class FadeTrackingSegment(FakeSegment):
    """FakeSegment that records the fade_in windows asked of it."""

    def __init__(self, length=0, fades=None):
        super().__init__(length)
        self.fades = fades if fades is not None else []

    def fade_in(self, ms):
        self.fades.append(ms)
        return self

    def __add__(self, other):
        return FadeTrackingSegment(self.length + len(other), self.fades)

    def overlay(self, other, position=0):
        return FadeTrackingSegment(self.length, self.fades)


class TestBringMusicUpUnder:
    """The theme under the tail of the cold open, the outro under the tail of
    the credits: the music starts early and fades up, the speech is untouched."""

    def test_music_starts_before_the_speech_ends(self, monkeypatch):
        monkeypatch.setattr(podcast_generator, "AudioSegment", FakeSegment)
        overlap = podcast_generator.MUSIC_BED_OVERLAP_MS
        combined = podcast_generator._bring_music_up_under(
            FakeSegment(10_000), FadeTrackingSegment(5_000)
        )
        assert len(combined) == 10_000 - overlap + 5_000

    def test_music_fades_in_across_the_overlap(self, monkeypatch):
        monkeypatch.setattr(podcast_generator, "AudioSegment", FakeSegment)
        music = FadeTrackingSegment(5_000)
        podcast_generator._bring_music_up_under(FakeSegment(10_000), music)
        assert music.fades == [podcast_generator.MUSIC_BED_OVERLAP_MS]

    def test_no_cold_open_degrades_to_a_plain_append(self, monkeypatch):
        # Nothing to come up under — the theme must open the episode at full
        # level, not fade up out of silence.
        monkeypatch.setattr(podcast_generator, "AudioSegment", FakeSegment)
        music = FadeTrackingSegment(5_000)
        combined = podcast_generator._bring_music_up_under(FakeSegment(0), music)
        assert len(combined) == 5_000
        assert music.fades == []

    def test_overlap_clamps_to_a_short_music_bed(self, monkeypatch):
        monkeypatch.setattr(podcast_generator, "AudioSegment", FakeSegment)
        music = FadeTrackingSegment(800)
        combined = podcast_generator._bring_music_up_under(FakeSegment(10_000), music)
        assert music.fades == [800]
        assert len(combined) == 10_000

    def test_bed_overlap_outlasts_the_speech_overlap(self):
        # A bed swelling in needs more room than a voice cutting through a
        # fade-out that is already on its way down.
        assert (podcast_generator.MUSIC_BED_OVERLAP_MS
                > podcast_generator.MUSIC_SPEECH_OVERLAP_MS)


class RichFakeSegment(FakeSegment):
    """FakeSegment extended with the methods generate_audio_from_script uses."""

    # Peak level of a normal take; the silent-take guard reads this off every
    # whole-section render, so the default has to be audible.
    max_dBFS = -3.0

    def __getitem__(self, key):
        if isinstance(key, slice):
            start, stop, _ = key.indices(self.length)
            return RichFakeSegment(max(stop - start, 0))
        return RichFakeSegment(1)

    def fade_out(self, ms=0):
        return self

    def fade_in(self, ms=0):
        return self

    def pan(self, amount=0.0):
        return self

    def overlay(self, other, position=0):
        return RichFakeSegment(self.length)

    def __add__(self, other):
        return RichFakeSegment(self.length + len(other))

    def export(self, path, format=None, bitrate=None):
        with open(path, "wb") as f:
            f.write(b"\x00" * max(self.length, 1))
        return path

    @staticmethod
    def empty():
        return RichFakeSegment(0)

    @staticmethod
    def silent(duration=0):
        return RichFakeSegment(duration)

    @staticmethod
    def from_mp3(*a, **k):
        return RichFakeSegment(5000)

    @staticmethod
    def from_file(*a, **k):
        return RichFakeSegment(5000)


class _FakeMusicPath:
    """Stand-in for the INTRO/INTERVAL/OUTRO Path constants."""

    def __init__(self, name):
        self._name = name

    def exists(self):
        return True

    def stat(self):
        return type("St", (), {"st_size": 12345})()

    def __str__(self):
        return self._name

    def __fspath__(self):
        return self._name


def _turns(*texts):
    return [{"speaker": ("riley" if i % 2 == 0 else "casey"),
             "text": t, "gap_ms": None} for i, t in enumerate(texts)]


class TestGeminiFailoverKeepsMusicAndCredits:
    """Regression: a Gemini section failure must degrade to Chirp in place —
    keeping intro music, interstitials, and spoken credits — instead of falling
    back to the bare TTS-only path (which dropped all three)."""

    def _setup(self, monkeypatch, tmp_path, canary_model="gemini-2.5-flash-preview-tts"):
        pg = podcast_generator
        monkeypatch.setattr(pg, "AudioSegment", RichFakeSegment)
        monkeypatch.setattr(pg, "USE_GEMINI_TTS", True)
        # The pre-flight canary decides the provider before any section renders.
        # Default: it passes, so these tests exercise the *per-section* fallback
        # that still has to work when Gemini dies mid-episode.
        monkeypatch.setattr(pg, "gemini_canary", lambda: canary_model)
        monkeypatch.setattr(pg, "gemini_set_render_deadline", lambda s: None)
        monkeypatch.setattr(pg, "_tts_provider_used", None)
        monkeypatch.setattr(pg, "gemini_available", lambda: True)
        monkeypatch.setattr(pg, "chirp_available", lambda: True)
        monkeypatch.setattr(pg, "_probe_chirp", lambda *a: None)
        monkeypatch.setattr(pg, "normalize_segment", lambda seg, *a, **k: seg)
        monkeypatch.setattr(pg, "trim_tts_silence", lambda seg, *a, **k: seg)
        monkeypatch.setattr(pg, "get_ambient_transition", lambda *a, **k: RichFakeSegment(1000))
        monkeypatch.setattr(pg, "_log_api_call", lambda *a, **k: None)
        for attr in ("INTRO_MUSIC", "INTERVAL_MUSIC", "OUTRO_MUSIC"):
            monkeypatch.setattr(pg, attr, _FakeMusicPath(attr.lower()))
        monkeypatch.setattr(pg, "derive_episode_sidecar_path",
                            lambda audio, prefix: str(tmp_path / f"{prefix}.json"))
        monkeypatch.setattr(pg, "parse_script_into_segments", lambda script: {
            "preamble": [],
            "welcome": _turns("Welcome to the show everyone.", "Great to be here today."),
            "news": _turns("First headline of the day.", "Interesting development indeed."),
            "meta_moment": [],
            "community_spotlight": [],
            "deep_dive": _turns("Let's dig into the main topic.", "Plenty to unpack here."),
        })
        # Gemini always fails; Chirp per-segment records calls
        monkeypatch.setattr(pg, "generate_gemini_tts_for_section",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("gemini down")))
        chirp_calls = []

        def _fake_chirp_segment(text, speaker, output_file):
            chirp_calls.append((speaker, text))
            with open(output_file, "wb") as f:
                f.write(b"\x00")

        monkeypatch.setattr(pg, "generate_tts_for_segment", _fake_chirp_segment)

        # generate_audio_tts_only must NOT be reached in this scenario
        tts_only_calls = []
        real_tts_only = pg.generate_audio_tts_only

        def _spy_tts_only(*a, **k):
            tts_only_calls.append(True)
            return real_tts_only(*a, **k)

        monkeypatch.setattr(pg, "generate_audio_tts_only", _spy_tts_only)
        return chirp_calls, tts_only_calls

    def test_degrades_in_place_keeping_structure(self, monkeypatch, tmp_path, capsys):
        pg = podcast_generator
        chirp_calls, tts_only_calls = self._setup(monkeypatch, tmp_path)
        out = str(tmp_path / "episode.mp3")

        result = pg.generate_audio_from_script("script", out, theme_name="Test Theme")

        # Episode still produced, via the music path — not the TTS-only fallback
        assert result == out
        assert tts_only_calls == [], "must not fall back to bare TTS-only path"
        # Degraded to Chirp voices, and credited as Chirp (spoken + written)
        assert pg._tts_provider_used == "chirp"
        assert pg.get_active_tts_provider() == "chirp"
        assert chirp_calls, "Chirp per-segment path should have rendered the sections"
        # Music/credits assembly ran to completion
        logs = capsys.readouterr().out
        assert "degrading to Chirp" in logs
        assert "Added spoken credits" in logs

    def test_failed_canary_routes_the_whole_episode_to_chirp(self, monkeypatch, tmp_path, capsys):
        """The mixed-voice episode this prevents: three of seven episodes in the
        week of 2026-08-01 shipped a Gemini cold open and an OpenAI show, because
        the provider fallback fires per-section mid-render. A canary that cannot
        get a note out of Gemini pins Chirp before a single section exists."""
        pg = podcast_generator
        chirp_calls, tts_only_calls = self._setup(monkeypatch, tmp_path, canary_model=None)
        gemini_calls = []
        monkeypatch.setattr(pg, "generate_gemini_tts_for_section",
                            lambda *a, **k: gemini_calls.append(True))
        out = str(tmp_path / "episode.mp3")

        assert pg.generate_audio_from_script("script", out, theme_name="Test Theme") == out

        assert gemini_calls == [], "no section may reach Gemini after a failed canary"
        assert chirp_calls, "the whole episode should render on Chirp"
        assert pg._tts_provider_used == "chirp"
        assert tts_only_calls == [], "music and credits must survive the canary decision"
        assert "Degraded 'render/gemini-canary'" in capsys.readouterr().out

    def test_passing_canary_lets_sections_reach_gemini(self, monkeypatch, tmp_path):
        """The canary must not become a second way to lose Gemini."""
        pg = podcast_generator
        self._setup(monkeypatch, tmp_path)
        gemini_calls = []

        def _fake_gemini(seg_list, output_file, context_tail=""):
            gemini_calls.append(len(seg_list))
            with open(output_file, "wb") as f:
                f.write(b"\x00")
            return "tail"

        monkeypatch.setattr(pg, "generate_gemini_tts_for_section", _fake_gemini)
        out = str(tmp_path / "episode.mp3")

        assert pg.generate_audio_from_script("script", out, theme_name="Test Theme") == out
        assert gemini_calls, "sections should render on Gemini when the canary passes"
        assert pg.get_active_tts_provider() == "gemini"

    def test_silent_gemini_section_falls_back_to_chirp(self, monkeypatch, tmp_path, capsys):
        """A whole-section render that succeeds and contains no speech is the
        same failure as a silent per-turn take, minutes wide. It must route to
        the Chirp re-render rather than appending dead air."""
        pg = podcast_generator
        chirp_calls, tts_only_calls = self._setup(monkeypatch, tmp_path)

        class SilentSegment(RichFakeSegment):
            max_dBFS = -90.0

        def _silent_gemini(seg_list, output_file, context_tail=""):
            with open(output_file, "wb") as f:
                f.write(b"\x00")
            return "tail"

        monkeypatch.setattr(pg, "generate_gemini_tts_for_section", _silent_gemini)
        monkeypatch.setattr(RichFakeSegment, "from_file",
                            staticmethod(lambda *a, **k: SilentSegment(5000)))
        out = str(tmp_path / "episode.mp3")

        assert pg.generate_audio_from_script("script", out, theme_name="Test Theme") == out
        assert chirp_calls, "the silent section must be re-rendered on Chirp"
        assert pg._tts_provider_used == "chirp"
        assert tts_only_calls == [], "music and credits must survive the fallback"
        assert "degrading to Chirp" in capsys.readouterr().out


def _chirp_setup(monkeypatch, tmp_path, silent_texts=()):
    """Patch generate_audio_from_script down to the Chirp per-turn path.

    Returns the list of texts that actually reached TTS — including the spoken
    credits, which render through the same call.
    """
    pg = podcast_generator
    monkeypatch.setattr(pg, "AudioSegment", RichFakeSegment)
    monkeypatch.setattr(pg, "USE_GEMINI_TTS", False)
    monkeypatch.setattr(pg, "_tts_provider_used", None)
    monkeypatch.setattr(pg, "chirp_available", lambda: True)
    monkeypatch.setattr(pg, "_probe_chirp", lambda *a: None)
    monkeypatch.setattr(pg, "normalize_segment", lambda seg, *a, **k: seg)
    monkeypatch.setattr(pg, "trim_tts_silence", lambda seg, *a, **k: seg)
    monkeypatch.setattr(pg, "heuristic_gap_ms", lambda *a, **k: 300)
    monkeypatch.setattr(pg, "get_ambient_transition", lambda *a, **k: RichFakeSegment(1000))
    monkeypatch.setattr(pg, "_log_api_call", lambda *a, **k: None)
    monkeypatch.setattr(pg, "_split_at_sentences", lambda text, **k: [text])
    for attr in ("INTRO_MUSIC", "INTERVAL_MUSIC", "OUTRO_MUSIC"):
        monkeypatch.setattr(pg, attr, _FakeMusicPath(attr.lower()))
    monkeypatch.setattr(pg, "derive_episode_sidecar_path",
                        lambda audio, prefix: str(tmp_path / f"{prefix}.json"))
    monkeypatch.setattr(pg, "parse_script_into_segments", lambda script: {
        "preamble": [],
        "welcome": _turns("Welcome to the show everyone."),
        "news": _turns("First headline of the day."),
        "meta_moment": [],
        "community_spotlight": [],
        "deep_dive": _turns("Opening the debate here.", "The dead turn.", "Closing it out."),
    })

    rendered = []

    def _fake_chirp_segment(text, speaker, output_file):
        if text in silent_texts:
            raise pg.SilentTakeError(f"two consecutive silent takes for {speaker}")
        rendered.append(text)
        with open(output_file, "wb") as f:
            f.write(b"\x00")

    monkeypatch.setattr(pg, "generate_tts_for_segment", _fake_chirp_segment)
    return rendered


class TestChirpFailureWithoutTheBackup:
    """With no backup voice to hand (KOKORO_HOME unset), no mp3 is left behind and the next run
    renders the saved script whole. When Chirp refuses one line, only that line goes."""

    def _fail_on(self, monkeypatch, tmp_path, failing_text, error="Chirp HTTP 503: down",
                 kind=podcast_generator.VoiceFailedError):
        pg = podcast_generator
        rendered = _chirp_setup(monkeypatch, tmp_path)
        working = pg.generate_tts_for_segment

        def segment(text, speaker, output_file):
            if failing_text in text:
                raise kind(error)
            working(text, speaker, output_file)

        monkeypatch.setattr(pg, "generate_tts_for_segment", segment)
        monkeypatch.setattr(pg, "_tts_out_of_credits", False)
        rows = []
        monkeypatch.setattr(pg, "degrade", lambda name, detail: rows.append(name))
        out = tmp_path / "episode.mp3"
        return pg.generate_audio_from_script("script", str(out)), out, rendered, rows

    def test_mid_episode_failure_stops_the_render(self, monkeypatch, tmp_path):
        result, out, rendered, rows = self._fail_on(monkeypatch, tmp_path, "The dead turn.")
        assert result is None and not out.exists()
        assert "Closing it out." not in rendered, "must stop at the failure"
        assert rendered.count("Welcome to the show everyone.") == 1, "must not start over"
        assert rows == ["render/chirp-failed"]
        assert podcast_generator._tts_out_of_credits is False

    def test_a_refused_line_is_cut_and_the_episode_airs(self, monkeypatch, tmp_path):
        """The producer's call, 2027-01-01: cut the line rather than hold the episode."""
        result, out, rendered, rows = self._fail_on(
            monkeypatch, tmp_path, "The dead turn.", "Chirp HTTP 400: INVALID_ARGUMENT",
            podcast_generator.RefusedTakeError)
        assert result == str(out)
        assert "Closing it out." in rendered
        assert rows == ["render/refused-line"]
        turns = json.load(open(tmp_path / "video_timeline.json"))["turns"]
        assert len([t for t in turns if t["section"] == "deep"]) == 2

    def test_a_billing_failure_keeps_its_own_exit_code(self, monkeypatch, tmp_path):
        self._fail_on(monkeypatch, tmp_path, "The dead turn.",
                      "Chirp HTTP 403: This API method requires billing to be enabled.")
        assert podcast_generator._tts_out_of_credits is True

    def test_losing_only_the_credits_still_ships(self, monkeypatch, tmp_path):
        result, out, _, rows = self._fail_on(monkeypatch, tmp_path, "theme by Suno")
        assert result == str(out)
        assert rows == ["render/credits"]

    def test_failed_canary_renders_nothing(self, monkeypatch, tmp_path):
        pg = podcast_generator
        rendered = _chirp_setup(monkeypatch, tmp_path)
        monkeypatch.setattr(pg, "_probe_chirp", lambda *a: RuntimeError("Chirp HTTP 503: down"))
        assert pg.generate_audio_from_script("script", str(tmp_path / "episode.mp3")) is None
        assert rendered == []

    def test_tts_only_path_stops_too(self, monkeypatch, tmp_path):
        pg = podcast_generator
        _chirp_setup(monkeypatch, tmp_path)

        def dead(*a):
            raise pg.VoiceFailedError("Chirp HTTP 503: down")

        monkeypatch.setattr(pg, "generate_tts_for_segment", dead)
        out = tmp_path / "episode.mp3"
        assert pg.generate_audio_tts_only("script", str(out)) is None
        assert not out.exists()


class TestKokoroTakesOver:
    """A failing Chirp hands the whole episode to Kokoro: never a show in two sets of voices."""

    def _night(self, monkeypatch, tmp_path, kokoro_fails=False, prepare=lambda: None):
        pg = podcast_generator
        _chirp_setup(monkeypatch, tmp_path)
        spoken, rows = [], []

        def segment(text, speaker, output_file):
            provider = pg.get_active_tts_provider()
            if provider == "chirp" and "The dead turn." in text:
                raise pg.VoiceFailedError("Chirp HTTP 503: down")
            if provider == "kokoro" and kokoro_fails:
                raise pg.VoiceFailedError("Kokoro: the worker died")
            spoken.append((provider, text))
            with open(output_file, "wb") as f:
                f.write(b"\x00")

        monkeypatch.setattr(pg, "generate_tts_for_segment", segment)
        monkeypatch.setattr(pg, "_tts_provider_used", None)
        monkeypatch.setattr(pg, "_tts_out_of_credits", False)
        monkeypatch.setattr(pg, "degrade", lambda name, detail: rows.append(name))
        monkeypatch.setattr(pg.kokoro_tts, "enabled", lambda: True)
        monkeypatch.setattr(pg.kokoro_tts, "prepare", prepare)
        return spoken, rows, tmp_path / "episode.mp3"

    def test_mid_episode_failure_starts_the_whole_show_again(self, monkeypatch, tmp_path):
        pg = podcast_generator
        spoken, rows, out = self._night(monkeypatch, tmp_path)
        assert pg.generate_audio_from_script("script", str(out), weather_used=True) == str(out)
        kokoro = [text for provider, text in spoken if provider == "kokoro"]
        assert "Welcome to the show everyone." in kokoro and "The dead turn." in kokoro
        assert rows == ["render/chirp-failed"]
        # Credited, in writing and aloud, as the one voice the listener hears.
        assert pg.get_tts_credit() == "Kokoro TTS"
        credits = next(t for t in kokoro if "is produced by" in t)
        assert "today's voices by Kokoro TTS" in credits and "Weather data from" in credits
        turns = json.load(open(tmp_path / "video_timeline.json"))["turns"]
        assert len([t for t in turns if t["section"] == "welcome"]) == 1, "the abandoned attempt leaves no turns"

    @pytest.mark.parametrize("gemini", [False, True])
    def test_failed_canary_goes_straight_to_kokoro(self, monkeypatch, tmp_path, gemini):
        pg = podcast_generator
        spoken, rows, out = self._night(monkeypatch, tmp_path)
        monkeypatch.setattr(pg, "USE_GEMINI_TTS", gemini)
        monkeypatch.setattr(pg, "gemini_available", lambda: True)
        monkeypatch.setattr(pg, "gemini_canary", lambda: None)
        monkeypatch.setattr(pg, "_probe_chirp", lambda *a: RuntimeError("Chirp HTTP 503: down"))
        assert pg.generate_audio_from_script("script", str(out)) == str(out)
        assert {provider for provider, _ in spoken} == {"kokoro"}
        assert rows == ["render/gemini-canary"] * gemini + ["render/chirp-canary"]

    def test_kokoro_failing_too_ends_the_render(self, monkeypatch, tmp_path):
        spoken, rows, out = self._night(monkeypatch, tmp_path, kokoro_fails=True)
        assert podcast_generator.generate_audio_from_script("script", str(out)) is None
        assert not out.exists()
        assert rows == ["render/chirp-failed", "render/kokoro-failed"]

    def test_a_backup_that_cannot_install_ends_the_render(self, monkeypatch, tmp_path):
        def prepare():
            raise RuntimeError("Kokoro could not be installed")
        _, rows, out = self._night(monkeypatch, tmp_path, prepare=prepare)
        assert podcast_generator.generate_audio_from_script("script", str(out)) is None
        assert rows == ["render/kokoro-failed", "render/chirp-failed"]

    def test_the_no_music_path_hands_over_too(self, monkeypatch, tmp_path):
        spoken, rows, out = self._night(monkeypatch, tmp_path)
        assert podcast_generator.generate_audio_tts_only("script", str(out)) == str(out)
        assert podcast_generator.get_tts_credit() == "Kokoro TTS"
        assert rows == ["render/chirp-failed"]


class TestSpokenCreditsNameTheirSources:
    """The spoken credits name only what the episode actually used. Brave and
    the weather sweep are both optional and both skipped on failure, so each is
    gated rather than always read."""

    def _credits(self, monkeypatch, tmp_path, **kwargs):
        rendered = _chirp_setup(monkeypatch, tmp_path)
        podcast_generator.generate_audio_from_script(
            "script", str(tmp_path / "episode.mp3"), theme_name="Test Theme", **kwargs
        )
        return next(t for t in rendered if "is produced by" in t)

    def test_weather_source_is_named_when_the_sweep_ran(self, monkeypatch, tmp_path):
        text = self._credits(monkeypatch, tmp_path, weather_used=True)
        assert "Open-Meteo" in text

    def test_weather_source_is_omitted_when_the_sweep_did_not_run(self, monkeypatch, tmp_path):
        text = self._credits(monkeypatch, tmp_path, weather_used=False)
        assert "Open-Meteo" not in text
        assert "Regional weather" not in text

    def test_weather_and_brave_credits_are_independent(self, monkeypatch, tmp_path):
        text = self._credits(monkeypatch, tmp_path, weather_used=True, brave_used=False)
        assert "Open-Meteo" in text
        assert "Brave Search" not in text

    def test_a_fallback_provider_is_named_instead(self, monkeypatch, tmp_path):
        # The night Environment Canada stood in, it is the provider owed the credit.
        text = self._credits(monkeypatch, tmp_path, weather_used=True,
                             weather_source="Environment Canada")
        assert "Weather data from Environment Canada." in text
        assert "Open-Meteo" not in text

    def test_weather_source_comes_from_config(self, monkeypatch, tmp_path):
        monkeypatch.setitem(podcast_generator.CONFIG['credits']['structured'],
                            'weather_data', 'Some Other Service')
        text = self._credits(monkeypatch, tmp_path, weather_used=True)
        assert "Some Other Service" in text


class TestSilentTakeIsDroppedNotShipped:
    """Regression for 2026-08-16: OpenAI returned a full-length, all-zero take
    for one deep-dive turn. trim_tts_silence passes an entirely silent clip
    through at full length by design and the duration check saw a correct
    length, so 27s of dead air went out mid-debate. A turn that cannot be
    rendered is cut — keeping it ships silence of exactly the same length."""

    def _setup(self, monkeypatch, tmp_path, silent_texts):
        return _chirp_setup(monkeypatch, tmp_path, silent_texts)

    def _timeline(self, tmp_path):
        return json.loads((tmp_path / "video_timeline.json").read_text())["turns"]

    def test_silent_turn_is_cut_and_the_rest_of_the_episode_survives(
        self, monkeypatch, tmp_path, capsys
    ):
        pg = podcast_generator
        rendered = self._setup(monkeypatch, tmp_path, {"The dead turn."})
        out = str(tmp_path / "episode.mp3")

        assert pg.generate_audio_from_script("script", out, theme_name="Test Theme") == out

        assert "The dead turn." not in rendered
        assert "Opening the debate here." in rendered
        assert "Closing it out." in rendered
        deep = [t for t in self._timeline(tmp_path) if t["section"] == "deep"]
        assert len(deep) == 2, "the silent turn must not occupy a slot in the timeline"
        assert "Dropping chunk" in capsys.readouterr().out

    def test_dropped_turn_is_recorded_as_a_degradation(self, monkeypatch, tmp_path):
        pg = podcast_generator
        monkeypatch.setattr(pg, "_RUN_SEGMENTS", [])
        self._setup(monkeypatch, tmp_path, {"The dead turn."})

        pg.generate_audio_from_script("script", str(tmp_path / "episode.mp3"),
                                      theme_name="Test Theme")

        rows = [r for r in pg._RUN_SEGMENTS if r["name"] == "render/silent-take"]
        assert len(rows) == 1, "a silent take must reach the run report, and only once"
        assert rows[0]["status"] == "degraded"

    def test_silent_opening_turn_hands_the_music_overlap_to_the_next_one(
        self, monkeypatch, tmp_path
    ):
        # Dropping the turn that would have started the section must not leave
        # the intro music fading out into a gap.
        pg = podcast_generator
        self._setup(monkeypatch, tmp_path, {"Opening the debate here."})
        out = str(tmp_path / "episode.mp3")

        assert pg.generate_audio_from_script("script", out, theme_name="Test Theme") == out

        deep = [t for t in self._timeline(tmp_path) if t["section"] == "deep"]
        assert len(deep) == 2
        chapters = json.loads((tmp_path / "podcast_chapters.json").read_text())["chapters"]
        deep_start_ms = next(c for c in chapters if c["title"] == "Deep Dive")["startTime"] * 1000
        # The surviving first turn starts at the chapter mark (inside the music
        # fade), not a full heuristic gap after the music ended.
        assert deep[0]["start_ms"] == pytest.approx(deep_start_ms, abs=100)


class TestChunkSeams:
    """A turn over TTS_SEGMENT_MAX_CHARS renders as several calls. Each take is
    trimmed of its own head and tail, so a bare join rushed the one sentence
    break per turn that fell on a seam (120-185 ms on 2026-10-02, against a
    ~305 ms pause between sentences inside a take)."""

    def test_chunks_of_one_turn_are_joined_with_a_sentence_pause(self, monkeypatch, tmp_path):
        pg = podcast_generator
        _chirp_setup(monkeypatch, tmp_path)
        monkeypatch.setattr(pg, "_split_at_sentences",
                            lambda text, **k: [text, text] if text == "Closing it out." else [text])

        pg.generate_audio_from_script("script", str(tmp_path / "episode.mp3"),
                                      theme_name="Test Theme")

        turns = json.loads((tmp_path / "video_timeline.json").read_text())["turns"]
        last = [t for t in turns if t["section"] == "deep"][-1]
        assert last["dur_ms"] == 2 * 5000 + pg.TTS_CHUNK_GAP_MS

    def test_split_never_lands_inside_an_initialism(self):
        text = ("Elections BC results from 2024 show he was first elected as a B.C. "
                "Liberal and re-elected as a B.C. Conservative in the same riding. ") * 6
        chunks = podcast_generator._split_at_sentences(text, max_chars=120)
        assert len(chunks) > 1
        assert not any(c.rstrip().endswith("B.C.") for c in chunks)

    def test_split_never_lands_after_a_police_rank(self):
        # The first piece ends on the rank near the limit, so a split there is
        # the natural one: only the abbreviation rule keeps the name with it.
        text = ("The detachment spokesperson who answered questions about the fraud "
                "schemes this week was Cpl. Jennifer Cooper, who said the schemes "
                "often start with a phone call to a band office. ") * 3
        chunks = podcast_generator._split_at_sentences(text, max_chars=120)
        assert len(chunks) > 1
        assert not any(c.rstrip().endswith("Cpl.") for c in chunks)

    def test_split_still_breaks_at_real_sentence_ends(self):
        text = ("One short sentence here. " * 30).strip()
        chunks = podcast_generator._split_at_sentences(text, max_chars=100)
        assert len(chunks) > 1
        assert all(c.endswith(".") for c in chunks)


class TestHostPanningDuringRoundupAndDeepDive:
    """Riley/Casey get a subtle stereo separation in the news roundup and deep
    dive only — never the welcome, cold open, spoken credits, or community
    spotlight (PSA). Per-segment path only: Gemini synthesizes a
    whole section (both hosts) as one clip, so there's no per-speaker channel
    to pan there."""

    def test_pan_applied_only_to_roundup_and_deep_dive_turns(self, monkeypatch, tmp_path):
        pg = podcast_generator
        _chirp_setup(monkeypatch, tmp_path)

        pans = []

        class PanRecordingSegment(RichFakeSegment):
            def pan(self, amount=0.0):
                pans.append(amount)
                return self

            @staticmethod
            def from_mp3(*a, **k):
                return PanRecordingSegment(5000)

        monkeypatch.setattr(pg, "AudioSegment", PanRecordingSegment)
        out = str(tmp_path / "episode.mp3")

        assert pg.generate_audio_from_script("script", out, theme_name="Test Theme") == out

        # welcome (riley) → no pan; news (riley) → -0.15; deep dive
        # (riley, casey, riley) → -0.15, +0.15, -0.15; credits → no pan.
        assert pans == [
            pg.HOST_PAN["riley"],
            pg.HOST_PAN["riley"],
            pg.HOST_PAN["casey"],
            pg.HOST_PAN["riley"],
        ]

    def test_riley_panned_left_casey_panned_right(self):
        assert podcast_generator.HOST_PAN["riley"] < 0
        assert podcast_generator.HOST_PAN["casey"] > 0
        # Subtle, not hard-panned.
        assert abs(podcast_generator.HOST_PAN["riley"]) <= 0.3
        assert abs(podcast_generator.HOST_PAN["casey"]) <= 0.3


class TestTtsOnlyEmitsSidecars:
    """Regression: the bare TTS-only fallback must still write chapters + timeline
    sidecars with real section boundaries, else the video renderer collapses the
    whole episode into one 'Introduction' chapter and parks the weather slide at
    the mid-point (the ~10-min bug)."""

    def test_per_segment_path_writes_chapters_and_timeline(self, monkeypatch, tmp_path):
        pg = podcast_generator
        monkeypatch.setattr(pg, "AudioSegment", RichFakeSegment)
        monkeypatch.setattr(pg, "normalize_segment", lambda seg, *a, **k: seg)
        monkeypatch.setattr(pg, "trim_tts_silence", lambda seg, *a, **k: seg)
        monkeypatch.setattr(pg, "heuristic_gap_ms", lambda *a, **k: 0)
        monkeypatch.setattr(pg, "chirp_available", lambda: True)
        monkeypatch.setattr(pg, "OUTRO_MUSIC", _FakeMusicPath("outro"))
        monkeypatch.setattr(pg, "derive_episode_sidecar_path",
                            lambda audio, prefix: str(tmp_path / f"{prefix}.json"))
        monkeypatch.setattr(pg, "parse_script_into_segments", lambda script: {
            "preamble": [],
            "welcome": _turns("Welcome to the show everyone.", "Great to be here today."),
            "news": _turns("First headline of the day.", "An interesting development indeed."),
            "meta_moment": [],
            "community_spotlight": [],
            "deep_dive": _turns("Let's dig into the main topic.", "Plenty to unpack here."),
        })
        monkeypatch.setattr(pg, "generate_tts_for_segment",
                            lambda text, speaker, out: open(out, "wb").write(b"\x00"))

        out = str(tmp_path / "episode.mp3")
        result = pg.generate_audio_tts_only("script", out)
        assert result == out

        chapters = json.load(open(tmp_path / "podcast_chapters.json"))["chapters"]
        assert [c["title"] for c in chapters] == ["Introduction", "News Roundup", "Deep Dive"]
        starts = [c["startTime"] for c in chapters]
        # Real, monotonically advancing boundaries — not one whole-episode chapter
        assert starts[0] == 0
        assert starts == sorted(starts)
        assert starts[1] > 0 and starts[2] > starts[1]

        turns = json.load(open(tmp_path / "video_timeline.json"))["turns"]
        assert len(turns) == 6
        assert {t["speaker"] for t in turns} == {"riley", "casey"}
        assert [t["section"] for t in turns[:2]] == ["Introduction", "Introduction"]

    def test_meta_moment_included_in_fallback_sidecars(self, monkeypatch, tmp_path):
        # Regression: raw_sections used to omit meta_moment, silently dropping
        # that speech from TTS-only episodes.
        pg = podcast_generator
        monkeypatch.setattr(pg, "AudioSegment", RichFakeSegment)
        monkeypatch.setattr(pg, "normalize_segment", lambda seg, *a, **k: seg)
        monkeypatch.setattr(pg, "trim_tts_silence", lambda seg, *a, **k: seg)
        monkeypatch.setattr(pg, "heuristic_gap_ms", lambda *a, **k: 0)
        monkeypatch.setattr(pg, "chirp_available", lambda: True)
        monkeypatch.setattr(pg, "OUTRO_MUSIC", _FakeMusicPath("outro"))
        monkeypatch.setattr(pg, "derive_episode_sidecar_path",
                            lambda audio, prefix: str(tmp_path / f"{prefix}.json"))
        monkeypatch.setattr(pg, "parse_script_into_segments", lambda script: {
            "preamble": [],
            "welcome": _turns("Welcome to the show everyone.", "Great to be here today."),
            "news": _turns("First headline of the day.", "An interesting development indeed."),
            "meta_moment": _turns("A word about how this show is made.", "Full details in the notes."),
            "community_spotlight": [],
            "deep_dive": _turns("Let's dig into the main topic.", "Plenty to unpack here."),
        })
        monkeypatch.setattr(pg, "generate_tts_for_segment",
                            lambda text, speaker, out: open(out, "wb").write(b"\x00"))

        out = str(tmp_path / "episode.mp3")
        assert pg.generate_audio_tts_only("script", out) == out

        chapters = json.load(open(tmp_path / "podcast_chapters.json"))["chapters"]
        assert [c["title"] for c in chapters] == [
            "Introduction", "News Roundup", "Meta Moment", "Deep Dive"]
        starts = [c["startTime"] for c in chapters]
        assert starts == sorted(starts) and starts[2] > starts[1]

        turns = json.load(open(tmp_path / "video_timeline.json"))["turns"]
        meta_idx = [i for i, t in enumerate(turns) if t["section"] == "Meta Moment"]
        assert len(meta_idx) == 2
        # Meta Moment turns sit between the news and deep-dive turns
        assert turns[meta_idx[0] - 1]["section"] == "News Roundup"
        assert turns[meta_idx[-1] + 1]["section"] == "Deep Dive"
