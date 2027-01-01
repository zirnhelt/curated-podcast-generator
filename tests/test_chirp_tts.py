"""Chirp 3 HD, the nightly voice: preflight, canary, exact sounds, and what a failure costs."""

import types

import pytest

import podcast_generator as pg

DENIED = RuntimeError("Chirp HTTP 403: Cloud Text-to-Speech API has not been used")
UNPAID = RuntimeError("Chirp HTTP 403: This API method requires billing to be enabled.")
DOWN = RuntimeError("Chirp HTTP 503: unavailable")


@pytest.fixture(autouse=True)
def _chirp_night(monkeypatch):
    monkeypatch.setattr(pg, "USE_GEMINI_TTS", False)
    monkeypatch.setattr(pg, "_tts_provider_used", None)
    monkeypatch.setattr(pg, "_tts_providers_rendered", [])
    monkeypatch.setattr(pg, "_tts_out_of_credits", False)
    monkeypatch.setattr(pg, "_refused_takes", 0)
    monkeypatch.setattr(pg, "chirp_available", lambda: True)
    monkeypatch.setattr(pg, "get_openai_client", lambda: pytest.fail("asked OpenAI for a voice"))


@pytest.fixture
def degraded(monkeypatch):
    rows = []
    monkeypatch.setattr(pg, "degrade", lambda name, detail: rows.append(name))
    return rows


def _probe(monkeypatch, exc):
    monkeypatch.setattr(pg, "_probe_chirp", lambda *a: exc)


@pytest.mark.parametrize("exc,refused", [
    (DENIED, True), (UNPAID, True), (DOWN, False),
    (RuntimeError("Read timed out"), False),
    (RuntimeError("Chirp HTTP 429: RESOURCE_EXHAUSTED"), False),
    (RuntimeError("no Google credentials configured"), True),
])
def test_refusal_is_told_apart_from_a_blip(exc, refused):
    assert bool(pg._tts_refusal(exc)) is refused


class TestPreflight:
    def test_healthy_chirp_passes_quietly(self, monkeypatch, degraded):
        _probe(monkeypatch, None)
        pg._check_tts_budget()
        assert degraded == []

    @pytest.mark.parametrize("exc,code", [
        (DENIED, pg.EXIT_RENDER_FAILED), (UNPAID, pg.EXIT_CREDITS_EXHAUSTED)])
    def test_stops_before_spending_when_chirp_refuses(self, monkeypatch, exc, code):
        _probe(monkeypatch, exc)
        with pytest.raises(SystemExit) as e:
            pg._check_tts_budget()
        assert e.value.code == code

    def test_a_blip_does_not_cost_the_day(self, monkeypatch):
        _probe(monkeypatch, DOWN)
        pg._check_tts_budget()

    def test_local_run_with_no_tts_is_left_alone(self, monkeypatch):
        monkeypatch.setattr(pg, "chirp_available", lambda: False)
        pg._check_tts_budget()

    @pytest.mark.parametrize("chirp_configured", [True, False])
    def test_a_refusal_goes_on_once_the_backup_is_installed(self, monkeypatch, degraded,
                                                            chirp_configured):
        _probe(monkeypatch, UNPAID)
        monkeypatch.setattr(pg, "chirp_available", lambda: chirp_configured)
        monkeypatch.setattr(pg.kokoro_tts, "enabled", lambda: True)
        monkeypatch.setattr(pg.kokoro_tts, "prepare", lambda: None)
        pg._check_tts_budget()
        assert degraded == ["script/budget-preflight"]

    def test_a_refusal_stops_the_day_when_the_backup_cannot_install(self, monkeypatch, degraded):
        def prepare():
            raise RuntimeError("Hugging Face is down")
        _probe(monkeypatch, UNPAID)
        monkeypatch.setattr(pg.kokoro_tts, "enabled", lambda: True)
        monkeypatch.setattr(pg.kokoro_tts, "prepare", prepare)
        with pytest.raises(SystemExit) as e:
            pg._check_tts_budget()
        assert e.value.code == pg.EXIT_CREDITS_EXHAUSTED
        assert degraded == ["render/kokoro-failed"]

    @pytest.mark.parametrize("gemini_answers", [True, False])
    def test_gemini_night_needs_one_of_the_two(self, monkeypatch, degraded, gemini_answers):
        monkeypatch.setattr(pg, "USE_GEMINI_TTS", True)
        monkeypatch.setattr(pg, "gemini_canary", lambda: "model" if gemini_answers else None)
        _probe(monkeypatch, DENIED)
        if gemini_answers:
            pg._check_tts_budget()
            assert degraded == ["script/budget-preflight"]
        else:
            with pytest.raises(SystemExit):
                pg._check_tts_budget()


