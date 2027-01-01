"""Claims against sources: extraction, matching, verdicts, and the pass around them."""
import json
from types import SimpleNamespace

import pytest

import claim_check as cc


def kinds(sentence):
    return [(c.kind, c.text) for c in cc.extract_claims(sentence)]


def unsupported(sentence, source):
    ev = cc.Evidence(source)
    return [c.text for c in cc.extract_claims(sentence) if not ev.supports(c)]


@pytest.mark.parametrize("said, source", [
    ("The district says 53 per cent are below it.", "about 53% of students fell short"),
    ("It costs $176,917.50.", "a request for $176,917.50 in funding"),
    ("It costs $1.2 million.", "a $1,200,000 grant"),
    ("They paid $93,000.", "paid $93K last year"),
    ("Council voted on December 1st.", "The Dec. 1 meeting ended with a vote."),
    ("Council voted on December 1st.", "published 2026-12-01"),
    ("In the 2025-26 fiscal year it rose.", "between 2025 and 2026"),
    ("It sits less than two kilometres from town.", "within 2 kilometres of the terminal"),
    ("There are 12 communities.", "twelve communities signed"),
    ("It holds about $221,000.", "a project worth $221,147"),
    ("The Gitxaała and Ehattesaht First Nations object.", "Gitxaala and Ehattesaht First Nations said"),
    ("Superintendent Cheryl Lenardon’s plan stands.", "superintendent Cheryl Lenardon said"),
    ("She called it “a very good start for us”.", 'It is "a very good start for us," she said'),
])
def test_the_same_fact_said_another_way_matches(said, source):
    assert unsupported(said, source) == []


@pytest.mark.parametrize("said, source, missing", [
    ("The district says 63 per cent are below it.", "about 53% of students", ["63%"]),
    ("It costs 53 dollars.", "about 53% of students", ["53 dollars"]),
    ("Council voted on December 2nd.", "The Dec. 1 meeting", ["December 2nd"]),
    ("The mayor is Walt Cobb.", "Mayor Surinderpal Rathor", ["Walt Cobb"]),
    ("It started in 2021.", "It started in 2022.", ["2021"]),
    ("She called it “a complete and total failure”.", "a good start", ["a complete and total failure"]),
])
def test_a_wrong_fact_does_not_match(said, source, missing):
    assert unsupported(said, source) == missing


@pytest.mark.parametrize("talk", [
    "Moot, says the province.", "Contractual, yes.", "Two things worry me here.",
    "I'm Riley, and that's Casey.", "Here in B.C. it matters."])
def test_talk_makes_no_claim(talk):
    assert kinds(talk) == []


def test_an_abbreviation_does_not_end_a_sentence():
    assert cc.split_sentences("[pause:1200] Dr. Milos Simovic led it. Work in B.C. forests goes on. Good.") == [
        "Dr. Milos Simovic led it.", "Work in B.C. forests goes on.", "Good."]
    assert cc.split_sentences("It moved to B.C. The province agreed.") == [
        "It moved to B.C.", "The province agreed."]


FIRE = cc.Story("Quesnel fire hall approved", "Quesnel Observer",
                "Quesnel council approved a $5 million fire hall. Mayor Ron Paull backed it.")
SCHOOL = cc.Story("Williams Lake school attendance up", "Williams Lake Tribune",
                  "Attendance in Williams Lake rose 10 per cent, said Cheryl Lenardon.")
SCRIPT = """**WELCOME**

**RILEY:** Welcome, with 900 listeners.

**NEWS ROUNDUP**

**CASEY:** [pause:1200] Quesnel council approved a $5 million fire hall, the Quesnel Observer reports. Mayor Cheryl Lenardon backed it. It opens in 2031.

**RILEY:** Opening with 40 staff.

**CASEY:** [pause:1200] Williams Lake school attendance rose 10 per cent.

**DEEP DIVE**

**RILEY:** That $5 million hall comes back here. Attendance rose 10 per cent."""


def check(script=SCRIPT, roundup=(FIRE, SCHOOL), **kw):
    return cc.find_mismatches(script, list(roundup), [], **kw)


def test_a_claim_is_checked_against_its_own_story():
    got = [(m.sentence, [c.text for c in m.claims]) for m in check().mismatches]
    assert got == [("Mayor Cheryl Lenardon backed it.", ["Mayor Cheryl Lenardon"]),
                   ("It opens in 2031.", ["2031"]),
                   ("Opening with 40 staff.", ["40"])]


