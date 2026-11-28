"""אילו פגישות המערכת סופרת מול תוכנית העבודה (meeting_rules.py): the org / school / round levels, the
check before a round is created, and the automatic counting afterwards. Fully offline."""
import sys
from datetime import date
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_plan  # noqa: E402
import meeting_rounds  # noqa: E402
import meeting_rules  # noqa: E402
import task_logic  # noqa: E402

YEAR = "תשפ\"ז"
TODAY = "2027-01-10"
NOW = "2027-01-10T08:00:00+00:00"
SCHOOL = {"id": "s1", "name": "אלון", "stage": "yesodi", "advisor_gefen": ["g"], "advisor_current": ["c"],
          "advisor_district": [], "advisor_gefen_current_same": False}
SKIP = {s: "skip" for s in meeting_rules.PAST_STATUSES}


def rule(**k):
    past = {**SKIP, **k.pop("past", {})}
    return meeting_rules.normalize_rule({"count_by": "min", "min_minutes": 20, "length_by": "actual", "past_status": past,
                                         "show_past": True, **k})


def mtg(day="2027-01-03", planned=60, actual=0, status="completed", mid="m1", token=None, service="gefen", school_rule=None, card=None):
    return {"id": mid, "school_id": "s1", "meeting_date": day, "meeting_service_type": service, "status": status,
            "stage_scope": None, "meeting_type": "remote", "booking_token_id": token, "plan_rule": school_rule,
            "start_time": "10:00", "end_time": f"{10 + planned // 60:02d}:{planned % 60:02d}" if planned else None,
            "calls_duration_seconds": actual * 60, "offline_work_entries": None, "card_minutes": {"gefen": card}}


def rnd(r=None, override=False, decisions=None):
    return {"id": "r1", "org_id": "o", "academic_year": YEAR, "start_date": "2027-01-01", "end_date": "2027-01-31",
            "requirement": {"meeting_service_type": "gefen", "count_per_school": 1},
            "meeting_rules": {"rule": r, "override": override} if r else None, "counted_meetings": decisions, "school_ids": ["s1"]}


def row(round_, meetings):
    return meeting_rounds.school_status(meeting_rounds.round_condition(round_), SCHOOL, meetings, {"service_type": "gefen"},
                                        set(), None, None, None, NOW)


def held(r, meetings, planned, duration=90, decisions=None):
    return meeting_rules.held_stats(meetings, r, planned, duration, TODAY, decisions)


# --- after creation: automatic, no questions

def test_a_five_minute_call_does_not_close_the_request():
    m = mtg(planned=5, actual=5)
    assert row(rnd(rule()), [m])["status"] == "untouched"
    assert row(rnd(rule()), [m])["uncounted_meetings"][0]["id"] == "m1"
    assert ("gefen", None) in meeting_rounds.needed_keys(rnd(rule()), SCHOOL, [m], {"service_type": "gefen"}, set())


def test_rounds_without_rules_count_everything_as_before():
    assert row(rnd(), [mtg(planned=5, actual=5)])["status"] == "done"


def test_after_creation_nobody_is_asked_anything():
    r = row(rnd(rule()), [mtg(planned=60, actual=12)])
    assert (r["status"], r["problem"]) == ("done", None)  # planned long enough
    assert row(rnd(rule()), [mtg(planned=10, actual=40)])["status"] == "done"  # really was long
    past_unmarked = mtg(status="scheduled")
    assert row(rnd(rule(past={"scheduled": "ask"})), [past_unmarked])["status"] == "booked"


def test_a_meeting_booked_through_a_link_always_fills_its_request():
    assert row(rnd(rule()), [mtg(planned=10, actual=3, token="t")])["status"] == "done"


def test_the_managers_answers_hold_and_not_held_ends_when_marked_completed():
    assert row(rnd(rule(), decisions={"m1": True}), [mtg(planned=5)])["status"] == "done"
    assert row(rnd(rule(), decisions={"m1": False}), [mtg(planned=60)])["status"] == "untouched"
    d = {"m1": "not_held"}
    assert row(rnd(rule(), decisions=d), [mtg(status="scheduled", token="t")])["status"] == "untouched"
    assert row(rnd(rule(), decisions=d), [mtg(status="completed")])["status"] == "done"


def test_the_school_rule_wins_over_the_org_rule_unless_the_round_overrides():
    m = mtg(planned=5, actual=5, school_rule=rule(count_by="all"))
    assert row(rnd(rule()), [m])["status"] == "done"
    assert row(rnd(rule(), override=True), [m])["status"] == "untouched"


