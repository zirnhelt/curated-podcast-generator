"""Chirp 3 HD audition in evaluate_tts.py: request shape, pairs, failure reporting."""

import base64
from pathlib import Path
from types import SimpleNamespace

import pytest

import evaluate_tts
import gemini_tts
import podcast_generator as pg


def test_payload_names_the_chirp_voice_and_carries_speed():
    payload = pg._chirp_payload("Hello.", "Charon", 1.1)
    assert payload["voice"]["name"] == "en-US-Chirp3-HD-Charon"
    assert payload["audioConfig"]["speakingRate"] == 1.1
    assert payload["input"] == {"text": "Hello."}


def test_default_pairs_cover_the_four_requested_voices_once():
    pairs = evaluate_tts._parse_voice_pairs("", evaluate_tts.CHIRP_PAIR_CANDIDATES)
    assert sorted(v for p in pairs for v in p) == ["Charon", "Iapetus", "Kore", "Leda"]


def test_synthesize_decodes_audio_and_surfaces_google_errors(monkeypatch):
    import requests
    monkeypatch.setattr(gemini_tts, "_cloud_access_token", lambda: "tok")
    monkeypatch.setattr(pg, "AudioSegment", SimpleNamespace(from_file=lambda buf, format: SimpleNamespace(
        export=lambda out, format, bitrate: out.write(b"mp3:" + buf.read()))))
    ok = SimpleNamespace(
        status_code=200, json=lambda: {"audioContent": base64.b64encode(b"wav").decode()})
    monkeypatch.setattr(requests, "post", lambda *a, **k: ok)
    assert pg._chirp_synthesize("Hi.", "Kore", 1.0) == b"mp3:wav"

    denied = SimpleNamespace(status_code=403, text="API not\n enabled")
    monkeypatch.setattr(requests, "post", lambda *a, **k: denied)
    with pytest.raises(RuntimeError, match="Chirp HTTP 403: API not enabled"):
        pg._chirp_synthesize("Hi.", "Kore", 1.0)


def test_pitch_speaks_faster_then_slows_the_clip_by_the_same_factor(monkeypatch):
    import requests
    sent, exported = {}, {}

    class Take:
        frame_rate, raw_data = 24000, b"pcm"

        def _spawn(self, data, overrides):
            exported.update(overrides)
            return self

        def export(self, out, **kwargs):
            exported.update(kwargs)

    monkeypatch.setattr(gemini_tts, "_cloud_access_token", lambda: "tok")
    monkeypatch.setattr(pg, "AudioSegment", SimpleNamespace(from_file=lambda buf, format: Take()))
    monkeypatch.setattr(requests, "post", lambda *a, **k: sent.update(k["json"]) or SimpleNamespace(
        status_code=200, json=lambda: {"audioContent": ""}))
    pg._chirp_synthesize("Hi.", "Leda", 1.0, -1)
    assert sent["audioConfig"]["speakingRate"] == pytest.approx(1.0595, abs=1e-4)
    assert exported["frame_rate"] == 22653
    assert exported["parameters"] == ["-ar", "24000"]


def test_audition_maps_hosts_to_voices_and_one_failure_does_not_stop_the_rest(monkeypatch):
    calls = []

    def fake_stitch(seg_list, section, out, synthesize):
        for seg in seg_list:
            synthesize(seg["text"], seg["speaker"])
        return out, 1.0, 1.0

    def fake_synth(text, voice, speed, pitch):
        if voice == "Kore":
            raise RuntimeError("Chirp HTTP 400: bad voice")
        calls.append((voice, speed, pitch))
        return b""

    monkeypatch.setattr(evaluate_tts, "_stitch_section", fake_stitch)
    monkeypatch.setattr(pg, "_chirp_synthesize", fake_synth)
    segs = [{"speaker": "riley", "text": "One."}, {"speaker": "casey", "text": "Two."}]
    ok = evaluate_tts._audition_chirp(
        segs, "deep_dive", list(evaluate_tts.CHIRP_PAIR_CANDIDATES), Path("."))
    assert ok is False
    assert calls == [("Leda", 1.0, -1), ("Iapetus", 1.1, 0)]
