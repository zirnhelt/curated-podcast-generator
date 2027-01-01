"""Tests for super-cycle focus rotation, article holding, and repeat-topic guards."""

from datetime import date, timedelta

import pytest

import podcast_generator as pg
from config_loader import (
    load_super_cycles_config,
    get_focus_for_day,
    get_event_focus_for_day,
    get_upcoming_day_slots,
)


# ---------------------------------------------------------------------------
# Calendar-derived cycle index
# ---------------------------------------------------------------------------

class TestFocusForDay:
    def test_deterministic_for_same_date(self):
        d = date(2026, 7, 21)  # a Tuesday
        assert get_focus_for_day(1, d) == get_focus_for_day(1, d)

    def test_advances_one_slot_per_week(self):
        d = date(2026, 7, 21)
        cycles = load_super_cycles_config()
        n = len(cycles["1"]["cycle"])
        this_week = get_focus_for_day(1, d)
        next_week = get_focus_for_day(1, d + timedelta(days=7))
        assert next_week["index"] == (this_week["index"] + 1) % n

    def test_full_cycle_returns_to_same_focus(self):
        d = date(2026, 7, 21)
        focus = get_focus_for_day(1, d)
        again = get_focus_for_day(1, d + timedelta(weeks=focus["cycle_length"]))
        assert again["slug"] == focus["slug"]

    def test_saturday_has_no_cycle(self):
        assert get_focus_for_day(5, date(2026, 7, 18)) is None

    def test_cycle_lengths(self):
        # Mon/Wed/Sun run 5-week cycles, Tue/Thu/Fri 4-week (2026-11-10).
        d = date(2026, 7, 20)  # a Monday
        lengths = {wd: get_focus_for_day(wd, d + timedelta(days=wd))["cycle_length"]
                   for wd in (0, 1, 2, 3, 4, 6)}
        assert lengths == {0: 5, 1: 4, 2: 5, 3: 4, 4: 4, 6: 5}

    def test_focus_carries_slug_name_keywords_lens(self):
        focus = get_focus_for_day(1, date(2026, 7, 21))
        assert focus["slug"] and focus["name"] and focus["keywords"] and focus["lens"]

    def test_upcoming_slots_exclude_today_and_cover_every_day(self):
        d = date(2026, 7, 18)  # Saturday
        slots = get_upcoming_day_slots(d, horizon_days=14)
        assert all(slot_date > d for slot_date, _, _, _ in slots)
        # Every day in the horizon gets a slot, uncycled Saturdays included:
        # the daily theme is a holding target even when the rotation has no
        # focus for that weekday.
        assert len(slots) == 14
        assert all(theme for _, _, theme, _ in slots)
        saturdays = [f for _, wd, _, f in slots if wd == 5]
        assert saturdays and all(f is None for f in saturdays)


# ---------------------------------------------------------------------------
# Focus-aware selection
# ---------------------------------------------------------------------------

def _article(title, url, kw=0, boosted=50, summary=""):
    return {
        "title": title,
        "url": url,
        "summary": summary,
        "_keyword_matches": kw,
        "_boosted_score": boosted,
    }


MINING_FOCUS = {
    "slug": "mining-energy",
    "name": "Mining & Energy",
    "keywords": ["mining", "mine", "copper", "gold", "exploration", "drilling", "tailings"],
    "lens": "Center the deep dive on mining and energy.",
}


class TestFocusAwareDeepDive:
    def test_focus_articles_win_deep_dive(self):
        articles = [
            _article("Timber supply review announced", "u1", kw=3, boosted=90),
            _article("Copper mine exploration drilling expands", "u2", kw=1, boosted=40),
            _article("Gold mine tailings upgrade approved", "u3", kw=1, boosted=40),
            _article("New mine drilling permits issued", "u4", kw=0, boosted=40),
            _article("Cattle prices hit record", "u5", kw=2, boosted=80),
        ]
        deep_dive, news = pg.select_deep_dive_from_feed(
            articles, "Working Lands & Industry", count=3, focus=MINING_FOCUS
        )
        assert {a["url"] for a in deep_dive} == {"u2", "u3", "u4"}
        assert {a["url"] for a in news} == {"u1", "u5"}

    def test_thin_focus_week_falls_back_to_theme(self):
        articles = [
            _article("Timber supply review announced", "u1", kw=3, boosted=90),
            _article("Copper mine exploration drilling expands", "u2", kw=1, boosted=40),
            _article("Cattle prices hit record", "u3", kw=2, boosted=80),
            _article("Sawmill reopens after retooling", "u4", kw=2, boosted=70),
        ]
        deep_dive, _ = pg.select_deep_dive_from_feed(
            articles, "Working Lands & Industry", count=3, focus=MINING_FOCUS
        )
        # Only one focus match (<3) — base theme keyword ranking applies
        assert deep_dive[0]["url"] == "u1"

    def test_two_focus_stories_centre_the_deep_dive(self):
        """2026-12-07: a focus with two strong stories fell back to the plain theme
        under a minimum of 4. Two now centre it; the theme ranking fills the rest."""
        articles = [
            _article("Timber supply review announced", "u1", kw=3, boosted=90),
            _article("Copper mine exploration drilling expands", "u2", kw=1, boosted=40),
            _article("Gold mine tailings upgrade approved", "u3", kw=1, boosted=40),
            _article("Cattle prices hit record", "u4", kw=2, boosted=80),
            _article("Sawmill reopens after retooling", "u5", kw=1, boosted=70),
        ]
        deep_dive, news = pg.select_deep_dive_from_feed(
            articles, "Working Lands & Industry", count=4, focus=MINING_FOCUS
        )
        urls = [a["url"] for a in deep_dive]
        assert urls[:2] == ["u2", "u3"] or urls[:2] == ["u3", "u2"]
        assert urls[2:] == ["u1", "u4"]          # the theme ranking, in its order
        assert all(a["_focus_centred"] for a in deep_dive)
        assert {a["url"] for a in news} == {"u5"}

    def test_no_focus_behaves_as_before(self):
        articles = [
            _article("Timber supply review announced", "u1", kw=3, boosted=90),
            _article("Cattle prices hit record", "u2", kw=2, boosted=80),
            _article("Unrelated celebrity news", "u3", kw=0, boosted=99),
        ]
        deep_dive, _ = pg.select_deep_dive_from_feed(
            articles, "Working Lands & Industry", count=2, focus=None
        )
        assert {a["url"] for a in deep_dive} == {"u1", "u2"}

    def test_theme_lens_appends_focus_lens(self):
        base = pg._build_theme_lens("Working Lands & Industry")
        with_focus = pg._build_theme_lens("Working Lands & Industry", focus=MINING_FOCUS)
        assert with_focus.startswith(base)
        assert MINING_FOCUS["lens"] in with_focus
        # Subtlety guardrail: focus steers curation but is never announced on air
        assert "never announce" in with_focus

    def test_no_prompt_surface_names_the_rotation(self):
        lens = pg._build_theme_lens("Working Lands & Industry", focus=MINING_FOCUS)
        for phrase in ("rotation", "this week's focus", "focus week", "super cycle"):
            assert phrase not in lens.lower()


def _story(title, raw=60, bonus=False, summary="", **extra):
    a = {"title": title, "url": title, "summary": summary, "_theme_score_raw": raw,
         "_is_bonus": bonus, "_keyword_matches": 0 if bonus else 1, "_boosted_score": raw}
    a.update(extra)
    return a


def _monday_focus(slug):
    d = date(2026, 11, 16)  # Film & Screen week
    for _ in range(8):
        f = get_focus_for_day(0, d)
        if f["slug"] == slug:
            return f
        d += timedelta(days=7)
    raise AssertionError(slug)


class TestStarvedFocusTakesTheCluster:
    """Episode note 2026-11-16: when the pool clusters around another week's focus,
    take that focus; that week's stories were about journalism."""

    def _nov16(self):
        theme = [
            _story("[Hyperallergic] Piecing Together Romare Bearden’s Life",
                   summary="A new documentary follows the painter."),
            _story("[Nieman Lab] Some local news outlets are losing physical newsrooms", raw=58),
            _story("[Nieman Lab] Student journalists are reporting more local news", raw=40),
            _story("[Country Life] How London made Peggy Guggenheim a great patron", raw=70),
            _story("[Williams Lake Tribune] $10,000 in public art funding supports two projects", raw=88),
        ]
        bonus = [
            _story("[Columbia Journalism Review] The Mississippi Free Press Is Using Journalism",
                   raw=40, bonus=True),
            _story("[Nieman Lab] Canada renews the Local Journalism Initiative", raw=58, bonus=True),
            _story("[Committee to Protect Journalists] CPJ calls on Cuba to drop charges",
                   raw=28, bonus=True, summary="Three independent journalists face prison."),
            _story("[prensa.com] Explosive device attacks home of Panamanian journalist",
                   raw=10, bonus=True),
        ]
        return theme, bonus

    def test_a_starved_week_takes_the_journalism_cluster(self):
        cal = _monday_focus("film-screen")
        theme, bonus = self._nov16()
        focus, theme_out, bonus_out = pg.pick_focus_for_cluster(cal, 0, theme, bonus)
        assert focus["slug"] == "small-town-journalism"
        assert focus["cycle_length"] == cal["cycle_length"] and "index" in focus
        moved = {a["title"][:20] for a in theme_out} - {a["title"][:20] for a in theme}
        assert moved == {"[Columbia Journalism", "[Nieman Lab] Canada ", "[Committee to Protec"}
        # Under the charter floor, a stray stays in the bonus bucket.
        assert [a["title"][:10] for a in bonus_out] == ["[prensa.co"]

    def test_the_deep_dive_then_centres_on_journalism(self, monkeypatch):
        monkeypatch.setattr(pg, "DEEP_DIVE_PICK_ENABLED", False)
        theme, bonus = self._nov16()
        focus, theme_out, _ = pg.pick_focus_for_cluster(_monday_focus("film-screen"), 0, theme, bonus)
        deep_dive, _ = pg.select_deep_dive_from_feed(
            theme_out, "Arts, Culture & Digital Storytelling", count=4, focus=focus)
        kws = pg._build_focus_keywords(focus)
        assert len(deep_dive) == 4 and all(pg._focus_hit_count(a, kws) for a in deep_dive)

    def test_a_week_with_enough_matches_keeps_its_focus(self):
        cal = _monday_focus("small-town-journalism")
        theme, bonus = self._nov16()
        theme += [_story("[CJR] Newsroom layoffs hit a weekly newspaper")] * 2
        focus, theme_out, bonus_out = pg.pick_focus_for_cluster(cal, 0, theme, bonus)
        assert focus is cal and theme_out is theme and bonus_out is bonus

    def test_a_week_short_on_theme_matches_keeps_its_focus_with_its_bonus_matches(self):
        # 2026-11-24: Mining & Energy had 9 with its bonus stories and still lost the day
        # to a sibling with 11, because only a sibling's bonus matches joined the pool.
        cal = _monday_focus("small-town-journalism")
        theme, bonus = self._nov16()
        focus, theme_out, bonus_out = pg.pick_focus_for_cluster(cal, 0, theme, bonus)
        assert focus is cal
        moved = {a["title"][:20] for a in theme_out} - {a["title"][:20] for a in theme}
        assert moved == {"[Columbia Journalism", "[Nieman Lab] Canada ", "[Committee to Protec"}
        assert [a["title"][:10] for a in bonus_out] == ["[prensa.co"]

    # 2026-11-25: Homestead & Off-Grid Tech matched 0 by keyword, though the producer
    # saw many stories that fit the week's own focus.
    def _offgrid_pool(self):
        theme = [_story("[Engadget] Which panel type suits a rural roof", raw=40),
                 _story("[Hackaday] A garage door opener that keeps working offline", raw=62),
                 _story("[Arts] A gallery opens downtown", raw=50)]
        bonus = [_story("[Hackster] Upcycle an old desktop into a four-bay home server", raw=62,
                        bonus=True),
                 _story("[New Atlas] Sun-powered pump cuts the cost of irrigation", raw=38, bonus=True),
                 _story("[prensa.com] A stray off the charter", raw=10, bonus=True)]
        return theme, bonus

    def _scores(self, monkeypatch, scores):
        seen = {}

        def fake(query, articles, top_n):
            seen["query"], seen["pool"] = query, [a["title"] for a in articles]
            return [(a, scores[a["title"]]) for a in articles if a["title"] in scores]
        monkeypatch.setattr(pg.cohere_enrichment, "rerank_scored", fake)
        return seen

    def test_a_keyword_starved_focus_keeps_the_day_on_cohere_s_reading(self, monkeypatch):
        cal = _monday_focus("film-screen")
        theme, bonus = self._offgrid_pool()
        seen = self._scores(monkeypatch, {theme[0]["title"]: 0.81, theme[1]["title"]: 0.62,
                                          bonus[0]["title"]: 0.55, bonus[1]["title"]: 0.47,
                                          theme[2]["title"]: 0.04})
        focus, theme_out, bonus_out = pg.pick_focus_for_cluster(cal, 0, theme, bonus)
        assert focus is cal and focus["name"] in seen["query"]
        assert "[prensa.com] A stray off the charter" not in seen["pool"]
        assert [a["title"][:10] for a in bonus_out] == ["[prensa.co"]
        assert {a["title"][:10] for a in theme_out} >= {"[Hackster]", "[New Atlas"}
        monkeypatch.setattr(pg, "DEEP_DIVE_PICK_ENABLED", False)
        monkeypatch.setattr(pg.cohere_enrichment, "rerank_for_deep_dive",
                            lambda *a, **k: pytest.fail("a second rerank for a found focus"))
        deep_dive, _ = pg.select_deep_dive_from_feed(
            theme_out, "Arts, Culture & Digital Storytelling", count=4, focus=focus)
        assert [a["title"][:10] for a in deep_dive] == [
            "[Engadget]", "[Hackaday]", "[Hackster]", "[New Atlas"]
        assert all(a["_focus_centred"] for a in deep_dive)

    def test_too_few_over_the_cutoff_leave_the_focus_starved(self, monkeypatch):
        cal = _monday_focus("film-screen")
        theme, bonus = self._offgrid_pool()
        self._scores(monkeypatch, {theme[0]["title"]: 0.81, theme[1]["title"]: 0.62,
                                   bonus[0]["title"]: 0.12})
        assert pg.pick_focus_for_cluster(cal, 0, theme, bonus) == (cal, theme, bonus)
        assert not any("_focus_semantic" in a for a in theme + bonus)

    def test_no_sibling_cluster_leaves_the_plain_fallback(self):
        cal = _monday_focus("film-screen")
        theme = [_story("[Hyperallergic] A documentary premieres"), _story("[Arts] A gallery opens")]
        bonus = [_story("[Nieman Lab] Newsroom closes", bonus=True)]
        assert pg.pick_focus_for_cluster(cal, 0, theme, bonus) == (cal, theme, bonus)

    def test_a_starved_week_never_borrows_a_sibling_that_repeats_a_deep_dive(self):
        cal = _monday_focus("film-screen")
        theme, bonus = self._nov16()
        fit = {"cycle": [], "stories": [],
               "repeat": {"small-town-journalism": {"max": 0.65, "date": "2026-11-09"}}}
        focus, theme_out, bonus_out = pg.pick_focus_for_cluster(cal, 0, theme, bonus, fit=fit)
        assert focus["slug"] != "small-town-journalism"

    def test_deferred_and_suppressed_stories_do_not_count(self):
        cal = _monday_focus("film-screen")
        theme, bonus = self._nov16()
        for a in theme + bonus:
            if "journalis" in a["title"].lower() or "news" in a["title"].lower():
                a["_no_deep_dive"] = True
        focus, _, _ = pg.pick_focus_for_cluster(cal, 0, theme, bonus)
        assert focus is cal

    def test_uncycled_day_untouched(self):
        assert pg.pick_focus_for_cluster(None, 5, [], []) == (None, [], [])


def _sunday_focus(slug):
    d = date(2026, 12, 13)
    for _ in range(8):
        f = get_focus_for_day(6, d)
        if f["slug"] == slug:
            return f
        d += timedelta(days=7)
    raise AssertionError(slug)


