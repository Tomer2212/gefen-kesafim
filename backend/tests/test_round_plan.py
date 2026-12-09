"""סבב "לפי תוכנית" — each school's own number of meetings from its card plan (meeting_plan.py +
meeting_rounds.plan_detail). The examples are the ones agreed with the product owner (אלון, ברוש,
גפן): a round for Dec–Feb; a missed meeting from before is offered now or deferred, never dropped.
Fully offline."""
import sys
import pytest
from datetime import date
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_plan  # noqa: E402
import meeting_rounds  # noqa: E402

YEAR = "תשפ\"ז"
NOW = "2026-12-01T08:00:00+00:00"
START, END = "2026-12-01", "2027-02-28"


def school(sid="s1", same=False, stage="yesodi"):
    return {"id": sid, "name": sid, "stage": stage, "advisor_gefen": ["g"], "advisor_current": ["g" if same else "c"],
            "advisor_district": [], "advisor_gefen_current_same": same}


def meeting(day, service_type="gefen", status="completed", mid=None):
    return {"id": mid or f"m-{day}-{service_type}", "school_id": "s1", "meeting_date": day,
            "meeting_service_type": service_type, "status": status, "stage_scope": None,
            "meeting_type": "remote", "booking_token_id": None}


def make_round(school_plan, service_type="by_service"):
    return {"id": "r1", "org_id": "o", "academic_year": YEAR, "start_date": START, "end_date": END,
            "plan_mode": "plan", "school_plan": school_plan,
            "requirement": {"meeting_service_type": service_type, "gefen_current_split": "separate", "count_per_school": 1}}


def snapshot(card, parts, offer=True):
    start, end = date.fromisoformat(START), date.fromisoformat(END)
    out = {}
    for p in parts:
        e = meeting_plan.snapshot_part(card, p, YEAR, start, end)
        e["offer"] = offer
        out[p] = e
    return out


def row(rnd, sch, year_row, meetings=()):
    # What's missing from before the round is fixed when it is saved (rounds_router._build_school_plan).
    for part, e in ((rnd.get("school_plan") or {}).get("s1") or {}).items():
        e.setdefault("carried", meeting_plan.held_before(
            list(meetings), part, YEAR, date.fromisoformat(START), None if e.get("manual") else e["planned_before"], None, None, START)["gap"])
    cond = meeting_rounds.round_condition(rnd)
    plan = meeting_rounds.plan_detail(rnd, cond, sch, list(meetings), year_row)
    return meeting_rounds.school_status(cond, sch, list(meetings), year_row, set(), None, None, None, NOW, None, plan)


def test_alon_missed_september_is_offered_with_the_quarter_meeting():
    card = {"gefen": meeting_plan.spread(4)}  # Sep, Dec, Mar, Jun
    year_row = {"service_type": "gefen", "meeting_plan": card}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    r = row(rnd, school(), year_row)
    assert r["required_count"] == 2
    part = r["plan"]["parts"]["gefen"]
    assert (part["planned_before"], part["planned_in"], part["carried"]) == (1, 1, 1)
    assert r["status"] == "untouched"


def test_alon_deferred_missed_meeting_is_not_asked_now_but_stays_missing():
    card = {"gefen": meeting_plan.spread(4)}
    year_row = {"service_type": "gefen", "meeting_plan": card}
    rnd = make_round({"s1": snapshot(card, ["gefen"], offer=False)})
    r = row(rnd, school(), year_row)
    assert r["required_count"] == 1
    assert r["plan"]["parts"]["gefen"]["carried"] == 1  # still shown as missing


def test_alon_with_september_held_and_december_booked_is_covered():
    card = {"gefen": meeting_plan.spread(4)}
    year_row = {"service_type": "gefen", "meeting_plan": card}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    r = row(rnd, school(), year_row, [meeting("2026-09-10"), meeting("2026-12-15", status="scheduled")])
    assert r["required_count"] == 1
    assert r["booked_count"] == 1
    assert r["status"] == "booked"


def test_a_cancelled_meeting_does_not_count():
    card = {"gefen": meeting_plan.spread(4)}
    year_row = {"service_type": "gefen", "meeting_plan": card}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    # The fetch only returns scheduled/completed meetings; a cancelled one must not count either way.
    r = row(rnd, school(), year_row, [meeting("2026-09-10", status="cancelled")])
    assert r["plan"]["parts"]["gefen"]["carried"] == 1
    assert r["required_count"] == 2


def test_brosh_every_two_months_missed_november():
    card = {"gefen": meeting_plan.spread(6)}  # Sep, Nov, Jan, Mar, May, Jul
    year_row = {"service_type": "gefen", "meeting_plan": card}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    r = row(rnd, school(), year_row, [meeting("2026-09-20")])
    part = r["plan"]["parts"]["gefen"]
    assert (part["planned_before"], part["carried"], part["planned_in"]) == (2, 1, 1)
    assert r["required_count"] == 2


def test_gefen_school_two_parts_each_counted_on_its_own():
    card = {"gefen": meeting_plan.spread(4), "current": meeting_plan.spread(12)}
    year_row = {"service_type": "gefen_current", "meeting_plan": card}
    rnd = make_round({"s1": snapshot(card, ["gefen", "current"])})
    held = [meeting("2026-09-05", "gefen"), meeting("2026-09-06", "current"),
            meeting("2026-10-06", "current"), meeting("2026-11-06", "current")]
    r = row(rnd, school(same=False), year_row, held)
    assert r["plan"]["parts"]["gefen"]["required"] == 1
    assert r["plan"]["parts"]["current"]["required"] == 3
    assert r["required_count"] == 4


def test_combined_meeting_counts_for_both_parts():
    card = {"gefen": {"09": 1}, "current": {"09": 1}}
    assert len(meeting_plan.meetings_before([meeting("2026-09-05", "gefen_current")], "gefen", YEAR, date(2026, 12, 1))) == 1
    assert len(meeting_plan.meetings_before([meeting("2026-09-05", "gefen_current")], "current", YEAR, date(2026, 12, 1))) == 1
    # Same advisors → one combined meeting asks as many as the larger part.
    by_type = meeting_plan.required_by_meeting_type(
        {"gefen": {"planned_before": 0, "planned_in": 1}, "current": {"planned_before": 0, "planned_in": 3}})
    assert by_type["gefen_current"] == 3
    assert card  # (fixture kept for readability)


def test_meetings_beyond_the_plan_never_reduce_the_round():
    card = {"gefen": meeting_plan.spread(4)}
    year_row = {"service_type": "gefen", "meeting_plan": card}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    r = row(rnd, school(), year_row, [meeting("2026-09-10"), meeting("2026-11-10")])
    assert r["required_count"] == 1
    assert r["status"] == "untouched"


