""""הוסף בכל זאת" (stage 5א): a meeting type the card doesn't have, asked in one round only
(meeting_rounds.part_additions → task_logic.apply_part_additions). Fully offline."""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_rounds  # noqa: E402
import task_logic  # noqa: E402
from routers import tasks_router  # noqa: E402

SCHOOL = {"id": "s1", "name": "אלון", "stage": "yesodi", "advisor_gefen": ["a1"], "advisor_current": [], "advisor_district": []}
ADD = {"s1": {"current": {"advisor_ids": ["a2"], "length": 45}}}
COND = {"type": "meeting", "meeting_service_type": task_logic.BY_SERVICE, "stage_scope": None,
        "date_segments": [{"date_from": "2026-12-01", "date_to": "2026-12-31"}]}


def test_an_added_part_comes_with_its_own_advisor_and_length():
    out, reason = task_logic.expand_for_school_reason({**COND, "school_part_additions": ADD}, SCHOOL, {"service_type": "gefen"})
    assert reason is None and [c["meeting_service_type"] for c in out] == ["gefen", "current"]
    cur = out[1]
    assert cur["advisor_mode"] == "manual" and cur["advisor_ids"] == ["a2"] and cur["duration_minutes"] == 45
    assert cur["added_by_round"] and "school_part_additions" not in cur and "school_part_additions" not in out[0]


def test_a_school_with_no_service_type_gets_only_the_added_part():
    out, _r = task_logic.expand_for_school_reason({**COND, "school_part_additions": ADD}, SCHOOL, {})
    assert [c["meeting_service_type"] for c in out] == ["current"]


def test_a_part_already_on_the_card_is_never_added_twice():
    add = {"s1": {"gefen": {"advisor_ids": ["a9"], "length": None}}}
    out, _r = task_logic.expand_for_school_reason({**COND, "school_part_additions": add}, SCHOOL, {"service_type": "gefen"})
    assert len(out) == 1 and out[0].get("advisor_mode") != "manual"


def test_not_needed_in_the_round_removes_an_added_part_too():
    cond = {**COND, "school_part_additions": ADD, "school_part_exclusions": {"s1": ["current"]}}
    out, _r = task_logic.expand_for_school_reason(cond, SCHOOL, {"service_type": "gefen"})
    assert [c["meeting_service_type"] for c in out] == ["gefen"]


def test_other_schools_are_untouched():
    out, _r = task_logic.expand_for_school_reason({**COND, "school_part_additions": ADD}, {**SCHOOL, "id": "s2"},
                                                  {"service_type": "gefen"})
    assert [c["meeting_service_type"] for c in out] == ["gefen"]


def test_sending_asks_the_added_part_with_its_advisor():
    out = tasks_router._school_meeting_conditions([{**COND, "school_part_additions": ADD}], {"gefen": ["a1"]}, "gefen", "s1")
    assert [(c["meeting_service_type"], c.get("advisor_ids")) for c in out] == [("gefen", None), ("current", ["a2"])]
    # No service type on the card: still something to send (the added part).
    assert [c["meeting_service_type"] for c in tasks_router._school_meeting_conditions(
        [{**COND, "school_part_additions": ADD}], {}, None, "s1")] == ["current"]


def test_the_round_passes_it_to_its_condition_and_dashboard_advisors():
    rnd = {"academic_year": 'תשפ"ז', "start_date": "2026-12-01", "end_date": "2026-12-31",
           "requirement": {"meeting_service_type": task_logic.BY_SERVICE}, "part_additions": ADD}
    cond = meeting_rounds.round_condition(rnd)
    assert cond["school_part_additions"] == ADD
    row = meeting_rounds.school_status(cond, SCHOOL, [], {"service_type": "gefen"}, set(), None, None, None,
                                       "2026-12-02T08:00:00+00:00")
    parts = {p["type"]: p["advisor_ids"] for p in row["parts"]}
    assert parts == {"gefen": ["a1"], "current": ["a2"]} and set(row["advisor_ids"]) == {"a1", "a2"}


def test_cleaning_keeps_only_round_schools_org_advisors_and_sane_lengths():
    from routers import rounds_router
    from tests.fake_supabase import FakeDb
    db = FakeDb({"profiles": [{"id": "a2", "org_id": "o"}, {"id": "x", "org_id": "other"}]})
    raw = {"s1": {"current": {"advisor_ids": ["a2", "x"], "length": 500}, "bogus": {"advisor_ids": ["a2"]}},
           "s9": {"current": {"advisor_ids": ["a2"]}}}
    assert rounds_router._clean_part_additions(db, "o", raw, ["s1"]) == {"s1": {"current": {"advisor_ids": ["a2"], "length": None}}}
    assert rounds_router._clean_part_additions(db, "o", {"s1": {"current": {"advisor_ids": ["x"]}}}, ["s1"]) is None


def test_advisor_not_set_on_the_card_never_blocks_a_part_the_round_gave_an_advisor():
    school = {**SCHOOL, "advisor_pending_types": ["current"]}
    rnd = {"academic_year": 'תשפ"ז', "start_date": "2026-12-01", "end_date": "2026-12-31",
           "requirement": {"meeting_service_type": task_logic.BY_SERVICE}, "part_additions": ADD}
    row = meeting_rounds.school_status(meeting_rounds.round_condition(rnd), school, [], {"service_type": "gefen"}, set(),
                                       None, None, None, "2026-12-02T08:00:00+00:00")
    assert row["status"] != "advisor_pending" and row["advisor_pending_parts"] == []


def test_meeting_choices_list_an_added_part_with_its_advisor():
    cond = {**COND, "school_part_additions": ADD}
    opts = meeting_rounds.part_options(cond, SCHOOL, {"service_type": "gefen"})
    assert {o["part"]: o["advisor_ids"] for o in opts} == {"gefen": ["a1"], "current": ["a2"]}