class TestThinFocusSwitchesOnFocusFit:
    """Episode note 2026-12-21 (approved 2026-12-23): Film & Screen kept the day on 2
    theme matches and 2 bonus ones while an archiving thread, stronger under Visual
    Arts & Heritage, aired in the roundup. No keyword of that focus named it."""

    CYCLE = ["film-screen", "music-performance", "visual-arts-heritage",
             "words-journalism", "small-town-journalism"]

    def _dec21(self):
        theme = [_story("[Open Culture] How Kubrick shot a film by candlelight", raw=70),
                 _story("[CBC Arts] A civil servant turned improv into a film career", raw=66),
                 _story("[NYT] Looted negatives return to the paper that lost them", raw=80),
                 _story("[Hyperallergic] When repatriation is used to launder a reputation", raw=78),
                 _story("[ArchDaily] The Mosul cultural centre reopens its doors", raw=76),
                 _story("[Open Culture] What really happened to the Library of Alexandria", raw=74)]
        bonus = [_story("[Variety] A documentary crew follows a ranch family", raw=60, bonus=True),
                 _story("[IndieWire] A filmmaker's first feature premieres", raw=55, bonus=True)]
        return theme, bonus

    def _fit(self, pool, vah=0.34, repeat=0.457):
        # Scores in cycle order; the film stories lean film, the archive ones heritage.
        lean = {"Kubrick": (0.29, 0.2, 0.25, 0.15, 0.16), "improv": (0.28, 0.21, 0.17, 0.22, 0.23),
                "documentary": (0.28, 0.2, 0.2, 0.2, 0.2), "filmmaker": (0.28, 0.2, 0.2, 0.2, 0.2),
                "negatives": (0.21, 0.12, vah, 0.21, 0.21), "repatriation": (0.23, 0.18, vah, 0.23, 0.12),
                "Mosul": (0.16, 0.15, vah, 0.2, 0.16), "Alexandria": (0.17, 0.14, vah, 0.29, 0.18)}
        stories = [{"url": a["url"], "scores": list(next(v for k, v in lean.items() if k in a["title"]))}
                   for a in pool]
        return {"cycle": self.CYCLE, "stories": stories,
                "repeat": {slug: {"max": repeat if slug == "visual-arts-heritage" else 0.43,
                                  "date": "2026-12-07"} for slug in self.CYCLE}}

    def test_the_stronger_thread_takes_the_day(self, monkeypatch):
        cal = _monday_focus("film-screen")
        theme, bonus = self._dec21()
        focus, theme_out, bonus_out = pg.pick_focus_for_cluster(
            cal, 0, theme, bonus, fit=self._fit(theme + bonus))
        assert focus["slug"] == "visual-arts-heritage"
        assert focus["cycle_length"] == 5 and focus["index"] == 2
        tagged = sorted(a["title"][:10] for a in theme_out if a.get("_focus_semantic"))
        assert tagged == ["[ArchDaily", "[Hyperalle", "[NYT] Loot", "[Open Cult"]
        assert bonus_out == bonus
        monkeypatch.setattr(pg, "DEEP_DIVE_PICK_ENABLED", False)
        monkeypatch.setattr(pg.cohere_enrichment, "rerank_for_deep_dive",
                            lambda *a, **k: pytest.fail("a second rerank for a found focus"))
        deep_dive, _ = pg.select_deep_dive_from_feed(
            theme_out, "Arts, Culture & Digital Storytelling", count=4, focus=focus)
        assert {a["title"][:10] for a in deep_dive} == set(tagged)
        assert all(a["_focus_centred"] for a in deep_dive)

    def test_without_fit_the_thin_focus_keeps_the_day(self):
        cal = _monday_focus("film-screen")
        theme, bonus = self._dec21()
        focus, _, _ = pg.pick_focus_for_cluster(cal, 0, theme, bonus)
        assert focus is cal

    def test_a_thread_not_clearly_stronger_leaves_the_focus(self):
        cal = _monday_focus("film-screen")
        theme, bonus = self._dec21()
        focus, _, _ = pg.pick_focus_for_cluster(
            cal, 0, theme, bonus, fit=self._fit(theme + bonus, vah=0.31))
        assert focus is cal
        assert not any("_focus_semantic" in a for a in theme + bonus)

    def test_a_sibling_that_repeats_a_recent_deep_dive_is_vetoed(self):
        cal = _monday_focus("film-screen")
        theme, bonus = self._dec21()
        focus, _, _ = pg.pick_focus_for_cluster(
            cal, 0, theme, bonus, fit=self._fit(theme + bonus, repeat=0.56))
        assert focus is cal

    def test_a_week_with_its_own_four_matches_is_never_switched(self):
        cal = _monday_focus("film-screen")
        theme, bonus = self._dec21()
        theme = theme + [dict(b, _is_bonus=False, _keyword_matches=1) for b in bonus]
        focus, _, _ = pg.pick_focus_for_cluster(cal, 0, theme, [], fit=self._fit(theme))
        assert focus is cal

    def test_a_focus_with_two_matches_and_no_bonus_is_thin_too(self):
        cal = _monday_focus("film-screen")
        theme, _ = self._dec21()
        focus, _, _ = pg.pick_focus_for_cluster(cal, 0, theme, [], fit=self._fit(theme))
        assert focus["slug"] == "visual-arts-heritage"

    def test_a_focus_falling_back_to_the_plain_theme_takes_the_stronger_thread(self):
        # 2026-12-17: Language & Culture matched 1 and the plain ranking took the day;
        # the producer extended the switch to the fallback (2026-12-23).
        cal = _monday_focus("film-screen")
        theme, _ = self._dec21()
        theme = [a for a in theme if "improv" not in a["title"]]
        focus, _, _ = pg.pick_focus_for_cluster(cal, 0, theme, [], fit=self._fit(theme))
        assert focus["slug"] == "visual-arts-heritage"

    def test_a_fallback_with_no_clearly_stronger_thread_stays_on_the_plain_theme(self):
        cal = _monday_focus("film-screen")
        theme, _ = self._dec21()
        theme = [a for a in theme if "improv" not in a["title"]]
        focus, _, _ = pg.pick_focus_for_cluster(cal, 0, theme, [],
                                                fit=self._fit(theme, vah=0.25))
        assert focus is cal


class TestStarvedFocusReadsItsFeed:
    """Episode note 2026-12-13: Health, Wellness & Aging matched nothing in Sunday's
    science pool while the wellness feed carried that week's dementia stories."""

    _SCIENCE = [_story("[ScienceDaily] Physicists detect a new exciton state"),
                _story("[phys.org] Deep-sea snails choose what to cement onto their shells"),
                _story("[Cell] The immortal jellyfish maps its way back to a polyp")]

    @staticmethod
    def _feed_story(title):
        return {"title": title, "url": title, "summary": "", "_keyword_matches": 0,
                "_is_bonus": False, "_focus_supplement": "wellness"}

    def test_the_focus_keeps_the_day_with_its_feed_s_stories(self, monkeypatch):
        cal = _sunday_focus("health-wellness-aging")
        assert cal["supplement_feed"] == "wellness"
        monkeypatch.setattr(pg.cohere_enrichment, "rerank_scored",
                            lambda *a, **k: pytest.fail("rerank before the free feed"))
        extra = [self._feed_story(t) for t in (
            "[Being Patient] What dementia caregivers should know about agitation",
            "[imt.ie] MRI models map brain aging and dementia risk",
            "[Being Patient] ApoE4, the Alzheimer's gene: what carriers should know",
            "[mainichi.jp] Brain age and heatstroke history linked to Alzheimer's")]
        asked = []
        focus, theme_out, bonus_out = pg.pick_focus_for_cluster(
            cal, 6, list(self._SCIENCE), [], supplement=lambda f: asked.append(f) or extra)
        assert focus is cal and asked == [cal]
        assert theme_out[-4:] == extra and bonus_out == []

    def test_too_few_from_the_feed_leave_the_week_starved(self, monkeypatch):
        cal = _sunday_focus("health-wellness-aging")
        monkeypatch.setattr(pg.cohere_enrichment, "rerank_scored", lambda *a, **k: [])
        extra = [self._feed_story("[Being Patient] What dementia caregivers should know")]
        focus, theme_out, _ = pg.pick_focus_for_cluster(
            cal, 6, list(self._SCIENCE), [], supplement=lambda f: extra)
        assert focus is cal and theme_out == self._SCIENCE

    def test_a_focus_naming_no_feed_never_asks(self):
        cal = _monday_focus("film-screen")
        assert "supplement_feed" not in cal
        pg.pick_focus_for_cluster(cal, 0, [], [], supplement=lambda f: pytest.fail("asked"))

    @staticmethod
    def _serve(monkeypatch, items, seen):
        class _Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"items": items}

        def get(url, timeout=None):
            seen.append(url)
            return _Resp()
        monkeypatch.setattr(pg.requests, "get", get)

    def test_the_feed_gives_fresh_unaired_focus_stories_with_their_own_links(self, monkeypatch):
        today = pg.get_pacific_now().date()
        recent, old = today.isoformat() + "T15:00:00+00:00", (today - timedelta(days=20)).isoformat()

        def item(slug, title, when=recent, body="<p>Researchers mapped brain aging.</p>"):
            return {"id": f"https://example.org/{slug}", "title": title, "date_published": when,
                    "url": f"https://clicks.example.workers.dev/go?u={slug}", "content_html": body,
                    "authors": [{"name": "Example"}], "_score": 40}
        items = [item("mri", "\U0001f513 [imt.ie] MRI models map brain aging and dementia risk"),
                 item("aired", "[Being Patient] Dementia caregivers and agitation"),
                 item("old", "[STAT] An Alzheimer's drug fails", when=old),
                 item("pool", "[NYT Well] Dementia risk and sleep"),
                 item("pillow", "[Ideal Home] Is a cooling pillow worth it?", body="<p>Comfort.</p>")]
        seen = []
        self._serve(monkeypatch, items, seen)
        monkeypatch.setattr(pg, "load_recent_citations",
                            lambda days=8: [{"url": "https://example.org/aired"}])
        out = pg.fetch_focus_supplement(_sunday_focus("health-wellness-aging"),
                                        {"https://example.org/pool"}, 6)
        assert seen == [f"{pg.SUPER_RSS_BASE_URL}/feed-wellness.json"]
        assert [a["url"] for a in out] == ["https://example.org/mri"]
        assert out[0]["summary"] == "Researchers mapped brain aging."
        assert out[0]["title"].startswith("[imt.ie]")
        assert out[0]["_focus_supplement"] == "wellness" and not out[0]["_is_bonus"]

    def test_opinion_and_bare_items_are_handled(self, monkeypatch):
        """CodeRabbit on #664: the category feed types opinion pieces, which never
        reach the day feed, and citations read authors[0]."""
        when = pg.get_pacific_now().date().isoformat() + "T15:00:00+00:00"
        items = [{"id": "https://example.org/op", "title": "[Globe] Dementia care is failing us",
                  "date_published": when, "_content_type": "opinion", "authors": [{"name": "Globe"}]},
                 {"id": "https://example.org/bare", "title": "\U0001f513 [Being Patient] Dementia caregivers",
                  "date_published": when, "content_html": None},
                 {"id": "https://example.org/odd", "title": None, "date_published": when,
                  "content_html": "<p>Dementia research.</p>", "authors": ["not a dict"]}]
        self._serve(monkeypatch, items, [])
        monkeypatch.setattr(pg, "load_recent_citations", lambda days=8: [])
        out = pg.fetch_focus_supplement(_sunday_focus("health-wellness-aging"), set(), 6)
        assert [a["url"] for a in out] == ["https://example.org/bare", "https://example.org/odd"]
        assert out[0]["authors"] == [{"name": "Being Patient"}]
        assert out[1]["authors"] == [{"name": "example.org"}] and out[1]["title"] == ""

    def test_no_feed_named_fetches_nothing(self, monkeypatch):
        monkeypatch.setattr(pg.requests, "get", lambda *a, **k: pytest.fail("fetched"))
        assert pg.fetch_focus_supplement(_monday_focus("film-screen"), set(), 0) == []

    def test_an_unreadable_feed_degrades(self, monkeypatch):
        def down(*a, **k):
            raise pg.requests.ConnectionError("no route")
        monkeypatch.setattr(pg.requests, "get", down)
        rows = []
        monkeypatch.setattr(pg, "degrade", lambda name, detail: rows.append(name))
        assert pg.fetch_focus_supplement(_sunday_focus("health-wellness-aging"), set(), 6) == []
        assert rows == ["script/focus-supplement"]


# ---------------------------------------------------------------------------
# Article holding & aired-early ledger
# ---------------------------------------------------------------------------

def _find_saturday_before_focus(slug, max_weeks=6):
    """First Saturday whose 14-day lookahead contains the given focus slug."""
    d = date(2026, 7, 18)  # a Saturday
    for _ in range(max_weeks):
        for slot_date, _wd, _theme, focus in get_upcoming_day_slots(d, horizon_days=14):
            if focus and focus["slug"] == slug:
                return d, slot_date
        d += timedelta(days=7)
    raise AssertionError(f"no Saturday found ahead of focus {slug}")


@pytest.fixture
def holding_env(tmp_path, monkeypatch):
    monkeypatch.setattr(pg, "HOLDING_FILE", tmp_path / "article_holding.json")
    monkeypatch.setattr(pg, "load_recent_citations", lambda days=14: [])
    return tmp_path


def _filler_pool(n: int | None = None):
    # Two over what the roundup and deep dive need, so the holding guard
    # (max_holds) leaves room to hold; sized from the constants so raising
    # either count doesn't silently turn holding off in these tests.
    if n is None:
        n = pg.NEWS_ROUNDUP_COUNT + pg.DEEP_DIVE_COUNT + 2
    return [
        _article(f"Williams Lake council briefs part {i}", f"filler-{i}", kw=2)
        for i in range(n)
    ]


