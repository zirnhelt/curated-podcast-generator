#!/usr/bin/env python3
"""Listening check: did the voice say what it was sent?

`podcast_generator.run_listen_stage` transcribes the cold open and the weather
from the finished episode; this module lines the transcript up with the text
those takes were synthesized from and names what differs. Pure text, no I/O, and
report only: nothing here re-renders a take or holds an episode.

What it cannot hear: a mispronunciation the transcriber writes as the right word.
"""

import difflib
import re
import unicodedata

import spoken_numbers

# Nothing rounds a transcript: the voice's input was already rounded.
_AS_HEARD = spoken_numbers.Options(round_above=None, negative_word="minus")

# Said or not, written or not, these move with the transcriber's formatting
# ("one hundred and five" / "105", "three degrees" / "3°"), never the meaning.
_UNCOUNTED = {"and", "degree", "degrees", "celsius"}
_SAME_WORD = {"negative": "minus"}

_NUMBER_WORDS = set(
    "minus point zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy "
    "eighty ninety hundred thousand million billion trillion half percent".split())

# A dotted initialism with an optional 's, else a run of letters, digits and apostrophes.
_TOKEN = re.compile(r"(?:[A-Za-z]\.){2,}(?:'s)?|[^\W_]+(?:'[^\W_]+)*")

# Two readings at least this alike, letters run together, are one word spelled two ways.
CLOSE_ENOUGH = 0.6


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.replace("’", "'"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"(?<!\w)[-−–](?=\d)", "minus ", text)
    return re.sub(r"°\s*[CF]?\b", " degrees ", text)


def _token(raw: str) -> str:
    """One word, bare. An initialism keeps its 's: "B.C.'s" read as "B C ess" was
    the first Chirp episode's error, and without the mark the two are the same letters."""
    stem = raw[:-2] if raw.endswith("'s") else ""
    letters = stem.replace(".", "")
    if len(letters) > 1 and letters.isupper():
        return letters.lower() + "'s"
    return re.sub(r"[^a-z0-9]", "", raw.lower())


def words(text: str) -> list[str]:
    """The words a listener would count: no case, accents, punctuation or digits."""
    text = spoken_numbers.speak(_plain(text), _AS_HEARD)
    text = re.sub(r"%|\bper cent\b", " percent", text, flags=re.IGNORECASE)
    out: list[str] = []
    letters = False  # the last word is a run of single letters: "p m" is "p.m."
    for raw in _TOKEN.findall(text):
        word = _token(raw)
        word = _SAME_WORD.get(word, word)
        if not word or word in _UNCOUNTED:
            continue
        single = len(raw) == 1 and raw.isalpha()
        if single and letters:
            out[-1] += word
        else:
            out.append(word)
        letters = single
    return out


def _unalias(tokens: list[str], aliases: dict[str, str]) -> list[str]:
    """Put respelled names back: the voice is sent "Kwenell", a transcriber writes "Quesnel"."""
    swaps = sorted(((words(alias), words(name)) for name, alias in aliases.items()),
                   key=lambda s: -len(s[0]))
    out: list[str] = []
    i = 0
    while i < len(tokens):
        for said, real in swaps:
            if said and said != real and tokens[i:i + len(said)] == said:
                out += real
                i += len(said)
                break
        else:
            out.append(tokens[i])
            i += 1
    return out


def _is_number(tokens: list[str]) -> bool:
    return any(t in _NUMBER_WORDS or t.isdigit() for t in tokens)


def _same_sound(said: list[str], heard: list[str]) -> bool:
    """Probably one word spelled two ways. Never a number ("thirteen" / "thirty") and
    never an initialism's 's."""
    if _is_number(said) or _is_number(heard) or any("'" in t for t in said + heard):
        return False
    return difflib.SequenceMatcher(None, "".join(said), "".join(heard),
                                   autojunk=False).ratio() >= CLOSE_ENOUGH


def compare(said: str, heard: str, aliases: dict[str, str]) -> dict[str, list[dict]]:
    """What the transcript has that the voice's text did not, and the other way round.

    `differences`: words missing, extra, repeated or changed. `spellings`: pairs close
    enough to be the transcriber's spelling, mostly names; worth an ear, not an alarm.
    """
    a, b = _unalias(words(said), aliases), _unalias(words(heard), aliases)
    differences, spellings = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        script, got = a[i1:i2], b[j1:j2]
        if op == "equal" or "".join(script) == "".join(got):
            continue
        pair = {"script": " ".join(script), "heard": " ".join(got)}
        if op == "replace" and _same_sound(script, got):
            spellings.append(pair)
            continue
        n = j2 - j1
        kind = {"delete": "missing", "replace": "changed"}.get(op) or (
            "repeated" if got in (b[max(j1 - n, 0):j1], b[j2:j2 + n]) else "extra")
        differences.append({"kind": kind, **pair, "after": " ".join(a[max(i1 - 3, 0):i1]),
                            "number": _is_number(script + got)})
    return {"differences": differences, "spellings": spellings}
