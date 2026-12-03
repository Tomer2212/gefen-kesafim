""""מה אם" (3ב-3א): round_capacity_sim.clean + capacity_for(sim=...). Fully offline; nothing is written."""
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import round_capacity_sim as sim_mod  # noqa: E402

PLAN = {"s1": {"gefen": {"months": {"03": 2, "04": 1}, "physical": ["04"]}}}


def clean(changes):
    return sim_mod.clean(changes, plan=PLAN, months=["03", "04"], start="2027-03-01", end="2027-04-30",
                         advisor_id="a1", org_advisor_ids={"a1", "a2"}, line_month="03")


# --- clean ---

def test_changes_are_applied_to_a_copy_only():
    sim, meetings, kept, affected, rejected = clean([
        {"kind": "move_month", "school_id": "s1", "part": "gefen", "from": "03", "to": "04", "count": 1},
        {"kind": "to_remote", "school_id": "s1", "part": "gefen", "month": "04"},
    ])
    assert meetings["s1"]["gefen"] == {"months": {"03": 1, "04": 2}, "physical": [], "planned_in": 3}
    assert PLAN["s1"]["gefen"] == {"months": {"03": 2, "04": 1}, "physical": ["04"]}  # the round's own plan is untouched
    assert len(kept) == 2 and rejected == [] and affected == {"a1"}


def test_move_advisor_length_field_day_and_event():
    sim, meetings, kept, affected, rejected = clean([
        {"kind": "move_advisor", "school_id": "s1", "part": "gefen", "to_advisor_id": "a2"},
        {"kind": "length", "school_id": "s1", "part": "gefen", "minutes": 45},
        {"kind": "add_field_day", "day": "2027-03-15", "from": "08:00", "to": "12:00"},
        {"kind": "ignore_event", "day": "2027-03-16", "from": "09:00", "to": "12:00"},
    ])
    assert rejected == [] and affected == {"a1", "a2"}
    # Into the plan copy — the fields "להחיל" saves; the month's length only.
    assert meetings["s1"]["gefen"]["advisor_swap"] == {"a1": "a2"} and meetings["s1"]["gefen"]["lengths"] == {"03": 45}
    assert sim["field_days"] == {"a1": [{"day": "2027-03-15", "from": "08:00", "to": "12:00"}]}
    assert sim["ignore_events"] == {"a1": [("2027-03-16", "09:00", "12:00")]}


@pytest.mark.parametrize("change,reason", [
    ({"kind": "move_advisor", "school_id": "other-org-school", "part": "gefen", "to_advisor_id": "a2"}, "school"),
    ({"kind": "move_advisor", "school_id": "s1", "part": "gefen", "to_advisor_id": "stranger"}, "advisor"),
    ({"kind": "length", "minutes": 500}, "minutes"),
    ({"kind": "move_month", "school_id": "s1", "part": "gefen", "from": "03", "to": "09", "count": 1}, "month"),
    ({"kind": "move_month", "school_id": "s1", "part": "gefen", "from": "03", "to": "04", "count": 5}, "count"),
    ({"kind": "to_remote", "school_id": "s1", "part": "gefen", "month": "03"}, "month"),
    ({"kind": "add_field_day", "day": "2027-06-01"}, "day"),
    ({"kind": "ignore_event", "day": "x"}, "event"),
    ({"kind": "drop_table"}, "kind"),
])
def test_a_change_that_does_not_fit_is_dropped_and_reported(change, reason):
    _s, meetings, kept, _a, rejected = clean([change])
    assert kept == [] and rejected == [{"index": 0, "reason": reason}] and meetings == PLAN


def test_access_rule_for_many_schools():
    schools = [{"id": "s1", "restrict_access_to": None}, {"id": "s2", "restrict_access_to": ["a1"]},
               {"id": "s3", "restrict_access_to": []}]
    out = sim_mod.advisors_with_access(schools, [{"school_id": "s3", "advisor_id": "a2"}], ["a1", "a2"])
    assert out == {"s1": ["a1", "a2"], "s2": ["a1"], "s3": ["a2"]}


