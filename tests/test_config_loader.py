"""Tests for config_loader module."""

import pytest
from config_loader import (
    load_podcast_config,
    load_hosts_config,
    load_themes_config,
    load_credits_config,
    load_interests,
    load_prompts_config,
    load_psa_organizations,
    load_psa_events,
    load_bespoke_hosts,
    load_notable_dates,
    get_chirp_voice_for_host,
    get_theme_for_day,
    get_all_config,
    message_text,
    json_output_config,
)
from types import SimpleNamespace


class TestMessageText:
    """message_text must survive non-text leading blocks (e.g. ThinkingBlock
    from reasoning models like claude-sonnet-5), not crash on content[0].text."""

    def _block(self, btype, text=None):
        # ThinkingBlock has no .text attribute at all — SimpleNamespace omits it.
        return SimpleNamespace(type=btype, text=text) if text is not None else SimpleNamespace(type=btype)

    def test_plain_text_block(self):
        resp = SimpleNamespace(content=[self._block("text", "hello")])
        assert message_text(resp) == "hello"

    def test_skips_leading_thinking_block(self):
        resp = SimpleNamespace(content=[self._block("thinking"), self._block("text", "answer")])
        assert message_text(resp) == "answer"

    def test_joins_multiple_text_blocks(self):
        resp = SimpleNamespace(content=[self._block("text", "a"), self._block("text", "b")])
        assert message_text(resp) == "ab"

    def test_no_text_blocks_returns_empty(self):
        resp = SimpleNamespace(content=[self._block("thinking")])
        assert message_text(resp) == ""


class TestConfigLoader:
    def test_load_podcast_config(self):
        config = load_podcast_config()
        assert config["title"] == "Cariboo Signals"
        assert "url" in config
        assert "language" in config

    def test_load_hosts_config(self):
        hosts = load_hosts_config()
        assert "riley" in hosts
        assert "casey" in hosts
        assert hosts["riley"]["chirp_voice"] == "Leda"
        assert hosts["casey"]["chirp_voice"] == "Iapetus"

    def test_load_themes_config(self):
        themes = load_themes_config()
        assert len(themes) == 7
        for day in range(7):
            assert str(day) in themes
            assert "name" in themes[str(day)]

    def test_load_credits_config(self):
        credits = load_credits_config()
        assert "text" in credits
        assert "structured" in credits

    def test_load_interests(self):
        interests = load_interests()
        assert isinstance(interests, str)
        assert len(interests) > 0

    def test_load_prompts_config(self):
        prompts = load_prompts_config()
        assert "script_generation" in prompts
        # script_polish was an orphaned 4th copy of the voice-audit list with no
        # reader in the repo; it had already drifted out of sync with the live three.
        assert "script_polish" not in prompts
        assert "agentic_polish_and_factcheck" in prompts
        assert "template" in prompts["script_generation"]

    def test_get_chirp_voice_for_host(self):
        assert get_chirp_voice_for_host("riley") == "Leda"
        assert get_chirp_voice_for_host("casey") == "Iapetus"

    def test_get_theme_for_day(self):
        theme = get_theme_for_day(0)
        assert isinstance(theme, str)
        assert len(theme) > 0

    def test_load_psa_organizations(self):
        orgs = load_psa_organizations()
        assert isinstance(orgs, dict)
        assert len(orgs) > 0
        for org_id, org in orgs.items():
            assert "name" in org
            assert "weekdays" in org

    def test_load_psa_events(self):
        events = load_psa_events()
        assert isinstance(events, list)
        assert len(events) > 0
        for event in events:
            assert "name" in event
            assert "start_date" in event

    def test_get_all_config(self):
        config = get_all_config()
        assert set(config.keys()) == {"podcast", "hosts", "themes", "credits", "interests", "prompts", "psa_organizations", "psa_events", "blocklist", "super_cycles", "weekly_anchors", "ai_tells"}

    def test_configs_are_cached(self):
        """Verify lru_cache returns the same object on repeated calls."""
        a = load_podcast_config()
        b = load_podcast_config()
        assert a is b

    def test_load_bespoke_hosts(self):
        hosts = load_bespoke_hosts()
        assert isinstance(hosts, dict)
        assert len(hosts) > 0
        for key, host in hosts.items():
            assert "name" in host
            assert "voice" in host

    def test_load_bespoke_hosts_cached(self):
        a = load_bespoke_hosts()
        b = load_bespoke_hosts()
        assert a is b

    def test_load_notable_dates(self):
        dates = load_notable_dates()
        assert isinstance(dates, list)

    def test_load_notable_dates_cached(self):
        a = load_notable_dates()
        b = load_notable_dates()
        assert a is b