def test_a_borrowed_name_reaches_the_model_with_both_stories():
    assert check().mismatches[0].stories == [FIRE, SCHOOL]


def test_a_reaction_belongs_to_the_story_before_it():
    assert check().mismatches[2].stories[0] is FIRE


def test_background_supports_any_turn():
    assert len(check(extra="It opens in 2031 with 40 staff.").mismatches) == 1


def test_a_two_outlet_story_matches_either_report():
    other = cc.Story("Quesnel fire hall approved by council", "CBC", "The Quesnel fire hall opens in 2031.")
    assert "It opens in 2031." not in [m.sentence for m in check(roundup=(FIRE, other, SCHOOL)).mismatches]


def test_verdicts_fix_cut_and_clear():
    r = check()
    out, counts = cc.apply_verdicts(SCRIPT, r, {
        0: {"verdict": "fix", "replacement": "Mayor Ron Paull backed it."},
        1: {"verdict": "cut"}, 2: {"verdict": "cut"}}, cut_max=5)
    assert ("**CASEY:** [pause:1200] Quesnel council approved a $5 million fire hall, "
            "the Quesnel Observer reports. Mayor Ron Paull backed it.\n\n**CASEY:** [pause:1200] Williams") in out
    assert "40 staff" not in out and "2031" not in out
    assert (counts["fixed"], counts["cut"], counts["left"]) == (1, 2, 0)
    assert counts["checked"] == counts["matched"] + 3
    assert "900 listeners" in out


def test_no_verdict_changes_nothing():
    out, counts = cc.apply_verdicts(SCRIPT, check(), {}, cut_max=5)
    assert out == SCRIPT and counts["left"] == 3


def test_a_fix_with_a_new_unsupported_name_is_refused():
    out, counts = cc.apply_verdicts(SCRIPT, check(), {
        0: {"verdict": "fix", "replacement": "Mayor Walt Cobb backed it."}}, cut_max=5)
    assert out == SCRIPT and counts["fixed"] == 0


def test_a_cut_never_takes_a_storys_lead():
    script = "**NEWS ROUNDUP**\n\n**CASEY:** Quesnel council approved a $9 million fire hall. Mayor Ron Paull backed it."
    r = check(script)
    out, counts = cc.apply_verdicts(script, r, {0: {"verdict": "cut"}}, cut_max=5)
    assert out == script and counts["left"] == 1


def test_a_night_with_dead_evidence_does_not_gut_the_script():
    out, counts = cc.apply_verdicts(SCRIPT, check(), {i: {"verdict": "cut"} for i in range(3)}, cut_max=2)
    assert out == SCRIPT and counts["cuts_refused"] == 3 and counts["left"] == 3


def test_a_callback_is_checked_against_the_past_week_only_when_it_says_so():
    past = "The company raised $6.5 billion."
    turn = "**NEWS ROUNDUP**\n\n**CASEY:** Quesnel council approved a $5 million fire hall. {}"
    assert not check(turn.format("We had the $6.5 billion figure."), aired=past).mismatches
    assert check(turn.format("It needs $6.5 billion."), aired=past).mismatches


def test_a_places_adjective_matches():
    assert unsupported("Rain fell in Western Australia.", "the Western Australian harvest") == []


def test_rows_never_repeat_an_unsupported_claim():
    _, counts = cc.apply_verdicts(SCRIPT, check(), {0: {"verdict": "cut"}}, cut_max=5)
    assert "Lenardon" not in json.dumps(counts) and counts["rows"][0]["outcome"] == "cut"


def test_a_roundup_fix_may_not_borrow_a_neighbouring_storys_name():
    """The model sees SCHOOL to spot a misplaced turn; its name can't fix FIRE's sentence."""
    r = check()
    assert r.mismatches[0].stories == [FIRE, SCHOOL] and r.mismatches[0].own == 1
    out, counts = cc.apply_verdicts(SCRIPT, r, {
        0: {"verdict": "fix", "replacement": "Cheryl Lenardon backed it."}}, cut_max=5)
    assert out == SCRIPT and counts["fixed"] == 0
    out, counts = cc.apply_verdicts(SCRIPT, r, {
        0: {"verdict": "fix", "replacement": "Mayor Ron Paull backed it."}}, cut_max=5)
    assert counts["fixed"] == 1