def test_school_without_numbers_is_a_problem_and_adds_nothing():
    year_row = {"service_type": "gefen", "meeting_plan": None}
    rnd = make_round({})
    r = row(rnd, school(), year_row)
    assert r["status"] == "problem"
    assert r["problem"] == "missing_plan"
    assert r["required_count"] == 0
    assert r["plan"]["parts"]["gefen"]["missing"] is True


def test_manual_number_for_a_school_without_plan():
    year_row = {"service_type": "gefen", "meeting_plan": None}
    rnd = make_round({"s1": {"gefen": {"planned_before": 0, "planned_in": 2, "offer": True, "manual": True,
                                       "source": meeting_plan.plan_source(None, "gefen")}}})
    r = row(rnd, school(), year_row)
    assert r["required_count"] == 2
    assert r["plan"]["changed"] is False


def test_card_change_after_the_snapshot_is_reported():
    card = {"gefen": meeting_plan.spread(4)}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    r = row(rnd, school(), {"service_type": "gefen", "meeting_plan": card})
    assert r["plan"]["changed"] is False
    r = row(rnd, school(), {"service_type": "gefen", "meeting_plan": {"gefen": meeting_plan.spread(12)}})
    assert r["plan"]["changed"] is True
    # A physical mark added on the card is a change too.
    r = row(rnd, school(), {"service_type": "gefen", "meeting_plan": {**card, "physical": {"gefen": ["12"]}}})
    assert r["plan"]["changed"] is True


def test_a_plan_added_to_the_card_after_a_manual_number_is_a_change():
    rnd = make_round({"s1": {"gefen": {"planned_before": 0, "planned_in": 1, "offer": True, "manual": True, "source": "|"}}})
    r = row(rnd, school(), {"service_type": "gefen", "meeting_plan": {"gefen": {"12": 1}}})
    assert r["plan"]["changed"] is True


def test_fixed_count_rounds_are_unchanged():
    rnd = {**make_round(None), "plan_mode": None, "requirement": {"meeting_service_type": "gefen", "count_per_school": 2}}
    cond = meeting_rounds.round_condition(rnd)
    assert cond["required_count"] == 2
    r = meeting_rounds.school_status(cond, school(), [], {"service_type": "gefen"}, set(), None, None, None, NOW)
    assert r["plan"] is None
    assert r["required_count"] == 2


def test_physical_months_inside_the_round():
    card = {"gefen": {"09": 1, "12": 1, "03": 1}, "physical": {"gefen": ["09", "12"]}}
    assert meeting_plan.physical_in(card, "gefen", YEAR, date(2026, 12, 1), date(2027, 2, 28)) == ["12"]


def test_overlap_only_between_rounds_that_can_count_the_same_meeting():
    from routers.rounds_router import _round_parts
    assert not (_round_parts("current") & _round_parts("gefen"))
    assert _round_parts("gefen_current") & _round_parts("gefen")
    assert _round_parts("by_service") & _round_parts("district")
    assert not (_round_parts("district") & _round_parts("takuma"))


# --- Phase ג: a task of the round sends one request per missing meeting, each with its dates ---

D = date.fromisoformat


def windows_for(card, part="gefen", meetings=(), today=START, offer=True, entry=None):
    s, e = D(START), D(END)
    entry = entry or {**meeting_plan.snapshot_part(card, part, YEAR, s, e), "offer": offer}
    gap = meeting_plan.held_before(list(meetings), part, YEAR, s, None if entry.get("manual") else entry["planned_before"], None, None, START)["gap"]
    entry = {**entry, "carried": gap}
    in_round = [m["meeting_date"] for m in meetings if START <= m["meeting_date"] <= END]
    return meeting_plan.request_windows(card, entry, part, YEAR, s, e, in_round, D(today))


def test_alon_gets_a_december_request_and_a_whole_round_one():
    w = windows_for({"gefen": meeting_plan.spread(4)})
    assert w == [(D("2026-12-01"), D("2026-12-31")), (D("2026-12-01"), D("2027-02-28"))]


def test_alon_deferred_gets_only_december():
    assert windows_for({"gefen": meeting_plan.spread(4)}, offer=False) == [(D("2026-12-01"), D("2026-12-31"))]


def test_a_meeting_already_in_december_takes_the_december_request():
    w = windows_for({"gefen": meeting_plan.spread(4)}, meetings=[meeting("2026-12-10", status="scheduled")])
    assert w == [(D("2026-12-01"), D("2027-02-28"))]


def test_monthly_plan_gets_one_request_per_month():
    card = {"current": meeting_plan.spread(12)}
    held = [meeting(d, "current") for d in ("2026-09-05", "2026-10-05", "2026-11-05")]
    w = windows_for(card, "current", held)
    assert [a.month for a, _b in w] == [12, 1, 2]


def test_a_month_already_over_moves_to_the_rest_of_the_round():
    card = {"current": meeting_plan.spread(12)}
    held = [meeting(d, "current") for d in ("2026-09-05", "2026-10-05", "2026-11-05")]
    w = windows_for(card, "current", held, today="2027-01-10")
    assert w == [(D("2027-01-10"), D("2027-01-31")), (D("2027-01-10"), D("2027-02-28")), (D("2027-02-01"), D("2027-02-28"))]


def test_nothing_is_sent_after_the_round_ended():
    assert windows_for({"gefen": meeting_plan.spread(4)}, today="2027-03-01") == []


def test_meetings_beyond_the_plan_drop_no_request():
    card = {"gefen": meeting_plan.spread(4)}
    assert windows_for(card, meetings=[meeting("2026-09-10"), meeting("2026-11-10")]) == [(D("2026-12-01"), D("2026-12-31"))]


def test_a_missed_meeting_is_only_asked_when_the_manager_chose_to():
    card = {"gefen": meeting_plan.spread(4)}
    entry = meeting_plan.snapshot_part(card, "gefen", YEAR, D(START), D(END))
    assert entry["offer"] is False
    entry["carried"] = 1
    need = meeting_plan.part_need(entry)
    assert (need["carried"], need["required"]) == (1, 1)
    assert meeting_plan.part_need({**entry, "offer": True})["required"] == 2


def test_typed_in_number_is_spread_over_the_round():
    entry = {"planned_before": 0, "planned_in": 2, "offer": True, "manual": True, "source": "|"}
    w = windows_for(None, entry=entry)
    assert len(w) == 2 and w[0][0] == D(START) and w[-1][1] == D(END) and w[0][1] < w[1][0]


