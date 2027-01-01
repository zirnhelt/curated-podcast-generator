"""Tests for the two per-take checksums in generate_tts_for_segment.

Duration: a truncated take (the voice silently dropping words) used to only
print a warning — the published transcript is built from the segment's
*real* measured duration, so a caption window still gets sized to whatever
audio actually rendered, but the text shown is the full (untruncated)
script line. The listener hears a shorter clip than the caption implies
actually got spoken. One retry usually recovers the full-length take.

Amplitude: a take can also come back the right length and completely
silent, which the duration check by construction cannot see. 2026-08-16
shipped 27s of digital silence in the middle of the deep dive that way.
"""

import io

import pytest

import podcast_generator as pg



AUDIBLE_DBFS = -3.0   # what a real take peaks at
SILENT_DBFS = -90.0   # what digital silence reads as


class FakeAudio:
    """Length+peak stand-in for an mp3 AudioSegment, keyed off the content bytes."""

    def __init__(self, duration_ms, max_dBFS=AUDIBLE_DBFS):
        self.duration_ms = duration_ms
        self.max_dBFS = max_dBFS

    def __len__(self):
        return self.duration_ms


def _content(duration_ms: int, peak_dbfs: float = AUDIBLE_DBFS) -> bytes:
    return f"{duration_ms}|{peak_dbfs}".encode()


def _decode(raw: bytes) -> FakeAudio:
    duration, _, peak = raw.decode().partition("|")
    return FakeAudio(int(duration), float(peak))


def _duration_of(path) -> int:
    return _decode(path.read_bytes()).duration_ms


class FakeAudioSegmentCls:
    """Decodes duration+peak from the fake TTS response bytes on disk / passed in."""

    @staticmethod
    def from_mp3(path):
        with open(path, "rb") as f:
            return _decode(f.read())

    @staticmethod
    def from_file(fileobj, format=None):
        return _decode(fileobj.read())


class FakeChirp:
    """Stands in for _chirp_synthesize, answering with each take in turn."""

    def __init__(self, takes):
        # Each take is either a duration, or a (duration, peak_dbfs) pair.
        self._takes = [t if isinstance(t, tuple) else (t, AUDIBLE_DBFS) for t in takes]
        self.calls = 0
        self.sent = None

    def __call__(self, text, voice, speed, pitch):
        self.calls += 1
        self.sent = (text, voice, speed, pitch)
        duration_ms, peak = self._takes[min(self.calls, len(self._takes)) - 1]
        return _content(duration_ms, peak)


TEXT = " ".join(["word"] * 20)  # 20 words, well above the 10-word floor


@pytest.fixture(autouse=True)
def _patch_tts_deps(monkeypatch):
    monkeypatch.setattr(pg, "AudioSegment", FakeAudioSegmentCls)
    monkeypatch.setattr(pg, "get_speed_for_host", lambda host: 1.0)


class TestTTSDurationRetry:
    def test_full_length_take_does_not_retry(self, monkeypatch, tmp_path):
        # Comfortably above _expected_speech_ms for 20 words; no retry.
        chirp = FakeChirp([8000])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)

        out = tmp_path / "seg.mp3"
        pg.generate_tts_for_segment(TEXT, "riley", str(out))

        assert chirp.calls == 1
        assert _duration_of(out) == 8000

    def test_short_take_retries_and_keeps_longer_result(self, monkeypatch, tmp_path, capsys):
        # First take is 50% of expected (well under the 0.80 threshold);
        # retry comes back full-length and should be what's on disk after.
        chirp = FakeChirp([4000, 8000])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)

        out = tmp_path / "seg.mp3"
        pg.generate_tts_for_segment(TEXT, "riley", str(out))

        assert chirp.calls == 2
        assert _duration_of(out) == 8000
        err = capsys.readouterr().out
        assert "possible word omission, retrying once" in err
        assert "Retry didn't recover" not in err

    def test_retry_still_short_keeps_longer_of_the_two_and_warns(self, monkeypatch, tmp_path, capsys):
        # Neither take clears the 0.80 threshold; keep whichever is longer
        # (the retry, at 4500ms) and warn that the retry didn't fully recover.
        chirp = FakeChirp([4000, 4500])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)

        out = tmp_path / "seg.mp3"
        pg.generate_tts_for_segment(TEXT, "riley", str(out))

        assert chirp.calls == 2
        assert _duration_of(out) == 4500
        out_text = capsys.readouterr().out
        assert "Retry didn't recover the missing words either" in out_text

    def test_retry_worse_than_original_keeps_original(self, monkeypatch, tmp_path):
        # Retry regresses (3000ms < the original 4000ms) — the original,
        # still-short take should be kept rather than the worse retry.
        chirp = FakeChirp([4000, 3000])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)

        out = tmp_path / "seg.mp3"
        pg.generate_tts_for_segment(TEXT, "riley", str(out))

        assert chirp.calls == 2
        assert _duration_of(out) == 4000

    def test_silent_longer_retry_falls_back_to_the_first_take(self, monkeypatch, tmp_path):
        # A short first take's retry came back longer and silent: it used to be
        # kept on length alone, shipping dead air the first-take check exists
        # to stop.
        monkeypatch.setattr(pg, "_RUN_SEGMENTS", [])
        chirp = FakeChirp([(4000, AUDIBLE_DBFS), (8000, SILENT_DBFS)])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)

        out = tmp_path / "seg.mp3"
        pg.generate_tts_for_segment(TEXT, "riley", str(out))

        assert chirp.calls == 2
        kept = FakeAudioSegmentCls.from_mp3(str(out))
        assert len(kept) == 4000 and kept.max_dBFS == AUDIBLE_DBFS
        assert any(r["name"] == "render/tts-silent-retry" for r in pg._RUN_SEGMENTS)

    def test_speed_multiplier_scales_expected_duration(self, monkeypatch, tmp_path):
        # speed=1.1 means ~10% shorter audio is expected and should not
        # itself trip the "possible word omission" retry.
        monkeypatch.setattr(pg, "get_speed_for_host", lambda host: 1.1)
        chirp = FakeChirp([int(8000 / 1.1)])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)

        out = tmp_path / "seg.mp3"
        pg.generate_tts_for_segment(TEXT, "casey", str(out))

        assert chirp.calls == 1