def test_a_deep_dive_fix_may_use_any_of_the_days_sources():
    script = "**DEEP DIVE**\n\n**RILEY:** That hall got the nod from Mayor Walt Cobb."
    r = cc.find_mismatches(script, [FIRE, SCHOOL], [])
    assert r.mismatches[0].own is None
    _, counts = cc.apply_verdicts(script, r, {
        0: {"verdict": "fix", "replacement": "That hall got the nod from Mayor Ron Paull."}}, cut_max=5)
    assert counts["fixed"] == 1


@pytest.mark.parametrize("verdicts, cut_max, reasons", [
    ({}, 5, {"no_verdict": 3}),
    ({0: {"verdict": "fix", "replacement": "Mayor Walt Cobb backed it."}}, 5,
     {"fix_rejected": 1, "no_verdict": 2}),
    ({i: {"verdict": "cut"} for i in range(3)}, 2, {"cut_limit": 3}),
])
def test_every_left_claim_has_a_reason_code(verdicts, cut_max, reasons):
    _, counts = cc.apply_verdicts(SCRIPT, check(), verdicts, cut_max=cut_max)
    assert counts["left_reasons"] == reasons
    assert sum(reasons.values()) == counts["left"]
    assert {r["reason"] for r in counts["rows"] if r["outcome"] == "left"} == set(reasons)
    assert "Lenardon" not in json.dumps(counts["left_reasons"])


def test_a_lead_sentence_left_is_coded():
    script = "**NEWS ROUNDUP**\n\n**CASEY:** Quesnel council approved a $9 million fire hall. Mayor Ron Paull backed it."
    _, counts = cc.apply_verdicts(script, check(script), {0: {"verdict": "cut"}}, cut_max=5)
    assert counts["left_reasons"] == {"lead_sentence": 1}


def test_nothing_left_records_no_reasons():
    _, counts = cc.apply_verdicts(SCRIPT, check(), {i: {"verdict": "supported"} for i in range(3)}, cut_max=5)
    assert counts["left_reasons"] == {} and all("reason" not in r for r in counts["rows"])


# --- The pass in podcast_generator ---------------------------------------------

STORY = "The regional district board voted to fund the new fire hall on Tuesday. " * 10


@pytest.fixture
def pg(monkeypatch):
    import podcast_generator as pg
    monkeypatch.setattr(pg, "_KAGI_EXTRACT_STATE", {"pages": 0, "used": False})
    monkeypatch.setattr(pg, "_RESEARCH_LOG", [])
    monkeypatch.setattr(pg, "_recent_aired", lambda today, days: [])
    return pg


@pytest.fixture
def degraded(pg, monkeypatch):
    rows = []
    monkeypatch.setattr(pg, "degrade", lambda name, detail: rows.append(name))
    return rows


def article(story):
    return {"title": f"[{story.outlet}] {story.title}", "authors": [{"name": story.outlet}], "_body": story.text}


def reply_with(pg, monkeypatch, reply):
    calls = []

    def send(client, **kwargs):
        calls.append(kwargs)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(reply))])
    monkeypatch.setattr(pg, "get_anthropic_client", lambda: object())
    monkeypatch.setattr(pg, "send_claude", send)
    monkeypatch.setattr(pg, "api_retry", lambda f: f())
    monkeypatch.setattr(pg, "_log_claude_usage", lambda r: None)
    return calls


def test_the_model_sees_only_mismatches_and_its_verdicts_air(pg, degraded, monkeypatch):
    calls = reply_with(pg, monkeypatch, {"verdicts": [
        {"id": 0, "verdict": "fix", "replacement": "Mayor Ron Paull backed it."},
        {"id": 1, "verdict": "supported", "replacement": ""},
        {"id": 2, "verdict": "cut", "replacement": ""}]})
    out, counts = pg.check_claims(SCRIPT, [article(FIRE), article(SCHOOL)], [], theme="Arts", today="2026-12-24")
    asked = calls[0]["messages"][0]["content"].split("Sentences:")[1]
    assert "Lenardon backed it" in asked and "$5 million" not in asked
    assert "Mayor Ron Paull backed it." in out and "40 staff" not in out
    assert counts["score"] == round(100 * (counts["checked"] - 2) / counts["checked"], 1)
    assert degraded == []


