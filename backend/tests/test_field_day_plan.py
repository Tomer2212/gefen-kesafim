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


# --- "הצעות לחיסכון בנסיעות" (4ג): smart_suggestions ---

def _m(key, city, month, aid="a1", days=(), count=1, length=60, offer=(), day_hours=None):
    return {"key": key, "school_id": key, "school_name": key, "city": city, "part": "gefen", "month": month,
            "advisor_ids": [aid] if isinstance(aid, str) else list(aid), "length": length, "count": count,
            "days": list(days), "offer": list(offer), "day_hours": day_hours or {}}


def _months(dec, jan):
    return [{"month": "12", "start": "2099-12-01", "end": "2099-12-31", "meetings": dec},
            {"month": "01", "start": "2100-01-01", "end": "2100-01-31", "meetings": jan}]


ADV = {"a1": {"days": [{"day": "2099-12-10", "travel_minutes": None}]}}


def test_a_lonely_january_meeting_in_the_same_city_is_offered_the_december_day():
    from field_day_plan import smart_suggestions
    out = smart_suggestions(_months([_m("alon", "אילת", "12", days=["2099-12-10"])], [_m("brosh", "אילת", "01")]), ADV)
    assert out == [{"key": "brosh", "school_id": "brosh", "school_name": "brosh", "city": "אילת", "part": "gefen",
                    "advisor_id": "a1", "from_month": "01", "to_month": "12", "day": "2099-12-10", "length": 60}]


def test_no_suggestion_for_another_city_advisor_or_a_trip_that_happens_anyway():
    from field_day_plan import smart_suggestions
    dec = [_m("alon", "אילת", "12", days=["2099-12-10"])]
    assert smart_suggestions(_months(dec, [_m("brosh", "חיפה", "01")]), ADV) == []
    assert smart_suggestions(_months(dec, [_m("brosh", "אילת", "01", aid="a2")]), ADV) == []
    # January has two meetings in Eilat: the advisor goes there anyway — nothing saved.
    assert smart_suggestions(_months(dec, [_m("brosh", "אילת", "01"), _m("gefen", "אילת", "01")]), ADV) == []
    assert smart_suggestions(_months(dec, [_m("brosh", "אילת", "01", count=2)]), ADV) == []


def test_only_ever_earlier_and_only_while_the_day_has_room():
    from field_day_plan import smart_suggestions
    # December meeting, January field day: never postponed.
    adv = {"a1": {"days": [{"day": "2100-01-10", "travel_minutes": None}]}}
    assert smart_suggestions(_months([_m("brosh", "אילת", "12")], [_m("alon", "אילת", "01", days=["2100-01-10"])]), adv) == []
    # A full day (row hours 09:00–11:00 with two hours already on it) has no room.
    full = [_m("alon", "אילת", "12", days=["2099-12-10"], length=120, day_hours={"2099-12-10": ["09:00", "11:00"]})]
    assert smart_suggestions(_months(full, [_m("brosh", "אילת", "01")]), ADV) == []


def test_travel_counts_and_each_meeting_is_offered_once():
    from field_day_plan import smart_suggestions
    # 6 h day, 4 h on it + 60 min travel → room for one more 60-min meeting + travel? 4h+1h+1h = 6h: exactly one.
    adv = {"a1": {"days": [{"day": "2099-12-10", "travel_minutes": 60}, {"day": "2099-12-11", "travel_minutes": None}]}}
    dec = [_m("alon", "אילת", "12", days=["2099-12-10"], length=240), _m("arava", "אילת", "12", days=["2099-12-11"])]
    jan = [_m("brosh", "אילת", "01")]
    out = smart_suggestions(_months(dec, jan), adv)
    assert [(s["key"], s["day"]) for s in out] == [("brosh", "2099-12-10")]
    # A meeting with two advisors moves only to a day both are out.
    two = [_m("brosh", "אילת", "01", aid=["a1", "a2"])]
    assert smart_suggestions(_months([_m("alon", "אילת", "12", days=["2099-12-10"])], two), ADV) == []


def test_a_meeting_already_booked_in_its_month_is_never_offered():
    from field_day_plan import smart_suggestions
    jan = [{**_m("brosh", "אילת", "01"), "booked": 1}]
    assert smart_suggestions(_months([_m("alon", "אילת", "12", days=["2099-12-10"])], jan), ADV) == []
