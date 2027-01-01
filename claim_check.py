"""Match every figure, date, name and quote the hosts say to the story's own source.

Pure Python, no API and no I/O: `find_mismatches` lists the claims a script makes that
its sources don't carry, and `apply_verdicts` applies what a model decided about them.
The model call lives in podcast_generator.check_claims. Design:
docs/superpowers/specs/2026-12-24-claim-check-design.md.

What this can't see: a wrong paraphrase whose names and numbers are right.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

# --- Normalising -------------------------------------------------------------

_SMALL = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split(), 1)}
_TENS = {w: 10 * i for i, w in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_SCALE = {"hundred": 1e2, "thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12,
          "K": 1e3, "M": 1e6, "B": 1e9}
_NUM_WORD = "|".join([*_SMALL, *_TENS])
_SPELLED_RE = re.compile(
    rf"\b(?:({'|'.join(_TENS)})[- ]({'|'.join(list(_SMALL)[:9])})|({_NUM_WORD}))\b", re.I)
# A spelled number is a claim only in front of something counted: "two kilometres" is,
# "two things worry me" is talk.
_UNIT_RE = re.compile(
    r"\s*-?(?:%|per\s?cent\b|hundred\b|thousand\b|million\b|billion\b|kilomet|km\b|met(?:er|re)|"
    r"hectares?\b|acres?\b|tonnes?\b|megawatt|dollars?\b|people\b|deaths?\b|homes?\b|"
    r"students?\b|jobs?\b|workers?\b|communit|nations\b|years?\b|months?\b|weeks?\b|days?\b)", re.I)


def normalize(text: str) -> str:
    """Accents, curly quotes, dotted initialisms and "per cent" flattened; case kept."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"',
                                         "–": "-", "—": " - ", "\u2011": "-", "\xa0": " ",
                                         "ł": "l", "Ł": "L"}))
    text = re.sub(r"\b(?:[A-Z]\.){2,}", lambda m: m.group().replace(".", ""), text)
    return re.sub(r"[\s-]*\bper[\s-]?cent\b(?!age)", "%", text, flags=re.I)


def _digits(text: str, counted_only: bool) -> str:
    """Spelled numbers as digits; `counted_only` leaves those with no unit after them."""
    def swap(m: re.Match) -> str:
        if counted_only and not _UNIT_RE.match(text, m.end()):
            return m.group()
        if m.group(1):
            return str(_TENS[m.group(1).lower()] + _SMALL[m.group(2).lower()])
        word = m.group(3).lower()
        return str(_SMALL.get(word) or _TENS[word])
    return _SPELLED_RE.sub(swap, text)


# --- Claims ------------------------------------------------------------------

@dataclass(frozen=True)
class Claim:
    kind: str            # figure | date | name | quote
    text: str            # as the host says it, for the model's prompt
    key: tuple           # what Evidence looks up
    approx: bool = False  # "about", "nearly": a rounded figure still matches


_MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MONTH = (r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
          r"Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
_MONTH_DAY_RE = re.compile(rf"\b{_MONTH}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?![\d,.]*\d%)")
_DAY_MONTH_RE = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\b")
_ISO_RE = re.compile(r"\b20\d\d-(\d\d)-(\d\d)\b")
_YEAR_SPAN_RE = re.compile(r"\b((?:19|20)\d\d)-(\d\d)\b(?!-)")
_NUMBER_RE = re.compile(
    r"(\$\s?)?(?<![\d.])(\d+(?:,\d{3})*(?:\.\d+)?)"
    r"(?:\s*-?(hundred|thousand|million|billion|trillion)\b|([KMB])\b)?(\s*%|\s+dollars\b)?")
_HEDGE_RE = re.compile(r"\b(?:about|around|nearly|roughly|almost|over|under|some|more than|"
                       r"less than|fewer than|close to|just|at least|up to)\s+(?:of\s+)?\$?$", re.I)
_QUOTE_RE = re.compile(r'"([^"]{8,}?)"')
APPROX_TOLERANCE = 0.03


def _dates(text: str) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """((month, day), span) for every calendar date."""
    found = [((_MONTHS[m[1][:3].lower()], int(m[2])), m.span()) for m in _MONTH_DAY_RE.finditer(text)]
    found += [((_MONTHS[m[2][:3].lower()], int(m[1])), m.span()) for m in _DAY_MONTH_RE.finditer(text)]
    found += [((int(m[1]), int(m[2])), m.span()) for m in _ISO_RE.finditer(text)]
    return found


def _numbers(text: str) -> list[tuple[float, str, tuple[int, int]]]:
    """(value, "$" | "%" | "", span). "2025-26" is two years."""
    out = []
    for m in _NUMBER_RE.finditer(text):
        try:
            value = float(m[2].replace(",", ""))
        except ValueError:
            continue
        value *= _SCALE.get((m[3] or "").lower(), 1) * _SCALE.get(m[4] or "", 1)
        tail = (m[5] or "").strip()
        unit = "$" if m[1] or tail == "dollars" else tail
        out.append((value, unit, m.span()))
    return out


def _expand_year_spans(text: str) -> str:
    return _YEAR_SPAN_RE.sub(lambda m: f"{m[1]} {m[1][:2]}{m[2]}", text)


# Capitalised for reasons other than being someone's name, or true of every episode.
_NOT_A_NAME = frozenset(
    "riley casey bc canada canadian canadians british columbia mr mrs ms dr const constable cst cpl "
    "corporal sgt sergeant i i'm i'd i'll i've monday tuesday wednesday thursday friday saturday sunday "
    "january february march april may june july august september october november december "
    "jan feb mar apr jun jul aug sept oct nov dec cariboo signals community spotlight news roundup".split())
_STARTERS = frozenset(
    "the a an in on at and but so or if it its it's he she they we you that this these those there "
    "here when where what who how why which while after before as by for from to of with no not yes "
    "both each every some many most all then now today tomorrow yesterday still also even right well "
    "their his her our your my one two is are was were do does did has have had can could would "
    "former another meanwhile over under up out back".split())
_WORD_RE = re.compile(r"[^\W_][\w'&]*(?:-[\w']+)*")


def _name_words(name: str) -> tuple[str, ...]:
    words = []
    for w in re.split(r"[\s-]+", name.lower()):
        w = re.sub(r"'s?$", "", w)
        if w and w not in _NOT_A_NAME:
            words.append(w)
    return tuple(words)


def _names(text: str, exempt: frozenset[str]) -> list[Claim]:
    """Runs of capitalised words. A lone capitalised word opening the sentence is grammar."""
    out, run = [], []
    tokens = list(_WORD_RE.finditer(text))

    def close() -> None:
        nonlocal run
        if run and run[0].start() == first and run[0].group().lower() in _STARTERS:
            run = run[1:]
        acronym = bool(run) and sum(c.isupper() for c in run[0].group()) >= 2
        if run and not (len(run) == 1 and run[0].start() == first and not acronym):
            said = text[run[0].start():run[-1].end()]
            words = tuple(w for w in _name_words(said) if w not in exempt)
            if words:
                out.append(Claim("name", said, words))
        run = []

    first = tokens[0].start() if tokens else 0
    for t in tokens:
        if not t.group()[0].isupper():
            close()
            continue
        if run and text[run[-1].end():t.start()].strip(" ") not in ("", "."):
            close()  # a comma or a quote ends a name
        run.append(t)
    close()
    return out


def extract_claims(sentence: str, exempt: frozenset[str] = frozenset()) -> list[Claim]:
    """The checkable claims in one spoken sentence, each once."""
    text = _digits(_expand_year_spans(normalize(sentence)), counted_only=True)
    claims, taken = [], []
    for key, span in _dates(text):
        claims.append(Claim("date", text[slice(*span)], key))
        taken.append(span)
    for value, unit, (start, end) in _numbers(text):
        if any(s <= start < e for s, e in taken):
            continue
        year = not unit and value.is_integer() and 1900 <= value <= 2100
        claims.append(Claim("figure", text[start:end].strip(), (value, unit),
                            approx=not year and bool(_HEDGE_RE.search(text[:start]))))
    claims += [Claim("quote", m[1], (_flat(m[1]),)) for m in _QUOTE_RE.finditer(text)
               if len(m[1].split()) >= 3]
    claims += _names(text, exempt)
    return list(dict.fromkeys(claims))


def _flat(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


# A rank or title the hosts say in full that sources abbreviate: on 2027-01-01 a general named
# with "Major General" aired against a source's "Maj. Gen.". The rank is still checked.
_ABBREVIATED = {"major": "maj", "general": "gen", "lieutenant": "lt", "colonel": "col",
                "captain": "capt", "brigadier": "brig", "admiral": "adm", "commander": "cmdr",
                "superintendent": "supt", "inspector": "insp", "professor": "prof",
                "senator": "sen", "governor": "gov", "reverend": "rev", "honourable": "hon"}


class Evidence:
    """One source text, indexed for `supports`."""

    def __init__(self, text: str) -> None:
        norm = normalize(text)
        self._flat = f" {_flat(norm)} "
        spelled = _digits(norm, counted_only=False)
        numbers = _numbers(spelled) + _numbers(_expand_year_spans(spelled))
        self._typed = {(v, u) for v, u, _ in numbers}
        self._values = {v for v, _, _ in numbers}
        self._dates = {d for d, _ in _dates(spelled)}
        words = set(re.findall(r"[\w']+", norm.lower()))
        self._words = words | {re.sub(r"'s?$", "", w) for w in words}

    def _has_word(self, w: str) -> bool:
        """The word, its plural or singular, its adjective ("Australia", "Australian"), or the
        source's abbreviation of a rank or title said in full ("Maj." for "Major")."""
        if _ABBREVIATED.get(w) in self._words:
            return True
        forms = {w, f"{w}s", f"{w}n", f"{w}an", f"{w}ian", re.sub(r"(?:s|n|an|ian)$", "", w)}
        return not forms.isdisjoint(self._words) if len(w) > 3 else w in self._words

    def mentions(self, claim: Claim) -> bool:
        """Looser than `supports`: half a name's words, to find which story a claim came from."""
        if claim.kind == "name":
            return 2 * sum(map(self._has_word, claim.key)) >= len(claim.key)
        return self.supports(claim)

    def supports(self, claim: Claim) -> bool:
        if claim.kind == "date":
            return claim.key in self._dates
        if claim.kind == "quote":
            return f" {claim.key[0]} " in self._flat
        if claim.kind == "name":
            # An outlet that arrives as its domain (lethbridgeherald.com, thetyee.ca) is one
            # word in the source: its name's words, run together, are that word (2026-12-31).
            joined = "".join(claim.key)
            return (all(self._has_word(w) for w in claim.key)
                    or (len(claim.key) > 1 or len(joined) > 3) and not {joined, f"the{joined}"}.isdisjoint(self._words))
        value, unit = claim.key
        pool = {v for v, u in self._typed if u == unit} if unit else self._values
        if value in pool:
            return True
        return claim.approx and any(abs(v - value) <= APPROX_TOLERANCE * value for v in pool)


# --- Sentences ---------------------------------------------------------------

_TAG_RE = re.compile(r"\[[^\]]*\]")
_BOUNDARY_RE = re.compile(r"[.!?][\"”’']?\s+(?=[\"“‘\w$])")
_ABBREVIATION_RE = re.compile(
    r"(?:^|[\s(\"“])(?:Dr|Mr|Mrs|Ms|St|Jr|Sr|Const|Cst|Cpl|Sgt|Insp|Supt|Rev|Hon|Prof|Gen|Lt|Col|Capt|"
    r"No|vs|Inc|Ltd|Corp|Co|Mt|Ft|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec|[A-Z])\.$")
_INITIALISM_RE = re.compile(r"\b(?:[A-Za-z]\.){2,}$")


def split_sentences(text: str) -> list[str]:
    """Verbatim sentences, [tags] left out. When a full stop is ambiguous it doesn't split:
    a cut takes a whole sentence, and half of one is worse than two."""
    out = []
    for part in _TAG_RE.split(text):
        start = 0
        for m in _BOUNDARY_RE.finditer(part):
            head = part[start:m.start() + 1]
            following = re.match(r"[\w']+", part[m.end():])
            if part[m.start()] == ".":
                if _INITIALISM_RE.search(head):
                    if not (following and following[0][0].isupper()
                            and following[0].lower() in _STARTERS):
                        continue
                elif _ABBREVIATION_RE.search(head):
                    continue
            out.append(part[start:m.end()].strip())
            start = m.end()
        out.append(part[start:].strip())
    return [s for s in out if s]


# --- The script against its sources ------------------------------------------

@dataclass
class Story:
    title: str
    outlet: str
    text: str  # everything the writer had, plus the page

    def __post_init__(self) -> None:
        self.evidence = Evidence(f"{self.title}\n{self.outlet}\n{self.text}")
        self.title_words = {w for w in _flat(normalize(self.title)).split() if len(w) > 3}
        self.outlet_flat = _flat(normalize(self.outlet))


@dataclass
class Mismatch:
    line: int                  # index into script.split("\n")
    sentence: str
    claims: list[Claim]        # the ones no source carries
    matched: list[Claim]       # the sentence's other claims
    stories: list[Story]       # what the model reads
    section: str               # roundup | deep_dive
    lead: bool                 # a roundup turn's first sentence: a cut would orphan the story
    own: int | None = None     # roundup: how many of `stories`, from the front, are its own story


@dataclass
class CheckResult:
    checked: int = 0
    matched: int = 0
    mismatches: list[Mismatch] = field(default_factory=list)


_TURN_RE = re.compile(r"^\*\*[A-Z]+:\*\*\s*")
_HEADER_RE = re.compile(r"^\*\*[^*]+\*\*$")
_CALLBACK_RE = re.compile(r"\b[Ww]e(?:'ve|’ve)?\s+(?:had|mentioned|covered|touched|heard|talked|told|looked|"
                          r"reported|said|asked)\b|\bearlier this week\b")
STORY_MIN_SCORE = 3   # under this a turn is a reaction to the story before it
SOURCES_PER_TURN = 4


def _turns(script: str) -> list[tuple[int, str, str]]:
    """(line index, section, spoken text) for the roundup's and the deep dive's lines."""
    section, out = "", []
    for i, line in enumerate(script.split("\n")):
        stripped = line.strip()
        if _HEADER_RE.match(stripped) and not _TURN_RE.match(stripped):
            head = stripped.upper()
            section = ("roundup" if head.startswith("**NEWS ROUNDUP") else
                       "deep_dive" if head.startswith("**DEEP DIVE") else "")
        elif section and stripped:
            out.append((i, section, _TURN_RE.sub("", stripped)))
    return out


def _story_score(story: Story, flat: str, claims: list[Claim]) -> int:
    """How surely a turn tells this story: headline words, its outlet named, claims it carries."""
    words = set(flat.split())
    named = bool(story.outlet_flat) and f" {story.outlet_flat} " in f" {flat} "
    return (len(story.title_words & words) + 2 * named
            + sum(story.evidence.supports(c) for c in claims))


def find_mismatches(script: str, roundup: list[Story], deep_dive: list[Story], extra: str = "",
                    aired: str = "", exempt: frozenset[str] = frozenset()) -> CheckResult:
    """Every claim no source carries, with the sources to judge it by.

    A roundup claim must be in its own story: a name borrowed from another town's race
    (2026-09-15) is the error this exists for. The deep dive argues across stories and
    calls back to the roundup, so any of the day's sources will do. `extra` (research,
    the running case, corrections) supports either; `aired`, the past week's scripts, supports
    only a sentence that says it is a callback.
    """
    result = CheckResult()
    background, past = Evidence(extra), Evidence(aired)
    current: list[Story] = []
    for line, section, spoken in _turns(script):
        sentences = [(s, extract_claims(s, exempt)) for s in split_sentences(spoken)]
        claims = [c for _, cs in sentences for c in cs]
        if section == "roundup":
            flat = _flat(normalize(spoken))
            scored = sorted(((_story_score(s, flat, claims), i) for i, s in enumerate(roundup)),
                            key=lambda p: (-p[0], p[1]))
            best = scored[0][0] if scored else 0
            if best >= STORY_MIN_SCORE:
                # A story told from two outlets scores high on both.
                current = [roundup[i] for score, i in scored[:SOURCES_PER_TURN] if score * 3 >= best * 2]
            sources = current
        else:
            sources = deep_dive + roundup
        for n, (sentence, found) in enumerate(sentences):
            result.checked += len(found)
            callback = bool(_CALLBACK_RE.search(sentence))
            missing = [c for c in found if not background.supports(c)
                       and not (callback and past.supports(c))
                       and not any(s.evidence.supports(c) for s in sources)]
            result.matched += len(found) - len(missing)
            if not missing:
                continue
            if section == "roundup":
                # A claim another story carries may be a misplaced turn: let the model see it.
                read = sources + [s for s in roundup if s not in sources
                                  and any(s.evidence.mentions(c) for c in missing)]
            else:
                read = deep_dive + sorted(roundup, key=lambda s: -_story_score(
                    s, _flat(normalize(sentence)), found))[:1]
            result.mismatches.append(Mismatch(
                line=line, sentence=sentence, claims=missing,
                matched=[c for c in found if c not in missing],
                stories=read[:SOURCES_PER_TURN + 2], section=section,
                lead=section == "roundup" and n == 0 and len(sentences) > 1,
                own=len(sources) if section == "roundup" else None))
    return result


def _fix_holds(m: Mismatch, fix: str, extra: Evidence, exempt: frozenset[str]) -> bool:
    """A rewrite may say only what the sources, or the sentence's matched claims, carry.

    A roundup sentence's sources are its own story's: the neighbours the model was
    shown (to spot a misplaced turn) can't support a rewrite, or a fix could borrow
    another town's name, the error the own-story rule exists for.
    """
    if not fix or "\n" in fix or "**" in fix or "[" in fix or len(fix) > 2 * len(m.sentence) + 40:
        return False
    stories = m.stories[:m.own] if m.own is not None else m.stories
    return all(c in m.matched or extra.supports(c) or any(s.evidence.supports(c) for s in stories)
               for c in extract_claims(fix, exempt))


# Why a claim aired unsupported, counted in `left_reasons` (codes and counts, never text).
LEFT_REASONS = ("no_verdict", "fix_rejected", "lead_sentence", "cut_limit", "sentence_changed")


def apply_verdicts(script: str, result: CheckResult, verdicts: dict[int, dict], cut_max: int,
                   extra: str = "", exempt: frozenset[str] = frozenset()) -> tuple[str, dict]:
    """Apply {mismatch index: {"verdict", "replacement"}}; return the script and the counts.

    Counts are claims, not sentences. `left` is what aired unsupported: no usable verdict,
    a rewrite that brought its own unsupported claim, or a cut that would orphan a story.
    `left_reasons` counts those claims by `LEFT_REASONS` code; each left row carries its code.
    """
    lines = script.split("\n")
    counts = {"checked": result.checked, "matched": result.matched,
              "cleared": 0, "fixed": 0, "cut": 0, "left": 0}
    reasons = dict.fromkeys(LEFT_REASONS, 0)
    rows = []
    background = Evidence(extra)
    cuts = sum(1 for v in verdicts.values() if v.get("verdict") == "cut")
    too_many = cuts > cut_max
    removed = set()
    for i, m in enumerate(result.mismatches):
        verdict = verdicts.get(i) or {}
        kind, outcome, aired, reason = verdict.get("verdict"), "left", "", ""
        if kind == "supported":
            outcome = "cleared"
        elif kind not in ("fix", "cut"):
            reason = "no_verdict"
        elif m.sentence not in lines[m.line]:
            reason = "sentence_changed"  # an earlier fix or cut on the line took it
        else:
            fix = str(verdict.get("replacement") or "").strip()
            if kind == "fix" and _fix_holds(m, fix, background, exempt):
                lines[m.line] = lines[m.line].replace(m.sentence, fix, 1)
                outcome, aired = "fixed", fix
            elif kind == "fix":
                reason = "fix_rejected"
            elif m.lead:
                reason = "lead_sentence"
            elif too_many:
                reason = "cut_limit"
            else:
                line = lines[m.line].replace(m.sentence, "", 1)
                lines[m.line] = re.sub(r"(?<=\S) {2,}", " ", line).rstrip()
                if not _TAG_RE.sub("", _TURN_RE.sub("", lines[m.line].strip())).strip():
                    removed.add(m.line)  # a reaction that was only this sentence
                outcome = "cut"
        counts[outcome] += len(m.claims)
        if outcome == "left":
            reasons[reason] += len(m.claims)
        # What was cut or left is never named: the citations are public, and an
        # unsupported claim about a person must not outlive its removal there.
        rows.append({"story": m.stories[0].title if m.section == "roundup" and m.stories else "Deep dive",
                     "kinds": sorted({c.kind for c in m.claims}), "outcome": outcome,
                     **({"aired": aired} if aired else {}),
                     **({"reason": reason} if outcome == "left" else {})})
    if cuts and too_many:
        counts["cuts_refused"] = cuts
    counts["left_reasons"] = {k: n for k, n in reasons.items() if n}
    kept = []
    for i, line in enumerate(lines):
        if i in removed or (not line.strip() and i - 1 in removed):
            continue
        kept.append(line)
    return "\n".join(kept), {**counts, "rows": rows}