def test_a_failed_check_ships_the_script_and_says_so(pg, degraded, monkeypatch):
    reply_with(pg, monkeypatch, ValueError("boom"))
    out, counts = pg.check_claims(SCRIPT, [article(FIRE), article(SCHOOL)], [], today="2026-12-24")
    assert out == SCRIPT and counts["score"] is None
    assert degraded == ["script/claim-check"]


def test_a_clean_script_costs_no_call(pg, monkeypatch):
    calls = reply_with(pg, monkeypatch, {"verdicts": []})
    clean = "**NEWS ROUNDUP**\n\n**CASEY:** Quesnel council approved a $5 million fire hall."
    out, counts = pg.check_claims(clean, [article(FIRE)], [], today="2026-12-24")
    assert (out, calls, counts["score"]) == (clean, [], 100.0)


def test_every_story_is_read_once_and_a_cluster_keeps_its_body(pg, monkeypatch):
    monkeypatch.setenv("KAGI_API_KEY", "k")
    sent = []

    def post(url, **kw):
        page = kw["json"]["pages"][0]["url"]
        sent.append(page)
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"data": [{"url": page, "markdown": STORY}]})
    monkeypatch.setattr(pg.requests, "post", post)
    thin = {"title": "T", "url": "https://x.test/t"}
    rich = {"title": "R", "url": "https://x.test/r", "_body": "x" * 450}
    kite = {"title": "K", "url": "https://x.test/k", "_body": "y" * 450, "_kite_sources": 5}
    pg._extract_roundup_stories([thin, rich, kite])
    assert sent == ["https://x.test/t"]
    pg._extract_roundup_stories([thin, rich, kite], every=True)
    assert sorted(sent) == ["https://x.test/k", "https://x.test/r", "https://x.test/t"]
    assert rich["_body"].startswith("The regional") and rich["_page_text"].startswith("The regional")
    assert kite["_body"] == "y" * 450 and kite["_page_text"].startswith("The regional")


def test_the_judge_reads_research_past_the_old_cap(pg, monkeypatch):
    calls = reply_with(pg, monkeypatch, {"verdicts": []})
    extra = "x" * 9000 + " DEEP DIVE RESEARCH TAIL"
    pg.check_claims(SCRIPT, [article(FIRE), article(SCHOOL)], [], extra=extra, today="2026-12-24")
    assert "DEEP DIVE RESEARCH TAIL" in calls[0]["messages"][0]["content"]
    assert pg.CLAIM_EXTRA_CHARS == 24000


def test_the_stage_puts_the_deep_dive_research_first(pg):
    import inspect
    src = inspect.getsource(pg.run_script_stage)
    call = src[src.index("script, claims = check_claims("):]
    call = call[:call.index("active_thought_seeds")]
    assert call.index("brave_context") < call.index("additional_research")


def _free_page(pg, monkeypatch, prose):
    """The free fetch reads *prose* as the page's own paragraphs; Kagi records each page sent."""
    html = "".join(f"<p>{sentence}</p>" for sentence in prose)
    monkeypatch.setattr(pg, "_fetch_page_html", lambda url: html if "free" in url else "")
    monkeypatch.setenv("KAGI_API_KEY", "k")
    sent = []

    def post(url, **kw):
        page = kw["json"]["pages"][0]["url"]
        sent.append(page)
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"data": [{"url": page, "markdown": STORY}]})
    monkeypatch.setattr(pg.requests, "post", post)
    return sent


def test_a_page_the_free_fetch_read_is_not_paid_for_again(pg, monkeypatch):
    """Dec 25-30: the every-story pass sent 18-20 pages a night, ~14 no longer than the body."""
    long_page = [f"Sentence {i} of the council story says the board met and voted on it." for i in range(60)]
    sent = _free_page(pg, monkeypatch, long_page)
    read = {"title": "R", "url": "https://free.test/r"}
    other = {"title": "O", "url": "https://other.test/o", "_body": "x" * 450}
    pg._enrich_articles_with_body([read, other], use_brave=False)
    assert len(read["_body"]) == 2000 and len(read["_page_text"]) > 3000  # the whole page, not the body
    pg._extract_roundup_stories([read, other], every=True)
    assert sent == ["https://other.test/o"]
    assert pg._LOOKUPS_REUSED == {"kagi-extract": 1}
    assert "Sentence 59" in pg._claim_story(read).text  # the claim check reads past the body
    assert "_page_via_kagi" not in read and other["_page_via_kagi"] is True


