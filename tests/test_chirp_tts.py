"""Chirp 3 HD as the nightly voice: preflight, canary, and the per-turn fallback."""

import pytest

import podcast_generator as pg

GONE = RuntimeError("Error code: 404 - {'error': {'code': 'model_not_found'}}")
DENIED = RuntimeError("Chirp HTTP 403: Cloud Text-to-Speech API has not been used")
TIMEOUT = RuntimeError("Read timed out")


@pytest.fixture(autouse=True)
def _chirp_night(monkeypatch):
    monkeypatch.setattr(pg, "TTS_PROVIDER", "chirp")
    monkeypatch.setattr(pg, "USE_GEMINI_TTS", False)
    monkeypatch.setattr(pg, "_tts_provider_used", None)
    monkeypatch.setattr(pg, "_tts_providers_rendered", [])
    monkeypatch.setattr(pg, "chirp_available", lambda: True)
    monkeypatch.setattr(pg, "get_openai_client", lambda: object())


@pytest.fixture
def degraded(monkeypatch):
    rows = []
    monkeypatch.setattr(pg, "degrade", lambda name, detail: rows.append(name))
    return rows


def _probes(monkeypatch, chirp, openai):
    monkeypatch.setattr(pg, "_probe_chirp", lambda: chirp)
    monkeypatch.setattr(pg, "_probe_openai_tts", lambda: openai)


@pytest.mark.parametrize("exc,refused", [
    (GONE, True), (DENIED, True), (TIMEOUT, False),
    (RuntimeError("Chirp HTTP 503: unavailable"), False),
    (RuntimeError("Error code: 429 - rate limit"), False),
    (RuntimeError("Error code: 429 - insufficient_quota"), True),
])
def test_refusal_is_told_apart_from_a_blip(exc, refused):
    assert bool(pg._tts_refusal(exc)) is refused


class TestPreflight:
    def test_healthy_chirp_never_asks_openai(self, monkeypatch, degraded):
        monkeypatch.setattr(pg, "_probe_chirp", lambda: None)
        monkeypatch.setattr(pg, "_probe_openai_tts", lambda: pytest.fail("asked OpenAI"))
        pg._check_tts_budget()
        assert degraded == []

    def test_openai_carries_the_night(self, monkeypatch, degraded):
        _probes(monkeypatch, DENIED, None)
        pg._check_tts_budget()
        assert degraded == ["script/budget-preflight"]

    def test_stops_before_spending_when_both_refuse(self, monkeypatch):
        _probes(monkeypatch, DENIED, GONE)
        with pytest.raises(SystemExit) as e:
            pg._check_tts_budget()
        assert e.value.code == pg.EXIT_RENDER_FAILED

    def test_empty_openai_balance_keeps_its_own_exit_code(self, monkeypatch):
        _probes(monkeypatch, DENIED, RuntimeError("insufficient_quota"))
        with pytest.raises(SystemExit) as e:
            pg._check_tts_budget()
        assert e.value.code == pg.EXIT_CREDITS_EXHAUSTED

    def test_a_blip_does_not_cost_the_day(self, monkeypatch):
        _probes(monkeypatch, TIMEOUT, GONE)
        pg._check_tts_budget()

    def test_local_run_with_no_tts_is_left_alone(self, monkeypatch):
        monkeypatch.setattr(pg, "chirp_available", lambda: False)
        monkeypatch.setattr(pg, "get_openai_client", lambda: None)
        pg._check_tts_budget()


class TestCanary:
    def test_pins_openai_before_any_audio(self, monkeypatch, degraded):
        _probes(monkeypatch, DENIED, None)
        assert pg._run_chirp_canary() is True
        assert pg.get_active_tts_provider() == "openai"
        assert degraded == ["render/chirp-canary"]

    def test_nothing_left_to_render_with(self, monkeypatch, degraded):
        _probes(monkeypatch, DENIED, None)
        monkeypatch.setattr(pg, "get_openai_client", lambda: None)
        assert pg._run_chirp_canary() is False


class TestTurnFallback:
    def _render(self, monkeypatch, failure):
        used = []

        def take(text, speaker, out):
            used.append(pg.get_active_tts_provider())
            if used[-1] == "chirp":
                raise failure
        monkeypatch.setattr(pg, "_render_take", take)
        return used

    def test_failed_turn_moves_the_rest_to_openai(self, monkeypatch, degraded):
        used = self._render(monkeypatch, DENIED)
        pg.generate_tts_for_segment("One.", "riley", "x")
        pg.generate_tts_for_segment("Two.", "casey", "x")
        assert used == ["chirp", "openai", "openai"]
        assert degraded == ["render/tts-provider-fallback"]

    def test_silent_take_is_the_callers_to_cut(self, monkeypatch, degraded):
        self._render(monkeypatch, pg.SilentTakeError("silent"))
        with pytest.raises(pg.SilentTakeError):
            pg.generate_tts_for_segment("One.", "riley", "x")
        assert pg.get_active_tts_provider() == "chirp"

    def test_without_openai_the_error_surfaces(self, monkeypatch):
        self._render(monkeypatch, DENIED)
        monkeypatch.setattr(pg, "get_openai_client", lambda: None)
        with pytest.raises(RuntimeError, match="403"):
            pg.generate_tts_for_segment("One.", "riley", "x")


def test_hosts_have_the_chosen_voices():
    assert pg.get_chirp_voice_for_host("riley") == "Leda"
    assert pg.get_chirp_voice_for_host("casey") == "Iapetus"


@pytest.mark.parametrize("apostrophe", ["'", "’"])
def test_bc_possessive_loses_the_periods_chirp_spells_out(apostrophe):
    # 2026-12-31: Chirp read "B.C.'s" as "B C ess".
    from config_loader import load_pronunciations
    text = f"On December 15th, B.C.{apostrophe}s Attorney General left B.C. today."
    for word, alias in load_pronunciations().items():
        text = text.replace(word, alias)
    assert text == "On December 15th, BC's Attorney General left B.C. today."