class TestArticleHolding:
    def test_offtheme_nonurgent_article_held_for_focus_day(self, holding_env):
        saturday, mining_day = _find_saturday_before_focus("mining-energy")
        mining = _article(
            "Copper mine expansion clears exploration drilling permit",
            "mining-url", kw=0, boosted=50,
        )
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool() + [mining], [], saturday, "Cariboo Local Affairs", None
        )
        assert all(a["url"] != "mining-url" for a in theme + bonus)
        holding = pg.load_memory(pg.HOLDING_FILE)
        entry = holding["mining-url"]
        assert entry["status"] == "held"
        assert entry["target_focus_slug"] == "mining-energy"
        assert entry["target_date"] == mining_day.isoformat()

    def test_urgent_offtheme_article_airs_in_bonus_with_ledger(self, holding_env):
        saturday, _ = _find_saturday_before_focus("digital-life-security")
        cyber = _article(
            "Ransomware phishing scam warning after fraud reports",
            "cyber-url", kw=0, boosted=95,
        )
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool() + [cyber], [], saturday, "Cariboo Local Affairs", None
        )
        assert any(a["url"] == "cyber-url" and a.get("_no_deep_dive") for a in bonus)
        assert all(a["url"] != "cyber-url" for a in theme)
        entry = pg.load_memory(pg.HOLDING_FILE)["cyber-url"]
        assert entry["status"] == "aired_early"
        assert entry["target_focus_slug"] == "digital-life-security"

    def test_ontheme_article_never_held(self, holding_env):
        saturday = date(2026, 7, 18)
        local = _article(
            "Williams Lake council approves mine reclamation budget",
            "local-url", kw=3, boosted=50,
        )
        theme, _ = pg.route_articles_for_focus(
            _filler_pool() + [local], [], saturday, "Cariboo Local Affairs", None
        )
        assert any(a["url"] == "local-url" for a in theme)
        assert "local-url" not in pg.load_memory(pg.HOLDING_FILE)

    def test_small_pool_never_shrunk_by_holding(self, holding_env):
        saturday, _ = _find_saturday_before_focus("mining-energy")
        mining = _article(
            "Copper mine expansion clears exploration drilling permit",
            "mining-url", kw=0, boosted=50,
        )
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool(5) + [mining], [], saturday, "Cariboo Local Affairs", None
        )
        # Pool below roundup+deep-dive budget: article airs today instead
        assert any(a["url"] == "mining-url" for a in theme)
        assert "mining-url" not in pg.load_memory(pg.HOLDING_FILE)

    def test_pool_exactly_at_budget_holds_nothing(self, holding_env):
        # The guard reserves the roundup plus the weekday deep dive. It used a
        # literal 3 for the deep dive; DEEP_DIVE_COUNT is 4 since 2026-10-14.
        saturday, _ = _find_saturday_before_focus("mining-energy")
        mining = _article(
            "Copper mine expansion clears exploration drilling permit",
            "mining-url", kw=0, boosted=50,
        )
        budget = pg.NEWS_ROUNDUP_COUNT + pg.DEEP_DIVE_COUNT
        theme, _ = pg.route_articles_for_focus(
            _filler_pool(budget - 1) + [mining], [], saturday, "Cariboo Local Affairs", None
        )
        assert any(a["url"] == "mining-url" for a in theme)
        assert "mining-url" not in pg.load_memory(pg.HOLDING_FILE)

    def test_release_on_target_day_flags_held_from(self, holding_env):
        target = date(2026, 7, 21)
        pg.save_memory(pg.HOLDING_FILE, {
            "mining-url": {
                "article": _article("Copper mine expansion", "mining-url"),
                "held_date": "2026-07-18",
                "target_date": target.isoformat(),
                "target_weekday": 1,
                "target_focus_slug": "mining-energy",
                "target_focus_name": "Mining & Energy",
                "status": "held",
            }
        })
        focus = get_focus_for_day(1, target)
        theme, _ = pg.route_articles_for_focus(
            _filler_pool(), [], target, "Working Lands & Industry", focus
        )
        released = [a for a in theme if a.get("url") == "mining-url"]
        assert released and released[0]["_held_from"] == "2026-07-18"
        # Same-day re-run releases again (idempotent), next day prunes
        theme2, _ = pg.route_articles_for_focus(
            _filler_pool(), [], target, "Working Lands & Industry", focus
        )
        assert any(a.get("url") == "mining-url" for a in theme2)
        pg._load_article_holding(target + timedelta(days=1))
        assert "mining-url" not in pg.load_memory(pg.HOLDING_FILE)

    def test_feed_copy_preferred_over_held_copy(self, holding_env):
        target = date(2026, 7, 21)
        pg.save_memory(pg.HOLDING_FILE, {
            "mining-url": {
                "article": _article("Copper mine expansion (stale copy)", "mining-url"),
                "held_date": "2026-07-18",
                "target_date": target.isoformat(),
                "target_focus_slug": "mining-energy",
                "status": "held",
            }
        })
        fresh = _article("Copper mine expansion (fresh copy)", "mining-url", kw=2)
        theme, _ = pg.route_articles_for_focus(
            _filler_pool() + [fresh], [], target, "Working Lands & Industry",
            get_focus_for_day(1, target),
        )
        copies = [a for a in theme if a.get("url") == "mining-url"]
        assert len(copies) == 1 and "_held_from" not in copies[0]

    # --- A far better fit on another day waits for it (2027-01-01) ----------
    #
    # Replayed on December: the week's best Indigenous Lands stories aired on the
    # outdoor and science days, where they scored 38 and 12 against 84 and 72 on
    # Thursday's charter.

    FRIDAY = date(2026, 12, 25)     # Wild Spaces & Outdoor Life
    THURSDAY = date(2026, 12, 31)   # Indigenous Lands & Innovation

    def _fit(self, url, today, scores, title="Nation files court challenge over northern mine",
             kw=2, boosted=50):
        a = _article(title, url, kw=kw, boosted=boosted)
        a["_theme_score_raw"] = today
        a["_theme_scores_raw"] = {"friday": today, **scores}
        return a

    def _route(self, articles, day=None):
        day = day or self.FRIDAY
        return pg.route_articles_for_focus(
            _filler_pool() + articles, [], day, pg.get_theme_for_day(day.weekday()),
            get_focus_for_day(day.weekday(), day))

    def test_a_story_that_fits_another_day_far_better_waits_for_it(self, holding_env):
        theme, bonus = self._route([self._fit("mine-url", 38, {"thursday": 84, "tuesday": 50})])
        assert all(a["url"] != "mine-url" for a in theme + bonus)
        entry = pg.load_memory(pg.HOLDING_FILE)["mine-url"]
        assert entry["status"] == "held" and entry["target_date"] == self.THURSDAY.isoformat()
        assert entry["charter_fit"] == 84

    def test_a_fit_short_of_twice_todays_stays(self, holding_env):
        theme, _ = self._route([self._fit("mine-url", 38, {"thursday": 70})])
        assert any(a["url"] == "mine-url" for a in theme)
        assert "mine-url" not in pg.load_memory(pg.HOLDING_FILE)

    def test_a_fit_under_the_floor_stays_however_weak_today(self, holding_env):
        theme, _ = self._route([self._fit("mine-url", 5, {"thursday": 55})])
        assert any(a["url"] == "mine-url" for a in theme)

    def test_a_local_story_never_waits(self, holding_env):
        local = self._fit("local-url", 10, {"thursday": 90},
                          title="Williams Lake First Nation opens new health centre")
        theme, _ = self._route([local])
        assert any(a["url"] == "local-url" for a in theme)
        # Never held; the keyword rule may still hand its deep dive to Thursday.
        assert pg.load_memory(pg.HOLDING_FILE).get("local-url", {}).get("status") != "held"

    def test_an_urgent_story_airs_today_with_a_callback(self, holding_env):
        urgent = self._fit("mine-url", 38, {"thursday": 84}, boosted=95)
        theme, bonus = self._route([urgent])
        assert any(a["url"] == "mine-url" and a.get("_no_deep_dive") for a in bonus)
        assert pg.load_memory(pg.HOLDING_FILE)["mine-url"]["status"] == "aired_early"

    def test_the_geographic_day_keeps_the_keyword_rule(self, holding_env):
        saturday = date(2026, 12, 26)
        stray = self._fit("stray-url", 5, {"thursday": 84}, title="A quiet column", kw=0)
        self._route([stray], day=saturday)
        assert "stray-url" not in pg.load_memory(pg.HOLDING_FILE)

    def test_a_released_story_arrives_with_its_days_fit(self, holding_env):
        held = self._fit("mine-url", 38, {"thursday": 84})
        pg.save_memory(pg.HOLDING_FILE, {"mine-url": {
            "article": held, "held_date": self.FRIDAY.isoformat(),
            "target_date": self.THURSDAY.isoformat(), "target_weekday": 3,
            "target_focus_slug": "x", "target_focus_name": "X", "status": "held",
            "charter_fit": 84}})
        pool = _filler_pool()
        for i, a in enumerate(pool):
            a["_theme_score_raw"] = 10 * i          # 0..(n-1)*10; 84 beats nine
        theme, _ = pg.route_articles_for_focus(
            pool, [], self.THURSDAY, pg.get_theme_for_day(3), get_focus_for_day(3, self.THURSDAY))
        released = next(a for a in theme if a["url"] == "mine-url")
        assert released["_theme_score_raw"] == 84
        assert released["_theme_score"] == round(9 / len(pool) * 100)

    def test_a_keyword_held_story_still_lands_unscored(self, holding_env):
        held = _article("Copper mine expansion", "mining-url")
        held["_theme_score_raw"], held["_theme_score"] = 38, 90
        held["_theme_scores_raw"] = {"tuesday": 70}
        pg.save_memory(pg.HOLDING_FILE, {"mining-url": {
            "article": held, "held_date": "2026-07-18", "target_date": "2026-07-21",
            "target_focus_slug": "mining-energy", "status": "held"}})
        theme, _ = pg.route_articles_for_focus(
            _filler_pool(), [], date(2026, 7, 21), "Working Lands & Industry",
            get_focus_for_day(1, date(2026, 7, 21)))
        released = next(a for a in theme if a["url"] == "mining-url")
        assert "_theme_score_raw" not in released and "_theme_score" not in released

    # --- Both buckets are routed (2026-08-17 regression) -------------------
    #
    # The hold loop used to iterate theme_articles only — the one bucket that by
    # definition contains nothing off-theme. Monday 2026-08-17 carried 8 theme
    # articles and 72 bonus ones, so nothing was ever eligible and the roundup
    # aired a lumber-tariffs piece (Tuesday's theme) and two 3D-printing pieces
    # (Wednesday's focus) on an Arts & Culture day.

    def test_bonus_bucket_article_is_held_for_its_focus_day(self, holding_env):
        saturday, mining_day = _find_saturday_before_focus("mining-energy")
        mining = _article(
            "Copper mine expansion clears exploration drilling permit",
            "mining-url", kw=0, boosted=50,
        )
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool(), [mining], saturday, "Cariboo Local Affairs", None
        )
        assert all(a["url"] != "mining-url" for a in theme + bonus)
        entry = pg.load_memory(pg.HOLDING_FILE)["mining-url"]
        assert entry["status"] == "held"
        assert entry["target_date"] == mining_day.isoformat()

    def test_kept_bonus_article_stays_in_the_bonus_bucket(self, holding_env):
        """Routing must not promote an off-theme story into the theme blocks."""
        saturday = date(2026, 7, 18)
        misc = _article("A wholly unrelated story about nothing", "misc-url", kw=0)
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool(), [misc], saturday, "Cariboo Local Affairs", None
        )
        assert any(a["url"] == "misc-url" for a in bonus)
        assert all(a["url"] != "misc-url" for a in theme)

    def test_held_for_an_upcoming_theme_when_no_focus_matches(self, holding_env):
        """Forestry is a Tuesday theme keyword every week, but only reaches a
        Tuesday slot on the weeks the rotation happens to sit on Forestry."""
        # A week whose Tuesday focus is *not* forestry, so only the theme can match.
        d = date(2026, 7, 18)
        for _ in range(6):
            tuesday = d + timedelta(days=(1 - d.weekday()) % 7 or 7)
            focus = get_focus_for_day(1, tuesday)
            if "forestry" not in pg._build_focus_keywords(focus):
                break
            d += timedelta(days=7)
        else:
            pytest.skip("every upcoming Tuesday sits on the forestry focus")

        lumber = _article(
            "New lumber tariffs restrict timber imports for sawmill operators",
            "lumber-url", kw=0, boosted=50,
        )
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool(), [lumber], d, "Arts, Culture & Digital Storytelling", None
        )
        assert all(a["url"] != "lumber-url" for a in theme + bonus)
        entry = pg.load_memory(pg.HOLDING_FILE)["lumber-url"]
        assert entry["status"] == "held"
        assert date.fromisoformat(entry["target_date"]).weekday() == 1

    def test_local_story_is_never_held(self, holding_env):
        """Local news is time-sensitive and geography is orthogonal to the
        rotation — a Cariboo story opens the show whatever day it matches.

        It does give up its deep-dive claim when it carries none of today's
        subject matter, but it airs today either way: the ledger entry is a
        callback, never a hold.
        """
        saturday, _ = _find_saturday_before_focus("mining-energy")
        local_mining = _article(
            "Williams Lake copper mine expansion clears drilling permit",
            "local-mining-url", kw=0, boosted=50,
        )
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool(), [local_mining], saturday, "Cariboo Local Affairs", None
        )
        assert any(a["url"] == "local-mining-url" for a in theme + bonus)
        entry = pg.load_memory(pg.HOLDING_FILE).get("local-mining-url")
        assert entry is None or entry["status"] != "held"


# ---------------------------------------------------------------------------
# The geographic day (2026-08-22)
#
# Cariboo Local Affairs is defined by WHERE a story is; every other theme is
# defined by what it is about. Scoring the two the same way made the word
# 'local' a theme keyword, so the day imported "8 local AI models that run
# great on 8GB of VRAM" and a Brooklyn ADU that "follows local and zoning
# laws", and it made place names the deep dive's ranking signal, so the debate
# ran on softwood duties and a beef-plant closure — Tuesday's episode.
# ---------------------------------------------------------------------------

class TestGeographicDay:
    def test_theme_is_flagged_geographic(self):
        assert pg._is_geographic_theme("Cariboo Local Affairs")
        assert not pg._is_geographic_theme("Working Lands & Industry")

    def test_strict_keywords_drop_the_description_prose(self):
        strict = pg._build_strict_theme_keywords("Cariboo Local Affairs")
        loose = pg._build_theme_keywords("Cariboo Local Affairs")
        for junk in ("that", "shape", "everyday", "life"):
            assert junk in loose, "description folding still expected in the loose set"
            assert junk not in strict

    def test_subject_keywords_are_civic_not_geographic(self):
        subject = pg._build_theme_subject_keywords("Cariboo Local Affairs")
        assert "council" in subject and "bylaw" in subject and "zoning" in subject
        for place in ("cariboo", "williams lake", "quesnel", "chilcotin"):
            assert place not in subject
        # 'local' matched "local AI models" and "Strange Spots on Local Fish"
        assert "local" not in subject

    def test_topical_theme_subject_keywords_are_unchanged(self):
        assert (pg._build_theme_subject_keywords("Working Lands & Industry")
                == pg._build_strict_theme_keywords("Working Lands & Industry"))

    def test_nothing_is_held_for_the_geographic_day(self, holding_env):
        """Five articles were waiting for 2026-08-22 on the word 'local'."""
        monday = date(2026, 8, 17)
        imports = [
            _article("8 local AI models that run great on 8GB of VRAM or less",
                     "vram-url", kw=0, boosted=50),
            _article("What Will It Take to Fix New York's Housing Shortage?",
                     "nyc-url", kw=0, boosted=70,
                     summary="A development and zoning fight over housing supply."),
        ]
        pg.route_articles_for_focus(_filler_pool(), imports, monday,
                                    "Arts, Culture & Digital Storytelling", None)
        holding = pg.load_memory(pg.HOLDING_FILE)
        saturday_slug = pg._theme_slug("Cariboo Local Affairs")
        assert all(e.get("target_focus_slug") != saturday_slug
                   for e in holding.values())

    def test_local_story_off_todays_subject_defers_its_deep_dive(self, holding_env):
        """The 2026-08-22 deep dive, in one article."""
        saturday = date(2026, 8, 22)
        lumber = _article(
            "B.C. lumber industry hoping for trade relief in new Canada-US deal",
            "lumber-url", kw=2, boosted=87,
            summary="Softwood lumber is subject to separate duties; sawmill "
                    "operators and the forestry sector await the outcome.",
        )
        lumber["authors"] = [{"name": "My Cariboo Now"}]
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool(), [lumber], saturday, "Cariboo Local Affairs", None
        )
        aired = [a for a in theme + bonus if a["url"] == "lumber-url"]
        assert aired, "a local story always airs the day it arrives"
        assert aired[0]["_no_deep_dive"] is True
        entry = pg.load_memory(pg.HOLDING_FILE)["lumber-url"]
        assert entry["status"] == "aired_early"
        assert date.fromisoformat(entry["target_date"]).weekday() == 1

        # ...and the callback lands on Working Lands day
        target = date.fromisoformat(entry["target_date"])
        context, urls = pg.format_focus_callbacks_for_prompt(
            get_focus_for_day(1, target), theme_name="Working Lands & Industry"
        )
        assert "lumber-url" in urls and "lumber industry" in context

    def test_local_civic_story_keeps_its_deep_dive_claim(self, holding_env):
        saturday = date(2026, 8, 22)
        civic = _article(
            "Williams Lake council approves the mine reclamation zoning bylaw",
            "civic-url", kw=2, boosted=60,
        )
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool(), [civic], saturday, "Cariboo Local Affairs", None
        )
        kept = [a for a in theme + bonus if a["url"] == "civic-url"]
        assert kept and not kept[0].get("_no_deep_dive")


class TestDeferredArticlesStayOutOfTheDeepDive:
    """`_no_deep_dive` was written by the router and read by nothing."""

    def test_substance_swap_will_not_promote_a_deferred_article(self):
        body = "word " * 200
        thin = _article("Quesnel council votes on the transit budget", "civic-url",
                        kw=2, boosted=60)
        thin["_body"] = "too short"
        deferred = _article("Softwood duties land on Cariboo timber", "lumber-url",
                            kw=3, boosted=90)
        deferred.update({"_body": body, "_no_deep_dive": True})
        spare = _article("Williams Lake council debates the zoning bylaw",
                         "zoning-url", kw=2, boosted=40)
        spare["_body"] = body

        deep_dive, news = pg._ensure_deep_dive_substance(
            [thin], [deferred, spare],
            theme_keywords=pg._build_theme_keywords("Cariboo Local Affairs"),
        )
        assert [a["url"] for a in deep_dive] == ["zoning-url"]
        assert "lumber-url" in {a["url"] for a in news}


class TestGeographicDeepDiveSelection:
    def _pool(self):
        return [
            _article("B.C. lumber industry hoping for trade relief in new deal",
                     "lumber-url", kw=3, boosted=87,
                     summary="Softwood duties on Cariboo timber."),
            _article("Ranching families west of Williams Lake recognized",
                     "ranch-url", kw=3, boosted=83,
                     summary="Cariboo Chilcotin cattle stewardship award."),
            _article("Quesnel council votes on the transit budget",
                     "civic-url", kw=1, boosted=55),
            _article("100 Mile House riders gear up for a training ride",
                     "ride-url", kw=2, boosted=67),
        ]

    def test_civic_subject_outranks_place_names(self):
        """The lumber story leads on every other signal — 3 feed keyword
        matches, a boosted score of 87, and two Cariboo place names against
        the council story's one."""
        deep_dive, _ = pg.select_deep_dive_from_feed(
            self._pool(), "Cariboo Local Affairs", count=2
        )
        assert deep_dive[0]["url"] == "civic-url"

    def test_deferred_articles_do_not_anchor_the_debate(self):
        pool = self._pool()
        for a in pool:
            if a["url"] in ("lumber-url", "ranch-url"):
                a["_no_deep_dive"] = True
        deep_dive, news = pg.select_deep_dive_from_feed(
            pool, "Cariboo Local Affairs", count=3
        )
        assert {a["url"] for a in deep_dive} == {"civic-url", "ride-url"}
        # Nothing is dropped — they still air in the roundup
        assert {a["url"] for a in news} == {"lumber-url", "ranch-url"}

    def test_a_non_local_story_never_joins_the_civic_deep_dive(self):
        """2026-11-14: a Home Assistant tool and a polar-vortex piece ('community')
        joined a Quesnel defamation case as its deep dive and aired nowhere."""
        pool = [
            _article("[My Cariboo Now] Former Quesnel Mayor's wife loses defamation case "
                     "against Quesnel City Councillor", "case-url", kw=3, boosted=90),
            _article("[simon42.com] AI tool HA-MCP arrives in the Home Assistant Marketplace",
                     "ha-url", kw=1, boosted=61, summary="The community add-on needs admin rights."),
            _article("[Scientific American] The polar vortex is about to go haywire",
                     "vortex-url", kw=1, boosted=33, summary="Forecasters warn the community."),
        ]
        deep_dive, news = pg.select_deep_dive_from_feed(pool, "Cariboo Local Affairs", count=5)
        assert [a["url"] for a in deep_dive] == ["case-url"]
        assert {a["url"] for a in news} == {"ha-url", "vortex-url"}

    def test_a_day_with_no_local_story_still_gets_a_deep_dive(self):
        pool = [_article("[Scientific American] The polar vortex is about to go haywire",
                         "vortex-url", kw=1, boosted=33, summary="Forecasters warn the community.")]
        deep_dive, _ = pg.select_deep_dive_from_feed(pool, "Cariboo Local Affairs", count=5)
        assert [a["url"] for a in deep_dive] == ["vortex-url"]

    def test_deferred_articles_return_when_the_day_is_too_thin(self):
        pool = self._pool()
        for a in pool:
            if a["url"] != "civic-url":
                a["_no_deep_dive"] = True
        deep_dive, _ = pg.select_deep_dive_from_feed(
            pool, "Cariboo Local Affairs", count=3
        )
        assert len(deep_dive) == 3, "a debate with no sources is the worse failure"

    def test_prune_drops_expired_holds(self, holding_env):
        today = date(2026, 7, 18)
        pg.save_memory(pg.HOLDING_FILE, {
            "stale": {
                "article": {}, "held_date": "2026-06-20",
                "target_date": "2026-06-24", "status": "held",
            },
            "future": {
                "article": {}, "held_date": today.isoformat(),
                "target_date": (today + timedelta(days=3)).isoformat(), "status": "held",
            },
        })
        holding = pg._load_article_holding(today)
        assert "stale" not in holding and "future" in holding


