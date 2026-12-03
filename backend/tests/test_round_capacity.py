"""Supply vs. demand of a round (round_capacity.py). Fully offline."""
import sys
from datetime import date
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import round_capacity as rc  # noqa: E402

D = date.fromisoformat
DAY = "2099-12-07"  # a Monday


def block(s, e, day=DAY):
    return {"start": f"{day}T{s}:00", "end": f"{day}T{e}:00"}


def test_only_gaps_a_meeting_fits_in_count():
    # 08:00-16:00 with busy 11:00-12:55 and 12:00-... → free 08-11 (180) and 12:55-16:00 (185).
    assert rc.free_minutes(DAY, [block("11:00", "12:55")], 60) == 180 + 185
    # A 5-minute hole between two meetings doesn't count.
    assert rc.free_minutes(DAY, [block("08:00", "10:55"), block("11:00", "16:00")], 60) == 0
    # Today: the time already gone is busy.
    assert rc.free_minutes(DAY, [], 60, now_min=14 * 60) == 120


def test_working_dates_skip_weekend_past_and_blocked():
    dates = rc.working_dates(D("2099-12-04"), D("2099-12-10"), D("2099-12-06"), {"2099-12-08"})
    # 12-04 Fri, 12-05 Sat (and both before today); 12-06 Sun ✓, 12-07 Mon ✓, 12-08 blocked, 12-09 Wed ✓, 12-10 Thu ✓.
    assert dates == ["2099-12-06", "2099-12-07", "2099-12-09", "2099-12-10"]


def test_a_field_day_takes_the_whole_day_from_remote_supply():
    all_day = {"start": f"{DAY}T00:00:00", "end": f"{DAY}T23:59:00"}
    assert rc.remote_supply([DAY], [all_day], 60, "2000-01-01", 0) == 0


def test_physical_supply_hours_or_default():
    hours = {"2099-12-07": [["08:00", "12:00"], ["11:00", "14:00"]]}  # union = 6 h
    assert rc.physical_supply(["2099-12-07", "2099-12-08"], hours, 6) == 360 + 360
    assert rc.physical_supply(["2099-12-08"], {}, 4) == 240


def test_status():
    assert rc.status(0, None) == "ok"
    assert rc.status(60, None) == "unknown"
    assert rc.status(100, 120) == "ok"
    assert rc.status(110, 120) == "risk"   # over 85%
    assert rc.status(130, 120) == "short"


def test_requests_spread_over_months_by_days():
    windows = {"12": (D("2099-12-01"), D("2099-12-31")), "01": (D("2100-01-01"), D("2100-01-31"))}
    assert rc.spread_over_months("2099-12-30", "2100-01-02", 60, windows) == {"12": 30, "01": 30}
    assert rc.spread_over_months("2099-12-05", "2099-12-05", 90, windows) == {"12": 90}