def test_card_changed_after_the_snapshot_spreads_evenly():
    card = {"gefen": meeting_plan.spread(4)}
    s, e = D(START), D(END)
    entry = {**meeting_plan.snapshot_part(card, "gefen", YEAR, s, e), "planned_in": 2}  # manager raised it
    w = meeting_plan.request_windows(card, entry, "gefen", YEAR, s, e, [], s)
    assert len(w) == 2


def test_split_evenly_covers_the_period_without_gaps():
    w = meeting_plan.split_evenly(D("2026-12-01"), D("2027-02-28"), 3)
    assert w[0][0] == D("2026-12-01") and w[-1][1] == D("2027-02-28")
    assert all(w[i][1].toordinal() + 1 == w[i + 1][0].toordinal() for i in range(2))


def test_task_send_expands_a_round_plan_condition_into_requests():
    from routers.tasks_router import _round_plan_requests
    card = {"gefen": meeting_plan.spread(4)}
    year_row = {"service_type": "gefen", "meeting_plan": card}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    rnd["school_plan"]["s1"]["gefen"]["carried"] = 1
    cond = {"type": "meeting", "meeting_service_type": "gefen", "round_plan": True,
            "date_segments": [{"date_from": START, "date_to": END}]}
    out = _round_plan_requests(rnd, [cond], school(), [], year_row, D(START))
    assert len(out) == 2
    assert all(c["round_plan_request"] and c["round_id"] == "r1" for c in out)
    assert out[0]["label_suffix"] == "דצמבר"
    assert out[1]["date_segments"] == [{"date_from": START, "date_to": END}]
    # A plain condition passes through; a school with no numbers gets nothing.
    plain = {"type": "meeting", "meeting_service_type": "current"}
    assert _round_plan_requests(rnd, [plain], school(), [], year_row, D(START)) == [plain]
    assert _round_plan_requests(make_round({}), [cond], school(), [], year_row, D(START)) == []


def test_task_progress_uses_the_schools_own_count():
    card = {"gefen": meeting_plan.spread(4)}
    year_row = {"service_type": "gefen", "meeting_plan": card}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    rnd["school_plan"]["s1"]["gefen"]["carried"] = 1
    cond = {"type": "meeting", "meeting_service_type": "gefen", "round_plan": True,
            "date_segments": [{"date_from": START, "date_to": END}]}
    c = meeting_rounds.with_round_plan(rnd, cond, school(), [], year_row)
    import task_logic
    assert task_logic._required_count_for_condition(c, school()) == 2
    # Not a round-plan condition / not a plan round → untouched.
    assert meeting_rounds.with_round_plan(rnd, {**cond, "round_plan": None}, school(), [], year_row) == {**cond, "round_plan": None}
    assert meeting_rounds.with_round_plan({**rnd, "plan_mode": None}, cond, school(), [], year_row) == cond


def test_remaining_need_closes_requests_once_the_school_has_enough(monkeypatch):
    import task_logic
    card = {"gefen": meeting_plan.spread(4)}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    rnd["school_plan"]["s1"]["gefen"]["carried"] = 1
    sch = school()
    state = {"meetings": []}
    monkeypatch.setattr(task_logic, "_fetch_schools_and_meetings", lambda *a, **k: (
        [sch], state["meetings"], {"s1": {"service_type": "gefen", "meeting_plan": card}}, {}, {}))
    assert meeting_rounds.remaining_need(None, rnd, "s1", "gefen")[0] == 2
    state["meetings"] = [meeting("2026-12-10", status="scheduled")]
    assert meeting_rounds.remaining_need(None, rnd, "s1", "gefen")[0] == 1
    state["meetings"] = [meeting("2026-12-10", status="scheduled", mid="a"), meeting("2027-01-10", mid="b")]
    left, latest = meeting_rounds.remaining_need(None, rnd, "s1", "gefen")
    assert left == 0 and latest["meeting_date"] == "2027-01-10"


def test_booking_page_keeps_a_round_plan_request_open_until_the_need_is_met(monkeypatch):
    from fake_supabase import FakeDb
    from routers import meeting_booking_router as mbr
    db = FakeDb({"meeting_rounds": [{**make_round({}), "org_id": "o"}]})
    token = {"id": "t1", "org_id": "o", "school_id": "s1"}
    rng = {"key": "r0", "service_type": "gefen", "round_plan_request": True, "round_id": "r1"}
    need = {"left": 1}
    monkeypatch.setattr(mbr.meeting_rounds, "remaining_need",
                        lambda _db, _r, _s, _t: (need["left"], {"meeting_date": "2027-01-10", "start_time": "10:00"}))
    assert mbr._range_blocking_meeting(db, token, rng) is None
    need["left"] = 0
    assert mbr._range_blocking_meeting(db, token, rng)["meeting_date"] == "2027-01-10"
    # Another org's round is never read.
    assert mbr._range_blocking_meeting(db, {**token, "org_id": "x"}, rng) is None


def test_six_year_separate_condition_is_not_split_by_month():
    from routers.tasks_router import _round_plan_requests
    card = {"gefen": meeting_plan.spread(4)}
    year_row = {"service_type": "gefen", "meeting_plan": card}
    six = {**school(stage="sheshshnati"), "principal_same_person": False}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    cond = {"type": "meeting", "meeting_service_type": "gefen", "round_plan": True, "stage_scope": "separate",
            "date_segments": [{"date_from": START, "date_to": END}]}
    assert _round_plan_requests(rnd, [cond], six, [], year_row, D(START)) == [cond]


def test_physical_request_without_field_days_in_its_month_uses_the_rest_of_the_round():
    from routers.tasks_router import _build_meeting_ranges, _round_plan_requests
    card = {"gefen": {"12": 1}}
    year_row = {"service_type": "gefen", "meeting_plan": card}
    sch = {**school(), "principal_name": "מנהלת", "principal_email": "p@example.com", "principal_phone": "050"}
    rnd = make_round({"s1": snapshot(card, ["gefen"])})
    cond = {"type": "meeting", "meeting_service_type": "gefen", "round_plan": True, "use_field_days": True,
            "meeting_type": "physical", "participant_roles": ["principal"], "advisor_mode": "default",
            "duration_mode": "manual", "duration_minutes": 60,
            "date_segments": [{"date_from": START, "date_to": END}]}
    reqs = _round_plan_requests(rnd, [cond], sch, [], year_row, D(START))
    assert len(reqs) == 1 and reqs[0]["label_suffix"] == "דצמבר"
    ranges = _build_meeting_ranges(sch, reqs, {"gefen": ["g"]}, {}, None, {"g": ["2027-01-12"]}, set(), None, None)
    assert ranges and len(ranges) == 1
    assert ranges[0]["segments"][0]["start_date"] == "2027-01-12"
    assert ranges[0]["label"].endswith("עד 28/02")
    assert ranges[0]["round_plan_request"] is True


