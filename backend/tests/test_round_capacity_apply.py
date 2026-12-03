""""להחיל" of "מה אם" (3ב-3ב): the round's own advisor / length for a meeting, its links updated in
place, and "מה אם" writing the very same fields. Fully offline."""
import sys
from datetime import date
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_plan  # noqa: E402
import meeting_rounds  # noqa: E402
import round_capacity_sim as sim_mod  # noqa: E402
import round_link_update as rlu  # noqa: E402
from tests.test_round_plan import END, START, make_round, school, snapshot  # noqa: E402

PLAN = {"s1": {"gefen": {"months": {"12": 1, "01": 1}, "physical": []}},
        "s2": {"gefen": {"months": {"12": 1}, "physical": []}}}


# --- the two rules ---

def test_plan_advisors_and_length():
    plan = {"s1": {"gefen": {"advisor_swap": {"a1": "a2"}, "lengths": {"12": 45}}}}
    assert meeting_rounds.plan_advisors(plan, "s1", ["gefen"], ["a1", "a3"]) == ["a2", "a3"]
    assert meeting_rounds.plan_advisors(plan, "s1", ["current"], ["a1"]) == ["a1"]  # another part: the card's
    assert meeting_rounds.plan_length(plan, "s1", ["gefen"], "12") == 45
    assert meeting_rounds.plan_length(plan, "s1", ["gefen"], "01") is None


def test_dashboard_row_follows_the_swap():
    rnd = {"school_plan": {"s1": {"gefen": {"advisor_swap": {"a1": "a2"}}}}}
    row = {"school_id": "s1", "advisor_ids": ["a1"], "parts": [{"type": "gefen", "advisor_ids": ["a1"]}]}
    out = meeting_rounds.round_advisors_on_row(rnd, row)
    assert out["parts"][0]["advisor_ids"] == ["a2"] and out["advisor_ids"] == ["a2"]


# --- "מה אם" writes into the plan copy ---

def test_simulation_writes_the_fields_apply_saves():
    _sim, meetings, kept, _aff, rejected = sim_mod.clean(
        [{"kind": "move_advisor", "school_id": "s1", "part": "gefen", "to_advisor_id": "a2"},
         {"kind": "length", "minutes": 30}],
        plan=PLAN, months=["12", "01"], start="2026-12-01", end="2027-01-31", advisor_id="a1",
        org_advisor_ids={"a1", "a2"}, line_month="12", line_parts=[("s1", "gefen"), ("s2", "gefen")])
    assert rejected == [] and len(kept) == 2
    assert meetings["s1"]["gefen"]["advisor_swap"] == {"a1": "a2"}
    assert meetings["s1"]["gefen"]["lengths"] == {"12": 30} and meetings["s2"]["gefen"]["lengths"] == {"12": 30}
    assert "advisor_swap" not in PLAN["s1"]["gefen"]  # the round's own plan untouched
    assert sim_mod.changed_parts(PLAN, meetings) == [("s1", "gefen"), ("s2", "gefen")]


def test_moving_the_last_meeting_of_an_in_person_month_drops_its_field_days():
    plan = {"s1": {"gefen": {"months": {"12": 1, "01": 1}, "physical": ["12"], "field_days": {"12": ["2026-12-14"]}}}}
    _s, meetings, _k, _a, _r = sim_mod.clean(
        [{"kind": "move_month", "school_id": "s1", "part": "gefen", "from": "12", "to": "01", "count": 1}],
        plan=plan, months=["12", "01"], start="2026-12-01", end="2027-01-31", advisor_id="a1", org_advisor_ids={"a1"})
    e = meetings["s1"]["gefen"]
    assert e["months"] == {"01": 2} and e["physical"] == [] and e["field_days"] == {} and e["planned_in"] == 2


# --- sending: the round's advisor and length on the request ---

