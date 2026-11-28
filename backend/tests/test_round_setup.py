"""The school-choice step of a new round: who answers the filter and why not (round_setup_router)."""
import round_membership
import task_logic
from routers import round_setup_router as rs


def field(name, value):
    return {"type": "field", "field": name, "op": "eq", "value": value}


SCHOOL = {"id": "s1", "name": "אלון", "city": "חיפה", "advisor_gefen": ["a1"]}
YEAR = {"client_status": "active", "service_type": "current"}


def failed(groups, school=SCHOOL, year=YEAR):
    return rs._failed_conditions({"groups": groups}, school, [], year, [], [])


def test_agrees_with_the_filter_engine():
    cases = [
        [{"conditions": [field("client_status", "active")]}],
        [{"conditions": [field("client_status", "active"), field("service_type", "gefen")]}],
        [{"conditions": [field("service_type", "gefen")]}, {"conditions": [field("city", "חיפה")]}],
        [{"conditions": []}],
    ]
    for groups in cases:
        answers = task_logic.evaluate_tree({"groups": groups}, SCHOOL, [], YEAR)
        assert (failed(groups) is None) == answers, groups


def test_reasons_come_from_the_closest_or_group():
    groups = [{"conditions": [field("service_type", "gefen"), field("city", "עכו")]},
              {"conditions": [field("client_status", "active"), field("service_type", "gefen")]}]
    out = failed(groups)
    assert [c["field"] for c in out] == ["service_type"]
    assert rs._reason(out[0], SCHOOL, YEAR, {}) == {"label": task_logic.FIELD_LABELS["service_type"], "value": "שוטף"}
    assert rs._reason(field("advisor_gefen", ["a2"]), SCHOOL, YEAR, {"a1": "יוסי"})["value"] == "יוסי"


def test_only_field_conditions():
    assert task_logic.only_field_conditions({"groups": [{"conditions": [field("city", "x")]}]})
    assert not task_logic.only_field_conditions({"groups": [{"conditions": [field("city", "x"), {"type": "goal"}]}]})


def test_school_added_by_hand_stays_until_another_detail_changes():
    criteria = {"groups": [{"conditions": [field("client_status", "active"), field("service_type", "gefen")]}]}
    entries = round_membership.manual_entries(criteria, [SCHOOL], {"s1": YEAR})
    rnd = {"school_ids": ["s1"], "auto_removed": entries}
    now = {"s1": round_membership.mismatch_reasons(criteria, SCHOOL, YEAR)}
    assert round_membership.plan_changes(rnd, [SCHOOL], now)[0] == []
    inactive = {**YEAR, "client_status": "inactive"}
    later = {"s1": round_membership.mismatch_reasons(criteria, SCHOOL, inactive)}
    assert round_membership.plan_changes(rnd, [SCHOOL], later)[0] == ["s1"]
