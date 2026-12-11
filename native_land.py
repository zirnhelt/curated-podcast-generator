"""Confirm which nations' territory a place sits in, before the show names one.

On 2026-09-18 the Wild Spaces episode ran a deep dive on a BC Wildfire Service
prescribed burn near Deer Park Mountain outside **Castlegar** — West Kootenay,
about 600 km southeast of here — and asked four separate times, in the cold
open, the deep dive and the outro, whether "Sinixt or Tŝilhqot'in voices" had
shaped the burn plan. Sinixt is right. Tŝilhqot'in is one of the show's own
three acknowledgment nations, whose territory is the Chilcotin plateau and
comes nowhere near Castlegar.

Nothing in the pipeline was wrong about a fact it had. The script prompt hands
the writer the three Cariboo nations as standing regional context, the writer
reached for the vocabulary it was given, and no stage after it had any way to
know that a nation and a place had been put together that do not go together.
This module is that stage.

**It disconfirms; it does not attribute.** Native Land Digital says plainly
that its maps are crowd-sourced, are not authoritative, and must not be used to
define legal or traditional boundaries — contacting the Nations directly is the
only way to do that. So the only question asked here is the negative one the
failure actually needs: *is the nation this script just named anywhere near the
place it named it for?* A lookup that comes back empty, errors, or is merely
unsure changes nothing and ships the line as written. The show's SOURCED OR
UNSAID rule is not weakened by a crowd-sourced map, and it must not be
strengthened by one either.

Two keyless lookups, both cached to disk forever, both bounded per run:

  place name  --Open-Meteo geocoding-->  lat/lon  --Native Land-->  territories

Open-Meteo is already the show's weather provider, so the geocoder adds a path
on a vendor the pipeline depends on rather than a vendor it does not.
Native Land's API takes a key (`NATIVE_LAND_API_KEY`, a repository *secret* —
unlike a model name, this one is a credential); it is sent when present and the
request is made without one when it is not, so a missing or expired key costs
the confirmation and never the episode.

Same circular-import constraint as `weekly_anchor` and `gemini_tts`: this
module records its own degradations and the script stage drains them.
"""

import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional

import requests

import config_loader

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
NATIVE_LAND_URL = "https://native-land.ca/api/index.php"

# Both services are small, free and normally answer in well under a second.
# A read timeout here is a blip and costs nothing but the confirmation, so
# there is one retry and then the check stands down.
REQUEST_TIMEOUT_S = 10
FETCH_ATTEMPTS = 2
RETRY_BACKOFF_S = 2

# Ceiling on network lookups per run. The check only runs at all when the
# finished script names a nation, and a script names two or three places
# alongside it, so this is a runaway bound rather than a working budget —
# the cache serves every place the show has talked about before.
MAX_LOOKUPS_PER_RUN = 8

# A geocoder will happily resolve "Deer Park" to Texas. A result is taken only
# when it is in British Columbia and carries exactly the name asked for,
# because everything this show discusses that is worth checking is in BC and a
# same-named town elsewhere is checked against the wrong map entirely. The
# fallback to other provinces did exactly that: "Lorne" (an MLA's first name)
# went to the Maritimes, and other names to Alberta and the Prairies, each a
# false finding against a nation the script had named correctly.
PREFERRED_COUNTRY = "CA"
PREFERRED_ADMIN1 = "British Columbia"

# A name that is several BC places this far apart ("Stump Lake") cannot say
# which one the script meant, so it disconfirms nothing.
AMBIGUOUS_SPREAD_DEG = 0.5

_degradations: List[str] = []
_lookups_this_run = 0


def drain_degradations() -> List[str]:
    """Hand the caller every degradation recorded since the last drain."""
    global _degradations
    drained, _degradations = _degradations, []
    return drained


def _cache_path() -> Path:
    # Same MEMORY_DIR indirection podcast_generator uses, so a multi-tenant
    # deployment keeps its territory cache beside the rest of its state.
    base = Path(os.environ.get("MEMORY_DIR", Path(__file__).parent)) / "podcasts"
    base.mkdir(parents=True, exist_ok=True)
    return base / "native_land_cache.json"