# --- the endpoint, with its data faked ---
def _capacity_preview_out(monkeypatch, now):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import booking_requests
    import graph_client
    import task_logic
    from routers import meeting_booking_router as mbr
    from routers import rounds_router as rr
    from tests.fake_supabase import FakeDb

    db = FakeDb({"profiles": [{"id": "a1", "org_id": "o", "full_name": "יוסי"}, {"id": "a2", "org_id": "o", "full_name": "דנה"}],
                 "blocked_dates": [], "advisor_field_days": []})
    db.rpc_results["pending_booking_demand"] = [
        {"token_id": "t1", "range_key": "r1", "advisor_ids": ["a1"],  # this round's own request: not "other"
         "range_row": {"start_date": "2027-03-10", "end_date": "2027-03-10", "duration_minutes": 60, "round_id": "R"}},
        {"token_id": "t2", "range_key": "r1", "advisor_ids": ["a1"],
         "range_row": {"start_date": "2027-03-11", "end_date": "2027-03-11", "duration_minutes": 45}},
    ]
    monkeypatch.setattr(rr, "get_admin_client", lambda: db)
    monkeypatch.setattr(rr, "_org_school_ids", lambda _db, _org, ids: set(ids))
    monkeypatch.setattr(rr, "_clean_exclusions", lambda _db, _org, _raw: {"a2": ["all"]})
    monkeypatch.setattr(rr, "physical_preview", lambda body, user: {"schools": [
        {"school_id": "s1", "parts": [{"part": "gefen", "advisor_ids": ["a1"]}]}]})
    # s2: its only advisor books their own — not in the round's table, still in the school list.
    monkeypatch.setattr(task_logic, "_fetch_schools_and_meetings", lambda *a, **k: (
        [{"id": "s1", "advisor_gefen": ["a1"]}, {"id": "s2", "advisor_gefen": ["a2"]}],
        [{"school_id": "s1", "meeting_service_type": "gefen", "meeting_date": "2027-03-09", "status": "scheduled"}],
        {"s1": {"service_type": "gefen", "meeting_duration_gefen": 60},
         "s2": {"service_type": "gefen", "meeting_duration_gefen": 90, "meeting_plan": {"gefen": {"03": 2}}}}, {}, {}))
    monkeypatch.setattr(booking_requests, "requests_already_filled", lambda _db, _rows: set())
    monkeypatch.setattr(graph_client, "get_org_connection", lambda _db, _org: {"status": "connected"})
    monkeypatch.setattr(graph_client, "_resolve_advisor_email", lambda _db, _org, aid: "y@x.co" if aid == "a1" else None)
    monkeypatch.setattr(graph_client, "get_freebusy", lambda *a: [])
    monkeypatch.setattr(graph_client, "reconcile_busy_blocks", lambda _db, blocks: blocks)
    monkeypatch.setattr(mbr, "_local_meeting_busy_by_advisor", lambda *a: {})
    monkeypatch.setattr(mbr, "_now_il", lambda: datetime(*now, tzinfo=ZoneInfo("Asia/Jerusalem")))

    body = rr.CapacityPreviewIn(academic_year='תשפ"ז', start_date="2027-03-01", end_date="2027-03-31", round_id="R",
                                school_ids=["s1", "s2"], requirement={"meeting_service_type": "gefen"},
                                meetings={"s1": {"gefen": {"months": {"03": 2}, "physical": []}}})
    return rr.capacity_preview(body, {"id": "u", "org_id": "o", "role": "manager"})


def test_capacity_preview_counts_what_is_still_needed(monkeypatch):
    out = _capacity_preview_out(monkeypatch, (2027, 2, 28, 7, 0))
    rows = {(a["id"], r["kind"]): r for a in out["advisors"] for r in a["rows"]}
    # 2 asked − 1 already booked in March = 1 meeting; the other task's 45 min count, the round's own don't.
    assert rows[("a1", "remote")]["demand_min"] == 60 and rows[("a1", "remote")]["other_demand_min"] == 45
    assert rows[("a1", "remote")]["status"] == "ok" and rows[("a1", "remote")]["supply_min"] > 0
    # Self-booking advisor: the card's 2 × 90 min, and no mailbox = unknown, never free.
    assert rows[("a2", "self")]["demand_min"] == 180 and rows[("a2", "self")]["supply_min"] is None
    assert rows[("a2", "self")]["status"] == "unknown"


def test_remote_supply_follows_the_advisors_week():
    week = {"4": ["08:00", "13:00"]}  # Thursdays only, until 13:00
    dates = rc.working_dates(D("2099-12-01"), D("2099-12-07"), D("2099-12-01"), set(), week)
    assert dates == ["2099-12-03"]
    assert rc.remote_supply(dates, [], 60, "2000-01-01", 0, week) == 300


def test_a_month_that_already_ended_is_not_checked(monkeypatch):
    # March is over: its missing meeting can't be booked any more — never a "shortage" alert.
    assert _capacity_preview_out(monkeypatch, (2027, 4, 2, 7, 0))["advisors"] == []