def test_a_short_free_page_is_still_read_by_kagi(pg, monkeypatch):
    short_page = ["The board met on Tuesday and voted to fund the new fire hall for the district."] * 5
    sent = _free_page(pg, monkeypatch, short_page)
    story = {"title": "S", "url": "https://free.test/s"}
    pg._enrich_articles_with_body([story], use_brave=False)
    assert 200 < len(story["_page_text"]) < pg.KAGI_SKIP_FREE_PROSE_CHARS
    pg._extract_roundup_stories([story], every=True)
    assert sent == ["https://free.test/s"] and story["_page_text"].startswith("The regional")
    assert pg._LOOKUPS_REUSED == {}


def test_the_thin_pass_is_unchanged_by_free_prose(pg, monkeypatch):
    sent = _free_page(pg, monkeypatch, [])
    thin = {"title": "T", "url": "https://x.test/t", "_page_text": "p" * 2000}
    pg._extract_roundup_stories([thin])
    assert sent == ["https://x.test/t"]


@pytest.mark.parametrize("via_kagi, credited", [(False, False), (True, True)])
def test_a_fix_credits_kagi_only_when_its_page_was_there(pg, degraded, monkeypatch, via_kagi, credited):
    reply_with(pg, monkeypatch, {"verdicts": [
        {"id": 0, "verdict": "fix", "replacement": "Mayor Ron Paull backed it."},
        {"id": 1, "verdict": "supported", "replacement": ""},
        {"id": 2, "verdict": "cut", "replacement": ""}]})
    stories = [dict(article(FIRE), _page_text=FIRE.text), article(SCHOOL)]
    if via_kagi:
        stories[0]["_page_via_kagi"] = True
    pg.check_claims(SCRIPT, stories, [], theme="Arts", today="2026-12-24")
    assert pg._KAGI_EXTRACT_STATE["used"] is credited


def test_the_fact_check_sees_what_the_writer_saw(pg):
    body = "z" * 1100 + " Walt Cobb"
    assert "Walt Cobb" in pg._build_verified_sources([{"title": "A", "summary": "s", "_body": body}], [])


# --- The score in the review -----------------------------------------------------

CLAIMS = {"checked": 200, "matched": 180, "cleared": 14, "fixed": 3, "cut": 2, "left": 1, "score": 97.0,
          "rows": [{"story": "Fire <hall>", "kinds": ["name"], "outcome": "fixed", "aired": "Mayor Ron Paull backed it."},
                   {"story": "Other", "kinds": ["date"], "outcome": "cleared"}]}


def test_the_review_shows_the_score_and_what_changed():
    import episode_review as er
    html = er.render_claims(CLAIMS)
    assert "97.0%" in html and "Fire &lt;hall&gt;" in html and "Ron Paull" in html and "Other" not in html
    assert er.render_claims(None) == ""
    assert "not judged" in er.render_claims({**CLAIMS, "score": None})


def test_the_score_sits_beside_the_grade_and_never_in_it(tmp_path):
    import episode_review as er
    grade = {d: 4 for d in er.GRADE_DIMENSIONS} | {"overall": 4.0}
    plain = er.record_grade("2026-12-24", "t", [grade], tmp_path / "a")
    scored = er.record_grade("2026-12-24", "t", [grade], tmp_path / "b", claims=er.claim_score(CLAIMS))
    assert scored.pop("claims") == {"score": 97.0, "checked": 200, "matched": 180, "cleared": 14,
                                    "fixed": 3, "cut": 2, "left": 1}
    assert scored == plain


def test_the_grade_row_carries_left_reason_counts_only(tmp_path):
    import episode_review as er
    claims = {**CLAIMS, "left_reasons": {"fix_rejected": 1},
              "rows": [{"story": "Fire hall", "kinds": ["name"], "outcome": "left", "reason": "fix_rejected"}]}
    row = er.claim_score(claims)
    assert row["left_reasons"] == {"fix_rejected": 1} and "rows" not in row