# --- The round's own numbers per month (the "כמה פגישות" table by month) ---------------------

def test_round_months_are_the_months_the_round_touches():
    assert meeting_plan.round_months(YEAR, D("2026-12-10"), D("2027-01-31")) == ["12", "01"]
    assert meeting_plan.round_months(YEAR, D(START), D(END)) == ["12", "01", "02"]
    assert meeting_plan.months_in({"gefen": {"12": 1, "03": 1}}, "gefen", YEAR, D(START), D(END)) == {"12": 1}


def test_clean_round_months():
    s, e = D(START), D(END)
    assert meeting_plan.clean_round_months({"01": 2, "12": 0, "02": 99}, YEAR, s, e) == {"01": 2, "02": meeting_plan.MAX_PER_MONTH}
    assert meeting_plan.clean_round_months(None, YEAR, s, e) is None
    with pytest.raises(ValueError):
        meeting_plan.clean_round_months({"03": 1}, YEAR, s, e)


def test_a_month_changed_in_the_round_sends_its_own_window():
    card = {"gefen": {"12": 1}}
    entry = {**meeting_plan.snapshot_part(card, "gefen", YEAR, D(START), D(END)), "planned_in": 2, "months": {"01": 1, "02": 1}}
    assert windows_for(card, entry={**entry, "offer": False}) == [(D("2027-01-01"), D("2027-01-31")), (D("2027-02-01"), D("2027-02-28"))]


def test_months_of_a_school_with_no_plan():
    entry = {"planned_before": 0, "planned_in": 1, "offer": False, "manual": True, "source": "|", "months": {"02": 1}}
    assert windows_for(None, entry=entry) == [(D("2027-02-01"), D("2027-02-28"))]


def test_months_clip_to_a_round_that_starts_mid_month():
    s, e = D("2026-12-10"), D("2027-01-31")
    entry = {"planned_before": 0, "planned_in": 1, "offer": False, "manual": True, "source": "|", "months": {"12": 1}, "carried": 0}
    assert meeting_plan.request_windows(None, entry, "gefen", YEAR, s, e, [], s) == [(s, D("2026-12-31"))]


# --- In person per meeting (🏫 per month in the setup table) --------------------------------------

def _per_meeting_round(physical_by_part, months_by_part, carried=0, offer=False):
    plan = {}
    for part, months in months_by_part.items():
        plan[part] = {"planned_before": 0, "planned_in": sum(months.values()), "months": months, "offer": offer,
                      "manual": True, "source": "|", "carried": carried, "physical": physical_by_part.get(part, [])}
    return make_round({"s1": plan})


def test_windows_keep_their_month_also_when_moved_to_the_rest_of_the_round():
    entry = {"planned_before": 0, "planned_in": 2, "offer": True, "manual": True, "source": "|", "months": {"12": 1, "01": 1}, "carried": 1}
    tagged = meeting_plan.request_windows_tagged(None, entry, "gefen", YEAR, D(START), D(END), [], D("2027-01-05"))
    assert [(a.isoformat(), b.isoformat(), m) for a, b, m in tagged] == [
        ("2027-01-05", "2027-01-31", "01"), ("2027-01-05", "2027-02-28", "12"), ("2027-01-05", "2027-02-28", None)]


def test_marked_physical_rule():
    rnd = _per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1, "01": 1}, "current": {"12": 1}})
    assert meeting_rounds.marks_per_meeting(rnd, "s1")
    assert meeting_rounds.marked_physical(rnd, "s1", ["gefen"], "12")
    assert not meeting_rounds.marked_physical(rnd, "s1", ["gefen"], "01")
    assert not meeting_rounds.marked_physical(rnd, "s1", ["current"], "12")
    assert meeting_rounds.marked_physical(rnd, "s1", ["gefen", "current"], "12")  # combined: either part
    assert not meeting_rounds.marked_physical(rnd, "s1", ["gefen"], None)  # a whole-round request
    assert meeting_rounds.physical_parts(rnd, "s1") == {"gefen"}
    assert meeting_rounds.derived_physical_school_ids(rnd["school_plan"]) == ["s1"]
    # A round that marks whole schools is unchanged.
    old = {**make_round({"s1": snapshot({"gefen": {"12": 1}}, ["gefen"])}), "physical_school_ids": ["s1"]}
    assert not meeting_rounds.marks_per_meeting(old, "s1")
    assert meeting_rounds.marked_physical(old, "s1", ["gefen"], "01")
    assert meeting_rounds.derived_physical_school_ids(old["school_plan"]) is None
    assert meeting_rounds.physical_parts(old, "s1") is None


def test_one_task_sends_a_physical_december_and_a_remote_january():
    from routers.tasks_router import _build_meeting_ranges, _round_plan_requests
    sch = {**school(), "principal_name": "מנהלת", "principal_email": "p@example.com", "principal_phone": "050"}
    rnd = _per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1, "01": 1}})
    cond = {"type": "meeting", "meeting_service_type": "gefen", "round_plan": True, "meeting_type": "remote",
            "participant_roles": ["principal"], "advisor_mode": "default", "duration_mode": "manual", "duration_minutes": 60,
            "date_segments": [{"date_from": START, "date_to": END}]}
    reqs = _round_plan_requests(rnd, [cond], sch, [], {"service_type": "gefen"}, D(START))
    assert [(r["round_month"], r["meeting_type"], r["use_field_days"]) for r in reqs] == [("12", "physical", True), ("01", "remote", False)]
    ranges = _build_meeting_ranges(sch, reqs, {"gefen": ["g"]}, {}, None, {"g": ["2026-12-14"]}, set(), None, None)
    assert [(r["meeting_type"], r["round_month"]) for r in ranges] == [("physical", "12"), ("remote", "01")]
    assert ranges[0]["segments"][0]["start_date"] == "2026-12-14"


def test_round_law_follows_each_meetings_mark():
    import round_requests
    before = _per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1, "01": 1}})
    after = _per_meeting_round({"gefen": ["01"]}, {"gefen": {"12": 1, "01": 1}})
    dec = {"service_type": "gefen", "round_month": "12"}
    jan = {"service_type": "gefen", "round_month": "01"}
    assert round_requests.expected_location(before, "s1", ["g"], dec) == "physical"
    assert round_requests.expected_location(after, "s1", ["g"], dec) == "remote"
    assert round_requests.expected_location(after, "s1", ["g"], jan) == "physical"