class TestJsonOutputConfig:
    """The API rejects an object schema that does not explicitly close itself,
    and the rejection only shows up as a 400 at the call site — which is how
    the roadmap distiller ran for two nights returning zero findings while its
    run stayed green. Stamping happens at this choke point so no schema in the
    repo can ship one level short again."""

    def test_every_object_node_is_closed(self):
        schema = json_output_config({
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {"type": "object", "properties": {"a": {"type": "string"}}},
                },
            },
        })["format"]["schema"]
        assert schema["additionalProperties"] is False
        assert schema["properties"]["items"]["items"]["additionalProperties"] is False

    def test_the_callers_schema_is_not_mutated(self):
        original = {"type": "object", "properties": {}}
        json_output_config(original)
        assert "additionalProperties" not in original

    def test_a_schema_that_already_says_so_is_unchanged(self):
        original = {"type": "object", "properties": {}, "additionalProperties": False}
        assert json_output_config(original)["format"]["schema"] == original

    def test_non_object_nodes_are_left_alone(self):
        schema = json_output_config(
            {"type": "object", "properties": {"n": {"type": "integer"}}}
        )["format"]["schema"]
        assert "additionalProperties" not in schema["properties"]["n"]


class TestIsProducerSender:
    """Attribution of inbound mail is decided from the raw From header at
    ingest, because the stored address is masked. Configured in
    config/blocklist.json alongside the other email routing rules."""

    AUTH = "mx.google.com; dkim=pass header.i=@gmail.com; spf=pass; dmarc=pass (p=NONE) header.from=gmail.com"

    def test_matches_the_configured_producer_address(self):
        from config_loader import is_producer_sender

        assert is_producer_sender("Pat Producer <producer.test@gmail.com>", self.AUTH)
        assert is_producer_sender("PRODUCER.TEST@GMAIL.COM", self.AUTH)

    def test_listener_address_is_not_the_producer(self):
        from config_loader import is_producer_sender

        assert not is_producer_sender("someone@example.com", self.AUTH)
        assert not is_producer_sender("", self.AUTH)

    def test_lookalikes_and_display_names_are_not_the_producer(self):
        from config_loader import is_producer_sender

        assert not is_producer_sender("producer.test@gmail.com.evil.test", self.AUTH)
        assert not is_producer_sender('"producer.test@gmail.com" <x@evil.test>', self.AUTH)
        assert not is_producer_sender("producer.test@gmail.com <x@evil.test>", self.AUTH)

    def test_unauthenticated_mail_is_not_the_producer(self):
        from config_loader import is_producer_sender

        assert not is_producer_sender("producer.test@gmail.com")
        assert not is_producer_sender("producer.test@gmail.com", "mx.google.com; dmarc=fail")
        # Only the receiving server's verdict counts, not one the sender wrote.
        assert not is_producer_sender("producer.test@gmail.com", "evil.test; dmarc=pass header.from=gmail.com")
        # A pass for some other domain says nothing about this address.
        assert not is_producer_sender("producer.test@gmail.com", "mx.google.com; dmarc=pass header.from=evil.test")

    def test_text_that_looks_like_a_pass_in_the_envelope_sender_is_not_one(self):
        """The envelope sender is the forger's to choose and is printed in the same header."""
        from config_loader import is_producer_sender

        for forged in (
            "mx.google.com; spf=pass (domain of dmarc=pass@evil.test) smtp.mailfrom=dmarc=pass@evil.test;"
            " dmarc=fail (p=NONE) header.from=gmail.com",
            'mx.google.com; spf=pass smtp.mailfrom="a; dmarc=pass header.from=gmail.com"@evil.test;'
            " dmarc=fail (p=NONE) header.from=gmail.com",
        ):
            assert not is_producer_sender("producer.test@gmail.com", forged)

    def test_a_folded_gmail_header_still_passes(self):
        from config_loader import is_producer_sender

        folded = ("mx.google.com;\r\n       dkim=pass header.i=@gmail.com header.s=20230601;\r\n"
                  "       spf=pass (google.com: domain of x@gmail.com designates 1.2.3.4 as permitted sender)"
                  " smtp.mailfrom=x@gmail.com;\r\n"
                  "       dmarc=pass (p=NONE sp=QUARANTINE dis=NONE) header.from=gmail.com")
        assert is_producer_sender("Pat Producer <producer.test@gmail.com>", folded)