class TestWeekInTheCariboo:
    """2026-11-14: weekday episodes had aired the week's local news, dedup dropped
    18 of the Saturday feed's 23 local-lane stories, and the Cariboo Local Affairs
    roundup aired no local story. The local day now recalls the week."""

    TODAY = date(2026, 11, 14)

    def _citations(self, tmp_path, day, roundup=(), deep_dive=()):
        import json
        body = {"segments": {"news_roundup": {"articles": list(roundup)},
                             "deep_dive": {"articles": list(deep_dive)}}}
        (tmp_path / f"citations_{day}_x.json").write_text(json.dumps(body))

    def _feed(self):
        return [
            _article("[Williams Lake Tribune] Millar Western to curtail Quesnel operations", "mill"),
            _article("[My Cariboo Now] Quesnel's new mayor and council sworn in", "council"),
            _article("[Williams Lake Tribune] Tsilhqot'in Nation releases its land law", "law"),
            _article("[WIRED] iPhone Duo screens crack", "phone"),
            _article("[100 Mile Free Press] South Cariboo holiday markets open", "markets"),
            _article("[Williams Lake Tribune] Williams Lake rodeo names its queen", "rodeo"),
        ]

    def _week(self, monkeypatch, tmp_path):
        monkeypatch.setattr(pg, "PODCASTS_DIR", tmp_path)
        self._citations(tmp_path, "2026-11-10", roundup=[
            {"url": "mill", "discussed": True}, {"url": "council", "discussed": False},
            {"url": "phone", "discussed": True}],
            deep_dive=[{"url": "law", "discussed": True}])
        self._citations(tmp_path, "2026-11-13", roundup=[{"url": "markets"}])
        # Last Saturday: outside the Sunday-to-Friday window.
        self._citations(tmp_path, "2026-11-07", roundup=[{"url": "rodeo", "discussed": True}])

    def test_a_told_local_story_comes_back_tagged_with_its_weekday(self, monkeypatch, tmp_path):
        self._week(monkeypatch, tmp_path)
        back = {a["url"]: a for a in pg.recall_week_local(self._feed(), self.TODAY)}
        assert back["mill"]["_recalled_from"] == "Tuesday" and back["mill"]["_week_recall"]
        assert back["markets"]["_recalled_from"] == "Friday"

    def test_a_story_listed_but_never_told_comes_back_fresh(self, monkeypatch, tmp_path):
        self._week(monkeypatch, tmp_path)
        back = {a["url"]: a for a in pg.recall_week_local(self._feed(), self.TODAY)}
        assert "_recalled_from" not in back["council"] and "_week_recall" not in back["council"]

    def test_deep_dive_sources_non_local_and_older_stories_stay_out(self, monkeypatch, tmp_path):
        self._week(monkeypatch, tmp_path)
        urls = {a["url"] for a in pg.recall_week_local(self._feed(), self.TODAY)}
        assert urls == {"mill", "council", "markets"}

    def test_recalls_are_capped_and_the_feed_copy_is_untouched(self, monkeypatch, tmp_path):
        self._week(monkeypatch, tmp_path)
        feed = self._feed()
        back = pg.recall_week_local(feed, self.TODAY, limit=1)
        assert [a["url"] for a in back if a.get("_week_recall")] == ["mill"]
        assert all("_week_recall" not in a for a in feed)

    def test_fresh_local_stories_air_ahead_of_the_weeks_recalls(self):
        recalled = dict(_article("[Williams Lake Tribune] Williams Lake council passes its budget",
                                 "old", boosted=95), _recalled_from="Tuesday", _week_recall=True)
        fresh = _article("[My Cariboo Now] Quesnel landfill fire is out", "new", boosted=40)
        ordered, _ = pg._annotate_roundup_blocks([recalled, fresh], "Cariboo Local Affairs")
        assert [a["url"] for a in ordered] == ["new", "old"]
        assert {a["_roundup_block"] for a in ordered} == {"local"}

    def test_a_fresh_civic_story_leads_the_deep_dive_over_a_recalled_one(self):
        recalled = dict(_article("[Williams Lake Tribune] Williams Lake council votes on the "
                                 "transit budget", "old", kw=3, boosted=95),
                        _recalled_from="Tuesday", _week_recall=True)
        fresh = _article("[My Cariboo Now] Quesnel council sets its meeting schedule",
                         "new", kw=1, boosted=40)
        deep_dive, _ = pg.select_deep_dive_from_feed([recalled, fresh],
                                                     "Cariboo Local Affairs", count=2)
        assert [a["url"] for a in deep_dive] == ["new", "old"]

    def test_the_tags_say_when_it_aired_and_ask_for_more_than_a_repeat(self):
        week = {"_recalled_from": "Tuesday", "_week_recall": True}
        tag = pg._roundup_recall_tag(week)
        assert "AIRED ON TUESDAY" in tag and "what comes next" in tag
        assert "leave it out" not in tag, "a recap airs even when nothing has moved"
        assert "go past what that mention said" in pg._deep_dive_recall_tag(week)
        # The election recall and the Cariboo connection keep their own wording.
        election = {"_recalled_from": "2026-09-08"}
        assert "leave it out" in pg._roundup_recall_tag(election)
        assert "bring the question home" in pg._deep_dive_recall_tag({"_recalled_from": "Friday"})
        assert pg._roundup_recall_tag({}) == "" and pg._deep_dive_recall_tag({}) == ""

    def test_a_week_recall_counts_as_a_deep_dive_source(self):
        deep_dive = [dict(_article("[Williams Lake Tribune] Williams Lake council budget", "a"),
                          _recalled_from="Tuesday", _week_recall=True),
                     dict(_article("[My Cariboo Now] Rogers outage in Quesnel", "b"),
                          _recalled_from="Thursday")]
        assert "sources 1" in pg.theme_fit_line([], deep_dive, [])

    def test_the_recall_is_wired_into_the_script_stage(self):
        import inspect
        src = inspect.getsource(pg.run_script_stage)
        assert "recall_week_local(" in src and "_is_geographic_theme(today_theme)" in src

    def test_an_off_charter_stray_is_not_a_theme_story_on_the_local_day(self):
        """A Home Assistant add-on (raw 8, p65) took the theme block on 'community'."""
        stray = {"_theme_score": 65, "_theme_score_raw": 8}
        assert pg._charter_demotes(stray, "Cariboo Local Affairs")
        assert not pg._charter_demotes({"_theme_score": 65, "_theme_score_raw": 12},
                                       "Cariboo Local Affairs")

    def test_a_weak_raw_fit_is_not_a_theme_story_on_a_topical_day(self):
        """Episode note 2026-11-30: a MacBook trackpad that speaks (p86, raw 16) aired as
        arts news on one keyword hit. A weak pool lifts percentiles; raw 25 is the bar."""
        arts = "Arts, Culture & Digital Storytelling"
        assert pg._charter_demotes({"_theme_score": 86, "_theme_score_raw": 16}, arts)
        assert not pg._charter_demotes({"_theme_score": 86, "_theme_score_raw": 25}, arts)
        assert not pg._charter_demotes({"_keyword_matches": 1}, arts), "unscored keeps the keyword test"
        trackpad = {"title": "[macrumors.com] Developer makes MacBook trackpad produce speech",
                    "url": "https://m.com/a", "_keyword_matches": 1, "_theme_score": 86,
                    "_theme_score_raw": 16, "_boosted_score": 80}
        ordered, _ = pg._annotate_roundup_blocks([trackpad], arts)
        assert ordered[0]["_roundup_block"] not in ("theme", "theme_adjacent")


    def test_a_specialist_story_is_not_a_theme_story_on_repair_day(self):
        """Episode note 2026-12-02: amateur-radio firmware (raw 52, p94) and an
        oscilloscope teardown (raw 45, p92) aired as Repair-day theme stories."""
        repair = "Repair Culture & Practical Tech"
        assert pg._charter_demotes({"_theme_score": 94, "_theme_score_raw": 52}, repair)
        assert not pg._charter_demotes({"_theme_score": 94, "_theme_score_raw": 55}, repair)
        assert not pg._charter_demotes({"_theme_score": 94, "_theme_score_raw": 52},
                                       "Working Lands & Industry")


class TestWeeklyNicheCloser:
    """Niche interests (super-rss-feed `_niche`: Dezeen, Architizer, PyTorch, Dark
    Reading) air about once a week, as the roundup's closer. The producer rated them
    "Niche but fun" now and then, "Too niche" or "No local hook" as regular stories."""

    TODAY = date(2026, 11, 16)

    def _cite(self, tmp_path, day, rows):
        import json
        body = {"segments": {"news_roundup": {"articles": rows}, "deep_dive": {"articles": []}}}
        (tmp_path / f"citations_{day}_x.json").write_text(json.dumps(body))

    def _pool(self):
        theme = [_article("[Dezeen] Glulam towers for a crematorium", "dezeen", boosted=48),
                 _article("[Small Dwellings] A Cariboo cabin retrofit", "cabin", boosted=60)]
        bonus = [_article("[PyTorch] Optimizing kernels on TPU v7", "pytorch", boosted=72),
                 _article("[CBC] Snowpack outlook for B.C.", "snow", boosted=55)]
        for a in theme + bonus:
            a["_niche"] = a["url"] in ("dezeen", "pytorch")
        return theme, bonus

    def test_due_when_no_niche_story_closed_the_past_six_days(self, monkeypatch, tmp_path):
        monkeypatch.setattr(pg, "PODCASTS_DIR", tmp_path)
        assert pg.niche_closer_due(self.TODAY)
        self._cite(tmp_path, "2026-11-09", [{"url": "old", "niche": True, "discussed": True}])
        assert pg.niche_closer_due(self.TODAY), "a week ago is a week ago"
        self._cite(tmp_path, "2026-11-12", [{"url": "cut", "niche": True, "discussed": False}])
        assert pg.niche_closer_due(self.TODAY), "a closer that never aired does not count"
        self._cite(tmp_path, "2026-11-13", [{"url": "aired", "niche": True, "discussed": True}])
        assert not pg.niche_closer_due(self.TODAY)

    def test_the_strongest_niche_story_closes_and_the_rest_stay_out(self, monkeypatch, tmp_path):
        monkeypatch.setattr(pg, "PODCASTS_DIR", tmp_path)
        theme, bonus = self._pool()
        theme, bonus, closer = pg.split_niche(theme, bonus, self.TODAY)
        assert [a["url"] for a in theme] == ["cabin"], "a niche story never anchors the deep dive"
        assert [a["url"] for a in bonus] == ["snow", "pytorch"]
        assert closer["url"] == "pytorch" and closer["_niche_closer"]

    def test_not_due_means_no_niche_story_at_all(self, monkeypatch, tmp_path):
        monkeypatch.setattr(pg, "PODCASTS_DIR", tmp_path)
        self._cite(tmp_path, "2026-11-14", [{"url": "aired", "niche": True}])
        theme, bonus = self._pool()
        theme, bonus, closer = pg.split_niche(theme, bonus, self.TODAY)
        assert closer is None
        assert not any(a.get("_niche") for a in theme + bonus)

    def test_a_day_without_niche_stories_is_untouched(self):
        theme = [_article("[CBC] Snowpack outlook", "snow")]
        assert pg.split_niche(theme, [], self.TODAY) == (theme, [], None)

    def test_the_niche_closer_is_the_kicker(self):
        standalone = [dict(_article(f"[Wire] Unrelated story number {i}", f"s{i}", boosted=50 + i),
                           _theme_score_raw=5) for i in range(4)]
        # On fit alone the wildcard rule would pick a standalone (raw 5), not this.
        closer = dict(_article("[PyTorch] Optimizing kernels on TPU v7", "pytorch", boosted=30),
                      _niche=True, _niche_closer=True, _theme_score_raw=60)
        ordered, _ = pg._annotate_roundup_blocks(standalone + [closer],
                                                 "Gear, Gadgets & Practical Tech")
        assert ordered[-1]["url"] == "pytorch" and ordered[-1]["_roundup_block"] == "kicker"
        assert sum(1 for a in ordered if a["_roundup_block"] == "kicker") == 1

    def test_the_citation_row_remembers_a_niche_story(self, monkeypatch, tmp_path):
        import json
        monkeypatch.setattr(pg, "PODCASTS_DIR", tmp_path)
        news = [dict(_article("[PyTorch] Optimizing kernels on TPU v7", "pytorch"), _niche=True),
                _article("[CBC] Snowpack outlook", "snow")]
        pg.generate_citations_file(news, [], "Gear, Gadgets & Practical Tech")
        rows = json.loads(next(tmp_path.glob("citations_*.json")).read_text())[
            "segments"]["news_roundup"]["articles"]
        assert {r["url"]: r.get("niche") for r in rows} == {"pytorch": True, "snow": None}

    def test_the_closer_is_wired_into_the_script_stage(self):
        import inspect
        src = inspect.getsource(pg.run_script_stage)
        assert "split_niche(" in src
        assert "_niche" in pg.FEED_CONTRACT_ITEM_FIELDS


class TestHomeJurisdictionCentrality:
    """Williams Lake is the home jurisdiction; Quesnel is a neighbour.

    Regression for 2026-09-05, when the Cariboo Local Affairs deep dive ran on
    Quesnel's winter-shelter siting and a Quesnel council candidate. Both are
    civic and both are local — nothing in the ranking could tell whose council
    it was.
    """

    THEME = "Cariboo Local Affairs"

    def _pool(self):
        return [
            _article("City of Quesnel makes final push for an alternative shelter site",
                     "quesnel-url", kw=1, boosted=84,
                     summary="Quesnel council weighs zoning and a bylaw amendment."),
            _article("Williams Lake council debates the water infrastructure budget",
                     "wl-url", kw=1, boosted=61,
                     summary="City of Williams Lake budget deliberations."),
        ]

    def test_home_council_outranks_a_denser_neighbour_story(self):
        deep_dive, _ = pg.select_deep_dive_from_feed(
            self._pool(), self.THEME, count=2
        )
        assert deep_dive[0]["url"] == "wl-url"

    def test_the_neighbour_story_still_airs(self):
        """An ordering rule, not an exclusion."""
        deep_dive, news = pg.select_deep_dive_from_feed(
            self._pool(), self.THEME, count=2
        )
        assert {a["url"] for a in deep_dive} == {"wl-url", "quesnel-url"}
        assert news == []

    def test_home_place_hits_are_zero_off_the_geographic_theme(self):
        """`home_places` is configured on the geographic day alone, so the term
        is a constant everywhere else and changes no existing ordering."""
        a = _article("Williams Lake council debates the budget", "wl-url")
        assert pg._home_place_hits(a, "Working Lands & Industry") == 0
        assert pg._home_place_hits(a, self.THEME) > 0

    def test_a_home_story_off_the_civic_subject_does_not_lead(self):
        """Subject matter still gates entry: this promotes a home *civic*
        story, never a home speedway story."""
        pool = [
            _article("Racers took their final laps at Thunder Mountain Speedway "
                     "in Williams Lake", "speedway-url", kw=2, boosted=90),
            _article("Quesnel council votes on the transit budget",
                     "quesnel-url", kw=1, boosted=55),
        ]
        deep_dive, _ = pg.select_deep_dive_from_feed(pool, self.THEME, count=2)
        assert deep_dive[0]["url"] == "quesnel-url"


class TestElectionEventFocus:
    """The event focus is calendar-bounded and outranks routine civic business.

    Unlike a super-cycle focus it is named on air — an election is the civic
    fact the coverage exists to serve, not a curation device.
    """

    THEME = "Cariboo Local Affairs"
    ELECTION = {
        "name": "Williams Lake 2026 general local election",
        "start": "2026-09-01",
        "end": "2026-10-24",
        "keywords": ["nomination", "candidate", "councillor", "seeking re-election",
                     "general local election", "acclamation"],
        "lens": "Name the election on air. Report the race, never endorse.",
    }

    def test_window_is_calendar_bounded(self):
        assert get_event_focus_for_day(5, date(2026, 9, 5)) is not None
        assert get_event_focus_for_day(5, date(2026, 10, 17)) is not None
        assert get_event_focus_for_day(5, date(2026, 10, 31)) is None
        assert get_event_focus_for_day(5, date(2026, 8, 29)) is None

    def test_no_event_focus_on_a_topical_theme(self):
        assert get_event_focus_for_day(1, date(2026, 9, 5)) is None

    def test_election_material_leads_the_deep_dive(self):
        pool = [
            _article("Williams Lake council debates the water budget",
                     "budget-url", kw=1, boosted=88,
                     summary="City of Williams Lake infrastructure spending."),
            _article("Three Williams Lake city councillors not seeking re-election",
                     "election-url", kw=1, boosted=52,
                     summary="Nomination papers are due Friday."),
        ]
        deep_dive, _ = pg.select_deep_dive_from_feed(
            pool, self.THEME, count=2, event_focus=self.ELECTION
        )
        assert deep_dive[0]["url"] == "election-url"

    def test_election_material_is_civic_without_a_theme_keyword(self):
        """An event match counts as civic subject matter in its own right —
        the vocabulary is safe here because every candidate is already local."""
        pool = [
            _article("Nomination papers filed ahead of Friday's deadline",
                     "nom-url", kw=0, boosted=40,
                     summary="Williams Lake residents step forward."),
            _article("Cariboo cattle prices hold steady into the fall",
                     "cattle-url", kw=0, boosted=80),
        ]
        deep_dive, _ = pg.select_deep_dive_from_feed(
            pool, self.THEME, count=1, event_focus=self.ELECTION
        )
        assert deep_dive[0]["url"] == "nom-url"

    def test_the_lens_is_named_on_air_unlike_a_focus(self):
        lens = pg._build_theme_lens(self.THEME, event_focus=self.ELECTION)
        assert "Name the election on air" in lens
        assert "never announce it" not in lens.lower()

    def test_the_shipped_lens_carries_the_no_endorsement_rule(self):
        event = get_event_focus_for_day(5, date(2026, 9, 5))
        lens = pg._build_theme_lens(self.THEME, event_focus=event).lower()
        assert "never tell listeners how to vote" in lens

    def test_no_event_focus_leaves_the_lens_untouched(self):
        assert (pg._build_theme_lens(self.THEME)
                == pg._build_theme_lens(self.THEME, event_focus=None))