def test_planned_or_actual_length():
    m = mtg(planned=60, actual=12)
    assert meeting_rules.length_verdict(m, rule(length_by="planned")) == "counted"
    assert meeting_rules.length_verdict(m, rule(length_by="actual")) == "ask"
    assert meeting_rules.length_verdict(mtg(planned=10, actual=40), rule(length_by="planned")) == "short"
    assert meeting_rules.length_verdict(mtg(planned=60), rule()) == "counted"  # not measured: as planned


def test_total_time_in_a_round_needs_a_full_meeting():
    r = rule(count_by="time", long_meeting="cap")
    assert row(rnd(r), [mtg(planned=5, card=90)])["status"] == "untouched"
    assert row(rnd(r), [mtg(planned=90, card=90)])["status"] == "done"
    assert row(rnd(r), [mtg(planned=5)])["status"] == "done"  # no length on the card: nothing to check


def test_task_of_the_round_agrees_with_it():
    ctx = {"round": rnd(rule()), "token_ids": set(), "members": {"s1"}}
    m = mtg(planned=5, actual=5)
    cond = meeting_rounds.apply_round_rule(meeting_rounds.school_rule(ctx, {}, SCHOOL, [m], {"service_type": "gefen"}), {
        "type": "meeting", "meeting_service_type": "gefen", "date_segments": [{"date_from": "2027-01-01", "date_to": "2027-01-31"}]})
    assert task_logic._fulfilled_count_for_meeting_condition(cond, [m], set(), SCHOOL) == 0


def test_booking_page_ignores_a_meeting_the_round_does_not_count(monkeypatch):
    from routers import meeting_booking_router as mbr
    seen = {}
    monkeypatch.setattr(mbr, "_additional_meeting_ids", lambda *a: frozenset())
    monkeypatch.setattr(mbr, "_find_existing_meeting_any_segment", lambda *a, **k: seen.update(k) or None)
    token = {"id": "t", "school_id": "s1", "_round_rule": {"meetings": [mtg(planned=5, actual=5), mtg(mid="ok")],
                                                          "counting": meeting_rounds.round_counting(rnd(rule()))}}
    mbr._range_existing_meeting(None, token, {"key": "k", "service_type": "gefen", "start_date": "a", "end_date": "b"})
    assert seen["excluded_ids"] == frozenset({"m1"})


# --- the check before creation

@pytest.mark.parametrize("status", meeting_rules.PAST_STATUSES)
def test_each_status_has_its_own_answer_whatever_the_other_answers(status):
    m = mtg(status=status)
    for extra in ({"count_by": "all"}, {}, {"show_past": False}):
        assert meeting_rules.check(m, rule(past={status: "count"}, **extra), TODAY) == "counted"
        assert meeting_rules.check(m, rule(past={status: "skip"}, **extra), TODAY) == "skip"
        assert meeting_rules.check(m, rule(past={status: "ask"}, **extra), TODAY) == "ask_status"


def test_future_meeting_counts_and_a_future_cancelled_one_never_does():
    r = rule(past={"cancelled": "count"})
    assert meeting_rules.check(mtg(day="2027-01-20", status="scheduled"), r, TODAY) == "counted"
    assert meeting_rules.check(mtg(day="2027-01-20", status="cancelled"), r, TODAY) == "skip"


def test_status_is_checked_before_the_link_and_the_length():
    assert meeting_rules.check(mtg(status="scheduled", token="t"), rule(past={"scheduled": "ask"}), TODAY) == "ask_status"
    assert meeting_rules.check(mtg(planned=5, status="scheduled"), rule(past={"scheduled": "count"}), TODAY) == "short"
    assert meeting_rules.check(mtg(planned=5, token="t"), rule(), TODAY) == "counted"


def test_gap_surplus_and_questions():
    five = [mtg(mid="a"), mtg(mid="b")] + [mtg(mid=x, planned=5, actual=5) for x in "cde"]
    h = held(rule(), five, 3)
    assert (h["recorded"], h["counted"], h["not_counted_short"], h["gap"], h["surplus"]) == (5, 2, 3, 1, 0)
    h = held(rule(), [mtg(planned=60, actual=12)], 1)
    assert (h["counted"], h["gap"], h["questions"][0]["reason"]) == (0, 1, "length")
    assert held(rule(), [mtg(planned=60, actual=12)], 1, decisions={"m1": True})["gap"] == 0


def test_without_a_plan_on_the_card_nothing_is_beyond_or_missing():
    h = held(rule(), [mtg(), mtg(mid="b")], None)
    assert (h["counted"], h["gap"], h["surplus"]) == (2, 0, 0)