# --- capacity_for(sim=...) ---

def _run(monkeypatch, sims, freebusy=None, meetings=None, end="2027-03-31", ours=None, field_days=()):
    import booking_requests
    import graph_client
    import task_logic
    from routers import meeting_booking_router as mbr
    from routers import rounds_router as rr
    from tests.fake_supabase import FakeDb

    db = FakeDb({"profiles": [{"id": "a1", "org_id": "o", "full_name": "יוסי"}, {"id": "a2", "org_id": "o", "full_name": "דנה"}],
                 "blocked_dates": [], "advisor_field_days": [{"org_id": "o", **f} for f in field_days]})
    import copy
    initial = copy.deepcopy(db.tables)
    reads = []
    monkeypatch.setattr(rr, "get_admin_client", lambda: db)
    monkeypatch.setattr(rr, "_org_school_ids", lambda _db, _org, ids: set(ids))
    monkeypatch.setattr(rr, "_clean_exclusions", lambda _db, _org, _raw: {})
    monkeypatch.setattr(rr, "physical_preview", lambda body, user: {"schools": [
        {"school_id": "s1", "parts": [{"part": "gefen", "advisor_ids": ["a1"]}]}]})
    monkeypatch.setattr(task_logic, "_fetch_schools_and_meetings", lambda *a, **k: (
        [{"id": "s1", "name": "אלון", "advisor_gefen": ["a1"]}], [],
        {"s1": {"service_type": "gefen", "meeting_duration_gefen": 60}}, {}, {}))
    monkeypatch.setattr(booking_requests, "requests_already_filled", lambda _db, _rows: set())
    monkeypatch.setattr(graph_client, "get_org_connection", lambda _db, _org: {"status": "connected"})
    monkeypatch.setattr(graph_client, "_resolve_advisor_email", lambda _db, _org, aid: "y@x.co")
    monkeypatch.setattr(graph_client, "get_freebusy", lambda _db, _org, aid, *a: reads.append(aid) or list(freebusy or []))
    monkeypatch.setattr(graph_client, "reconcile_busy_blocks", lambda _db, blocks: blocks)
    monkeypatch.setattr(mbr, "_local_meeting_busy_by_advisor", lambda _db, ids, *a, **k: {a_: [] for a_ in ids})
    monkeypatch.setattr(mbr, "_now_il", lambda: datetime(2027, 2, 28, 7, 0, tzinfo=ZoneInfo("Asia/Jerusalem")))
    monkeypatch.setattr(rr, "_our_meeting_schools", lambda _db, _org, blocks: dict(ours or {}))
    body = rr.CapacityPreviewIn(academic_year='תשפ"ז', start_date="2027-03-01", end_date=end, round_id="R",
                                school_ids=["s1"], requirement={"meeting_service_type": "gefen"},
                                meetings=meetings or {"s1": {"gefen": {"months": {"03": 3}, "physical": []}}})
    cache = {}
    outs = [rr.capacity_for(body.model_copy(update={"meetings": m}) if m else body, {"id": "u", "org_id": "o", "role": "manager"},
                            sim=s, only_advisors={"a1", "a2"}, outlook_cache=cache) for s, m in sims]
    # (advisor, kind) for March; (advisor, kind, month) for any other month.
    rows = [{((a["id"], r["kind"]) if r["month"] == "03" else (a["id"], r["kind"], r["month"])): r
             for a in o["advisors"] for r in a["rows"]} for o in outs]
    # Reading a table the fake doesn't have adds it empty; no row anywhere changed.
    untouched = all(db.tables.get(k) == v for k, v in initial.items()) and not any(
        rows_ for k, rows_ in db.tables.items() if k not in initial)
    return rows, reads, untouched