class TestElectionRecall:
    """An election story airs the day it breaks AND returns on the civic day.

    Both dates matter: it is news on the day it breaks and context on the day
    the show covers the race. So this is a recall, not a hold — nothing is
    withheld from today to pay for Saturday.
    """

    EVENT = {
        "name": "Williams Lake 2026 general local election",
        "start": "2026-09-01",
        "end": "2026-10-24",
        "weekday": 5,
        "keywords": ["nomination", "candidate", "seeking re-election", "councillor"],
        "lens": "Name the election on air.",
    }
    TUESDAY = date(2026, 9, 8)
    SATURDAY = date(2026, 9, 12)

    def _story(self):
        return _article(
            "Three Williams Lake city councillors not seeking re-election",
            "wl-election-url", kw=2, boosted=79,
            summary="Nomination papers are due Friday in Williams Lake.")

    def test_recall_targets_the_next_civic_day(self):
        assert pg._recall_target_date(self.TUESDAY, self.EVENT) == self.SATURDAY

    def test_the_window_closes_the_lane(self):
        assert pg._recall_target_date(date(2026, 10, 20), self.EVENT) == date(2026, 10, 24)
        assert pg._recall_target_date(date(2026, 10, 27), self.EVENT) is None
        assert pg._recall_target_date(self.TUESDAY, None) is None

    def test_the_story_still_airs_on_the_day_it_breaks(self, holding_env):
        """Local news is the most time-sensitive material in the pool. A recall
        must never become a hold."""
        theme, bonus = pg.route_articles_for_focus(
            [self._story()], [], self.TUESDAY, "Working Lands & Industry",
            None, event_focus=self.EVENT)
        assert [a["url"] for a in theme] == ["wl-election-url"]
        assert bonus == []

    def test_it_comes_back_on_the_civic_day(self, holding_env):
        pg.route_articles_for_focus([self._story()], [], self.TUESDAY,
                                    "Working Lands & Industry", None,
                                    event_focus=self.EVENT)
        theme, _ = pg.route_articles_for_focus(
            [], [], self.SATURDAY, "Cariboo Local Affairs", None,
            event_focus=self.EVENT)
        assert [a["url"] for a in theme] == ["wl-election-url"]
        assert theme[0]["_recalled_from"] == self.TUESDAY.isoformat()

    def test_a_recall_survives_having_been_cited(self, holding_env, monkeypatch):
        """Every other holding status is pruned once the URL appears in recent
        citations. A recall exists *because* the story already aired."""
        monkeypatch.setattr(pg, "load_recent_citations",
                            lambda days=7: [{"url": "wl-election-url"}])
        pg.route_articles_for_focus([self._story()], [], self.TUESDAY,
                                    "Working Lands & Industry", None,
                                    event_focus=self.EVENT)
        theme, _ = pg.route_articles_for_focus(
            [], [], self.SATURDAY, "Cariboo Local Affairs", None,
            event_focus=self.EVENT)
        assert [a["url"] for a in theme] == ["wl-election-url"]

    def test_a_fresh_copy_in_the_feed_wins_over_the_recall(self, holding_env):
        """No double-listing when the outlet re-runs the story."""
        pg.route_articles_for_focus([self._story()], [], self.TUESDAY,
                                    "Working Lands & Industry", None,
                                    event_focus=self.EVENT)
        theme, _ = pg.route_articles_for_focus(
            [self._story()], [], self.SATURDAY, "Cariboo Local Affairs", None,
            event_focus=self.EVENT)
        assert [a["url"] for a in theme] == ["wl-election-url"]

    def test_it_does_not_fire_twice(self, holding_env):
        """Released is released — the story must not return every Saturday."""
        pg.route_articles_for_focus([self._story()], [], self.TUESDAY,
                                    "Working Lands & Industry", None,
                                    event_focus=self.EVENT)
        pg.route_articles_for_focus([], [], self.SATURDAY, "Cariboo Local Affairs",
                                    None, event_focus=self.EVENT)
        theme, _ = pg.route_articles_for_focus(
            [], [], date(2026, 9, 19), "Cariboo Local Affairs", None,
            event_focus=self.EVENT)
        assert theme == []

    def test_a_non_election_local_story_is_not_recalled(self, holding_env):
        pool = [_article("Cariboo cattle prices hold steady into the fall",
                         "cattle-url", kw=2, boosted=80,
                         summary="Williams Lake ranchers report a steady season.")]
        pg.route_articles_for_focus(pool, [], self.TUESDAY,
                                    "Working Lands & Industry", None,
                                    event_focus=self.EVENT)
        theme, _ = pg.route_articles_for_focus(
            [], [], self.SATURDAY, "Cariboo Local Affairs", None,
            event_focus=self.EVENT)
        assert theme == []

    def test_a_non_local_election_story_is_not_recalled(self, holding_env):
        """US midterm coverage carries the same vocabulary."""
        pool = [_article("What to watch in the Massachusetts primary election",
                         "us-url", kw=0, boosted=70,
                         summary="A crowded field of candidates in Boston.")]
        pg.route_articles_for_focus(pool, [], self.TUESDAY,
                                    "Working Lands & Industry", None,
                                    event_focus=self.EVENT)
        theme, _ = pg.route_articles_for_focus(
            [], [], self.SATURDAY, "Cariboo Local Affairs", None,
            event_focus=self.EVENT)
        assert theme == []

    def test_the_civic_day_does_not_book_stories_back_to_itself(self, holding_env):
        pg.route_articles_for_focus([self._story()], [], self.SATURDAY,
                                    "Cariboo Local Affairs", None,
                                    event_focus=self.EVENT)
        theme, _ = pg.route_articles_for_focus(
            [], [], date(2026, 9, 19), "Cariboo Local Affairs", None,
            event_focus=self.EVENT)
        assert theme == []

    def test_a_recalled_story_can_anchor_the_deep_dive(self, holding_env):
        pg.route_articles_for_focus([self._story()], [], self.TUESDAY,
                                    "Working Lands & Industry", None,
                                    event_focus=self.EVENT)
        theme, _ = pg.route_articles_for_focus(
            [], [], self.SATURDAY, "Cariboo Local Affairs", None,
            event_focus=self.EVENT)
        theme.append(_article("Quesnel council votes on the transit budget",
                              "quesnel-url", kw=1, boosted=95))
        deep_dive, _ = pg.select_deep_dive_from_feed(
            theme, "Cariboo Local Affairs", count=2, event_focus=self.EVENT)
        assert deep_dive[0]["url"] == "wl-election-url"


class TestFocusCallbacks:
    def test_callback_block_and_consumption(self, holding_env):
        pg.save_memory(pg.HOLDING_FILE, {
            "cyber-url": {
                "article": {"title": "Ransomware scam warning"},
                "held_date": "2026-07-18",
                "target_date": "2026-07-22",
                "target_focus_slug": "digital-life-security",
                "status": "aired_early",
            }
        })
        focus = {"slug": "digital-life-security", "name": "Digital Life & Security"}
        context, urls = pg.format_focus_callbacks_for_prompt(focus)
        assert "Ransomware scam warning" in context
        assert "call back" in context
        assert urls == ["cyber-url"]
        pg.consume_focus_callbacks(urls)
        assert pg.load_memory(pg.HOLDING_FILE) == {}

    def test_no_callbacks_for_other_focus(self, holding_env):
        pg.save_memory(pg.HOLDING_FILE, {
            "cyber-url": {
                "article": {"title": "Ransomware scam warning"},
                "held_date": "2026-07-18",
                "target_focus_slug": "digital-life-security",
                "status": "aired_early",
            }
        })
        context, urls = pg.format_focus_callbacks_for_prompt(MINING_FOCUS)
        assert context == "" and urls == []


# ---------------------------------------------------------------------------
# Repeat-topic acknowledgment & focus-aware memory
# ---------------------------------------------------------------------------

class TestPriorCoverage:
    def test_overlap_with_past_topic_flagged(self):
        deep_dive = [{"title": "Arts on the Fly permit dispute heads back to council"}]
        episode_memory = {
            "2026-07-11": {"date": "2026-07-11",
                           "topics": ["Arts on the Fly permit question"]},
        }
        context = pg.format_prior_coverage_for_prompt(deep_dive, episode_memory, {})
        assert "PRIOR COVERAGE ALERT" in context
        assert "2026-07-11" in context

    def test_overlap_with_past_debate_question_flagged(self):
        deep_dive = [{"title": "Sawmill closure raises timber supply fears"}]
        debate_memory = {
            "2026-07-07": {"date": "2026-07-07",
                           "central_question": "Can the timber supply survive another sawmill closure?"},
        }
        context = pg.format_prior_coverage_for_prompt(deep_dive, {}, debate_memory)
        assert "PRIOR COVERAGE ALERT" in context

    def test_no_overlap_no_block(self):
        deep_dive = [{"title": "Aurora forecast looks strong this weekend"}]
        episode_memory = {
            "2026-07-11": {"date": "2026-07-11", "topics": ["Sawmill closure in Quesnel"]},
        }
        assert pg.format_prior_coverage_for_prompt(deep_dive, episode_memory, {}) == ""


class TestFocusMemory:
    def test_last_time_on_focus_recalled(self):
        episode_memory = {
            "2026-06-23": {"date": "2026-06-23", "topics": ["Copper mine expansion"],
                           "focus": "mining-energy"},
            "2026-07-14": {"date": "2026-07-14", "topics": ["Ranch water tech"],
                           "focus": "agriculture-ranching"},
        }
        context = pg.format_memory_for_prompt(episode_memory, {}, today_focus=MINING_FOCUS)
        assert "RELATED EARLIER EPISODE" in context
        assert "2026-06-23" in context
        assert "rotation" not in context.split("RELATED EARLIER EPISODE")[0].lower()

    def test_no_focus_no_recall_line(self):
        episode_memory = {
            "2026-06-23": {"date": "2026-06-23", "topics": ["Copper mine expansion"],
                           "focus": "mining-energy"},
        }
        context = pg.format_memory_for_prompt(episode_memory, {}, today_focus=None)
        assert "RELATED EARLIER EPISODE" not in context

    def test_debate_must_differ_keys_on_theme_and_focus(self):
        debate_memory = {
            "2026-06-23": {"date": "2026-06-23", "theme": "Working Lands & Industry",
                           "focus": "mining-energy", "central_question": "Mining question?"},
            "2026-06-30": {"date": "2026-06-30", "theme": "Working Lands & Industry",
                           "focus": "forestry", "central_question": "Forestry question?"},
            "2026-07-01": {"date": "2026-07-01", "theme": "Working Lands & Industry",
                           "central_question": "Legacy question?"},  # pre-focus entry
        }
        context = pg.format_debate_memory_for_prompt(
            debate_memory, "Working Lands & Industry", today_focus=MINING_FOCUS
        )
        must_differ = context.split("cross-reference")[0]
        assert "Mining question?" in must_differ
        assert "Legacy question?" in must_differ  # no focus recorded — stay strict
        assert "Forestry question?" not in must_differ
        assert "Forestry question?" in context  # demoted to cross-reference list

    def test_update_memories_record_focus(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pg, "EPISODE_MEMORY_FILE", tmp_path / "episode_memory.json")
        monkeypatch.setattr(pg, "DEBATE_MEMORY_FILE", tmp_path / "debate_memory.json")
        pg.update_episode_memory("2026-07-21", ["topic"], ["theme"], focus=MINING_FOCUS)
        assert pg.load_memory(pg.EPISODE_MEMORY_FILE)["2026-07-21"]["focus"] == "mining-energy"
        pg.update_debate_memory("2026-07-21", "Working Lands & Industry",
                                {"central_question": "q"}, focus=MINING_FOCUS)
        assert pg.load_memory(pg.DEBATE_MEMORY_FILE)["2026-07-21"]["focus"] == "mining-energy"


class TestCandidateRecordRules:
    """The election lens must ask for the whole record, not the flattering slice.

    On 2026-09-12 the deep dive reported a mayoral candidate's 2014 win ("that's
    a mandate") as his current standing, never mentioned the 2022 loss that
    followed it, and called the incumbent "the sitting incumbent" for the entire
    segment while its own source carried the name. Every assertion here names a
    sentence of that failure.
    """

    THEME = "Cariboo Local Affairs"

    @pytest.fixture
    def lens(self):
        event = get_event_focus_for_day(5, date(2026, 9, 19))
        assert event is not None
        return pg._build_theme_lens(self.THEME, event_focus=event).lower()

    def test_every_race_on_the_ballot_is_named(self, lens):
        """A race the episode never names is a race it did not cover — and the
        CRD electoral area directors are on the same ballot as the city races."""
        for race in ("mayor", "council", "electoral area director",
                     "school district 27 trustee"):
            assert race in lens, race

    def test_candidates_are_named_not_described_by_role(self, lens):
        assert "the sitting incumbent" in lens  # quoted as the thing not to say
        assert "placeholders, not reporting" in lens

    def test_a_previous_loss_is_reported_as_plainly_as_a_win(self, lens):
        assert "the losses exactly as plainly as the wins" in lens
        assert "most recent" in lens

    def test_an_older_win_is_never_current_standing(self, lens):
        assert "never called a mandate, a landslide or name recognition" in lens

    def test_documented_controversy_is_part_of_the_record(self, lens):
        for term in ("conflict-of-interest", "censure", "resignation"):
            assert term in lens, term
        assert "thumb on the scale" in lens

    def test_the_record_is_sourced_or_unsaid(self, lens):
        """The counterweight to the rules above: naming a loss or a controversy
        is reporting only when a source establishes it."""
        assert "never infer a record" in lens
        assert "allegation" in lens

    def test_no_endorsement_survives_the_rewrite(self, lens):
        assert "never tell listeners how to vote" in lens
        assert "never rank them" in lens

    def test_the_anchor_yields_to_the_race(self, lens):
        """Half the 2026-09-12 deep dive was the week's anchor question about
        friction rather than the race in front of it."""
        assert "drop the anchor for the day" in lens

    def test_crd_areas_rank_as_home_jurisdiction(self):
        """`home_places` answers 'is this story ours?'. An area-director story
        is a race the listener votes in, so it cannot rank as a neighbour."""
        article = _article("Electoral Area F director acclaimed for a third term",
                           "area-f-url", kw=0, boosted=40,
                           summary="Horsefly and Likely voters get no ballot.")
        assert pg._home_place_hits(article, self.THEME) > 0


