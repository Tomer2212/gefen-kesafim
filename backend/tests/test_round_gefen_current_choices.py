"""גפן+שוטף in a round (stage 5ב): one choice for schools whose גפן and שוטף advisors differ, one for
those with the same advisor, and "התאמה אישית" per school (task_logic.expand_meeting_condition).
Fully offline."""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_rounds  # noqa: E402
import task_logic  # noqa: E402
from routers import tasks_router  # noqa: E402

BASE = {"type": "meeting", "meeting_service_type": task_logic.BY_SERVICE, "gefen_current_split": "combined"}


def types(cond, same, card_separate=False, sid="s1"):
    return [c["meeting_service_type"] for c in task_logic.expand_meeting_condition(cond, "gefen_current", same, card_separate, sid)]


@pytest.mark.parametrize("same,cond_extra,card_sep,expected", [
    # Nothing new set: exactly as before.
    (True, {}, False, ["gefen_current"]),
    (True, {}, True, ["gefen", "current"]),
    (False, {}, False, ["gefen_current"]),
    (False, {"gefen_current_split": "separate"}, False, ["gefen", "current"]),
    # The new same-advisor default.
    (True, {"gefen_current_same_split": "separate"}, False, ["gefen", "current"]),
    (False, {"gefen_current_same_split": "separate"}, False, ["gefen_current"]),  # not for different advisors
    # The school's own choice wins over everything, the card's flag too.
    (True, {"gefen_current_split_by_school": {"s1": "combined"}}, True, ["gefen_current"]),
    (True, {"gefen_current_split_by_school": {"s1": "separate"}}, False, ["gefen", "current"]),
    (False, {"gefen_current_split_by_school": {"s1": "separate"}}, False, ["gefen", "current"]),
    (False, {"gefen_current_split": "separate", "gefen_current_split_by_school": {"s1": "combined"}}, False, ["gefen_current"]),
])
def test_the_rule(same, cond_extra, card_sep, expected):
    assert types({**BASE, **cond_extra}, same, card_sep) == expected


def test_another_schools_choice_does_not_apply():
    assert types({**BASE, "gefen_current_split_by_school": {"s2": "separate"}}, True) == ["gefen_current"]


def test_a_same_advisor_split_still_counts_a_combined_meeting_held_anyway():
    out = task_logic.expand_meeting_condition({**BASE, "gefen_current_same_split": "separate"}, "gefen_current", True, False, "s1")
    assert all(c.get("also_matches_types") == ["gefen_current"] for c in out)


def test_round_send_and_dashboard_agree():
    rnd = {"academic_year": 'תשפ"ז', "start_date": "2026-12-01", "end_date": "2026-12-31",
           "requirement": {"meeting_service_type": task_logic.BY_SERVICE, "gefen_current_split": "combined",
                           "gefen_current_same_split": "combined", "gefen_current_split_by_school": {"s1": "separate"}}}
    cond = meeting_rounds.round_condition(rnd)
    school = {"id": "s1", "stage": "yesodi", "advisor_gefen": ["a1"], "advisor_current": ["a1"], "advisor_district": [],
              "advisor_gefen_current_same": True}
    expanded, _r = task_logic.expand_for_school_reason(cond, school, {"service_type": "gefen_current"})
    sent = tasks_router._school_meeting_conditions([cond], {"gefen": ["a1"], "current": ["a1"]}, "gefen_current", "s1")
    assert [c["meeting_service_type"] for c in expanded] == [c["meeting_service_type"] for c in sent] == ["gefen", "current"]


def test_the_round_stamps_its_choices_on_its_tasks_and_clears_them():
    c = {"type": "meeting", "gefen_current_split_by_school": {"x": "separate"}}
    tasks_router._stamp_gefen_current_choices(c, {"gefen_current_same_split": "separate", "gefen_current_split_by_school": {"s1": "combined"}})
    assert c["gefen_current_same_split"] == "separate" and c["gefen_current_split_by_school"] == {"s1": "combined"}
    tasks_router._stamp_gefen_current_choices(c, {})
    assert "gefen_current_same_split" not in c and "gefen_current_split_by_school" not in c


def test_requirement_cleaning():
    from routers import rounds_router
    from tests.fake_supabase import FakeDb
    from fastapi import HTTPException
    db = FakeDb({"schools": [{"id": "s1", "org_id": "o"}, {"id": "s9", "org_id": "other"}]})
    req = rounds_router.RequirementIn(meeting_service_type="by_service", gefen_current_split="combined",
                                      gefen_current_same_split="separate",
                                      gefen_current_split_by_school={"s1": "separate", "s9": "combined", "s2": "bogus"})
    out = rounds_router._validate_requirement(req, db, "o")
    assert out["gefen_current_same_split"] == "separate" and out["gefen_current_split_by_school"] == {"s1": "separate"}
    with pytest.raises(HTTPException):
        rounds_router._validate_requirement(req.model_copy(update={"gefen_current_same_split": "maybe"}), db, "o")
    fixed = rounds_router._validate_requirement(req.model_copy(update={"meeting_service_type": "gefen"}), db, "o")
    assert fixed["gefen_current_same_split"] is None and fixed["gefen_current_split_by_school"] is None