def test_round_status_marks_only_the_part_with_an_in_person_month():
    sch = {**school(), "advisor_gefen": ["g"], "advisor_current": ["c"]}
    rnd = {**_per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1}, "current": {"12": 1}}), "physical_school_ids": ["s1"]}
    rnd["requirement"] = {"meeting_service_type": "by_service", "gefen_current_split": "separate", "count_per_school": 1}
    cond = meeting_rounds.round_condition(rnd)
    year_row = {"service_type": "gefen_current"}
    plan = meeting_rounds.plan_detail(rnd, cond, sch, [], year_row)
    row = meeting_rounds.school_status(cond, sch, [], year_row, set(), None, None, None, NOW, None, plan,
                                       True, None, set(), marked_parts=meeting_rounds.physical_parts(rnd, "s1"))
    assert {p["type"]: p["physical"] for p in row["parts"]} == {"gefen": True, "current": False}


def test_a_meeting_is_offered_only_its_assigned_field_days():
    from routers.tasks_router import _build_meeting_ranges, _round_plan_requests
    sch = {**school(), "principal_name": "מנהלת", "principal_email": "p@example.com", "principal_phone": "050"}
    rnd = _per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1}})
    rnd["school_plan"]["s1"]["gefen"]["field_days"] = {"12": ["2026-12-14"]}
    cond = {"type": "meeting", "meeting_service_type": "gefen", "round_plan": True, "meeting_type": "remote",
            "participant_roles": ["principal"], "advisor_mode": "default", "duration_mode": "manual", "duration_minutes": 60,
            "date_segments": [{"date_from": START, "date_to": END}]}
    reqs = _round_plan_requests(rnd, [cond], sch, [], {"service_type": "gefen"}, D(START))
    assert reqs[0]["field_day_dates"] == ["2026-12-14"]
    ranges = _build_meeting_ranges(sch, reqs, {"gefen": ["g"]}, {}, None, {"g": ["2026-12-07", "2026-12-14", "2027-01-11"]}, set(), None, None)
    assert [s["start_date"] for s in ranges[0]["segments"]] == ["2026-12-14"]
    # The assigned day isn't a field day (anymore): nothing is offered — never another day of the round.
    assert not _build_meeting_ranges(sch, reqs, {"gefen": ["g"]}, {}, None, {"g": ["2026-12-07", "2027-01-11"]}, set(), None, None)


def test_changing_the_assigned_days_drops_the_request():
    import round_requests
    before = _per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1}})
    before["school_plan"]["s1"]["gefen"]["field_days"] = {"12": ["2026-12-14"]}
    after = _per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1}})
    after["school_plan"]["s1"]["gefen"]["field_days"] = {"12": ["2026-12-21"]}
    before["school_ids"] = after["school_ids"] = ["s1"]
    rng = {"key": "a", "service_type": "gefen", "meeting_type": "physical", "round_month": "12", "advisor_ids": ["g"],
           "round_plan_request": True, "start_date": "2026-12-14", "end_date": "2026-12-14", "label": "a"}
    data = {"tasks": [{"id": "t", "status": "active", "success_criteria": {}}],
            "links": [{"id": "k", "task_id": "t", "school_id": "s1", "date_ranges": [rng], "booked_ranges": []}],
            "schools": {"s1": school()}, "meetings": {"s1": []}, "year": {"s1": {"service_type": "gefen"}},
            "requests": {}, "tokens": {}, "token_ids": {"k"}, "now": "2026-11-01T00:00:00+00:00", "round": before}
    whys = [x["why"] for c in round_requests.stale_requests(before, after, data) for x in c["ranges"]]
    assert "days" in whys
    assert not round_requests.stale_requests(before, before, data)


def test_field_day_hours_are_cleaned_and_cut_to_the_row():
    days = {"12": ["2026-12-14", "2026-12-21"]}
    row = {"12": {"2026-12-14": ["08:00", "12:00"]}}
    assert meeting_rounds.clean_field_day_hours(row, days) == row
    own = {"12": {"2026-12-14": ["07:00", "10:00"], "2026-12-21": ["13:00", "12:00"], "2026-12-28": ["08:00", "09:00"]}}
    # Cut to the row's hours; a start after its end and a day not in the list are dropped.
    assert meeting_rounds.clean_field_day_hours(own, days, row) == {"12": {"2026-12-14": ["08:00", "10:00"]}}
    assert meeting_rounds.clean_field_day_hours({"12": {"2026-12-14": ["8:00", "x"]}}, days) == {}


def test_a_field_day_with_hours_is_offered_only_in_them():
    from routers.tasks_router import _build_meeting_ranges, _round_plan_requests
    sch = {**school(), "principal_name": "מנהלת", "principal_email": "p@example.com", "principal_phone": "050"}
    rnd = _per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1}})
    entry = rnd["school_plan"]["s1"]["gefen"]
    entry["field_days"] = {"12": ["2026-12-14", "2026-12-21"]}
    entry["field_day_offer_hours"] = {"12": {"2026-12-14": ["08:00", "12:00"], "2026-12-21": ["12:00", "16:00"], "2026-12-28": ["08:00", "09:00"]}}
    entry["field_day_hours"] = {"12": {"2026-12-14": ["09:00", "11:00"]}}  # the school's own wins
    assert meeting_rounds.assigned_field_day_hours(rnd, "s1", ["gefen"], "12") == {
        "2026-12-14": ["09:00", "11:00"], "2026-12-21": ["12:00", "16:00"]}
    cond = {"type": "meeting", "meeting_service_type": "gefen", "round_plan": True, "meeting_type": "remote",
            "participant_roles": ["principal"], "advisor_mode": "default", "duration_mode": "manual", "duration_minutes": 60,
            "date_segments": [{"date_from": START, "date_to": END}]}
    reqs = _round_plan_requests(rnd, [cond], sch, [], {"service_type": "gefen"}, D(START))
    ranges = _build_meeting_ranges(sch, reqs, {"gefen": ["g"]}, {}, None, {"g": ["2026-12-14", "2026-12-21"]}, set(), None, None)
    assert [(s["start_date"], s.get("start_time"), s.get("end_time")) for s in ranges[0]["segments"]] == [
        ("2026-12-14", "09:00", "11:00"), ("2026-12-21", "12:00", "16:00")]
    from routers.meeting_booking_router import _day_hours
    assert _day_hours(ranges[0], "2026-12-14") == (540, 660)
    assert _day_hours(ranges[0], "2026-12-21") == (720, 960)
    # A link without hours (any older one): the whole working day.
    assert _day_hours({"segments": [{"start_date": "2026-12-14", "end_date": "2026-12-14"}]}, "2026-12-14") is None