class TestEventResearchSweep:
    """The lens can only demand facts the research pass went and got.

    A nomination-day story carries none of a candidate's record, so without the
    sweep every rule in TestCandidateRecordRules degrades to "the show has not
    established that".
    """

    ARTICLES = [{"title": "Nominations close for Williams Lake council",
                 "summary": "s", "_body": "b"}]

    @pytest.fixture
    def capture(self, monkeypatch):
        seen = {}

        def fake_loop(client, model, system_prompt, user_content, tools,
                      tool_executors, max_iterations, max_tokens):
            seen["system"] = system_prompt
            seen["user"] = user_content
            seen["tools"] = [t["name"] for t in tools]
            seen["tool_defs"] = tools
            seen["executors"] = tool_executors
            seen["iterations"] = max_iterations
            return seen.get("reply", "NONE")

        seen["queries"] = []

        seen["freshness"] = {}

        def fake_search(query, api_key, count=5, freshness=None):
            seen["queries"].append(query)
            seen["freshness"][query] = freshness
            return [{"title": f"hit for {query}", "url": "https://example.org",
                     "description": "snippet"}]

        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "test-key")
        monkeypatch.setattr(pg, "_run_agentic_loop", fake_loop)
        monkeypatch.setattr(pg, "_brave_research_available", lambda: True)
        monkeypatch.setattr(pg, "_brave_search", fake_search)
        monkeypatch.setattr(pg, "_BRAVE_WALLS", {
            "search": {"hit": False, "detail": ""}, "answers": {"hit": False, "detail": ""}})
        monkeypatch.setattr(pg, "_BRAVE_SEARCH_STATE", {
            "search_calls": 0, "search_ts": 0.0, "deep_calls": 0, "deep_ts": 0.0,
            "answer_calls": 0, "event_calls": 0, "page_fetches": 0})
        seen["degraded"] = []
        monkeypatch.setattr(pg, "degrade", lambda seg, detail: seen["degraded"].append(detail))
        return seen

    def _run(self, event):
        return pg.research_deep_dive_with_agent(
            self.ARTICLES, "Cariboo Local Affairs", object(), event_focus=event)

    def test_the_shipped_event_carries_a_research_brief(self):
        event = get_event_focus_for_day(5, date(2026, 9, 19))
        brief = event.get("research", "").lower()
        assert "won or lost" in brief
        assert "incumbent" in brief
        assert "could not find a record for" in brief

    def test_an_active_event_makes_research_a_standing_assignment(self, capture):
        self._run(get_event_focus_for_day(5, date(2026, 9, 19)))
        assert "STANDING ASSIGNMENT" in capture["system"]
        assert "Research IS warranted today" in capture["system"]

    def test_an_active_event_widens_the_search_allowance(self, capture):
        self._run(get_event_focus_for_day(5, date(2026, 9, 19)))
        assert f"up to {pg.EVENT_RESEARCH_SEARCH_LIMIT} targeted" in capture["system"]
        assert capture["iterations"] == (pg.EVENT_RESEARCH_SEARCH_LIMIT
                                         + pg.EVENT_PAGE_FETCH_LIMIT + 1)
        assert capture["tools"] == ["web_search", "fetch_page"]

    def test_the_roll_call_searches_every_race_and_candidate(self, capture):
        """2026-09-26: eight agent searches met a twenty-name ballot, and eleven
        council candidates plus three CRD seats aired as "nothing found"."""
        event = get_event_focus_for_day(5, date(2026, 9, 26))
        self._run(event)
        races = event["roster"]["races"]
        running = {c for r in races for c in r["candidates"]} - {"Jared Wardlaw-Gimbel"}
        for race in races:
            assert race["search"] in capture["queries"]
        for name in running:
            assert f'"{name}" Williams Lake' in capture["queries"], name
        assert '"Jared Wardlaw-Gimbel" Williams Lake' not in capture["queries"]
        assert len(capture["queries"]) == len(races) + len(running)
        assert len(capture["queries"]) <= pg.BRAVE_EVENT_CALL_LIMIT
        # The agent reads the roll call before it spends a search.
        assert "ROLL-CALL SEARCHES" in capture["user"]
        assert 'QUERY: "Ruth Lloyd" Williams Lake' in capture["user"]

    def test_the_roll_call_stops_at_its_own_meter(self, capture, monkeypatch):
        monkeypatch.setattr(pg, "BRAVE_EVENT_CALL_LIMIT", 5)
        self._run(get_event_focus_for_day(5, date(2026, 9, 26)))
        assert len(capture["queries"]) == 5
        # The deep-dive meter fact resolution runs on is untouched.
        assert pg._BRAVE_SEARCH_STATE["deep_calls"] == 0
        assert any("event-sweep budget spent" in d for d in capture["degraded"])

    def test_an_ordinary_day_runs_no_roll_call(self, capture):
        self._run(None)
        assert capture["queries"] == []
        # Page reads are on no Brave meter, so every day's pass gets them.
        assert capture["tools"] == ["web_search", "fetch_page"]

    def test_a_thin_result_degrades(self, capture):
        """Most of the ballot unfound is a research failure the run report
        carries, not a quiet green day."""
        event = get_event_focus_for_day(5, date(2026, 9, 26))
        capture["reply"] = ("PRE-RESEARCHED INSIGHTS FOR THE DEEP DIVE\n...\n"
                            "NO RECORD FOUND: Ruth Lloyd; Charlene Hays; Cianna O'Connor; "
                            "Billie Sheridan; Nathan Wiebe; Kayla Zaruk; Greg Jeannotte; "
                            "Mary Forbes; Laura Zimmerman")
        assert self._run(event)
        assert any("no record for 9 of 24" in d for d in capture["degraded"])

    def test_a_mostly_sourced_result_does_not_degrade(self, capture):
        event = get_event_focus_for_day(5, date(2026, 9, 26))
        capture["reply"] = ("PRE-RESEARCHED INSIGHTS FOR THE DEEP DIVE\n...\n"
                            "NO RECORD FOUND: Ruth Lloyd; Kayla Zaruk")
        self._run(event)
        assert not any("no record" in d for d in capture["degraded"])

    def test_an_empty_result_on_a_ballot_day_degrades(self, capture):
        self._run(get_event_focus_for_day(5, date(2026, 9, 26)))
        assert any("returned nothing" in d for d in capture["degraded"])

    def test_page_reads_are_budgeted(self, capture, monkeypatch):
        monkeypatch.setattr(pg, "EVENT_PAGE_FETCH_LIMIT", 1)
        monkeypatch.setattr(pg, "_fetch_page_text", lambda url: "Area F: acclaimed")
        assert pg._fetch_page_tool_executor({"url": "https://a.example"}) == "Area F: acclaimed"
        assert "budget spent" in pg._fetch_page_tool_executor({"url": "https://b.example"})

    def test_page_reads_refuse_non_http(self):
        assert pg._fetch_page_text("file:///etc/passwd") == ""


    def test_an_ordinary_day_decides_for_itself(self, capture):
        """Six days in seven still decide for themselves whether to research,
        at the original four-search budget, now with page reads."""
        self._run(None)
        assert "STANDING ASSIGNMENT" not in capture["system"]
        assert "up to 4 targeted" in capture["system"]
        assert capture["iterations"] == 4 + pg.TOPIC_PAGE_FETCH_LIMIT + 1

    # --- An all-week election gets its own pass (2026-10-02) ---------------
    # From 2026-09-28 the provincial vote rode in on a roundup story every
    # weekday and took the whole research pass: every research question was the
    # ballot, none was the deep dive's.

    @staticmethod
    def _weekday_events():
        from config_loader import get_research_events
        return get_research_events(1, date(2026, 10, 6))

    def test_a_provincial_story_leaves_the_deep_dive_its_own_pass(self, capture):
        pg.research_deep_dive_with_agent(self.ARTICLES, "Working Lands & Industry",
                                         object(), events=self._weekday_events())
        assert "STANDING ASSIGNMENT" not in capture["system"]
        assert "up to 4 targeted" in capture["system"]
        assert capture["queries"] == [], "the roll call belongs to the election pass"

    def test_saturday_still_shares_one_pass(self, capture):
        from config_loader import get_research_events
        events = get_research_events(5, date(2026, 10, 3))
        assert pg._ballot_pass_events(events) == []
        pg.research_deep_dive_with_agent(self.ARTICLES, "Cariboo Local Affairs",
                                         object(), events=events)
        assert "STANDING ASSIGNMENT" in capture["system"]

    def test_only_a_weekday_all_week_event_gets_a_pass(self):
        names = [e["name"] for e in pg._ballot_pass_events(self._weekday_events())]
        assert names == ["2026 B.C. provincial general election"]
        assert pg._ballot_pass_events([]) == []

    def test_the_ballot_pass_runs_on_the_election_meter(self, capture):
        events = self._weekday_events()
        pg._research_event_ballot(self.ARTICLES, object(), events)
        assert "ELECTION RESEARCH" in capture["system"]
        assert "not the deep dive's subject" in capture["system"]
        assert "STANDING ASSIGNMENT" in capture["system"]
        assert capture["tools"] == ["web_search", "fetch_page"]
        assert pg._BRAVE_SEARCH_STATE["deep_calls"] == 0
        assert pg._BRAVE_SEARCH_STATE["event_calls"] == len(capture["queries"]) > 0

    def test_who_is_running_is_asked_of_this_campaign_only(self, capture):
        events = self._weekday_events()
        pg._research_event_ballot(self.ARTICLES, object(), events)
        race = "Cariboo-Chilcotin candidates 2026 B.C. election"
        assert capture["freshness"][race].startswith("2026-09-22to")
        # A candidate's record is the earlier pages.
        assert capture["freshness"]['"Lorne Doerkson" B.C. election 2026'] is None

    def test_the_ballot_search_is_results_only(self, capture, monkeypatch):
        """SOURCED OR UNSAID: an Answers reply carries no URL."""
        events = self._weekday_events()
        pg._research_event_ballot(self.ARTICLES, object(), events)
        tool = next(t for t in capture["tool_defs"] if t["name"] == "web_search")
        assert "mode" not in tool["input_schema"]["properties"]

        def _no_answers(q):
            raise AssertionError("the election pass asked Answers")
        monkeypatch.setattr(pg, "_brave_summarize", _no_answers)
        out = capture["executors"]["web_search"]({"query": "who filed", "mode": "answer"})
        assert "Source: https://example.org" in out
        assert pg._BRAVE_SEARCH_STATE["deep_calls"] == 0

    def test_recent_applies_the_campaign_window(self, capture):
        pg._research_event_ballot(self.ARTICLES, object(), self._weekday_events())
        capture["executors"]["web_search"]({"query": "who filed now", "recent": True})
        capture["executors"]["web_search"]({"query": "2020 result"})
        assert capture["freshness"]["who filed now"].startswith("2026-09-22to")
        assert capture["freshness"]["2020 result"] is None

    def test_each_pass_is_held_to_its_search_allowance(self, capture):
        """2026-09-29: 24 searches against an allowance of 12, then all 8
        Answers calls, before fact resolution ran."""
        self._run(None)
        run = capture["executors"]["web_search"]
        outs = [run({"query": f"q{i}", "mode": "results"}) for i in range(5)]
        assert all("Source:" in o for o in outs[:4])
        assert "allowance for this pass is spent" in outs[4]
        assert pg._BRAVE_SEARCH_STATE["deep_calls"] == 4

    def test_the_deep_dive_pass_reads_pages_on_its_own_budget(self, capture, monkeypatch):
        monkeypatch.setattr(pg, "_fetch_page_text", lambda url: "the report")
        self._run(None)
        read = capture["executors"]["fetch_page"]
        outs = [read({"url": f"https://p.example/{i}"}) for i in range(pg.TOPIC_PAGE_FETCH_LIMIT + 1)]
        assert outs[:-1] == ["the report"] * pg.TOPIC_PAGE_FETCH_LIMIT
        assert "budget spent" in outs[-1]
        # The election passes' page budget is untouched.
        assert pg._BRAVE_SEARCH_STATE["page_fetches"] == 0

    def test_the_election_pass_reads_the_stories_that_brought_it_in(self):
        askew = {"title": "Retired school teacher named BC NDP candidate for Cariboo-Chilcotin",
                 "summary": "Kathryn Askew of Canim Lake"}
        sar = {"title": "Volunteer search and rescue in the Chilcotin", "summary": "Callouts"}
        assert pg._event_articles(self._weekday_events(), [sar, askew]) == [askew]

    def test_the_pipeline_runs_the_ballot_after_the_deep_dive_in_its_own_segment(self):
        from pathlib import Path
        src = (Path(__file__).resolve().parent.parent / "podcast_generator.py").read_text()
        deep = src.index("brave_context = research_deep_dive_with_agent(")
        seg = src.index('with segment("script/election-research", critical=False):')
        ballot = src.index("ballot_context = _research_event_ballot(")
        assert deep < seg < ballot

    # --- The weekday pass reuses a settled ballot (2026-10-06) -------------
    # The pass researched the whole ballot again every weekday and handed the
    # writer the same records as new; a vote count aired four days running.

    BALLOT = ("ELECTION RESEARCH — 2026 B.C. provincial general election\n"
              "- Lorne Doerkson won in 2024 with 13,714 votes (BC Ballot, 2026-10-05).\n"
              "NO RECORD FOUND: none")

    POLL = [{"title": "B.C. Conservatives hold 5 point lead over NDP, says election poll",
             "summary": "A new poll as voters firm up their choices."}]

    def _ballot_on(self, monkeypatch, day, events=None, articles=None):
        from datetime import datetime
        monkeypatch.setattr(pg, "get_pacific_now", lambda: datetime.combine(day, datetime.min.time()))
        return pg._research_event_ballot(articles if articles is not None else self.POLL,
                                         object(), events or self._weekday_events())

    def test_a_settled_ballot_is_reused_without_a_search(self, capture, monkeypatch):
        capture["reply"] = self.BALLOT
        first = self._ballot_on(monkeypatch, date(2026, 10, 6))
        searched = len(capture["queries"])
        assert searched > 0 and "13,714" in first

        monkeypatch.setattr(pg, "_RESEARCH_LOG", [])
        monkeypatch.delenv("BRAVE_SEARCH_API_KEY")
        again = self._ballot_on(monkeypatch, date(2026, 10, 8))

        assert len(capture["queries"]) == searched
        assert "Ballot researched Tuesday October 6 and unchanged since" in again
        assert "13,714" in again
        assert pg._RESEARCH_LOG == [{"kind": "cached", "researched": "2026-10-06"}]

    def test_the_field_is_researched_daily_until_nominations_close(self, capture, monkeypatch):
        capture["reply"] = self.BALLOT
        self._ballot_on(monkeypatch, date(2026, 10, 3))   # closing day itself
        searched = len(capture["queries"])
        self._ballot_on(monkeypatch, date(2026, 10, 5))
        assert len(capture["queries"]) > searched

    def test_a_week_old_ballot_is_researched_again(self, capture, monkeypatch):
        capture["reply"] = self.BALLOT
        self._ballot_on(monkeypatch, date(2026, 10, 6))
        searched = len(capture["queries"])
        self._ballot_on(monkeypatch, date(2026, 10, 6 + pg.BALLOT_RESEARCH_MAX_AGE_DAYS))
        assert len(capture["queries"]) > searched

    def test_a_roster_edit_is_researched_again(self, capture, monkeypatch):
        capture["reply"] = self.BALLOT
        events = self._weekday_events()
        self._ballot_on(monkeypatch, date(2026, 10, 6), events)
        searched = len(capture["queries"])
        edited = [{**e, "roster": {**e["roster"], "races": [
            {**e["roster"]["races"][0], "withdrawn": ["Douglas Gook"]}] + e["roster"]["races"][1:]}}
            for e in events]
        self._ballot_on(monkeypatch, date(2026, 10, 7), edited)
        assert len(capture["queries"]) > searched

    def test_an_incomplete_ballot_is_researched_again(self, capture, monkeypatch):
        capture["reply"] = self.BALLOT.replace("NO RECORD FOUND: none",
                                               "NO RECORD FOUND: Douglas Gook")
        self._ballot_on(monkeypatch, date(2026, 10, 6))
        searched = len(capture["queries"])
        self._ballot_on(monkeypatch, date(2026, 10, 7))
        assert len(capture["queries"]) > searched

    def test_a_story_that_changes_the_field_is_researched_again(self, capture, monkeypatch):
        capture["reply"] = self.BALLOT
        self._ballot_on(monkeypatch, date(2026, 10, 6))
        searched = len(capture["queries"])
        story = {"title": "Green candidate withdraws from Cariboo-Chilcotin race", "summary": ""}
        self._ballot_on(monkeypatch, date(2026, 10, 7), articles=[story])
        assert len(capture["queries"]) > searched

    def test_a_failed_pass_leaves_the_cache_alone(self, capture, monkeypatch):
        capture["reply"] = self.BALLOT
        self._ballot_on(monkeypatch, date(2026, 10, 6))
        capture["reply"] = "NONE"
        self._ballot_on(monkeypatch, date(2026, 10, 13))   # stale: researched, came back empty
        assert pg.load_memory(pg.BALLOT_RESEARCH_CACHE_FILE)["researched"] == "2026-10-06"

    # --- A fresh pass starts from the last one (2026-10-14) ----------------
    # The show called unestablished what earlier passes had sourced, and the
    # pass read a syndicated copy because it was never given the story's URL.

    def test_a_fresh_pass_is_handed_the_prior_one(self, capture, monkeypatch):
        capture["reply"] = self.BALLOT.replace("NO RECORD FOUND: none",
                                               "NO RECORD FOUND: Douglas Gook")
        self._ballot_on(monkeypatch, date(2026, 10, 6))
        assert "PRIOR RESEARCH" not in capture["user"]
        self._ballot_on(monkeypatch, date(2026, 10, 7))
        assert "PRIOR RESEARCH (researched 2026-10-06)" in capture["user"]
        assert "13,714" in capture["user"]
        assert "never put on the NO RECORD FOUND line" in capture["system"]

    def test_the_pass_gets_each_story_url_and_a_longer_body(self, capture, monkeypatch):
        story = {"title": "Can a former BC Liberal unseat Quesnel's mayor?",
                 "url": "https://thetyee.example/quesnel", "summary": "Incumbent Ron Paull",
                 "_body": "x" * 400 + " Coralee Oakes is running " + "y" * 3000}
        self._ballot_on(monkeypatch, date(2026, 10, 6), articles=[story])
        assert "URL: https://thetyee.example/quesnel" in capture["user"]
        assert "Coralee Oakes" in capture["user"]
        assert "the outlet's own page comes before a copy elsewhere" in capture["system"]

    def test_the_sweep_fits_under_the_deep_dive_meter(self):
        """`_resolve_script_questions_with_brave` runs after the research pass on
        the same meter — the widened sweep must not spend the whole budget."""
        assert pg.EVENT_RESEARCH_SEARCH_LIMIT < pg.BRAVE_DEEP_DIVE_CALL_LIMIT
        assert pg.BRAVE_DEEP_DIVE_CALL_LIMIT - pg.EVENT_RESEARCH_SEARCH_LIMIT >= 4


class TestAllWeekEvents:
    """The 2026 provincial snap vote belongs to no one theme: it is swept on
    whichever day the episode carries its material."""

    def test_provincial_event_is_live_every_day_of_its_window(self):
        from config_loader import get_research_events

        for weekday in range(7):
            names = [e["name"] for e in get_research_events(weekday, date(2026, 10, 6))]
            assert "2026 B.C. provincial general election" in names
        assert get_research_events(1, date(2026, 11, 1)) == []

    def test_saturday_carries_both_ballots_own_day_first(self):
        from config_loader import get_research_events

        events = get_research_events(5, date(2026, 10, 3))
        assert [e["_own_day"] for e in events] == [True, False]

    def test_provincial_sweep_needs_provincial_material(self):
        from config_loader import get_research_events

        events = get_research_events(1, date(2026, 10, 6))
        tech = [{"title": "A new 3D printer review", "summary": "Hands-on with the X1"}]
        prov = [{"title": "Cariboo-Chilcotin candidates debate in Williams Lake",
                 "summary": "The B.C. NDP and B.C. Conservatives met at the hall."}]
        us = [{"title": "Senate race tightens", "summary": "US midterm election polls"}]
        assert pg._events_in_play(events, tech) == []
        assert pg._events_in_play(events, us) == []
        assert [e["name"] for e in pg._events_in_play(events, prov)] == [
            "2026 B.C. provincial general election"]

    def test_mla_matches_on_word_boundary(self):
        from config_loader import get_research_events

        events = get_research_events(1, date(2026, 10, 6))
        assert pg._events_in_play(events, [{"title": "Dalmatian rescue", "summary": ""}]) == []
        assert pg._events_in_play(events, [{"title": "MLA opens office", "summary": ""}])

    def test_provincial_roll_call_covers_ridings_and_seat_holders(self):
        from config_loader import get_research_events

        event = [e for e in get_research_events(1, date(2026, 10, 6)) if not e["_own_day"]][0]
        queries = pg._event_sweep_queries(event)
        assert "Cariboo-Chilcotin candidates 2026 B.C. election" in queries
        assert '"Lorne Doerkson" B.C. election 2026' in queries
        assert '"Sheldon Clare" B.C. election 2026' in queries

    def test_provincial_lens_rides_along_without_changing_the_theme(self):
        from config_loader import get_research_events

        event = [e for e in get_research_events(1, date(2026, 10, 6)) if not e["_own_day"]][0]
        plain = pg._build_theme_lens("Working Lands & Industry")
        lens = pg._build_theme_lens("Working Lands & Industry", extra_events=[event])
        assert lens.startswith(plain)
        assert "never move a name between the two ballots" in lens
        assert "Seat held going in by Lorne Doerkson" in lens


# ---------------------------------------------------------------------------
# Released articles must carry the target day's labels, not the hold day's
#
# The 2026-09-17 episode is the whole reason this block exists. Three Indigenous
# articles were held earlier in the week FOR Indigenous Lands day, released into
# that day's pool, and then cut by the same run as "over budget/unconnected" —
# because the labels that travelled with them (`_keyword_matches`, `_is_bonus`)
# describe whichever day they were held ON, and both consumers read exactly
# those. The roundup aired 15 stories with an empty theme block.
# ---------------------------------------------------------------------------

THURSDAY_THEME = "Indigenous Lands & Innovation"


def _held_article(title, url, summary="", **extra):
    """An article as the holding pen stores it: stamped by the day it was held."""
    a = _article(title, url, kw=0, boosted=50, summary=summary)
    a["_is_bonus"] = True          # the hold day's verdict, not today's
    a["_theme_score"] = 97         # a percentile from the hold day's feed
    a["_theme_score_raw"] = 6      # that day's charter, not this one's
    a.update(extra)
    return a


class TestReleasedArticleRelabelling:
    def test_relabel_recomputes_against_the_day_it_lands_on(self):
        a = _held_article(
            "[APTN News] Fighting fires with good fire: how Indigenous land "
            "guardians are protecting the boreal forest", "good-fire",
        )
        pg._relabel_for_day(a, THURSDAY_THEME)
        assert a["_keyword_matches"] > 0
        assert a["_is_bonus"] is False

    def test_relabel_drops_the_hold_days_scores_rather_than_rewriting_them(self):
        a = _held_article("Something off-theme entirely", "off")
        pg._relabel_for_day(a, THURSDAY_THEME)
        # There is no charter judgment for today's theme to substitute, and a
        # wrong number that looks authoritative is worse than no number.
        assert "_theme_score" not in a
        assert "_theme_score_raw" not in a
        assert a["_keyword_matches"] == 0
        assert a["_is_bonus"] is True

    def test_relabel_strips_the_source_tag_before_matching(self):
        # "[APTN News]" is a source tag, not evidence about the body.
        tagged = _held_article("[APTN News] Ottawa budget briefing", "t1")
        pg._relabel_for_day(tagged, THURSDAY_THEME)
        assert tagged["_keyword_matches"] == 0

    def test_released_article_reaches_the_roundup_theme_block(self):
        a = _held_article(
            "[APTN News] B.C. wildfires hit First Nations reserves harder, "
            "human rights report says", "aptn-fires",
        )
        pg._relabel_for_day(a, THURSDAY_THEME)
        a["_held_from"] = "2026-09-16"
        pg._annotate_roundup_blocks([a], THURSDAY_THEME)
        assert a["_roundup_block"] in ("theme", "theme_adjacent")

    def test_released_article_is_never_relegated_to_the_offtheme_tail(self):
        # Even with nothing matching, an imported article is theme_adjacent —
        # the router already overruled the feed's `_is_bonus` by releasing it.
        a = _held_article("An article about nothing in particular", "nowt")
        pg._relabel_for_day(a, THURSDAY_THEME)
        a["_held_from"] = "2026-09-16"
        pg._annotate_roundup_blocks([a], THURSDAY_THEME)
        assert a["_roundup_block"] == "theme_adjacent"
        assert a["_roundup_block"] not in ("standalone", "kicker")

    def test_released_article_is_protected_from_the_roundup_cap(self):
        released = _held_article("[APTN News] Treaty talks resume", "rel")
        pg._relabel_for_day(released, THURSDAY_THEME)
        released["_held_from"] = "2026-09-16"
        filler = [_article(f"Gadget review number {i}", f"f{i}", kw=0)
                  for i in range(40)]
        kept, dropped = pg._curate_roundup_pool(
            [released] + filler, THURSDAY_THEME, pg.NEWS_ROUNDUP_COUNT
        )
        assert any(a["url"] == "rel" for a in kept)
        assert all(a["url"] != "rel" for a in dropped)

    def test_released_article_can_reach_the_deep_dive(self):
        released = _held_article("A held story with no keyword hits", "rel")
        pg._relabel_for_day(released, THURSDAY_THEME)
        released["_held_from"] = "2026-09-16"
        assert released["_keyword_matches"] == 0  # would have been weak_match
        deep, _news = pg.select_deep_dive_from_feed(
            [released] + [_article(f"Filler {i}", f"f{i}", kw=0) for i in range(5)],
            THURSDAY_THEME, count=3,
        )
        assert any(a["url"] == "rel" for a in deep)

    def test_a_genuine_keyword_match_still_outranks_an_imported_article(self):
        # `_imported` is the last sort key, so this promotes nothing.
        released = _held_article("A held story with no keyword hits", "rel")
        pg._relabel_for_day(released, THURSDAY_THEME)
        released["_held_from"] = "2026-09-16"
        strong = _article("Indigenous guardians expand treaty land stewardship",
                          "strong", kw=4, boosted=90)
        deep, _news = pg.select_deep_dive_from_feed(
            [released, strong], THURSDAY_THEME, count=1,
        )
        assert deep[0]["url"] == "strong"