def _load_cache() -> Dict:
    try:
        return json.loads(_cache_path().read_text(encoding="utf-8")) or {}
    except Exception:
        # The loaders elsewhere in this pipeline swallow a truncated JSON as {}
        # and so does this one — but this cache is a convenience, not history:
        # losing it costs a handful of repeat lookups, never a claim.
        return {}


def _save_cache(cache: Dict) -> None:
    try:
        config_loader.atomic_write_json(_cache_path(), cache, indent=2, ensure_ascii=False)
    except Exception as e:
        _degradations.append(f"territory cache not written ({e}) — lookups repeat next run")


def _get_json(url: str, params: Dict):
    """GET with one retry on a transport failure. Returns None on give-up.

    A malformed body is never re-asked: it would come back malformed.
    """
    last = None
    for attempt in range(FETCH_ATTEMPTS):
        try:
            r = requests.get(url, params=params, timeout=REQUEST_TIMEOUT_S)
            r.raise_for_status()
            # From bytes, not r.json(): Native Land sends no charset, requests
            # falls back to Latin-1, and Mi’kma’ki came back as "Miâkmaâki" —
            # a mangled territory name that no nation can ever match.
            return json.loads(r.content)
        except ValueError as e:      # body is not JSON — a verdict, not a blip
            return None
        except Exception as e:
            last = e
            if attempt + 1 < FETCH_ATTEMPTS:
                time.sleep(RETRY_BACKOFF_S)
    if last is not None:
        # The exception's own message carries the full request URL, and that URL
        # carries the API key. Only the exception TYPE is recorded, because a
        # degradation row is written to the job summary and the run report.
        _degradations.append(f"lookup failed ({type(last).__name__}) — claim left as written")
    return None


class GeocoderUnavailable(Exception):
    """The geocoder could not be asked, so the place is unknown, not unresolved."""


def geocode_place(place: str) -> Optional[Dict]:
    """Resolve a place name to {lat, lon, name, admin1, country}, or None.

    Asked for Canada only. Worldwide, the top ten "Vernon"s were in Texas,
    Alabama, France and New York, and Vernon, BC was not among them, so a BC
    town that shares its name with bigger places elsewhere (Nelson, Houston,
    Hope, Princeton, Clinton, Creston, Sidney) came back as no place at all
    (2026-12-10). Raises GeocoderUnavailable when the request itself failed.
    """
    data = _get_json(GEOCODE_URL, {"name": place, "count": 10, "language": "en",
                                   "format": "json", "countryCode": PREFERRED_COUNTRY})
    if data is None:
        raise GeocoderUnavailable(place)
    if not data:
        return None
    results = [r for r in (data.get("results") or [])
               if r.get("country_code") == PREFERRED_COUNTRY
               and r.get("admin1") == PREFERRED_ADMIN1
               and _normalize(r.get("name", "")) == _normalize(place)
               and r.get("latitude") is not None and r.get("longitude") is not None]
    if not results:
        return None
    lats = [r["latitude"] for r in results]
    lons = [r["longitude"] for r in results]
    if max(lats) - min(lats) > AMBIGUOUS_SPREAD_DEG or max(lons) - min(lons) > AMBIGUOUS_SPREAD_DEG:
        return None
    best = max(results, key=lambda r: r.get("population") or 0)
    return {
        "lat": best.get("latitude"),
        "lon": best.get("longitude"),
        "name": best.get("name"),
        "admin1": best.get("admin1"),
        "country": best.get("country_code"),
    }


def _territory_names(payload) -> List[str]:
    """Pull territory names out of whichever shape the API returns.

    The endpoint has historically answered with a bare list of GeoJSON
    Features and, elsewhere, a FeatureCollection wrapping the same features.
    Both are accepted rather than guessed at, because the failure mode of
    guessing wrong is an empty list, and an empty list here reads as
    "no territory contradicts this claim".
    """
    features = []
    if isinstance(payload, list):
        features = payload
    elif isinstance(payload, dict):
        features = payload.get("features") or []
    names = []
    for f in features:
        if not isinstance(f, dict):
            continue
        props = f.get("properties") if isinstance(f.get("properties"), dict) else f
        name = props.get("Name") or props.get("name")
        if name:
            names.append(str(name))
    return names