class TestCanary:
    def test_answering_chirp_goes_ahead(self, monkeypatch, degraded):
        _probe(monkeypatch, None)
        assert pg._run_chirp_canary() is True
        assert degraded == []

    @pytest.mark.parametrize("exc,out_of_credits", [(DENIED, False), (UNPAID, True)])
    def test_failure_is_reported_with_its_kind(self, monkeypatch, degraded, exc, out_of_credits):
        _probe(monkeypatch, exc)
        assert pg._run_chirp_canary() is False
        assert degraded == ["render/chirp-canary"]
        assert pg._tts_out_of_credits is out_of_credits

    def test_no_credentials_is_a_failure_not_a_crash(self, monkeypatch, degraded):
        monkeypatch.setattr(pg, "chirp_available", lambda: False)
        assert pg._run_chirp_canary() is False
        assert degraded == ["render/chirp-canary"]


class TestTurnFailure:
    def _synthesis(self, monkeypatch, *outcomes):
        """_chirp_synthesize answering with each outcome in turn, the last one forever."""
        calls = []

        def synthesize(text, voice, speed, pitch):
            outcome = outcomes[min(len(calls), len(outcomes) - 1)]
            calls.append(voice)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        monkeypatch.setattr(pg, "_chirp_synthesize", synthesize)
        monkeypatch.setattr("time.sleep", lambda s: None)
        take = types.SimpleNamespace(max_dBFS=-3.0)
        monkeypatch.setattr(pg, "AudioSegment", types.SimpleNamespace(from_mp3=lambda p: take))
        monkeypatch.setattr(pg, "_is_silent_take", lambda t: False)
        return calls

    @pytest.mark.parametrize("blip", [500, 502, 503, 504, 429])
    def test_a_blip_is_ridden_out(self, monkeypatch, tmp_path, blip):
        calls = self._synthesis(monkeypatch, RuntimeError(f"Chirp HTTP {blip}: x"), DOWN, b"mp3")
        pg.generate_tts_for_segment("One.", "riley", str(tmp_path / "x.mp3"))
        assert len(calls) == 3
        assert (tmp_path / "x.mp3").read_bytes() == b"mp3"

    @pytest.mark.parametrize("failure,tries", [(DOWN, 1 + pg.CHIRP_TAKE_RETRIES), (DENIED, 1)])
    def test_a_lasting_failure_names_itself(self, monkeypatch, tmp_path, failure, tries):
        calls = self._synthesis(monkeypatch, failure)
        with pytest.raises(pg.VoiceFailedError, match="riley turn.*Chirp HTTP"):
            pg.generate_tts_for_segment("One.", "riley", str(tmp_path / "x.mp3"))
        assert len(calls) == tries

    def test_a_refused_line_is_cut_until_there_are_too_many(self, monkeypatch, tmp_path):
        calls = self._synthesis(monkeypatch, RuntimeError("Chirp HTTP 400: INVALID_ARGUMENT"))
        for _ in range(pg.MAX_REFUSED_TAKES):
            with pytest.raises(pg.RefusedTakeError, match="HTTP 400"):
                pg.generate_tts_for_segment("One.", "riley", str(tmp_path / "x.mp3"))
        with pytest.raises(pg.VoiceFailedError):
            pg.generate_tts_for_segment("One.", "riley", str(tmp_path / "x.mp3"))
        assert len(calls) == pg.MAX_REFUSED_TAKES + 1, "a refusal is not worth a retry"

    def test_silent_take_is_the_callers_to_cut(self, monkeypatch):
        def silent(*a):
            raise pg.SilentTakeError("silent")
        monkeypatch.setattr(pg, "_render_take", silent)
        with pytest.raises(pg.SilentTakeError):
            pg.generate_tts_for_segment("One.", "riley", "x")


