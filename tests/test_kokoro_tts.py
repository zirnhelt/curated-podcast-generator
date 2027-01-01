"""The backup voice: what it is sent, and a worker that dies, hangs or can't be installed.

Kokoro itself never runs here (it is a gigabyte); the Kokoro Drill workflow renders a real
episode on it.
"""

import subprocess
import sys

import pytest

import kokoro_tts
import podcast_generator as pg

WORKER = """
import json, sys, time
for line in sys.stdin:
    ask = json.loads(line)
    if ask["text"] == "die": sys.exit(1)
    if ask["text"] == "hang": time.sleep(60)
    if ask["text"] == "bad": print(json.dumps({"error": "ValueError: no"}), flush=True); continue
    open(ask["out"], "wb").write(json.dumps([ask["text"], ask["voice"], ask["speed"]]).encode())
    print("{}", flush=True)
"""


@pytest.fixture
def worker(monkeypatch, tmp_path):
    """synthesize() talking to a stand-in for the real worker."""
    script = tmp_path / "worker.py"
    script.write_text(WORKER)
    monkeypatch.setenv("KOKORO_HOME", str(tmp_path))
    monkeypatch.setattr(kokoro_tts, "__file__", str(script))
    monkeypatch.setattr(kokoro_tts, "_python", lambda: sys.executable)
    monkeypatch.setattr(kokoro_tts, "_worker", None)
    yield
    if kokoro_tts._worker:
        kokoro_tts._worker.kill()


def test_one_worker_serves_every_take(worker):
    assert kokoro_tts.synthesize("One.", "af_heart", 1.0) == b'["One.", "af_heart", 1.0]'
    first = kokoro_tts._worker
    assert kokoro_tts.synthesize("Two.", "am_michael", 1.1) == b'["Two.", "am_michael", 1.1]'
    assert kokoro_tts._worker is first


@pytest.mark.parametrize("text,reason", [("bad", "ValueError: no"), ("die", "the worker died"),
                                         ("hang", "timed out")])
def test_a_failed_take_raises_and_never_answers_the_next(worker, monkeypatch, text, reason):
    monkeypatch.setattr(kokoro_tts, "TAKE_TIMEOUT_S", 2)
    with pytest.raises(RuntimeError, match=reason):
        kokoro_tts.synthesize(text, "af_heart", 1.0)
    assert b"Next." in kokoro_tts.synthesize("Next.", "af_heart", 1.0)


def test_the_worker_sees_no_api_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("KOKORO_HOME", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert "ANTHROPIC_API_KEY" not in kokoro_tts._worker_env()


class TestPrepare:
    @pytest.fixture
    def steps(self, monkeypatch, tmp_path):
        ran = []
        monkeypatch.setenv("KOKORO_HOME", str(tmp_path))
        monkeypatch.setattr("time.sleep", lambda s: None)
        monkeypatch.setattr(subprocess, "run", lambda step, **k: ran.append(step))
        return ran

    def test_installs_once_a_run(self, steps):
        kokoro_tts.prepare()
        kokoro_tts.prepare()
        assert len(steps) == 3
        assert "--require-hashes" in steps[1]

    def test_gives_up_after_its_tries(self, steps, monkeypatch, tmp_path):
        def fail(step, **k):
            steps.append(step)
            raise subprocess.CalledProcessError(1, step)
        monkeypatch.setattr(subprocess, "run", fail)
        with pytest.raises(RuntimeError, match="could not be installed"):
            kokoro_tts.prepare()
        assert len(steps) == kokoro_tts.INSTALL_TRIES
        assert not (tmp_path / "ready").exists()


def test_off_unless_the_workflow_asks_for_it(monkeypatch):
    monkeypatch.delenv("KOKORO_HOME", raising=False)
    assert not kokoro_tts.enabled()


@pytest.mark.parametrize("host,voice,speed", [("riley", "af_heart", 1.0), ("casey", "am_michael", 1.1)])
def test_a_turn_goes_out_respelled_in_the_hosts_voice(monkeypatch, tmp_path, host, voice, speed):
    sent = []
    monkeypatch.setattr(pg, "_tts_provider_used", "kokoro")
    monkeypatch.setattr(pg, "_kokoro_synthesize", lambda *a: sent.append(a) or b"mp3")
    monkeypatch.setattr(pg, "_chirp_synthesize", lambda *a: pytest.fail("asked Chirp"))
    monkeypatch.setattr(pg, "AudioSegment", type("A", (), {"from_mp3": staticmethod(lambda p: None)}))
    monkeypatch.setattr(pg, "_is_silent_take", lambda t: False)
    pg.generate_tts_for_segment("Quesnel is 5.", host, str(tmp_path / "x.mp3"))
    assert sent == [("Kwenell is five.", voice, speed)]


def test_kokoro_gets_its_own_spelling_of_the_outlet(monkeypatch):
    sent = []
    monkeypatch.setattr(kokoro_tts, "synthesize", lambda text, *a: sent.append(text) or b"wav")
    take = type("Take", (), {"export": lambda self, *a, **k: None})()
    monkeypatch.setattr(pg, "AudioSegment", type("A", (), {"from_file": staticmethod(lambda *a, **k: take)}))
    pg._kokoro_synthesize(pg._voice_text("My Cariboo Now reports from the Cariboo."), "af_heart", 1.0)
    assert sent == ["My caribou now reports from the caribou."]


def test_takes_are_shorter_on_kokoro(monkeypatch):
    monkeypatch.setattr(pg, "_tts_provider_used", "chirp")
    assert pg._max_take_chars() == pg.TTS_SEGMENT_MAX_CHARS
    monkeypatch.setattr(pg, "_tts_provider_used", "kokoro")
    assert pg._max_take_chars() == pg.KOKORO_SEGMENT_MAX_CHARS


def test_every_requirement_is_pinned_and_hashed():
    text = kokoro_tts.REQUIREMENTS.read_text()
    blocks = [b for b in text.replace("\\\n", " ").splitlines() if b.strip() and not b.strip().startswith("#")]
    for block in blocks:
        assert "--hash=sha256:" in block, block
        assert "==" in block.split("--hash")[0] or " @ https://" in block, block
    assert len(kokoro_tts.REVISION) == 40