class TestCharterScoreGuardsTheExport:
    def test_high_charter_fit_is_never_exported_despite_zero_keywords(self, holding_env):
        # The 2026-09-17 export: an IndigiNews feature on an Nlaka'pamux
        # community's wildfire-mitigation programme. Zero strict Thursday
        # keywords — the nation's name is not in the list and "[IndigiNews]" is
        # stripped as a source tag — and it matched Friday's wildfire slot twice.
        thursday = date(2026, 9, 17)
        goats = _article(
            "[IndigiNews] Call in the goats: Kanaka Bar calls on herd for help "
            "with wildfire risk", "goats-url", kw=0, boosted=69,
            summary="As wildfires gain intensity each year, this Nlaka'pamux "
                    "community is finding creative ways to prepare",
        )
        goats["_theme_score_raw"] = pg.HOLD_MIN_THEME_RAW
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool() + [goats], [], thursday, THURSDAY_THEME, None
        )
        assert any(a["url"] == "goats-url" for a in theme + bonus)
        assert "goats-url" not in pg.load_memory(pg.HOLDING_FILE)

    def test_low_charter_fit_still_routes_to_its_day(self, holding_env):
        # The guard must not simply disable holding. Same shape, charter says no.
        thursday = date(2026, 9, 17)
        paleo = _article(
            "Wildfires near the South Pole burned 90 million years ago",
            "paleo-url", kw=0, boosted=40,
            summary="Ancient charcoal shows wildfire in Antarctic forests",
        )
        paleo["_theme_score_raw"] = 2
        # A pool that IS scored, so the rank bar is live and still declines to
        # protect a raw of 2 — rank without a floor is not evidence.
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool() + [paleo], [], thursday, THURSDAY_THEME, None
        )
        assert all(a["url"] != "paleo-url" for a in theme + bonus)
        assert pg.load_memory(pg.HOLDING_FILE)["paleo-url"]["status"] == "held"

    def test_top_of_a_collapsed_pool_is_protected_by_rank(self, holding_env):
        # When the joint-scoring collapse holds a whole theme under the absolute
        # floor, nothing clears HOLD_MIN_THEME_RAW and only the relative bar
        # fires. This is the case that was live on 2026-09-17.
        thursday = date(2026, 9, 17)
        best = _article(
            "Wildfire crews trial a new mitigation programme", "best-url",
            kw=0, boosted=60, summary="A community prepares for fire season",
        )
        best["_theme_score_raw"] = pg.HOLD_MIN_THEME_RAW - 1
        pool = _filler_pool()
        for a in pool:
            a["_theme_score_raw"] = 3
        theme, bonus = pg.route_articles_for_focus(
            pool + [best], [], thursday, THURSDAY_THEME, None
        )
        assert any(a["url"] == "best-url" for a in theme + bonus)
        assert "best-url" not in pg.load_memory(pg.HOLDING_FILE)

    def test_missing_charter_score_changes_nothing(self, holding_env):
        # Scripts and feeds predating `_theme_score_raw` must route as before.
        thursday = date(2026, 9, 17)
        a = _article("Copper mine expansion clears drilling permit", "mine-url",
                     kw=0, boosted=50)
        assert "_theme_score_raw" not in a
        theme, bonus = pg.route_articles_for_focus(
            _filler_pool() + [a], [], thursday, THURSDAY_THEME, None
        )
        assert all(x["url"] != "mine-url" for x in theme + bonus)
        assert pg.load_memory(pg.HOLDING_FILE)["mine-url"]["status"] == "held"

    def test_rank_guard_stays_dark_when_the_pool_is_mostly_unscored(self, holding_env):
        # A feed predating `_theme_score_raw`, or one where most items lack it,
        # gives a ranking that says nothing. Better to hold as before than to
        # protect whichever article happens to carry the only number.
        thursday = date(2026, 9, 17)
        a = _article("Copper mine expansion clears drilling permit", "mine-url",
                     kw=0, boosted=50)
        a["_theme_score_raw"] = pg.HOLD_RANK_MIN_THEME_RAW + 1
        pool = _filler_pool()  # none of these carry a charter score
        theme, bonus = pg.route_articles_for_focus(
            pool + [a], [], thursday, THURSDAY_THEME, None
        )
        assert all(x["url"] != "mine-url" for x in theme + bonus)
        assert pg.load_memory(pg.HOLDING_FILE)["mine-url"]["status"] == "held"


class TestThinThemePoolIsReported:
    def test_empty_theme_block_on_a_themed_day_is_a_degradation(self):
        # 2026-09-17 aired 15 roundup stories with an empty theme block on
        # Indigenous Lands day and the run went green. The floor is the signal.
        assert pg.ROUNDUP_THEME_FLOOR > 0
        assert pg.THEME_POOL_FLOOR >= pg.ROUNDUP_THEME_FLOOR + 3

    def test_geographic_day_is_exempt_from_the_theme_floor(self):
        # Saturday has no theme block by construction — every candidate is local.
        assert pg._is_geographic_theme("Cariboo Local Affairs")
        assert not pg._is_geographic_theme(THURSDAY_THEME)


class TestSameStorySimilarityLog:
    """The producer's call (2026-12-01): log the clustering pass's similarity for
    the deep-dive candidates for a week, then set a same-story cutoff."""

    def test_the_closest_pairs_are_logged_and_nothing_else_changes(self, monkeypatch, capsys):
        import cohere_enrichment as ce
        monkeypatch.setattr(ce, "_vectors", {"g": [1.0, 0.1], "p": [1.0, 0.12], "k": [0.0, 1.0]})
        arts = [_article("Doerkson orders reversal", "g"), _article("Premier reverses", "p"),
                _article("Kalshi ruling", "k")]
        before = [dict(a) for a in arts]
        pg._log_same_story_pairs(arts)
        out = capsys.readouterr().out
        lines = [l for l in out.splitlines() if l.strip()[:1].isdigit()]
        assert "Same-story similarity" in out and len(lines) == 3
        assert "Doerkson orders reversal" in lines[0] and "Premier reverses" in lines[0]
        assert arts == before

    def test_no_vectors_no_line(self, monkeypatch, capsys):
        import cohere_enrichment as ce
        monkeypatch.setattr(ce, "_vectors", {})
        pg._log_same_story_pairs([_article("a", "a"), _article("b", "b")])
        assert capsys.readouterr().out == ""


class TestCohereDeepDiveRerank:
    """USE_COHERE reranks the live deep-dive pick. It reorders the head of the
    rule-ranked list and never admits what the rules left out. On 2026-10-02
    the Tyee's "Municipal Campaign Trail" piece reached the Wild Spaces deep
    dive on the focus keyword "trail"."""

    RECREATION_FOCUS = {
        "slug": "recreation-access", "name": "Recreation & Backcountry Access",
        "keywords": ["trail", "backcountry", "hiking", "access", "camping"],
        "lens": "Center the deep dive on recreation and backcountry access.",
    }

    @pytest.fixture
    def rerank(self, monkeypatch):
        import cohere_enrichment as ce
        seen = {"calls": []}

        class _Client:
            def rerank(self, query, documents, model, top_n):
                seen["calls"].append({"query": query, "docs": documents, "top_n": top_n})
                order = seen.get("order") or list(range(len(documents)))
                return type("R", (), {"results": [type("H", (), {"index": i})()
                                                  for i in order[:top_n]]})()

        monkeypatch.setattr(ce, "COHERE_ENABLED", True)
        monkeypatch.setattr(ce, "_get_client", lambda: _Client())
        monkeypatch.setattr(ce, "_degradations", [])
        return seen

    def _focus_pool(self):
        return [
            _article("Harassment and Hate on the Municipal Campaign Trail", "tyee", kw=1, boosted=63),
            _article("Backcountry access road reopens to hikers", "road", kw=1, boosted=55),
            _article("Hiking trail stewardship crew expands", "crew", kw=1, boosted=50),
            _article("Camping fees rise at recreation sites", "fees", kw=1, boosted=45),
            _article("Celebrity gossip with no keywords", "gossip", kw=0, boosted=99),
        ]

    def _keyword_pool(self):
        """The keyword ranking puts the Tyee piece first, on a word coincidence."""
        pool = self._focus_pool()
        pool[0]["_keyword_matches"] = 2
        return pool

    def test_rerank_picks_from_the_rule_ranked_head(self, rerank):
        rerank["order"] = [1, 2, 3, 0]   # the model puts the Tyee piece last
        deep_dive, news = pg.select_deep_dive_from_feed(
            self._keyword_pool(), "Wild Spaces & Outdoor Life", count=3)
        assert [a["url"] for a in deep_dive] == ["road", "crew", "fees"]
        assert "tyee" in {a["url"] for a in news}

    def test_rerank_never_admits_what_the_rules_left_out(self, rerank):
        pg.select_deep_dive_from_feed(
            self._focus_pool(), "Wild Spaces & Outdoor Life", count=3,
            focus=self.RECREATION_FOCUS)
        docs = " ".join(rerank["calls"][0]["docs"])
        assert "Celebrity gossip" not in docs

    def test_query_is_theme_and_focus_never_the_anchor(self, rerank):
        pg.select_deep_dive_from_feed(
            self._focus_pool(), "Wild Spaces & Outdoor Life", count=3,
            focus=self.RECREATION_FOCUS)
        query = rerank["calls"][0]["query"]
        assert "Wild Spaces & Outdoor Life" in query
        assert "Recreation & Backcountry Access" in query
        assert "backcountry access" in query.lower()

    def test_one_coincidental_focus_word_does_not_admit(self, rerank):
        # 2026-10-23: "amusement park" and "campaign trail" each scored one focus
        # hit, joined the focus pool, and rerank picked both for the deep dive.
        # Rerank only reorders, so the focus keywords themselves must not match.
        focus = next(f for f in load_super_cycles_config()["4"]["cycle"]
                     if f["slug"] == "recreation-access")
        pool = [
            _article("Provincial park campsite reservations open", "u1", kw=1, boosted=40),
            _article("Backcountry hunting season opens", "u2", kw=1, boosted=40),
            _article("New trailhead for hiking near Horsefly", "u3", kw=1, boosted=40),
            _article("Paddling and fishing on the Quesnel", "u4", kw=1, boosted=40),
            _article("A Tragic Death at Six Flags Has Exposed a Terrifying Truth", "six",
                     kw=1, boosted=90,
                     summary="Questions are mounting about amusement park regulations."),
            _article("Conservatives remain ahead in polls as B.C. election day nears", "poll",
                     kw=1, boosted=90,
                     summary="Party leaders on the campaign trail ahead of the election."),
        ]
        rerank["order"] = [4, 5, 0, 1, 2, 3]   # the model prefers the strays
        deep_dive, _ = pg.select_deep_dive_from_feed(
            pool, "Wild Spaces & Outdoor Life", count=4, focus=focus)
        assert {a["url"] for a in deep_dive} == {"u1", "u2", "u3", "u4"}

    def test_pool_is_bounded(self, rerank):
        pool = [_article(f"Trail story {i}", f"u{i}", kw=1, boosted=50) for i in range(30)]
        pg.select_deep_dive_from_feed(pool, "Wild Spaces & Outdoor Life", count=3,
                                      focus=self.RECREATION_FOCUS)
        assert len(rerank["calls"][0]["docs"]) == pg.DEEP_DIVE_RERANK_POOL

    def test_nothing_to_choose_means_no_call(self, rerank):
        pool = self._focus_pool()[:3]
        pg.select_deep_dive_from_feed(pool, "Wild Spaces & Outdoor Life", count=3,
                                      focus=self.RECREATION_FOCUS)
        assert rerank["calls"] == []

    def test_the_geographic_day_is_never_reranked(self, rerank):
        pool = [_article(f"Williams Lake council votes on budget {i}", f"c{i}",
                         kw=1, boosted=50) for i in range(6)]
        pg.select_deep_dive_from_feed(pool, "Cariboo Local Affairs", count=3)
        assert rerank["calls"] == []

    def test_a_failed_rerank_keeps_the_keyword_ranking(self, monkeypatch):
        import cohere_enrichment as ce

        class _Broken:
            def rerank(self, **kw):
                raise RuntimeError("down")
        monkeypatch.setattr(ce, "COHERE_ENABLED", True)
        monkeypatch.setattr(ce, "_get_client", lambda: _Broken())
        monkeypatch.setattr(ce, "_degradations", [])
        deep_dive, _ = pg.select_deep_dive_from_feed(
            self._keyword_pool(), "Wild Spaces & Outdoor Life", count=3)
        assert [a["url"] for a in deep_dive] == ["tyee", "road", "crew"]
        assert any("deep-dive rerank" in d for d in ce.drain_degradations())

    def test_the_run_report_carries_cohere_fallbacks(self, monkeypatch):
        import cohere_enrichment as ce
        rows = []
        monkeypatch.setattr(pg, "degrade", lambda seg, detail: rows.append((seg, detail)))
        monkeypatch.setattr(ce, "_degradations", ["deep-dive rerank: failed"])
        pg._report_cohere_degradations("script/cohere")
        assert rows == [("script/cohere", "deep-dive rerank: failed")]


def _focus_named(name):
    for day, cfg in load_super_cycles_config().items():
        if not day.startswith("_"):
            for focus in cfg["cycle"]:
                if focus["name"] == name:
                    return focus
    raise KeyError(name)


class TestFocusNameKeywords:
    def test_a_listed_name_word_admits_and_an_unlisted_one_only_confirms(self):
        kws = pg._build_focus_keywords({"name": "Forestry & Timber", "keywords": ["mill", "timber"]})
        assert "timber" in kws and "mill" in kws
        assert "forestry" not in kws and pg.CONFIRMING_PREFIX + "forestry" in kws

    def test_a_confirming_word_counts_only_beside_a_real_keyword(self):
        kws = ["scam", pg.CONFIRMING_PREFIX + "life"]
        assert pg._keyword_hit_count("life after the mill closes", kws) == 0
        assert pg._keyword_hit_count("a phone scam took their life savings", kws) == 2

    @pytest.mark.parametrize("name, stray, real", [
        # Producer, 2026-11-19: "similar to the crime logic, we should also check the content".
        ("Digital Life & Security", "What retirement life looks like in a small town",
         "Seniors lose life savings to a phone scam"),
        ("Vehicles & Field Gear", "Field day for the 4-H club at the fairgrounds",
         "Field test: three satellite messenger units in the backcountry"),
        ("Guardians & Land Stewardship", "Land prices climb across the Interior",
         "Land guardians begin watershed protection survey"),
        ("Music & Live Performance", "Live updates: the provincial budget",
         "Live from the hall: a choir's first concert in years"),
        ("Economic Development", "Housing development approved on the old mill site",
         "Nation's development corporation takes an equity stake in the mine"),
        ("Wildfire & Climate Resilience", "Climate talks stall over finance",
         "Climate adaptation plan readies the town for fire season"),
    ])
    def test_a_bare_name_word_needs_the_content_to_confirm_it(self, name, stray, real):
        kws = pg._build_focus_keywords(_focus_named(name))
        assert pg._focus_hit_count({"title": stray, "summary": ""}, kws) == 0
        assert pg._focus_hit_count({"title": real, "summary": ""}, kws) >= 2

    @pytest.mark.parametrize("name, title", [
        ("Sky & Cosmos", "Euclid maps the cosmos"),
        ("Books, Libraries & Podcasting", "Rural libraries extend their hours"),
        ("Homestead & Off-Grid Tech", "A homestead in the Chilcotin, ten years on"),
        ("Guardians & Land Stewardship", "Guardians patrol the river this fall"),
        ("Governance, Title & Treaty", "Nation adopts a new governance code"),
    ])
    def test_a_strong_name_word_still_admits_alone(self, name, title):
        kws = pg._build_focus_keywords(_focus_named(name))
        assert pg._focus_hit_count({"title": title, "summary": ""}, kws)

    @pytest.mark.parametrize("name, stray, real", [
        # Episode note 2026-11-29: an ESA flood study joined a space deep dive on "satellite".
        ("Sky & Cosmos", "Satellite study finds sinking African cities face higher coastal flood risk",
         "Satellite images from the space telescope show a comet's tail"),
        # Same night: the climate focus matched fossils and lunar soil, not climate.
        ("Earth Systems & Climate Science", "Researchers grow potatoes in simulated lunar soil",
         "Soil moisture falls as drought deepens across the Prairies"),
    ])
    def test_a_word_with_another_sense_confirms_only(self, name, stray, real):
        kws = pg._build_focus_keywords(_focus_named(name))
        assert pg._focus_hit_count({"title": stray, "summary": ""}, kws) == 0
        assert pg._focus_hit_count({"title": real, "summary": ""}, kws) >= 2

    @pytest.mark.parametrize("title", [
        "Scientists say record-high ocean temperatures off B.C. coast signal a shift",
        "El Niño is driving a record marine heat wave off the California coast",
        "Draining peatlands leaves a long legacy of warming",
    ])
    def test_the_climate_focus_matches_climate_stories(self, title):
        kws = pg._build_focus_keywords(_focus_named("Earth Systems & Climate Science"))
        assert pg._focus_hit_count({"title": title, "summary": ""}, kws)

    def test_the_cold_open_count_reads_a_confirming_word_as_a_word(self):
        assert pg._focus_hits("a new satellite and a telescope", _focus_named("Sky & Cosmos")) == 2

    def test_name_words_lose_their_punctuation(self):
        kws = pg._build_focus_keywords(_focus_named("Books, Libraries & Podcasting"))
        assert not any(k.endswith(",") for k in kws)

    def test_name_keywords_replaces_name_words(self):
        focus = {"name": "Remote Work & Broadband", "name_keywords": ["broadband"],
                 "keywords": ["remote work"]}
        kws = pg._build_focus_keywords(focus)
        assert "work" not in kws and "remote" not in kws
        assert "broadband" in kws and "remote work" in kws

    def test_no_configured_name_word_has_a_common_other_sense(self):
        risky = {"work", "remote", "environment", "aging", "health", "tech", "life"}
        for day, cfg in load_super_cycles_config().items():
            if day.startswith("_"):
                continue
            for focus in cfg["cycle"]:
                if "name_keywords" not in focus:
                    continue
                assert not risky & set(pg._build_focus_keywords(focus)), focus["slug"]