def test_changing_a_days_hours_drops_the_request():
    import round_requests
    before = _per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1}})
    after = _per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1}})
    for rnd, hours in ((before, ["08:00", "12:00"]), (after, ["12:00", "16:00"])):
        rnd["school_plan"]["s1"]["gefen"]["field_days"] = {"12": ["2026-12-14"]}
        rnd["school_plan"]["s1"]["gefen"]["field_day_offer_hours"] = {"12": {"2026-12-14": hours}}
        rnd["school_ids"] = ["s1"]
    rng = {"key": "a", "service_type": "gefen", "meeting_type": "physical", "round_month": "12", "advisor_ids": ["g"],
           "round_plan_request": True, "start_date": "2026-12-14", "end_date": "2026-12-14", "label": "a"}
    data = {"tasks": [{"id": "t", "status": "active", "success_criteria": {}}],
            "links": [{"id": "k", "task_id": "t", "school_id": "s1", "date_ranges": [rng], "booked_ranges": []}],
            "schools": {"s1": school()}, "meetings": {"s1": []}, "year": {"s1": {"service_type": "gefen"}},
            "requests": {}, "tokens": {}, "token_ids": {"k"}, "now": "2026-11-01T00:00:00+00:00", "round": before}
    whys = [x["why"] for c in round_requests.stale_requests(before, after, data) for x in c["ranges"]]
    assert "days" in whys


def test_a_link_that_already_offers_the_new_days_is_not_dropped():
    # A field day deleted from the board left the link (field_day_links) before the round was saved:
    # the round's days changed, but the link offers exactly them — the request still fits.
    import round_requests
    before = _per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1}})
    after = _per_meeting_round({"gefen": ["12"]}, {"gefen": {"12": 1}})
    before["school_plan"]["s1"]["gefen"]["field_days"] = {"12": ["2026-12-14", "2026-12-21"]}
    after["school_plan"]["s1"]["gefen"]["field_days"] = {"12": ["2026-12-14"]}
    before["school_ids"] = after["school_ids"] = ["s1"]
    rng = {"key": "a", "service_type": "gefen", "meeting_type": "physical", "round_month": "12", "advisor_ids": ["g"],
           "round_plan_request": True, "start_date": "2026-12-14", "end_date": "2026-12-14", "label": "a",
           "segments": [{"start_date": "2026-12-14", "end_date": "2026-12-14"}]}
    data = {"tasks": [{"id": "t", "status": "active", "success_criteria": {}}],
            "links": [{"id": "k", "task_id": "t", "school_id": "s1", "date_ranges": [rng], "booked_ranges": []}],
            "schools": {"s1": school()}, "meetings": {"s1": []}, "year": {"s1": {"service_type": "gefen"}},
            "requests": {}, "tokens": {}, "token_ids": {"k"}, "now": "2026-11-01T00:00:00+00:00", "round": before}
    assert not round_requests.stale_requests(before, after, data)
    # The link still offering the removed day → it goes.
    rng["segments"].append({"start_date": "2026-12-21", "end_date": "2026-12-21"})
    assert [x["why"] for c in round_requests.stale_requests(before, after, data) for x in c["ranges"]] == ["days"]


# --- 5ג: how many of a month's meetings are in person ------------------------------------------

def _counted_round(k=1, n=3, month="12"):
    rnd = _per_meeting_round({"gefen": [month]}, {"gefen": {month: n}})
    if k is not None:
        rnd["school_plan"]["s1"]["gefen"]["physical_counts"] = {month: k}
    return rnd


def _plan_cond():
    return {"type": "meeting", "meeting_service_type": "gefen", "round_plan": True, "count_any_meeting_type": True, "meeting_type": "remote",
            "participant_roles": ["principal"], "advisor_mode": "default", "duration_mode": "manual", "duration_minutes": 60,
            "date_segments": [{"date_from": START, "date_to": END}]}


def test_physical_count_rule():
    assert meeting_rounds.physical_count(_counted_round(1, 3), "s1", ["gefen"], "12") == 1
    assert meeting_rounds.physical_count(_counted_round(5, 3), "s1", ["gefen"], "12") == 3  # never above the month's meetings
    assert meeting_rounds.physical_count(_counted_round(None, 3), "s1", ["gefen"], "12") is None  # 🏫 without a count = all
    assert meeting_rounds.physical_count(_counted_round(1, 3), "s1", ["gefen"], "01") == 0
    assert meeting_rounds.physical_split(_counted_round(2, 3), "s1", ["gefen"], "12", 3, booked_physical=1) == 1
    assert meeting_rounds.physical_split(_counted_round(None, 3), "s1", ["gefen"], "12", 2) == 2


def test_one_of_three_december_meetings_is_sent_in_person():
    from routers.tasks_router import _round_plan_requests
    sch = {**school(), "principal_name": "מנהלת", "principal_email": "p@example.com", "principal_phone": "050"}
    reqs = _round_plan_requests(_counted_round(1, 3), [_plan_cond()], sch, [], {"service_type": "gefen"}, D(START))
    assert [r["meeting_type"] for r in reqs] == ["physical", "remote", "remote"]
    # A round from before the count (🏫 = every meeting of the month) is unchanged.
    reqs = _round_plan_requests(_counted_round(None, 3), [_plan_cond()], sch, [], {"service_type": "gefen"}, D(START))
    assert [r["meeting_type"] for r in reqs] == ["physical"] * 3


def test_an_in_person_meeting_already_booked_leaves_remote_requests():
    from routers.tasks_router import _round_plan_requests
    sch = {**school(), "principal_name": "מנהלת", "principal_email": "p@example.com", "principal_phone": "050"}
    held = {**meeting("2026-12-10", status="scheduled"), "meeting_type": "physical"}
    reqs = _round_plan_requests(_counted_round(1, 3), [_plan_cond()], sch, [held], {"service_type": "gefen"}, D(START))
    assert [r["meeting_type"] for r in reqs] == ["remote", "remote"]


def test_the_rounds_own_advisor_and_length_survive_a_round_marking_each_meeting():
    from routers.tasks_router import _round_plan_requests
    sch = {**school(), "principal_name": "מנהלת", "principal_email": "p@example.com", "principal_phone": "050"}
    rnd = _counted_round(1, 1)
    rnd["school_plan"]["s1"]["gefen"].update({"advisor_swap": {"g": "x"}, "lengths": {"12": 45}})
    req = _round_plan_requests(rnd, [_plan_cond()], sch, [], {"service_type": "gefen"}, D(START))[0]
    assert req["advisor_swap"] == {"g": "x"} and req["duration_minutes"] == 45 and req["meeting_type"] == "physical"


def _links_data(rnd, ranges):
    rnd["school_ids"] = ["s1"]
    return {"tasks": [{"id": "t", "status": "active", "success_criteria": {}}],
            "links": [{"id": "k", "task_id": "t", "school_id": "s1", "date_ranges": ranges, "booked_ranges": []}],
            "schools": {"s1": school()}, "meetings": {"s1": []}, "year": {"s1": {"service_type": "gefen"}},
            "requests": {}, "tokens": {}, "token_ids": {"k"}, "now": "2026-11-01T00:00:00+00:00", "round": rnd}


