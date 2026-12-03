""""למה חסר זמן?" (3ב-2ב): round_capacity_why.explain + the baseline kept by the daily check.
Fully offline."""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import round_capacity_daily as rcd  # noqa: E402
import round_capacity_why as why  # noqa: E402
import work_hours  # noqa: E402


def details(days, events=(), today="2026-12-06", **extra):
    return {"today": today, "days": dict(days), "events": list(events), "blocked": [], "field_days": [],
            "week": work_hours.DEFAULT_WEEK, "round_min": 600, "self_min": 0, "other_min": 0, "booked": [], **extra}


def ev(day, frm, to, title="השתלמות", **extra):
    return {"id": extra.pop("id", None), "day": day, "from": frm, "to": to, "title": title, "ours": False, "private": False, **extra}


BASE_DAYS = {"2026-12-06": 480, "2026-12-07": 480, "2026-12-08": 480}


def base(d):
    return {"at": "2026-12-03T05:10:00+00:00", "details": d}


def kinds(result):
    return [i["kind"] for i in result["items"]]


def test_a_new_calendar_event_is_named_with_its_hours():
    now = details({**BASE_DAYS, "2026-12-07": 300}, [ev("2026-12-07", "09:00", "12:00")])
    out = why.explain(base(details(BASE_DAYS)), now)
    assert out["since"] == "2026-12-03T05:10:00+00:00" and out["supply_delta_min"] == -180
    item = out["items"][0]
    assert item["kind"] == "calendar" and item["minutes"] == -180
    assert item["added"] == [{"day": "2026-12-07", "from": "09:00", "to": "12:00", "title": "השתלמות", "private": False, "ours": False}]


def test_a_private_event_has_no_title_and_is_never_in_the_bell_text():
    now = details({**BASE_DAYS, "2026-12-07": 300}, [ev("2026-12-07", "09:00", "12:00", title=None, private=True)])
    out = why.explain(base(details(BASE_DAYS)), now)
    assert out["items"][0]["added"][0]["title"] is None and out["items"][0]["added"][0]["private"]
    assert "השתלמות" not in (why.main_reason(out) or "")


def test_a_moved_event_is_told_apart_from_a_new_one():
    b = details(BASE_DAYS, [ev("2026-12-07", "09:00", "10:00", id="E1")])
    n = details({**BASE_DAYS, "2026-12-08": 420, "2026-12-07": 480}, [ev("2026-12-08", "09:00", "10:00", id="E1")])
    out = why.explain(base(b), n)
    by_day = {i["day"]: i for i in out["items"] if i["kind"] == "calendar"}
    assert by_day["2026-12-08"]["moved_in"] and by_day["2026-12-07"]["moved_out"]


def test_days_that_passed_without_bookings():
    b = details({"2026-12-03": 480, "2026-12-04": 240, **BASE_DAYS}, today="2026-12-03")
    out = why.explain(base(b), details(BASE_DAYS))
    passed = [i for i in out["items"] if i["kind"] == "passed"][0]
    assert passed == {"kind": "passed", "days": 2, "minutes": -720}
    assert why.main_reason(out) == "עברו ימי עבודה בלי שנקבעו פגישות"


def test_a_new_blocked_date_and_a_new_field_day():
    n = details({"2026-12-06": 480, "2026-12-08": 0}, blocked=["2026-12-07"], field_days=["2026-12-08"])
    out = why.explain(base(details(BASE_DAYS)), n)
    assert {"blocked", "field_day"} <= set(kinds(out))


def test_shorter_working_hours():
    week = {**work_hours.DEFAULT_WEEK, "1": ["08:00", "13:00"]}  # Monday 7.12.2026 until 13:00
    n = details({**BASE_DAYS, "2026-12-07": 300}, week=week)
    item = why.explain(base(details(BASE_DAYS)), n)["items"][0]
    assert item["kind"] == "work_hours" and item["hours"] == (8 * 60, 13 * 60)


def test_a_cancelled_meeting_and_more_open_requests():
    b = details(BASE_DAYS, booked=[{"id": "m1", "school": "אלון", "date": "2026-12-10"}])
    n = details(BASE_DAYS, round_min=660, other_min=120)
    out = why.explain(base(b), n)
    assert {"kind": "cancelled", "school": "אלון", "date": "2026-12-10"} in out["items"]
    assert {"kind": "round_demand", "minutes": -60, "cancelled": 1} in out["items"]
    assert {"kind": "other_requests", "minutes": -120} in out["items"]
    assert out["demand_delta_min"] == 180


def test_a_line_short_from_the_first_check_says_so():
    out = why.explain(None, details(BASE_DAYS, [ev("2026-12-07", "09:00", "12:00")]))
    assert out["first"] and out["busy_min"] == 180
    assert why.main_reason(out) == "היה חסר זמן כבר בבדיקה הראשונה"


# --- the baseline kept by the daily check ---

def result(status, d):
    return {"advisors": [{"id": "a1", "name": "יוסי", "rows": [
        {"month": "12", "kind": "remote", "demand_min": 600, "other_demand_min": 0, "supply_min": 500, "status": status, "details": d}]}]}


