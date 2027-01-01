"""Kokoro-82M, the backup voice for a night Google Chirp fails (docs/decisions/kokoro-tts.md).

An open model that runs on the runner: no account, no key, no bill. Two halves in one file.
Imported by the pipeline, it is standard library only: it installs Kokoro into a virtualenv
of its own the first time it is needed (torch and spaCy must never meet the pipeline's
locked packages) and talks to a worker. Run by that virtualenv's python, it is the worker.
"""
from __future__ import annotations

import hashlib
import json
import os
import select
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = "hexgrad/Kokoro-82M"
# A commit, never a branch: the voice the producer approved (2027-01-01) is this one.
REVISION = "f3ff3571791e39611d31c381e3a41a3af07b4987"
REQUIREMENTS = Path(__file__).with_name("requirements-kokoro.txt")
SAMPLE_RATE = 24000

INSTALL_TRIES = 3
INSTALL_RETRY_WAIT_S = 20
STEP_TIMEOUT_S = 300      # one install or download step; the whole setup takes about a minute
TAKE_TIMEOUT_S = 180      # one take; the slowest seen is well under 30 s, model load included

_worker: subprocess.Popen | None = None


def enabled() -> bool:
    """Whether this run may use the backup. Unset on a developer's machine, where a dead
    Chirp must not download a gigabyte, and in the recover stage, whose step is too short."""
    return bool(os.getenv("KOKORO_HOME"))


def _home() -> Path:
    return Path(os.environ["KOKORO_HOME"]).resolve()


def _python() -> str:
    return str(_home() / "venv" / "bin" / "python")


def prepare() -> None:
    """Install Kokoro and download its model unless this run already has. Raises if it can't."""
    ready = _home() / "ready"
    want = hashlib.sha256(REQUIREMENTS.read_bytes() + REVISION.encode()).hexdigest()
    if ready.exists() and ready.read_text() == want:
        return
    steps = (
        [sys.executable, "-m", "venv", "--clear", str(_home() / "venv")],
        [_python(), "-m", "pip", "install", "-q", "--disable-pip-version-check",
         "--no-deps", "--require-hashes", "-r", str(REQUIREMENTS)],
        [_python(), __file__, "--download"],
    )
    started = time.monotonic()
    for attempt in range(1, INSTALL_TRIES + 1):
        try:
            for step in steps:
                subprocess.run(step, check=True, timeout=STEP_TIMEOUT_S, env=_worker_env())
            break
        except (subprocess.SubprocessError, OSError) as e:
            print(f"  ⚠️  Kokoro setup failed ({attempt}/{INSTALL_TRIES}): {type(e).__name__}")
            if attempt == INSTALL_TRIES:
                raise RuntimeError(f"Kokoro could not be installed: {e}") from e
            time.sleep(INSTALL_RETRY_WAIT_S)
    ready.write_text(want)
    print(f"  🗣️  Kokoro ready in {time.monotonic() - started:.0f}s")


def _worker_env() -> dict[str, str]:
    """What the install and the worker get to see: none of the pipeline's API keys."""
    keep = {"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SSL_CERT_FILE", "HTTPS_PROXY", "NO_PROXY"}
    return {**{k: v for k, v in os.environ.items() if k in keep},
            "HF_HOME": str(_home() / "hf"), "PYTHONUNBUFFERED": "1"}


def synthesize(text: str, voice: str, speed: float) -> bytes:
    """One take as WAV bytes. Raises RuntimeError when the worker fails, dies or hangs."""
    global _worker
    if _worker is None or _worker.poll() is not None:
        _worker = subprocess.Popen([_python(), __file__], text=True, env=_worker_env(),
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "take.wav"
        try:
            _worker.stdin.write(json.dumps(
                {"text": text, "voice": voice, "speed": speed, "out": str(out)}) + "\n")
            _worker.stdin.flush()
            answered, _, _ = select.select([_worker.stdout], [], [], TAKE_TIMEOUT_S)
            reply = json.loads(_worker.stdout.readline()) if answered else {"error": "timed out"}
        except (OSError, ValueError) as e:
            reply = {"error": f"the worker died ({type(e).__name__})"}
        if "error" in reply:
            _worker.kill()  # a late answer must never be read as the next take's
            _worker = None
            raise RuntimeError(f"Kokoro: {reply['error']}")
        return out.read_bytes()


# ---- Below here runs only under Kokoro's own virtualenv. ----

_FILES = ("config.json", "kokoro-v1_0.pth", "voices/*.pt")


def _model_dir(**kwargs: object) -> Path:
    from huggingface_hub import snapshot_download

    return Path(snapshot_download(REPO, revision=REVISION, allow_patterns=list(_FILES), **kwargs))


def _serve() -> None:
    """Answer one JSON request per line until stdin closes."""
    answers = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)  # whatever the libraries print goes to the log, not into an answer

    import wave

    import numpy as np
    from kokoro import KModel, KPipeline

    model = _model_dir(local_files_only=True)
    pipeline = KPipeline(lang_code="a", repo_id=REPO, model=KModel(
        repo_id=REPO, config=str(model / "config.json"), model=str(model / "kokoro-v1_0.pth")).eval())
    for line in sys.stdin:
        ask = json.loads(line)
        try:
            parts = [r.audio.numpy() for r in pipeline(
                ask["text"], voice=str(model / "voices" / f"{ask['voice']}.pt"), speed=ask["speed"])]
            with wave.open(ask["out"], "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SAMPLE_RATE)
                w.writeframes((np.clip(np.concatenate(parts), -1, 1) * 32767).astype("<i2").tobytes())
            reply = {}
        except Exception as e:  # noqa: BLE001 - every failure is the pipeline's to report
            reply = {"error": f"{type(e).__name__}: {e}"}
        answers.write(json.dumps(reply) + "\n")
        answers.flush()


if __name__ == "__main__":
    if "--download" in sys.argv:
        _model_dir()
    else:
        _serve()