@pytest.mark.parametrize("apostrophe", ["'", "’"])
def test_bc_possessive_loses_the_periods_chirp_spells_out(apostrophe):
    # 2026-12-31: Chirp read "B.C.'s" as "B C ess".
    from config_loader import load_pronunciations
    text = f"On December 15th, B.C.{apostrophe}s Attorney General left B.C. today."
    for word, alias in load_pronunciations().items():
        text = text.replace(word, alias)
    assert text == "On December 15th, BC's Attorney General left B.C. today."


class TestExactSounds:
    """IPA rides beside the respelling, so losing it costs the sounds and never the line."""

    @pytest.fixture(autouse=True)
    def _table(self, monkeypatch):
        monkeypatch.setattr(pg, "load_ipa", lambda: {"Kwenell": "kwəˈnɛl", "Dahkel": "dɑːkɛl"})
        monkeypatch.setattr(pg, "_refused_ipa", set())

    @pytest.fixture
    def google(self, monkeypatch):
        """Google answering with each status in turn. Returns the request inputs it was sent."""
        import base64

        import gemini_tts
        sent, statuses = [], []

        def post(url, json, **kwargs):
            sent.append(json["input"])
            return types.SimpleNamespace(
                status_code=statuses.pop(0) if statuses else 200, text="INVALID_ARGUMENT",
                json=lambda: {"audioContent": base64.b64encode(b"wav").decode()})
        monkeypatch.setattr(pg.requests, "post", post)
        monkeypatch.setattr(gemini_tts, "_cloud_access_token", lambda: "tok")
        monkeypatch.setattr(pg, "AudioSegment", types.SimpleNamespace(
            from_file=lambda buf, format: types.SimpleNamespace(
                export=lambda out, **kwargs: out.write(b"mp3"))))
        return types.SimpleNamespace(sent=sent, statuses=statuses)

    def test_a_name_goes_out_respelled_with_its_sounds(self, google):
        pg._chirp_synthesize("Kwenell's mayor spoke.", "Leda", 1.0)
        assert google.sent == [{"text": "Kwenell's mayor spoke.", "customPronunciations": {
            "pronunciations": [{"phrase": "Kwenell", "phoneticEncoding": "PHONETIC_ENCODING_IPA",
                                "pronunciation": "kwəˈnɛl"}]}}]

    @pytest.mark.parametrize("text", ["No names here.", "Kwenellian is another word."])
    def test_a_line_without_a_name_is_sent_as_before(self, google, text):
        pg._chirp_synthesize(text, "Leda", 1.0)
        assert google.sent == [{"text": text}]

    def test_refused_sounds_cost_the_sounds_and_not_the_line(self, google, degraded):
        google.statuses[:] = [400, 200]
        assert pg._chirp_synthesize("In Kwenell.", "Leda", 1.0) == b"mp3"
        assert google.sent[1] == {"text": "In Kwenell."}
        assert degraded == ["render/refused-ipa"]
        pg._chirp_synthesize("Kwenell and Dahkel.", "Leda", 1.0)
        phrases = [p["phrase"] for p in google.sent[2]["customPronunciations"]["pronunciations"]]
        assert phrases == ["Dahkel"], "a refused name stays off for the run, the others stay on"

    def test_a_line_refused_either_way_is_the_callers_to_cut(self, google, degraded):
        google.statuses[:] = [400, 400]
        with pytest.raises(RuntimeError, match="Chirp HTTP 400"):
            pg._chirp_synthesize("In Kwenell.", "Leda", 1.0)
        assert degraded == [] and not pg._refused_ipa, "the words were at fault, not the sounds"

    def test_an_outage_is_not_blamed_on_the_sounds(self, google):
        google.statuses[:] = [503]
        with pytest.raises(RuntimeError, match="Chirp HTTP 503"):
            pg._chirp_synthesize("In Kwenell.", "Leda", 1.0)
        assert len(google.sent) == 1