def test_left_claims_keep_their_text_privately_and_only_there(pg, degraded, monkeypatch, tmp_path):
    """The producer's call, 2026-12-29: a left claim's text goes to curator-data, so a real
    error can be told from a missing source; the public counts still carry none of it."""
    monkeypatch.setattr(pg, "_CLAIMS_LEFT_STATE", {})
    reply_with(pg, monkeypatch, {"verdicts": [
        {"id": 0, "verdict": "fix", "replacement": "Mayor Walt Cobb backed it."},
        {"id": 1, "verdict": "supported", "replacement": ""},
        {"id": 2, "verdict": "supported", "replacement": ""}]})
    out, counts = pg.check_claims(SCRIPT, [article(FIRE), article(SCHOOL)], [], today="2026-12-24")
    left = pg._CLAIMS_LEFT_STATE["rows"]
    assert counts["left"] == sum(len(r["claims"]) for r in left) == 1
    assert left[0]["reason"] == "fix_rejected" and left[0]["section"] == "roundup"
    assert "Lenardon backed it" in left[0]["sentence"]
    assert "Lenardon" not in json.dumps(counts)
    monkeypatch.setenv("CURATOR_DATA_DIR", str(tmp_path))
    assert pg.record_left_claims("2026-12-24", left) == 1
    stored = json.loads((tmp_path / "podcasts" / "claims_left.json").read_text())
    assert stored == {"2026-12-24": left}


def test_an_unjudged_night_records_nothing(pg, degraded, monkeypatch):
    monkeypatch.setattr(pg, "_CLAIMS_LEFT_STATE", {})
    reply_with(pg, monkeypatch, ValueError("boom"))
    pg.check_claims(SCRIPT, [article(FIRE), article(SCHOOL)], [], today="2026-12-24")
    assert "rows" not in pg._CLAIMS_LEFT_STATE


def test_left_claims_replace_their_date_and_drop_old_nights(pg, monkeypatch, tmp_path):
    monkeypatch.setenv("CURATOR_DATA_DIR", str(tmp_path))
    path = tmp_path / "podcasts" / "claims_left.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"2026-09-01": [{"sentence": "old"}], "2026-12-24": [{"sentence": "x"}],
                                "2026-12-20": [{"sentence": "kept"}]}))
    assert pg.record_left_claims("2026-12-24", []) == 0
    assert json.loads(path.read_text()) == {"2026-12-20": [{"sentence": "kept"}], "2026-12-24": []}


def test_without_the_private_checkout_nothing_is_written(pg, monkeypatch, tmp_path):
    """Unset, the private path resolves into this public repo."""
    monkeypatch.delenv("CURATOR_DATA_DIR", raising=False)
    monkeypatch.setattr(pg, "private_path", lambda rel: tmp_path / rel)
    assert pg.record_left_claims("2026-12-24", [{"sentence": "x"}]) == 0
    assert not (tmp_path / "podcasts" / "claims_left.json").exists()


def test_an_outlet_credited_by_name_matches_its_domain():
    """2026-12-31: the hosts credited "the Lethbridge Herald" for a story whose outlet arrived
    as lethbridgeherald.com; no word matched, the judge's rewrite was refused, and a correct
    credit aired as unsupported (the night's one left claim)."""
    story = cc.Story("B.C. defends private-college loan freeze", "lethbridgeherald.com",
                     "The British Columbia government is defending its freeze on loans.")
    for said in ("The Lethbridge Herald reports the freeze stands.",
                 "The Tyee reports the freeze stands.", "The Straits Times reports it."):
        ev = cc.Evidence(f"{story.title}\n{story.outlet}\nthetyee.ca straitstimes.com\n{story.text}")
        assert [c.text for c in cc.extract_claims(said) if not ev.supports(c)] == [], said
    assert [c.text for c in cc.extract_claims("The Calgary Herald reports it.")
            if not story.evidence.supports(c)] == ["Calgary Herald"]


def test_a_rank_said_in_full_matches_its_abbreviation():
    """2027-01-01: the deep dive named a general as "Major General …"; the source wrote
    "Maj. Gen. …", so the correct name aired counted as unsupported."""
    ev = cc.Evidence("Wildfire Today\nMaj. Gen. Dana Reyes, who oversees the headquarters, said the fire "
                     "moved a kilometer in 36 seconds. Lt. Col. Ann Poe agreed.")
    said = ("Wildfire Today quotes Major General Dana Reyes on the fire. "
            "Lieutenant Colonel Ann Poe agreed.")
    assert [c.text for c in cc.extract_claims(said) if c.kind == "name" and not ev.supports(c)] == []
    # The rank is still checked: a different one misses.
    only = cc.Evidence("Maj. Gen. Dana Reyes said the fire moved fast.")
    assert [c.text for c in cc.extract_claims("Colonel Dana Reyes spoke.") if not only.supports(c)] == [
        "Colonel Dana Reyes"]
