"""The "ימי שטח" board: summary, suggested days by advisor + city, and the check. Fully offline."""
import sys
from datetime import date
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import field_day_plan as fdp  # noqa: E402

D = date.fromisoformat


def m(sid, city, minutes=60, advisors=("a1",), part="gefen", month="12", count=1):
    return {"key": fdp.meeting_key(sid, part, month), "school_id": sid, "school_name": sid, "city": city, "part": part,
            "month": month, "advisor_ids": list(advisors), "length": minutes // count, "count": count, "minutes": minutes}


MEETINGS = [m("e1", "אילת", 90), m("e2", "אילת", 90), m("e3", "אילת", 90), m("k1", "קרית שמונה", 60), m("k2", "קרית שמונה", 60)]


def test_summary_by_city_and_advisor():
    s = fdp.summarize(MEETINGS + [m("j1", "ירושלים", 60, ("a2",))])
    assert (s["meetings"], s["minutes"]) == (6, 450)
    assert [(c["city"], c["meetings"], c["minutes"]) for c in s["by_city"]] == [("אילת", 3, 270), ("קרית שמונה", 2, 120), ("ירושלים", 1, 60)]
    assert [(a["advisor_id"], a["meetings"], a["cities"]) for a in s["by_advisor"]] == [("a1", 5, ["אילת", "קרית שמונה"]), ("a2", 1, ["ירושלים"])]


def test_days_needed():
    assert fdp.days_needed(270, 6) == 1 and fdp.days_needed(400, 6) == 2 and fdp.days_needed(0, 6) == 0


def test_suggest_one_day_per_city_never_on_a_taken_or_weekend_day():
    days = fdp.suggest(MEETINGS, {"a1": ["2099-12-10"]}, D("2099-12-01"), D("2099-12-31"), 6, D("2099-11-01"))
    assert sorted(d["city"] for d in days) == ["אילת", "קרית שמונה"]
    assert len({d["date"] for d in days}) == 2 and "2099-12-10" not in {d["date"] for d in days}
    assert all(D(d["date"]).weekday() in fdp.WORK_WEEKDAYS for d in days)
    eilat = next(d for d in days if d["city"] == "אילת")
    assert sorted(eilat["meeting_keys"]) == ["e1|gefen|12", "e2|gefen|12", "e3|gefen|12"] and eilat["minutes"] == 270


def test_suggest_splits_a_city_over_several_days():
    many = [m(f"e{i}", "אילת", 120) for i in range(5)]  # 10 hours → 2 days of 6
    days = fdp.suggest(many, {}, D("2099-12-01"), D("2099-12-31"), 6, D("2099-11-01"))
    assert len(days) == 2 and sum(len(d["meeting_keys"]) for d in days) == 5 and all(d["minutes"] <= 360 for d in days)


def test_suggest_from_today_on_and_a_joint_day_for_two_visiting_advisors():
    days = fdp.suggest([m("x", "חיפה", 60, ("a1", "a2"))], {"a2": []}, D("2099-12-01"), D("2099-12-31"), 6, D("2099-12-20"))
    assert len(days) == 1 and days[0]["date"] >= "2099-12-20" and days[0]["advisor_ids"] == ["a1", "a2"]


def test_validate():
    meetings = [m("e1", "אילת"), m("k1", "קרית שמונה"), m("x", "חיפה", 60, ("a1", "a2"))]
    problems = fdp.validate(meetings, {"e1|gefen|12": ["2099-12-10"], "x|gefen|12": ["2099-12-11"]},
                            {"a1": ["2099-12-10", "2099-12-11"], "a2": []})
    assert problems == [{"key": "k1|gefen|12", "reason": "none"}, {"key": "x|gefen|12", "reason": "not_field_day"}]


def test_validate_hours_shorter_than_the_meeting():
    two_days = {"e1|gefen|12": ["2099-12-10", "2099-12-11"]}
    fd = {"a1": ["2099-12-10", "2099-12-11"]}
    short = {**m("e1", "אילת", 120), "day_hours": {"2099-12-10": ["08:00", "09:00"], "2099-12-11": ["12:00", "13:30"]}}
    assert fdp.validate([short], two_days, fd) == [{"key": "e1|gefen|12", "reason": "short_hours"}]
    # One day long enough (or a day without hours = the whole day) is enough.
    ok = {**short, "day_hours": {"2099-12-10": ["08:00", "09:00"], "2099-12-11": ["12:00", "14:00"]}}
    assert fdp.validate([ok], two_days, fd) == []
    assert fdp.validate([{**short, "day_hours": {"2099-12-10": ["08:00", "09:00"]}}], two_days, fd) == []