def test_not_showing_the_past_shows_no_gap_and_asks_nothing_about_it():
    h = held(rule(show_past=False), [mtg(planned=60, actual=12)], 3)
    assert (h["gap"], h["surplus"], h["questions"]) == (0, 0, [])


def test_total_time_three_hours_and_five_minutes_are_two_meetings():
    two = [mtg(mid="a", actual=180), mtg(mid="b", actual=5)]
    h = held(rule(count_by="time", long_meeting="cap"), two, 2)
    assert (h["counted"], h["questions"]) == (2, [])


def test_one_long_meeting_is_each_orgs_choice():
    one = [mtg(actual=180)]
    assert held(rule(count_by="time", long_meeting="cap"), one, 2)["counted"] == 1
    assert held(rule(count_by="time", long_meeting="time"), one, 2)["counted"] == 2


def test_creation_fixes_past_meetings_nobody_marked():
    r = {"rule": rule(), "override": False}
    past, future, done = mtg(status="scheduled"), mtg(day="2027-01-20", status="scheduled", mid="f"), mtg(mid="d")
    assert meeting_rules.auto_decisions([past, future, done], r, TODAY) == {"m1": "not_held"}
    assert meeting_rules.auto_decisions([past], r, TODAY, {"m1": True}) == {}
    assert meeting_rules.auto_decisions([past], {"rule": rule(past={"scheduled": "ask"})}, TODAY) == {}
    assert meeting_rules.auto_decisions([past], None, TODAY) == {}


def test_part_minimum_and_combined_meeting_uses_the_lower():
    r = rule(min_minutes=30, min_by_part={"current": 10})
    assert meeting_rules.minimum(r, mtg(service="gefen")) == 30
    assert meeting_rules.minimum(r, mtg(service="gefen_current")) == 10


def test_plan_keeps_the_school_rule_even_without_months():
    plan = meeting_plan.normalize_plan({"rules": rule(min_minutes=15)})
    assert plan["rules"]["min_minutes"] == 15 and meeting_plan.type_total(plan, "gefen") == 0


GOOD = {"count_by": "min", "min_minutes": 20, "length_by": "actual", "past_status": SKIP, "show_past": True}


@pytest.mark.parametrize("bad", [
    [1], "x", {}, {"count_by": None}, {"count_by": "?"}, {"min_minutes": 0}, {"min_minutes": -1}, {"min_minutes": 9999},
    {"min_minutes": True}, {"length_by": None}, {"count_by": "time"}, {"past_status": {}}, {"past_status": {**SKIP, "x": "skip"}},
    {"past_status": {**SKIP, "cancelled": "?"}}, {"show_past": None}, {"min_by_part": {"x": 1}}])
def test_malformed_or_unanswered_rules_are_rejected(bad):
    if bad == {}:
        assert meeting_rules.normalize_rule({}) is None
        return
    with pytest.raises((ValueError, TypeError)):
        meeting_rules.normalize_rule({**GOOD, **bad} if isinstance(bad, dict) else bad)


def test_a_stored_rule_of_the_old_shape_is_no_rule():
    assert meeting_rules.clean_or_none({"statuses": ["completed"], "min_minutes": 20, "compare": "plan"}) is None


def test_held_before_uses_the_card_length_of_the_part():
    h = meeting_plan.held_before([mtg(day="2026-11-03", actual=180), mtg(day="2026-11-04", mid="x", actual=5)], "gefen", YEAR,
                                 date(2027, 1, 1), 2, {"rule": rule(count_by="time", long_meeting="cap"), "override": False},
                                 {"meeting_duration_gefen": 90}, TODAY)
    assert (h["counted"], h["gap"]) == (2, 0)


def test_each_meeting_not_counted_says_why():
    """"פגישות השנה" in the round setup shows why a meeting before the round wasn't counted."""
    short = mtg(planned=10, actual=10, mid="short")
    cancelled = mtg(status="cancelled_reviewed", mid="cancelled")
    refused = mtg(planned=60, mid="refused")
    h = held(rule(), [short, cancelled, refused, mtg(mid="ok")], planned=4, decisions={"refused": False})
    assert h["counted_ids"] == ["ok"]
    assert h["not_counted_reasons"] == {
        "short": {"kind": "short", "need": 20, "minutes": 10, "length_by": "actual"},
        "cancelled": {"kind": "status", "status": "cancelled_reviewed"},
        "refused": {"kind": "decided"},
    }