def test_baseline_moves_only_while_fine_and_a_same_day_recheck_keeps_the_answer():
    ok_day = details(BASE_DAYS)
    baseline, whys = rcd.apply_why({}, result("ok", ok_day), "2026-12-03T05:00:00+00:00")
    assert baseline["a1|12|remote"]["details"] == ok_day and whys == {}

    worse = details({**BASE_DAYS, "2026-12-07": 300}, [ev("2026-12-07", "09:00", "12:00")])
    r = result("short", worse)
    baseline2, whys = rcd.apply_why(baseline, r, "2026-12-04T05:00:00+00:00")
    assert baseline2 == baseline  # a short line never becomes the baseline
    assert whys["a1|12|remote"]["items"][0]["kind"] == "calendar"
    row = r["advisors"][0]["rows"][0]
    assert "details" not in row and row["why"]["items"]  # details never reach the snapshot

    # "לבדוק עכשיו" later the same day, nothing changed: still explained against the fine check.
    _b, whys = rcd.apply_why(baseline2, result("short", worse), "2026-12-04T10:00:00+00:00")
    assert whys["a1|12|remote"]["since"] == "2026-12-03T05:00:00+00:00"


def test_an_unread_calendar_keeps_the_baseline():
    baseline = {"a1|12|remote": base(details(BASE_DAYS))}
    r = result("unknown", None)
    r["advisors"][0]["rows"][0].pop("details")
    assert rcd.apply_why(baseline, r, "x")[0] == baseline


def test_ended_rounds_keep_no_calendar_details():
    from tests.fake_supabase import FakeDb
    db = FakeDb({"meeting_rounds": [
        {"id": "old", "end_date": "2026-11-30", "status": "active", "capacity_baseline": {"k": {}},
         "capacity_snapshot": {"advisors": [{"id": "a1", "rows": [{"month": "11", "why": {"items": []}}]}]}},
        {"id": "live", "end_date": "2026-12-31", "status": "active", "capacity_baseline": {"k": {}}, "capacity_snapshot": None},
    ]})
    assert rcd.purge_ended(db, "2026-12-06") == 1
    rows = {r["id"]: r for r in db.tables["meeting_rounds"]}
    assert rows["old"]["capacity_baseline"] is None and "why" not in rows["old"]["capacity_snapshot"]["advisors"][0]["rows"][0]
    assert rows["live"]["capacity_baseline"] == {"k": {}}


def test_a_meeting_booked_in_the_round_is_not_a_reason():
    b = details(BASE_DAYS)
    booked = {"id": "m9", "school": "ברוש", "date": "2026-12-07"}
    n = details({**BASE_DAYS, "2026-12-07": 420}, [ev("2026-12-07", "09:00", "10:00", title="ברוש", ours=True)],
                round_min=540, booked=[booked])
    out = why.explain(base(b), n)
    assert kinds(out) == ["booked"] and out["items"][0]["schools"] == ["ברוש"]
    assert out["supply_delta_min"] == 0 and out["demand_delta_min"] == 0
    # A new outside event the same day still shows.
    n2 = details({**BASE_DAYS, "2026-12-07": 300},
                 [ev("2026-12-07", "09:00", "10:00", title="ברוש", ours=True), ev("2026-12-07", "12:00", "14:00")],
                 round_min=540, booked=[booked])
    cal = [i for i in why.explain(base(b), n2)["items"] if i["kind"] == "calendar"][0]
    assert cal["minutes"] == -120 and [e["title"] for e in cal["added"]] == ["השתלמות"]


def test_nearly_full_from_the_start_then_short_is_explained_from_the_nearly_full_check():
    first = details(BASE_DAYS)
    baseline, whys = rcd.apply_why({}, result("risk", first), "2026-12-03T05:00:00+00:00")
    assert baseline["a1|12|remote"]["details"] == first and whys["a1|12|remote"]["status"] == "risk"
    assert why.main_reason(whys["a1|12|remote"]) == "היומן היה כמעט מלא כבר בבדיקה הראשונה"
    worse = details({**BASE_DAYS, "2026-12-07": 300}, [ev("2026-12-07", "09:00", "12:00")])
    _b, whys = rcd.apply_why(baseline, result("short", worse), "2026-12-04T05:00:00+00:00")
    assert not whys["a1|12|remote"]["first"] and whys["a1|12|remote"]["items"][0]["kind"] == "calendar"


def test_more_travel_time_is_told_apart_from_more_meetings():
    b = {"today": "2026-12-06", "days": {"2026-12-14": 360}, "round_min": 180, "travel_min": 0, "booked": []}
    n = {**b, "travel_min": 60}
    out = why.explain(base(b), n, kind="physical")
    assert kinds(out) == ["travel"] and out["items"][0]["minutes"] == -60 and out["demand_delta_min"] == 60
    assert why.main_reason(out) == "נוסף זמן נסיעה בין פגישות"