def _rng(key, kind, start):
    return {"key": key, "service_type": "gefen", "meeting_type": kind, "round_month": "12", "advisor_ids": ["g"],
            "round_plan_request": True, "start_date": start, "end_date": "2026-12-31", "label": key}


def test_changing_the_count_drops_only_the_extra_request():
    import round_requests
    before, after = _counted_round(1, 3), _counted_round(2, 3)
    after["school_ids"] = ["s1"]
    ranges = [_rng("a", "physical", "2026-12-01"), _rng("b", "remote", "2026-12-01"), _rng("c", "remote", "2026-12-02")]
    data = _links_data(before, ranges)
    dropped = [(x["key"], x["why"]) for c in round_requests.stale_requests(before, after, data) for x in c["ranges"]]
    assert dropped == [("c", "location")]  # one remote too many — the latest
    assert not round_requests.stale_requests(before, before, data)
    # Back to fewer in person: the extra physical one goes.
    dropped = [x["key"] for c in round_requests.stale_requests(after, before, _links_data(after, [
        _rng("a", "physical", "2026-12-01"), _rng("b", "physical", "2026-12-02"), _rng("c", "remote", "2026-12-01")])) for x in c["ranges"]]
    assert dropped == ["b"]


def test_board_and_capacity_count_only_the_in_person_ones():
    import round_capacity_sim
    entry = {"months": {"12": 3, "01": 1}, "physical": ["12"], "physical_counts": {"12": 2}}
    assert meeting_rounds.part_physical_count(entry, "12") == 2
    entry["months"] = {"12": 1, "01": 3}  # "מה אם" moved meetings out of December
    round_capacity_sim._tidy(entry)
    assert entry["physical_counts"] == {"12": 1}


def test_a_school_joining_a_counted_round_gets_one_in_person_meeting_per_card_month(monkeypatch):
    from routers import rounds_router
    card = {"gefen": {"12": 3}, "physical": {"gefen": ["12"]}}
    sch = school()
    monkeypatch.setattr(rounds_router, "_plan_inputs", lambda *a: ([sch], {"s1": []}, {"s1": {"service_type": "gefen", "meeting_plan": card}}, {}))
    monkeypatch.setattr(rounds_router, "_check_meetings", lambda *a: {})
    monkeypatch.setattr(rounds_router, "_school_parts", lambda *a: ["gefen"])
    monkeypatch.setattr(rounds_router, "get_admin_client", lambda: None)
    rnd = make_round({})
    plan, _missing = rounds_router._build_school_plan("o", rnd, ["s1"], None, None, False, default_physical=True)
    assert plan["s1"]["gefen"]["physical"] == ["12"] and plan["s1"]["gefen"]["physical_counts"] == {"12": 1}


# --- A combined גפן+שוטף meeting: what both parts have is combined, the rest is its own (2026-12-09) ---

def _combined_round(card, sch_plan=None):
    rnd = make_round(sch_plan or {"s1": snapshot(card, ["gefen", "current"], offer=False)})
    rnd["requirement"]["gefen_current_same_split"] = "combined"
    for e in rnd["school_plan"]["s1"].values():
        e["carried"] = 0
    return rnd


def _combined_cond():
    return {"type": "meeting", "meeting_service_type": "by_service", "round_plan": True, "gefen_current_split": "separate",
            "gefen_current_same_split": "combined", "participant_roles": ["principal"], "advisor_mode": "default",
            "duration_mode": "default", "date_segments": [{"date_from": START, "date_to": END}]}


def test_split_months_rule():
    assert meeting_plan.split_months({"12": 1, "01": 1}, {"12": 1}) == ({"12": 1}, {"01": 1}, {})
    assert meeting_plan.split_months({"01": 1}, {"01": 2}) == ({"01": 1}, {}, {"01": 1})
    assert meeting_plan.split_months({"12": 2}, {"12": 2}) == ({"12": 2}, {}, {})


def test_a_month_with_only_gefen_asks_a_gefen_meeting_not_a_combined_one():
    import task_logic
    from routers.tasks_router import _round_plan_requests, _school_meeting_conditions
    card = {"gefen": {"12": 1, "01": 1, "02": 1}, "current": {"12": 1, "02": 1}}
    year_row = {"service_type": "gefen_current", "meeting_plan": card}
    rnd = _combined_round(card)
    sch = {**school(same=True), "principal_name": "מנהלת", "principal_email": "p@example.com", "principal_phone": "050"}
    # The round: 2 combined + 1 גפן alone.
    r = row(rnd, sch, year_row)
    assert sorted((p["type"], p["required"]) for p in r["parts"]) == [("gefen", 1), ("gefen_current", 2)]
    assert r["required_count"] == 3
    # The send: the same three requests, each in its own month.
    conds = _school_meeting_conditions([_combined_cond()], {"gefen": ["g"], "current": ["g"]}, "gefen_current", "s1")
    conds = task_logic.apply_combined_split([meeting_rounds.with_round_plan(rnd, c, sch, [], year_row) for c in conds])
    reqs = _round_plan_requests(rnd, conds, sch, [], year_row, D(START))
    assert sorted((q["meeting_service_type"], q["round_month"]) for q in reqs) == [
        ("gefen", "01"), ("gefen_current", "02"), ("gefen_current", "12")]
    assert all("also_matches_types" not in q for q in reqs)


def test_gefen_one_current_two_is_one_combined_plus_one_current():
    card = {"gefen": {"01": 1}, "current": {"01": 2}}
    year_row = {"service_type": "gefen_current", "meeting_plan": card}
    rnd = _combined_round(card)
    r = row(rnd, school(same=True), year_row)
    assert sorted((p["type"], p["required"]) for p in r["parts"]) == [("current", 1), ("gefen_current", 1)]
    # A combined meeting booked never counts again for the שוטף one.
    r = row(rnd, school(same=True), year_row, [meeting("2027-01-10", "gefen_current", "scheduled"),
                                               meeting("2027-01-12", "gefen_current", "scheduled")])
    assert {p["type"]: p["booked"] for p in r["parts"]} == {"gefen_current": 1, "current": 0}
    r = row(rnd, school(same=True), year_row, [meeting("2027-01-10", "gefen_current", "scheduled"),
                                               meeting("2027-01-12", "current", "scheduled")])
    assert r["status"] == "booked"