def test_moving_a_school_to_another_advisor_and_reading_outlook_once(monkeypatch):
    rows, reads, untouched = _run(monkeypatch, [
        ({"contrib": True}, None),
        ({"contrib": True}, {"s1": {"gefen": {"months": {"03": 3}, "physical": [], "advisor_swap": {"a1": "a2"}}}}),
    ])
    before, after = rows
    assert before[("a1", "remote")]["demand_min"] == 180 and ("a2", "remote") not in before
    assert ("a1", "remote") not in after and after[("a2", "remote")]["demand_min"] == 180
    assert before[("a1", "remote")]["contributions"][0]["school"] == "אלון"
    assert reads.count("a1") == 1  # before and after share the Outlook read
    assert untouched  # nothing written


def test_length_ignored_event_and_field_day(monkeypatch):
    busy = [{"id": "E1", "start": "2027-03-02T08:00:00", "end": "2027-03-02T16:00:00", "subject": "השתלמות"}]
    rows, _r, _w = _run(monkeypatch, [
        ({"contrib": True}, None),
        ({"contrib": True, "ignore_events": {"a1": [("2027-03-02", "08:00", "16:00")]},
          "field_days": {"a1": [{"day": "2027-03-03", "from": None, "to": None}]}},
         {"s1": {"gefen": {"months": {"03": 3}, "physical": [], "lengths": {"03": 45}}}}),
    ], freebusy=busy)
    before, after = rows
    assert after[("a1", "remote")]["demand_min"] == 135
    # +8 h back on 2.3 (event ignored), −8 h on 3.3 (now a field day): the same supply.
    assert after[("a1", "remote")]["supply_min"] == before[("a1", "remote")]["supply_min"]
    assert any(e["title"] == "השתלמות" for e in before[("a1", "remote")]["events"])


def test_length_for_the_month_changes_only_that_month(monkeypatch):
    rows, _r, _u = _run(monkeypatch, [({"contrib": True}, {"s1": {"gefen": {"months": {"03": 2, "04": 2}, "physical": [],
                                                                          "lengths": {"03": 30}}}})], end="2027-04-30")
    assert rows[0][("a1", "remote")]["demand_min"] == 60          # March: 2 × 30
    assert rows[0][("a1", "remote", "04")]["demand_min"] == 120   # April: the card's 2 × 60, untouched


def test_a_multi_day_event_can_be_ignored_and_our_meetings_are_not_listed(monkeypatch):
    busy = [{"id": "E1", "start": "2027-03-02T00:00:00", "end": "2027-03-04T00:00:00", "subject": "חופשה"},
            {"id": "M1", "start": "2027-03-08T09:00:00", "end": "2027-03-08T10:00:00", "subject": "פגישת ליווי"}]
    rows, _r, _u = _run(monkeypatch, [
        ({"contrib": True}, None),
        ({"contrib": True, "ignore_events": {"a1": [("2027-03-02", "00:00", "23:59")]}}, None),
    ], freebusy=busy, ours={"M1": "אלון"})
    before, after = rows
    events = before[("a1", "remote")]["events"]
    assert [e["title"] for e in events] == ["חופשה"] and events[0]["to"] == "23:59"  # our meeting isn't offered
    assert after[("a1", "remote")]["supply_min"] > before[("a1", "remote")]["supply_min"]


def test_travel_between_in_person_meetings_counts_as_time_asked(monkeypatch):
    # 3 in-person meetings of 60 min on one field day with 30 min travel → 2 gaps → +60 min.
    rows, _r, _u = _run(monkeypatch, [({"contrib": True}, {"s1": {"gefen": {"months": {"03": 3}, "physical": ["03"]}}})],
                        field_days=[{"id": "f1", "advisor_id": "a1", "day": "2027-03-10", "travel_minutes": 30}])
    phys = rows[0][("a1", "physical")]
    assert phys["demand_min"] == 240 and phys["travel_min"] == 60