class TestPronunciations:
    """The alias table moved from azure_tts.py to config/pronunciations.json on
    2026-09-23; OpenAI and Gemini both apply it with a naive str.replace."""

    def test_longer_names_precede_the_names_they_contain(self):
        from config_loader import load_pronunciations
        names = list(load_pronunciations())
        assert names, "pronunciations.json is empty or unreadable"
        for i, name in enumerate(names):
            for later in names[i + 1:]:
                assert name not in later, (
                    f"{later!r} contains {name!r} but comes after it, so it can never match")

    def test_ranks_and_the_tribune_address_are_spoken(self):
        """2026-12-10: "Cpl." was read as its letters and the Tribune's web
        address was misread."""
        from config_loader import load_pronunciations
        line = ("BC RCMP's spokesperson, Cpl. Jennifer Cooper, and Cst. Nihal Singh. "
                "wltribune.com reports it.")
        for word, alias in load_pronunciations().items():
            line = line.replace(word, alias)
        assert "Corporal Jennifer Cooper" in line and "Constable Nihal Singh" in line
        assert "double you el Tribune dot com reports" in line

    def test_aliases_carry_no_pause_markers(self):
        """OpenAI TTS reads a hyphen as an audible pause."""
        from config_loader import load_pronunciations
        for name, alias in load_pronunciations().items():
            assert "-" not in alias, (name, alias)
            assert not alias.isupper(), (name, alias)


class TestIpa:
    """2027-01-01: exact sounds for Chirp, beside the respellings."""

    # Google's US English phonemes for Text-to-Speech, longest first, and the marks.
    SOUNDS = ("aɪ aʊ eɪ oʊ ɔɪ ɑː iː uː ɔː p b t d k ɡ m n ŋ f v θ ð s z ʃ ʒ h l ɹ ʧ ʤ j w "
              "æ ə ɚ ɛ ɪ ʊ ʌ ˈ ˌ .").split()

    def _table(self):
        import json

        import config_loader
        return json.loads((config_loader.CONFIG_DIR / "pronunciations.json").read_text(encoding="utf-8"))["ipa"]

    def test_every_entry_has_a_respelling_a_source_and_sounds_chirp_lists(self):
        from config_loader import load_ipa, load_pronunciations
        aliases, table = load_pronunciations(), self._table()
        assert table and len(load_ipa()) == len(table)
        for name, entry in table.items():
            assert load_ipa()[aliases[name]] == entry["ipa"], name
            assert entry["source"].strip(), name
            rest = entry["ipa"].replace(" ", "")
            for sound in self.SOUNDS:
                rest = rest.replace(sound, "")
            assert rest == "", f"{name}: {rest!r} is not a US English sound"

    def test_a_broken_table_costs_the_sounds_only(self, monkeypatch, tmp_path):
        import config_loader
        (tmp_path / "pronunciations.json").write_text('{"aliases": {"A": "B"}, "ipa": {"C": {"ipa": "k"}}}')
        monkeypatch.setattr(config_loader, "CONFIG_DIR", tmp_path)
        for load in (config_loader.load_pronunciations, config_loader.load_ipa):
            monkeypatch.setattr(config_loader, load.__name__, load.__wrapped__)
        assert config_loader.load_ipa() == {}
        assert config_loader.load_pronunciations() == {"A": "B"}

    def test_the_acknowledged_nations_read_the_same_however_spelled(self):
        from config_loader import load_pronunciations
        table = load_pronunciations()
        assert table["Tŝilhqot'in"] == table["Tsilhqot'in"] == "Sillkohteen"  # BC guide: sill-ko-teen
        assert table["Secwépemc"] == table["Secwepemc"] == "Shuhweppum"  # Ministry of Education guide: She-whep-m