def test_equal_numbers_stay_one_combined_meeting_as_before():
    card = {"gefen": {"12": 1, "01": 1}, "current": {"12": 1, "01": 1}}
    year_row = {"service_type": "gefen_current", "meeting_plan": card}
    r = row(_combined_round(card), school(same=True), year_row)
    assert [(p["type"], p["required"]) for p in r["parts"]] == [("gefen_current", 2)]


def test_separate_meetings_are_not_split():
    card = {"gefen": {"12": 1, "01": 1}, "current": {"12": 1}}
    year_row = {"service_type": "gefen_current", "meeting_plan": card}
    rnd = _combined_round(card)
    r = row(rnd, school(same=False), year_row)  # different advisors + split "separate"
    assert sorted((p["type"], p["required"]) for p in r["parts"]) == [("current", 1), ("gefen", 2)]


def test_board_and_capacity_see_one_combined_meeting():
    from routers import rounds_router
    parts = [{"part": "gefen", "advisor_ids": ["g"], "combined": True}, {"part": "current", "advisor_ids": ["g"], "combined": True}]
    meetings = {"s1": {"gefen": {"months": {"12": 1, "01": 1}, "physical": ["12"], "field_days": {"12": ["2026-12-14"]}},
                       "current": {"months": {"12": 1}, "physical": ["12"], "field_days": {"12": ["2026-12-21"]}}}}
    units = rounds_router._meeting_units("s1", parts, meetings)
    assert [(u["part"], u["entry"]["months"]) for u in units] == [("gefen_current", {"12": 1}), ("gefen", {"01": 1})]
    assert units[0]["entry"]["field_days"] == {"12": ["2026-12-14", "2026-12-21"]}  # as the send reads them
    # Not combined → one unit per part, as before.
    plain = [{"part": "gefen", "advisor_ids": ["g"]}, {"part": "current", "advisor_ids": ["c"]}]
    assert [u["part"] for u in rounds_router._meeting_units("s1", plain, meetings)] == ["gefen", "current"]


def test_what_if_changes_both_parts_of_a_combined_meeting():
    import round_capacity_sim
    plan = {"s1": {"gefen": {"months": {"12": 1}}, "current": {"months": {"12": 1}}}}
    _sim, meetings, kept, _aff, rejected = round_capacity_sim.clean(
        [{"kind": "move_advisor", "school_id": "s1", "part": "gefen_current", "to_advisor_id": "x"}],
        plan=plan, months=["12"], start=START, end=END, advisor_id="g", org_advisor_ids={"g", "x"},
        line_month="12", line_parts=[("s1", "gefen_current")])
    assert not rejected and kept
    assert meetings["s1"]["gefen"]["advisor_swap"] == {"g": "x"} == meetings["s1"]["current"]["advisor_swap"]


def test_one_of_two_in_person_is_one_not_one_of_each():
    # גפן 1 + שוטף 2 in January = one combined + one שוטף; 🏫 "1 of 2" → only the combined one in person.
    eg = {"months": {"01": 1}, "physical": ["01"], "physical_counts": {"01": 1}}
    ec = {"months": {"01": 2}, "physical": ["01"], "physical_counts": {"01": 1}}
    units = {"gefen_current": {"01": 1}, "gefen": {}, "current": {"01": 1}}
    out = meeting_plan.split_physical(eg, ec, units)
    assert out["gefen_current"]["physical_counts"] == {"01": 1} and out["current"]["physical"] == []
    ec["physical_counts"] = {"01": 2}
    out = meeting_plan.split_physical(eg, ec, units)
    assert out["current"]["physical_counts"] == {"01": 1}
    ec.pop("physical_counts")  # 🏫 without a count = all of them
    assert meeting_plan.split_physical(eg, ec, units)["current"]["physical_counts"] == {"01": 1}


def test_send_puts_only_the_combined_meeting_in_person():
    import task_logic
    from routers.tasks_router import _round_plan_requests, _school_meeting_conditions
    card = {"gefen": {"01": 1}, "current": {"01": 2}}
    year_row = {"service_type": "gefen_current", "meeting_plan": card}
    rnd = _combined_round(card)
    for e in rnd["school_plan"]["s1"].values():
        e.update({"months": dict(card["gefen"] if e is rnd["school_plan"]["s1"]["gefen"] else card["current"]),
                  "physical": ["01"], "physical_counts": {"01": 1}})
    sch = {**school(same=True), "principal_name": "מנהלת", "principal_email": "p@example.com", "principal_phone": "050"}
    conds = _school_meeting_conditions([_combined_cond()], {"gefen": ["g"], "current": ["g"]}, "gefen_current", "s1")
    conds = task_logic.apply_combined_split([meeting_rounds.with_round_plan(rnd, c, sch, [], year_row) for c in conds])
    reqs = _round_plan_requests(rnd, conds, sch, [], year_row, D(START))
    assert sorted((q["meeting_service_type"], q["meeting_type"]) for q in reqs) == [("current", "remote"), ("gefen_current", "physical")]


# --- "רק לפי תוכנית העבודה" (meeting_rules {plan_only}, 2026-12-09) ------------------------------

def test_plan_only_rule_normalizes_and_wins_over_the_schools_rule():
    import meeting_rules
    r = meeting_rules.normalize_round_rules({"plan_only": True})
    assert r == {"plan_only": True, "rule": None, "override": True}
    school_rule = {**meeting_rules.LEGACY_RULE, "count_by": "min", "min_minutes": 40, "show_past": True}
    assert meeting_rules.rule_for(r, school_rule) is meeting_rules.PLAN_ONLY_RULE
    assert meeting_rules.auto_decisions([meeting("2026-12-02", status="scheduled")], r, "2026-12-10") == {}


def test_plan_only_ignores_what_happened_before_the_round():
    import meeting_rules
    r = meeting_rules.normalize_round_rules({"plan_only": True})
    rule = meeting_rules.rule_for(r, None)
    for held in ([], [meeting(f"2026-09-{d:02d}") for d in range(1, 10)]):
        s = meeting_rules.held_stats(held, rule, 3, 60, "2026-12-01")
        assert (s["gap"], s["surplus"], s["questions"]) == (0, 0, [])


def test_plan_only_counts_any_meeting_inside_the_round():
    import meeting_rules
    short = {**meeting("2026-12-10", status="scheduled"), "start_time": "10:00", "end_time": "10:10"}
    counting = meeting_rounds.round_counting({"meeting_rules": meeting_rules.normalize_round_rules({"plan_only": True})})
    assert meeting_rules.counts_in_round(short, counting)


def test_plan_only_round_doesnt_take_the_orgs_rule(monkeypatch):
    from routers import rounds_router
    monkeypatch.setattr(rounds_router, "_org_rule", lambda db, org: {"count_by": "min"})
    assert rounds_router._round_rules(None, "o", {"plan_only": True})["plan_only"] is True
