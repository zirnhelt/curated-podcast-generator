"""requirements-lock.txt must satisfy requirements.txt.

Every workflow installs from the lock, so a pin bumped in requirements.txt alone
would never reach CI. This catches that drift without a network call.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _version(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", v))


def _lines(path: Path) -> list[str]:
    return [l.split("#")[0].strip() for l in path.read_text().splitlines() if l.split("#")[0].strip()]


_GIT_PIN = re.compile(r"([A-Za-z0-9_.\-]+) @ git\+https://\S+@[0-9a-f]{40}")


def _locked() -> dict[str, str]:
    """name -> version; a commit-pinned git requirement maps to its sha."""
    out = {}
    for l in _lines(ROOT / "requirements-lock.txt"):
        git = _GIT_PIN.fullmatch(l)
        n, v = (git.group(1), l[-40:]) if git else l.split("==")
        out[_norm(n)] = v
    return out


def test_lock_is_exact_pins_only() -> None:
    for line in _lines(ROOT / "requirements-lock.txt"):
        if _GIT_PIN.fullmatch(line):
            continue  # a dependency that is not on PyPI, pinned to a full commit
        assert re.fullmatch(r"[A-Za-z0-9_.\-]+==[A-Za-z0-9_.]+", line), line


def test_every_requirement_is_locked_within_its_specifier() -> None:
    locked = _locked()
    ops = {
        "==": lambda a, b: a == b, ">=": lambda a, b: a >= b, "<": lambda a, b: a < b,
        "<=": lambda a, b: a <= b, ">": lambda a, b: a > b,
    }
    for line in _lines(ROOT / "requirements.txt"):
        name, spec = re.match(r"([A-Za-z0-9_.\-]+)\s*(.*)", line).groups()
        assert _norm(name) in locked, f"{name} is missing from requirements-lock.txt"
        if _GIT_PIN.fullmatch(line):
            assert line in _lines(ROOT / "requirements-lock.txt"), f"{name}: lock pins a different commit"
            continue
        have = _version(locked[_norm(name)])
        for clause in filter(None, (c.strip() for c in spec.split(","))):
            op, want = re.match(r"(==|>=|<=|<|>)\s*(.+)", clause).groups()
            assert ops[op](have, _version(want)), f"{name}=={locked[_norm(name)]} fails {clause}"