def test_a_round_request_carries_the_rounds_advisor_and_length():
    from routers.tasks_router import _round_plan_requests
    card = {"gefen": meeting_plan.spread(4)}
    year_row = {"service_type": "gefen", "meeting_plan": card}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    rnd["school_plan"]["s1"]["gefen"].update({"advisor_swap": {"a1": "a2"}, "lengths": {"12": 45}})
    cond = {"type": "meeting", "meeting_service_type": "gefen", "round_plan": True,
            "date_segments": [{"date_from": START, "date_to": END}]}
    out = _round_plan_requests(rnd, [cond], school(), [], year_row, date.fromisoformat(START))
    dec = [c for c in out if c["round_month"] == "12"][0]
    assert dec["advisor_swap"] == {"a1": "a2"} and dec["duration_mode"] == "manual" and dec["duration_minutes"] == 45
    assert all(c.get("duration_minutes") != 45 for c in out if c["round_month"] != "12")


# --- links already sent ---

def link(booked=()):
    return {"id": "t1", "school_id": "s1", "booked_ranges": list(booked), "date_ranges": [
        {"key": "dec", "service_type": "gefen", "round_plan_request": True, "round_month": "12", "advisor_ids": ["a1"], "duration_minutes": 60},
        {"key": "jan", "service_type": "gefen", "round_plan_request": True, "round_month": "01", "advisor_ids": ["a1"], "duration_minutes": 60},
        {"key": "other", "service_type": "current", "advisor_ids": ["a1"], "duration_minutes": 60},
    ]}


def test_open_requests_follow_the_new_advisor_and_length_but_booked_ones_stay():
    new = {"s1": {"gefen": {"advisor_swap": {"a1": "a2"}, "lengths": {"12": 45}}}}
    ups = rlu.planned_updates([link(booked=["jan"])], {}, new, lambda sid, parts: 60)
    assert ups == [{"token_id": "t1", "school_id": "s1", "key": "dec", "advisor_ids": ["a2"], "duration_minutes": 45}]


def test_undoing_brings_the_cards_advisor_and_length_back():
    old = {"s1": {"gefen": {"advisor_swap": {"a1": "a2"}, "lengths": {"12": 45}}}}
    lk = link()
    lk["date_ranges"][0].update({"advisor_ids": ["a2"], "duration_minutes": 45})
    ups = rlu.planned_updates([lk], old, {"s1": {"gefen": {}}}, lambda sid, parts: 60)
    assert {"key": "dec", "advisor_ids": ["a1"], "duration_minutes": 60}.items() <= ups[0].items()


def test_apply_writes_only_requests_not_booked_meanwhile(monkeypatch):
    from contextlib import nullcontext
    from tests.fake_supabase import FakeDb
    monkeypatch.setattr(rlu.booking_lock, "booking_locks", lambda *_a: nullcontext())
    lk = {**link(), "advisor_ids": ["a1"]}
    db = FakeDb({"meeting_booking_tokens": [{**lk, "booked_ranges": ["dec"]}], "booking_slot_locks": []})
    n = rlu.apply(db, [{"token_id": "t1", "key": "dec", "advisor_ids": ["a2"]},
                       {"token_id": "t1", "key": "jan", "advisor_ids": ["a2"]}])
    ranges = {r["key"]: r for r in db.tables["meeting_booking_tokens"][0]["date_ranges"]}
    assert n == 1 and ranges["dec"]["advisor_ids"] == ["a1"] and ranges["jan"]["advisor_ids"] == ["a2"]


def test_reset_brings_a_part_back_to_the_card():
    plan = {"s1": {"gefen": {"months": {"12": 1}, "advisor_swap": {"a1": "a2"}, "lengths": {"12": 45}}}}
    _s, meetings, kept, affected, rejected = sim_mod.clean(
        [{"kind": "reset", "school_id": "s1", "part": "gefen"}], plan=plan, months=["12"], start="2026-12-01",
        end="2026-12-31", advisor_id="a2", org_advisor_ids={"a1", "a2"}, line_month="12")
    assert rejected == [] and meetings["s1"]["gefen"] == {"months": {"12": 1}} and {"a1", "a2"} <= affected


def test_a_change_to_a_meeting_outside_the_advisors_line_is_refused():
    _s, meetings, kept, _a, rejected = sim_mod.clean(
        [{"kind": "move_advisor", "school_id": "s2", "part": "gefen", "to_advisor_id": "a2"}],
        plan=PLAN, months=["12"], start="2026-12-01", end="2026-12-31", advisor_id="a1",
        org_advisor_ids={"a1", "a2"}, line_month="12", line_parts=[("s1", "gefen")])
    assert kept == [] and rejected == [{"index": 0, "reason": "school"}] and meetings == PLAN