class TestTTSSilentTake:
    def test_audible_take_does_not_retry(self, monkeypatch, tmp_path):
        chirp = FakeChirp([(8000, AUDIBLE_DBFS)])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)

        out = tmp_path / "seg.mp3"
        pg.generate_tts_for_segment(TEXT, "riley", str(out))

        assert chirp.calls == 1

    def test_silent_take_retries_and_keeps_audible_result(self, monkeypatch, tmp_path, capsys):
        # The silent take is the *right length* for its text, so the duration
        # ratio is 1.0 — only the peak level can catch it.
        chirp = FakeChirp([(8000, SILENT_DBFS), (8000, AUDIBLE_DBFS)])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)

        out = tmp_path / "seg.mp3"
        pg.generate_tts_for_segment(TEXT, "riley", str(out))

        assert chirp.calls == 2
        assert FakeAudioSegmentCls.from_mp3(str(out)).max_dBFS == AUDIBLE_DBFS
        assert "of silence for riley" in capsys.readouterr().out

    def test_two_silent_takes_raise(self, monkeypatch, tmp_path):
        chirp = FakeChirp([(8000, SILENT_DBFS), (8000, SILENT_DBFS)])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)

        out = tmp_path / "seg.mp3"
        with pytest.raises(pg.SilentTakeError):
            pg.generate_tts_for_segment(TEXT, "riley", str(out))

        assert chirp.calls == 2

    def test_silence_is_caught_even_when_duration_check_would_pass(self, monkeypatch, tmp_path):
        # Regression for 2026-08-16: a full-length silent take sailed through
        # the duration ratio (~1.0) and shipped 27s of dead air on air.
        chirp = FakeChirp([(8000, SILENT_DBFS), (8000, SILENT_DBFS)])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)

        with pytest.raises(pg.SilentTakeError):
            pg.generate_tts_for_segment(TEXT, "riley", str(tmp_path / "seg.mp3"))

    def test_quiet_but_audible_take_is_not_treated_as_silent(self, monkeypatch, tmp_path):
        # A genuinely soft delivery must not be thrown away — the threshold
        # sits in dead space well below any real speech.
        chirp = FakeChirp([(8000, -35.0)])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)

        pg.generate_tts_for_segment(TEXT, "riley", str(tmp_path / "seg.mp3"))

        assert chirp.calls == 1

    def test_empty_take_counts_as_silent(self, monkeypatch, tmp_path):
        # A zero-length clip has no peak to measure; _is_silent_take must not
        # depend on max_dBFS being meaningful for it.
        assert pg._is_silent_take(FakeAudio(0, AUDIBLE_DBFS))


def test_the_host_voice_speed_and_pitch_are_sent(monkeypatch, tmp_path):
    monkeypatch.setattr(pg, "get_pitch_for_host", lambda host: -1)
    monkeypatch.setattr(pg, "get_speed_for_host", lambda host: 1.1)
    chirp = FakeChirp([8000])
    monkeypatch.setattr(pg, "_chirp_synthesize", chirp)
    pg.generate_tts_for_segment(TEXT, "casey", str(tmp_path / "seg.mp3"))
    assert chirp.sent == (TEXT, pg.get_chirp_voice_for_host("casey"), 1.1, -1)


class TestSpokenNumbers:
    """Digits become words in the text sent to TTS; the script text is untouched."""

    def test_synthesis_input_is_spoken_but_source_text_is_not(self, monkeypatch, tmp_path):
        chirp = FakeChirp([8000])
        monkeypatch.setattr(pg, "_chirp_synthesize", chirp)
        text = "The 1990s plan stalled and the build opens in 2027, at a cost of about $1.5 billion."

        pg.generate_tts_for_segment(text, "riley", str(tmp_path / "seg.mp3"))

        sent = chirp.sent[0]
        assert not any(c.isdigit() for c in sent)
        assert "twenty twenty-seven" in sent
        assert "2027" in text  # the caller's string (the published script) keeps its digits

    def test_respelled_names_are_numbered_after_the_pronunciation_table(self, monkeypatch):
        monkeypatch.setattr(pg, "load_pronunciations", lambda: {"Kúkpi7": "Kookpee"})
        assert pg.speak_numbers("Kookpee said 12 homes.") == "Kookpee said twelve homes."

    def test_library_failure_airs_the_digits_and_degrades(self, monkeypatch):
        def boom(_text):
            raise RuntimeError("voxnorm exploded")
        monkeypatch.setattr(pg.spoken_numbers, "speak", boom)
        monkeypatch.setattr(pg, "_RUN_SEGMENTS", [])

        assert pg.speak_numbers("In 2027.") == "In 2027."
        assert pg._RUN_SEGMENTS[0]["name"] == "render/spoken-numbers"
        assert pg._RUN_SEGMENTS[0]["status"] == "degraded"
