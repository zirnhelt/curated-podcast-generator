"""Baseline, evaluation, revert decision. Pure: no files."""
from __future__ import annotations

from evolution.evolve import Baseline, Night, build_baseline, evaluate, nights_from

G, H = "haiku", "h1"
BASE_GRADES = [3.6, 3.7, 3.5, 3.6, 3.8, 3.6, 3.7]


def _n(i, grade, grader=G, rh=H, failed=False, cost=None, repair=None):
    return Night(f"2026-12-{i:02d}", grade, grader if grade is not None else None,
                 rh if grade is not None else None, failed, cost, repair)


def _base(**kw):
    d = dict(grade_mean=3.643, grade_sd=0.098, failed_nights=0, cost_mean=1.0,
             repair_median=10.0, grader=G, rubric_hash=H, dates=[])
    d.update(kw)
    return Baseline(**d)


def _after(grades, **kw):
    return [_n(i + 1, g, **kw) for i, g in enumerate(grades)]


def test_three_low_episodes_revert():
    v = evaluate(_base(), _after([3.2, 3.1, 3.3]), 3)
    assert v.outcome == "revert" and "consecutive" in v.reason


def test_two_low_then_recover_does_not_revert():
    v = evaluate(_base(), _after([3.2, 3.1, 3.6, 3.2]), 4)
    assert v.outcome == "pending" and v.after["streak"] == 1


def test_missing_night_does_not_break_streak():
    assert evaluate(_base(), _after([3.2, None, 3.1, 3.3]), 4).outcome == "revert"


def test_grader_change_excluded():
    v = evaluate(_base(), _after([3.2, 3.1, 3.3], grader="other"), 3)
    assert v.outcome == "pending" and v.after["graded_count"] == 0


def test_cost_regression_reverts():
    v = evaluate(_base(), _after([3.7] * 7, cost=1.16), 7)
    assert v.outcome == "revert" and "cost" in v.reason


def test_extra_failed_night_reverts():
    a = _after([3.7] * 6) + [_n(7, None, failed=True)]
    assert evaluate(_base(), a, 7).outcome == "revert"


def test_repair_regression_reverts():
    v = evaluate(_base(), _after([3.7] * 7, repair=70.0), 7)
    assert v.outcome == "revert" and "repair" in v.reason


def test_seven_good_nights_keep():
    assert evaluate(_base(), _after([3.7] * 7, cost=1.0, repair=10.0), 7).outcome == "keep"


def test_run_health_skipped_with_too_few_values():
    assert evaluate(_base(), _after([3.7] * 7, cost=None), 7).outcome == "keep"


def test_inconclusive_at_day_10():
    v = evaluate(_base(), _after([3.7, 3.7, None, 3.7, None, 3.7]), 10)
    assert v.outcome == "inconclusive"


def test_all_ungraded_day_5_pending():
    assert evaluate(_base(), _after([None] * 5), 5).outcome == "pending"


def test_five_graded_not_kept_stops_at_14():
    a = _after([3.7] * 5)
    assert evaluate(_base(), a, 10).outcome == "pending"
    assert evaluate(_base(), a, 14).outcome == "inconclusive"


def test_build_baseline_needs_five_graded():
    ok = [_n(i + 1, g) for i, g in enumerate(BASE_GRADES)]
    b = build_baseline(ok, "2026-12-20")
    assert b and abs(b.grade_mean - 3.643) < 0.001 and abs(b.grade_sd - 0.098) < 0.001
    few = [_n(i + 1, g if i < 4 else None) for i, g in enumerate(BASE_GRADES)]
    assert build_baseline(few, "2026-12-20") is None


def test_build_baseline_window_and_common_pair():
    ns = [_n(i, 3.6) for i in range(1, 9)]
    ns[7] = _n(8, 3.0, grader="other")
    b = build_baseline(ns, "2026-12-09")
    assert b.dates[0] == "2026-12-02" and len(b.dates) == 7
    assert b.grader == G and abs(b.grade_mean - 3.6) < 1e-9
    assert build_baseline(ns, "2026-12-08").dates[-1] == "2026-12-07"


def test_nights_from_join_and_failed_rules():
    grades = [
        {"date": "2026-12-01", "grade": 3.0, "grader": G, "rubric_hash": H, "source": "nightly"},
        {"date": "2026-12-01", "grade": 3.5, "grader": G, "rubric_hash": H, "source": "nightly"},
        {"date": "2026-12-02", "grade": 4.0, "grader": "weekly-review", "rubric_hash": "legacy",
         "source": "weekly"},
        {"date": "2026-12-03", "grade": 3.9, "grader": G, "rubric_hash": H, "source": "nightly"},
    ]
    index = [
        {"date": "2026-12-01", "metrics": {"cost_usd": 1.2, "repair_minutes": 5},
         "summary": {"level": "good"}},
        {"date": "2026-12-02", "metrics": {}, "summary": {"level": "bad"}},
    ]
    n = {x.date: x for x in nights_from(grades, index)}
    assert n["2026-12-01"].grade == 3.5 and not n["2026-12-01"].failed
    assert n["2026-12-01"].cost_usd == 1.2 and n["2026-12-01"].repair_minutes == 5
    assert n["2026-12-02"].grade is None and n["2026-12-02"].failed
    assert n["2026-12-03"].failed and n["2026-12-03"].grade == 3.9
    w = {x.date: x for x in nights_from(grades, index, "weekly")}
    assert w["2026-12-02"].grade == 4.0