def territories_for_point(lat: float, lon: float) -> Optional[List[str]]:
    """Territory names covering a coordinate, or None when the lookup failed.

    None and [] are deliberately different answers: None is "the map did not
    answer" and [] is "the map answered and covers nothing here". Only a
    non-empty list is ever evidence.
    """
    params = {"maps": "territories", "position": f"{lat},{lon}"}
    key = os.getenv("NATIVE_LAND_API_KEY")
    if key:
        params["key"] = key
    payload = _get_json(NATIVE_LAND_URL, params)
    if payload is None:
        return None
    return _territory_names(payload)


def territories_for_place(place: str) -> Optional[List[str]]:
    """Cached place-name -> territory names. None when it could not be resolved.

    Cached permanently: a town does not move, and the territory map changes on
    a scale of years rather than episodes. Delete
    `podcasts/native_land_cache.json` to refresh it.
    """
    global _lookups_this_run
    key = place.strip().lower()
    if not key:
        return None

    cache = _load_cache()
    if key in cache:
        entry = cache[key]
        return entry.get("territories") if entry.get("resolved") else None

    if _lookups_this_run >= MAX_LOOKUPS_PER_RUN:
        _degradations.append(
            f"per-run lookup ceiling ({MAX_LOOKUPS_PER_RUN}) reached — "
            f"'{place}' not checked"
        )
        return None
    _lookups_this_run += 1

    try:
        geo = geocode_place(place)
    except GeocoderUnavailable:
        return None  # transport failure — not cached, so it retries tomorrow
    if not geo or geo.get("lat") is None:
        # Not a place, or not a Canadian one. Cached as unresolved so the same
        # capitalized word is not geocoded again every night.
        cache[key] = {"resolved": False}
        _save_cache(cache)
        return None

    territories = territories_for_point(geo["lat"], geo["lon"])
    if territories is None:
        return None  # transport failure — not cached, so it retries tomorrow

    cache[key] = {
        "resolved": True,
        "lat": geo["lat"],
        "lon": geo["lon"],
        "admin1": geo.get("admin1"),
        "territories": territories,
    }
    _save_cache(cache)
    return territories


def _fold(text: str) -> str:
    """Lower-case, strip diacritics and apostrophes, keep the word breaks.

    Orthography is the whole difficulty: Tŝilhqot'in, Tsilhqot'in and
    TSILHQOT’IN are one nation, and a comparison that keeps diacritics or
    apostrophes would call them three. Spaces and hyphens survive so a caller
    can still match on whole words.
    """
    folded = unicodedata.normalize("NFKD", (text or "").lower())
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return re.sub(r"[ʼ’‘'`]", "", folded.replace("ł", "l"))


def _normalize(text: str) -> str:
    """Fold a nation or territory name for substring comparison.

    `_fold`, then everything not a letter or digit dropped, so "Secwepemc
    (Shuswap)" and "Tsilhqot'in National Government" compare on their letters.
    """
    return re.sub(r"[^a-z0-9]+", "", _fold(text))


def nation_matches_territories(nation: str, aliases: List[str],
                               territories: List[str]) -> bool:
    """True when the nation (or one of its aliases) appears in the territories.

    Substring in both directions on the folded forms, because Native Land
    names a territory "Secwepemc (Shuswap)" and the script says "Secwépemc",
    while elsewhere the script says "Williams Lake First Nation" against a
    territory simply named "Secwepemc". Either containing the other is a
    match — a false *match* only means the line ships as written, which is
    the safe direction for this check to fail in.
    """
    candidates = [_normalize(n) for n in ([nation] + list(aliases)) if n]
    folded_territories = [_normalize(t) for t in territories]
    for c in candidates:
        if len(c) < 4:
            continue
        for t in folded_territories:
            if c in t or t in c:
                return True
    return False