# ---------------------------------------------------------------------------
# High-impact focus override
# ---------------------------------------------------------------------------

def _wide(title, kite=20, raw=70, **extra):
    a = {"title": title, "url": title, "summary": "", "_kite_sources": kite,
         "_theme_score_raw": raw, "_is_bonus": False}
    a.update(extra)
    return a


def _tuesday_focus(slug):
    d = date(2026, 7, 21)  # a Tuesday
    for _ in range(8):
        f = get_focus_for_day(1, d)
        if f["slug"] == slug:
            return f
        d += timedelta(days=7)
    raise AssertionError(slug)


class TestPickFocusForPool:
    def test_no_wide_story_keeps_calendar(self):
        cal = _tuesday_focus("forestry")
        pool = [_wide("Cattle prices rise at auction", kite=3)]
        assert pg.pick_focus_for_pool(cal, 1, pool) == (cal, None)

    def test_wide_story_moves_to_sibling_focus(self):
        cal = _tuesday_focus("forestry")
        story = _wide("H5N1 hits dairy herds as cattle ranching losses mount", kite=14, raw=78)
        focus, picked = pg.pick_focus_for_pool(cal, 1, [story])
        assert picked is story
        assert focus["slug"] == "agriculture-ranching"
        assert focus["cycle_length"] == cal["cycle_length"]

    @staticmethod
    def _fit(repeats):
        return {"cycle": [], "stories": [],
                "repeat": {slug: {"max": m, "date": "2026-12-22"} for slug, m in repeats.items()}}

    def test_a_sibling_that_repeats_a_recent_deep_dive_is_vetoed(self):
        """2026-12-29: a 30-outlet Chile story moved a Tourism week to Mining & Energy,
        whose deep dive had aired on 12-22 (approved veto, 2026-12-08)."""
        cal = _tuesday_focus("forestry")
        story = _wide("H5N1 hits dairy herds as cattle ranching losses mount", kite=14, raw=78)
        focus, picked = pg.pick_focus_for_pool(
            cal, 1, [story], fit=self._fit({"agriculture-ranching": 0.58}))
        assert focus is cal and picked is story
        focus, _ = pg.pick_focus_for_pool(
            cal, 1, [story], fit=self._fit({"agriculture-ranching": 0.42}))
        assert focus["slug"] == "agriculture-ranching"
        # No fit record (Cohere off): the move stands, as before.
        focus, _ = pg.pick_focus_for_pool(cal, 1, [story])
        assert focus["slug"] == "agriculture-ranching"

    def test_a_vetoed_sibling_gives_way_to_the_next_one_the_story_hits(self):
        cal = _tuesday_focus("forestry")
        cycle = load_super_cycles_config()["1"]["cycle"]
        others = [f for f in cycle if f["slug"] not in ("forestry", "agriculture-ranching")]
        second = others[0]
        word = pg._build_focus_keywords(second)[0]
        story = _wide(f"Cattle ranching and {word} hit by H5N1 losses", kite=14, raw=78)
        assert pg._focus_hit_count(story, pg._build_focus_keywords(second))
        focus, _ = pg.pick_focus_for_pool(
            cal, 1, [story], fit=self._fit({"agriculture-ranching": 0.6}))
        assert focus["slug"] == second["slug"]

    def test_story_already_on_calendar_focus_keeps_it(self):
        cal = _tuesday_focus("agriculture-ranching")
        story = _wide("Cattle ranching hit by drought", kite=30)
        focus, picked = pg.pick_focus_for_pool(cal, 1, [story])
        assert focus is cal and picked is story

    def test_a_story_that_fits_no_focus_never_moves_the_day(self):
        # Episode note 2026-11-27: California's king tides fit no Wild Spaces focus, the day
        # dropped Recreation & Backcountry Access for the plain theme, and the story never
        # reached the deep dive. The week keeps its focus; the starved-week search runs.
        cal = _tuesday_focus("forestry")
        story = _wide("Federal budget reshapes rural industry", kite=25, raw=60)
        focus, picked = pg.pick_focus_for_pool(cal, 1, [story])
        assert focus is cal and picked is story

    def test_a_week_with_its_own_stories_keeps_its_focus(self):
        # Episode note 2026-11-29: a 14-outlet Mercury story took Sunday off a climate week
        # with its own stories in the pool. A week that isn't short keeps its focus.
        cal = _tuesday_focus("forestry")
        story = _wide("H5N1 hits dairy herds as cattle ranching losses mount", kite=14, raw=78)
        own = [_wide(f"Sawmill {i} restarts as timber prices climb", kite=0) for i in range(3)]
        bonus = [_wide("Timber harvest plan approved", kite=0, raw=40, _is_bonus=True)]
        focus, picked = pg.pick_focus_for_pool(cal, 1, [story] + own, bonus)
        assert focus is cal and picked is story
        # One story short, and the wide story moves the day as before.
        focus, _ = pg.pick_focus_for_pool(cal, 1, [story] + own, [])
        assert focus["slug"] == "agriculture-ranching"

    def test_wide_but_off_charter_story_ignored(self):
        # Broad world news with no theme fit must not move the day.
        cal = _tuesday_focus("forestry")
        pool = [_wide("US strikes island as talks continue, cattle", kite=53, raw=4)]
        assert pg.pick_focus_for_pool(cal, 1, pool) == (cal, None)

    def test_bonus_suppressed_and_deferred_ignored(self):
        cal = _tuesday_focus("forestry")
        pool = [_wide("Cattle ranching a", _is_bonus=True),
                _wide("Cattle ranching b", _cluster_suppressed=True),
                _wide("Cattle ranching c", _no_deep_dive=True)]
        assert pg.pick_focus_for_pool(cal, 1, pool) == (cal, None)

    def test_uncycled_day_untouched(self):
        assert pg.pick_focus_for_pool(None, 5, [_wide("Council budget")]) == (None, None)


def _sunday_focus(slug):
    d = date(2026, 11, 15)  # a Sunday, Sky & Cosmos week
    for _ in range(8):
        f = get_focus_for_day(6, d)
        if f["slug"] == slug:
            return f
        d += timedelta(days=7)
    raise AssertionError(slug)


class TestSkyAndCosmosKeepsItsWeek:
    """Episode note 2026-11-15: the deep dive belonged on the week's cosmos focus."""

    # The producer's "should have been the deep dive" calls, plus the story that moved the day.
    COSMOS_STORIES = [
        "[scimex.org] Astronomers trace eight-minute radio pulses to white dwarf and Sun-like star",
        "[astronomy.com] Mars orbiter finds volcanic gas near Alba Mons, hinting magma persists",
        "[dlr.de] Europe’s Hera probe reveals Didymos ridge as asteroid-defense survey begins",
        "[NYT Top Stories] Gaze at the Cosmic Dawn in Dizzying Detail",
        "[phys.org] Euclid releases 1.7 petabytes as European teams process cosmic data",
    ]

    @pytest.mark.parametrize("title", COSMOS_STORIES)
    def test_space_stories_hit_sky_and_cosmos(self, title):
        kws = pg._build_focus_keywords(_sunday_focus("sky-cosmos"))
        assert pg._focus_hit_count({"title": title, "summary": ""}, kws)

    def test_a_wide_space_story_keeps_the_cosmos_week(self):
        # 2026-11-15: a 31-outlet Euclid story missed every Sky & Cosmos keyword and hit
        # Earth Systems on the bare name words "earth" and "science".
        cal = _sunday_focus("sky-cosmos")
        story = _wide("[phys.org] Euclid releases 1.7 petabytes as European teams process cosmic data",
                      kite=31, raw=70,
                      summary="The largest 3D map of the universe yet, a milestone for science "
                              "far beyond Earth.")
        focus, picked = pg.pick_focus_for_pool(cal, 6, [story])
        assert picked is story and focus is cal

    def test_sunday_name_words_are_phrases(self):
        bare = {"earth", "systems", "climate", "science", "living", "world", "works", "health"}
        for focus in load_super_cycles_config()["6"]["cycle"]:
            assert not bare & set(pg._build_focus_keywords(focus)), focus["slug"]


class TestFocusFitShadow:
    """Focus fit phase 1 (approved 2026-12-08): similarities logged and recorded,
    no decision changed."""

    CYCLE = {"1": {"cycle": [
        {"slug": "ag", "name": "Agriculture & Ranching", "lens": "farms"},
        {"slug": "forest", "name": "Forestry & Timber", "lens": "forests"}]}}

    def _setup(self, monkeypatch, tmp_path, vectors):
        import json
        import cohere_enrichment as ce
        monkeypatch.setattr(pg, "PODCASTS_DIR", tmp_path)
        monkeypatch.setattr(pg, "load_super_cycles_config", lambda: self.CYCLE)
        (tmp_path / "citations_2026-12-01_x.json").write_text(json.dumps(
            {"storyboard": {"deep_dive": {"central_question": "Who pays for the mill closure?"}}}))
        (tmp_path / "citations_2026-11-01_x.json").write_text(json.dumps(
            {"storyboard": {"deep_dive": {"central_question": "Too old to count?"}}}))
        asked = []
        monkeypatch.setattr(ce, "embed_queries", lambda texts: asked.append(list(texts)) or vectors)
        story_vectors = {"u1": [1.0, 0.0], "u2": [0.0, 1.0]}
        monkeypatch.setattr(ce, "vector_for", lambda url: story_vectors.get(url))
        return asked

    def test_scores_every_story_against_every_focus_and_the_past_fortnight(self, monkeypatch, tmp_path):
        from datetime import date
        asked = self._setup(monkeypatch, tmp_path, [[1.0, 0.0], [0.0, 1.0], [0.6, 0.8]])
        pool = [{"url": "u1", "title": "Cattle prices"}, {"url": "u2", "title": "Sawmill reopens"},
                {"url": "u3", "title": "Never embedded"}]
        fit = pg.focus_fit_shadow(1, date(2026, 12, 8), pool)
        # Two lenses plus the one question inside FOCUS_FIT_REPEAT_DAYS (14).
        assert asked == [["Agriculture & Ranching: farms", "Forestry & Timber: forests",
                          "Who pays for the mill closure?"]]
        assert fit["cycle"] == ["ag", "forest"]
        assert fit["stories"] == [{"url": "u1", "scores": [1.0, 0.0]},
                                  {"url": "u2", "scores": [0.0, 1.0]}]
        assert fit["repeat"] == {"ag": {"max": 0.6, "date": "2026-12-01"},
                                 "forest": {"max": 0.8, "date": "2026-12-01"}}

    def test_no_vectors_records_nothing(self, monkeypatch, tmp_path):
        from datetime import date
        self._setup(monkeypatch, tmp_path, None)
        assert pg.focus_fit_shadow(1, date(2026, 12, 8), [{"url": "u1"}]) is None

    def test_a_day_without_a_cycle_is_skipped(self, monkeypatch, tmp_path):
        from datetime import date
        self._setup(monkeypatch, tmp_path, [[1.0, 0.0]])
        assert pg.focus_fit_shadow(5, date(2026, 12, 12), [{"url": "u1"}]) is None

    def test_the_record_carries_the_fit(self):
        fit = {"cycle": ["ag"], "stories": [], "repeat": {}}
        record = pg.focus_record({"name": "Agriculture & Ranching"}, {"name": "Agriculture & Ranching"},
                                 [], fit=fit)
        assert record["fit"] == fit


# ---------------------------------------------------------------------------
# Deep-dive fill: related or on-charter only
# ---------------------------------------------------------------------------

# The 2026-12-30 deep dive, from its citations: a Pentagon printer-ban lead and
# three hobby builds the script never used (all three set aside by the storyboard).
PENTAGON = {"title": "[Tom's Hardware] Pentagon bans US military from buying Bambu Lab, "
                     "Creality, and Elegoo 3D printers",
            "url": "https://www.tomshardware.com/3d-printing/pentagon-bans",
            "summary": "The Pentagon just released a memo detailing how Section 849 of the 2026 "
                       "NDAA, which bans certain 3D printers from military use, should be implemented.",
            "ai_score": 62}
HOBBY_1230 = [
    {"title": "[Hackster News] Go Wireless Without Switching Keyboards",
     "url": "https://www.hackster.io/news/go-wireless", "ai_score": 42,
     "summary": "A Raspberry Pi Pico 2 W gave a Logitech mechanical keyboard a wireless upgrade."},
    {"title": "[LoRaMeshDevices] Turn Your Raspberry Pi into a Meshtastic Node with the Elecrow MeshStick",
     "url": "https://www.lorameshdevices.com/blog/meshstick", "ai_score": 59,
     "summary": "Pair it with the Elecrow MeshStick and Meshtastic software."},
    {"title": "[Adafruit Blog] Controlling CNC with a USB HID keyboard jog pendant",
     "url": "https://blog.adafruit.com/2026/12/28/jog-pendant", "ai_score": 40,
     "summary": "A board that shows up to the computer as a USB keyboard."},
]
BAMBU_FOLLOWUP = {"title": "[The Verge] Bambu Lab says owners are unaffected by the military purchase ban",
                  "url": "https://www.theverge.com/bambu-ban", "ai_score": 55,
                  "summary": "The printer maker says consumer sales continue."}

REPAIR = "Repair Culture & Practical Tech"


def _scored(a, kw=0, pct=None, boosted=None):
    return {**a, "_keyword_matches": kw, "_theme_score": pct,
            "_boosted_score": a["ai_score"] if boosted is None else boosted}


class TestDeepDiveFill:
    @pytest.fixture(autouse=True)
    def _no_pick(self, monkeypatch):
        # The Cariboo bar is a model call; these tests are about the ranked fill.
        monkeypatch.setattr(pg, "DEEP_DIVE_PICK_ENABLED", False)

    def test_unrelated_weak_matches_stay_in_the_roundup(self):
        lead = _scored(PENTAGON, kw=2, pct=92)
        hobby = [_scored(a, kw=0, pct=80) for a in HOBBY_1230]
        follow = _scored(BAMBU_FOLLOWUP, kw=0, pct=60)
        deep_dive, news = pg.select_deep_dive_from_feed([lead, *hobby, follow], REPAIR, count=4)
        assert [a["url"] for a in deep_dive] == [lead["url"], follow["url"]]
        assert {a["url"] for a in news} == {a["url"] for a in hobby}

    def test_focus_fill_takes_on_charter_or_related_stories_only(self):
        focus = {"slug": "maker-repair", "name": "Maker & Repair", "lens": "making and fixing",
                 "keywords": ["3D printer", "3D printers", "soldering"]}
        lead = _scored(PENTAGON, kw=1, pct=92)
        second = _scored({"title": "[Hackaday] Soldering a 3D printer hot end back to life",
                          "url": "https://hackaday.com/hot-end", "ai_score": 60, "summary": ""},
                         kw=1, pct=85)
        on_charter = _scored({"title": "[iFixit] Dishwasher pump swap guide", "url": "https://ifixit.com/pump",
                              "ai_score": 58, "summary": ""}, kw=2, pct=78)
        under_floor = _scored({"title": "[Wired] Smart ring battery review", "url": "https://wired.com/ring",
                               "ai_score": 70, "summary": ""}, kw=1, pct=40)
        weak = _scored(HOBBY_1230[0], kw=0, pct=90)
        deep_dive, news = pg.select_deep_dive_from_feed(
            [lead, second, under_floor, on_charter, weak], REPAIR, count=4, focus=focus)
        urls = [a["url"] for a in deep_dive]
        assert set(urls[:2]) == {lead["url"], second["url"]}
        assert urls[2:] == [on_charter["url"]]
        assert {a["url"] for a in news} == {under_floor["url"], weak["url"]}
        assert all(a["_focus_centred"] for a in deep_dive)

    def test_same_subject_or_same_story_fills_whatever_its_score(self, monkeypatch):
        head = [_scored(PENTAGON, kw=1, pct=92)]
        assert pg._fills_deep_dive(_scored(BAMBU_FOLLOWUP, kw=0, pct=10), head)
        hobby = _scored(HOBBY_1230[1], kw=0, pct=10)
        assert not pg._fills_deep_dive(hobby, head)
        monkeypatch.setattr(pg, "_same_story_by_meaning", lambda a, b: True)
        assert pg._fills_deep_dive(hobby, head)

    def test_a_shorter_deep_dive_still_counts_its_research(self):
        """Fewer rows lean on the research findings for the <3-source Opus rule."""
        rows = [_scored(PENTAGON, kw=2, pct=92)]
        research = "RESEARCH QUESTION: q\nFindings: a\n\nRESEARCH QUESTION: r\nFindings: b\n"
        assert pg._deep_dive_source_count(rows, research) == 3
        assert pg._deep_dive_source_count(rows, "") == 1