class TestUnaliasedIndigenousNames:
    """2026-11-08: "Kukpi7" and three Tŝilhqot'in communities aired with no
    respelling, read letter by letter; the producer heard it before any check did."""

    def test_the_names_that_aired_are_now_covered(self):
        import podcast_generator as pg
        line = ("**CASEY:** Williams Lake First Nation Kukpi7 Willie Sellars thanked them. "
                "The work spans the Tŝideldel, Tl'etinqox and Yunesit'in territories.")
        assert pg.unaliased_indigenous_names(line) == []

    def test_the_researched_names_are_covered(self):
        """2026-11-08 follow-up: the three most-aired names the first guide lacked."""
        import podcast_generator as pg
        line = ("**RILEY:** Tk'emlúps te Secwépemc and the St'át'imc Chiefs Council "
                "met at Yuneŝit'in and Tl'esqox, and Esk'etemc voted at the Esk'et Gym.")
        assert pg.unaliased_indigenous_names(line) == []

    def test_kwalaams_is_covered_from_the_bc_guide(self):
        """2026-12-06: Kw'alaams aired unmapped. The 2018 BC guide gives
        "Lax Kw'alaams Band: lacks-qwah-lambs"."""
        import podcast_generator as pg
        from config_loader import load_pronunciations
        line = "**RILEY:** Lax Kw'alaams signed it, and Kw'alaams members voted."
        assert pg.unaliased_indigenous_names(line) == []
        table = load_pronunciations()
        assert table["Lax Kw'alaams"] == "Lacks Kwahlams" and table["Kw'alaams"] == "Kwahlams"
        names = list(table)
        assert names.index("Lax Kw'alaams") < names.index("Kw'alaams")
    def test_mikmaw_is_covered_from_the_nova_scotia_guide(self):
        """2026-12-08: Mi'kmaw aired unmapped. Not a B.C. nation, so not in the BC
        guide; Nova Scotia's Treaty Education guide gives meeg-gah-maw / meeg-gah-mah."""
        import podcast_generator as pg
        line = "**CASEY:** A Mi'kmaw scholar spoke for the Mi'kmaq of Nova Scotia."
        assert pg.unaliased_indigenous_names(line) == []

    def test_tenneh_is_covered_derived_from_lheidli_tenneh(self):
        """2026-12-29: T'enneh aired unmapped in a development corporation's name.
        Derived from the table's Lheidli T'enneh entry at the producer's decision."""
        import podcast_generator as pg
        from config_loader import load_pronunciations
        line = "**CASEY:** Tano T'enneh Enterprises is the Lheidli T'enneh First Nation's arm."
        assert pg.unaliased_indigenous_names(line) == []
        table = load_pronunciations()
        assert table["T'enneh"] == "Denay"
        for word, alias in table.items():
            line = line.replace(word, alias)
        assert "Tano Denay Enterprises" in line and "Claytclay Denay First Nation" in line

    def test_a_new_name_is_reported_and_english_is_not(self):
        import podcast_generator as pg
        line = ("**RILEY:** The Lhoosk'uz Dené Nation's chief said it's Riley's call; "
                "the Tŝilhqot'in won't wait, and Nuxalk'mc elders spoke. ʔAqam too.")
        assert pg.unaliased_indigenous_names(line) == ["Lhoosk'uz", "Nuxalk'mc", "ʔAqam"]

    def test_surnames_and_model_numbers_are_not_names(self):
        """Over 284 committed scripts these were the check's only false hits."""
        import podcast_generator as pg
        line = "**CASEY:** Kevin O'Leary, the Sony A7R, an HX711 board and SD73 trustees."
        assert pg.unaliased_indigenous_names(line) == []


class TestModelSwitch:
    def test_thinking_off_follows_the_model(self):
        from config_loader import thinking_off
        assert thinking_off("claude-sonnet-5") == {"type": "disabled"}
        assert thinking_off("claude-sonnet-5-5") == {"type": "between_tools"}
        assert thinking_off("claude-haiku-5-5") == {"type": "disabled"}
        for model in ("claude-opus-5-5", "claude-opus-5-6", "claude-sonnet-5-6"):
            assert thinking_off(model) == {"type": "adaptive"}
        assert thinking_off("claude-opus-5") == {"type": "disabled"}

    def test_quick_call_leaves_the_current_models_requests_alone(self):
        from config_loader import quick_call
        assert quick_call("claude-haiku-5-5", 300) == {
            "thinking": {"type": "disabled"}, "max_tokens": 300}
        assert quick_call("claude-sonnet-5-5", 300, {"format": "f"}) == {
            "thinking": {"type": "between_tools"}, "max_tokens": 300,
            "output_config": {"format": "f"}}

    def test_quick_call_makes_room_where_thinking_cannot_be_turned_off(self):
        from config_loader import THINKING_HEADROOM, quick_call
        assert quick_call("claude-sonnet-5-6", 300, {"format": "f"}) == {
            "thinking": {"type": "adaptive"}, "max_tokens": 300 + THINKING_HEADROOM,
            "output_config": {"effort": "low", "format": "f"}}

    def test_an_empty_variable_means_the_default(self, monkeypatch):
        """GitHub passes an unset repository variable as an empty string."""
        import importlib
        import config_loader
        monkeypatch.setenv("CLAUDE_SONNET_MODEL", "")
        try:
            assert importlib.reload(config_loader).SONNET_MODEL == "claude-haiku-5-5"
            monkeypatch.setenv("CLAUDE_SONNET_MODEL", "claude-sonnet-5-5")
            assert importlib.reload(config_loader).SONNET_MODEL == "claude-sonnet-5-5"
        finally:
            monkeypatch.delenv("CLAUDE_SONNET_MODEL")
            importlib.reload(config_loader)


def test_an_unset_producer_secret_warns(monkeypatch, capsys):
    import config_loader
    # Without PRODUCER_EMAILS the producer's own mail reads as a listener's: say so in the log.
    monkeypatch.delenv("PRODUCER_EMAILS", raising=False)
    monkeypatch.setattr(config_loader, "_warned_producer", False, raising=False)
    config_loader.is_producer_sender("x@gmail.com", "dmarc=pass header.from=gmail.com")
    assert "PRODUCER_EMAILS" in capsys.readouterr().err
