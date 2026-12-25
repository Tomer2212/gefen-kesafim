""""משתתפים קבועים" — a school's fixed participants per meeting type, set in its work plan, and the
booking-link answer "לפי המשתתפים הקבועים בכרטיס בית הספר" with "עדיפות 2". Fully offline.
"""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_participants  # noqa: E402
import meeting_plan  # noqa: E402
from routers import tasks_router  # noqa: E402

PLAIN = {
    "id": "plain", "name": "רגיל", "stage": "yesodi",
    "principal_name": "מנהלת", "principal_email": "p@example.com",
    "secretary_name": "מזכירה", "secretary_email": "s@example.com",
    "finance_contact_name": "גזבר", "finance_contact_email": "f@example.com",
    "extra_contacts": [{"name": "אורי", "role": "סגן"}, {"name": "דנה לוי", "role": "רכזת פדגוגית", "email": "d@example.com"}],
    "meeting_coordinators": {"gefen": "secretary", "current": "secretary", "district": "secretary"},
}
SIX_YEAR = {
    "id": "six", "name": "שש", "stage": "sheshshnati",
    "principal_name": "מנהל", "principal_email": "p@example.com",
    "principal_chativa_name": "מנהלת חטב", "principal_chativa_email": "pc@example.com",
    "principal_same_person": False,
    "secretary_name": "מזכירה", "secretary_email": "s@example.com", "secretary_same_person": True,
    "meeting_coordinators": {"gefen_tichon": "secretary", "gefen_beinayim": "secretary"},
}
ADVISORS = {"gefen": ["a1"], "current": ["a2"], "district": ["a3"], "takuma": ["a1"]}
DURATIONS = {"meeting_duration_gefen": 60, "meeting_duration_current": 60, "meeting_duration_district": 60}


def cond(service_type="gefen", roles=("principal",), source=None, scope=None):
    c = {
        "type": "meeting", "meeting_service_type": service_type, "stage_scope": scope,
        "date_segments": [{"date_from": "2026-12-01", "date_to": "2026-12-31"}],
        "participant_roles": list(roles), "meeting_type": "remote",
    }
    if source:
        c["participant_source"] = source
    return c


def keys(school, condition, card=None):
    ranges = tasks_router._build_meeting_ranges(school, [condition], ADVISORS, DURATIONS, card_participants=card)
    return [[p["key"] for p in r["participants"]] for r in ranges or []]


# ── storage ──────────────────────────────────────────────────────────────────

def test_normalize_keeps_known_roles_and_named_extras_only():
    out = meeting_participants.normalize({
        "gefen": ["principal", "principal", "boss", {"extra": "1", "name": " דנה  לוי "}, {"extra": 2, "name": ""}],
        "takuma": ["principal"], "current": [],
    })
    assert out == {"gefen": ["principal", {"extra": 1, "name": "דנה לוי"}]}


def test_plan_keeps_explicit_empty_participants_and_drops_missing():
    assert meeting_plan.normalize_plan({"participants": {}}) == {"participants": {}}
    assert meeting_plan.normalize_plan({"gefen": {"09": 1}}) == {"gefen": {"09": 1}}
    assert meeting_plan.normalize_plan({"participants": {"gefen": ["secretary"]}}) == {"participants": {"gefen": ["secretary"]}}


def test_participants_never_change_the_round_fingerprint():
    plan = {"gefen": {"09": 1}}
    with_people = {**plan, "participants": {"gefen": ["principal"]}}
    assert meeting_plan.plan_source(plan, "gefen") == meeting_plan.plan_source(with_people, "gefen")


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def execute(self):
        return type("R", (), {"data": self.rows})()


class _Db:
    def __init__(self, rows):
        self.rows = rows

    def table(self, _name):
        return _Query(self.rows)


def test_inherits_from_the_latest_earlier_year_unless_the_year_answers():
    rows = [
        {"school_id": "a", "academic_year": 'תשפ"ו', "meeting_plan": {"participants": {"gefen": ["principal"]}}},
        {"school_id": "a", "academic_year": 'תשפ"ז', "meeting_plan": {"gefen": {"09": 1}}},
        {"school_id": "b", "academic_year": 'תשפ"ו', "meeting_plan": {"participants": {"gefen": ["principal"]}}},
        {"school_id": "b", "academic_year": 'תשפ"ז', "meeting_plan": {"participants": {}}},
    ]
    eff = meeting_participants.effective_for_schools(_Db(rows), ["a", "b", "c"], 'תשפ"ז')
    assert eff["a"] == {"participants": {"gefen": ["principal"]}, "from_year": 'תשפ"ו'}
    assert eff["b"] == {"participants": {}, "from_year": 'תשפ"ז'}
    assert "c" not in eff


def test_roles_for_combined_and_takuma():
    card = {"gefen": ["principal"], "current": ["secretary", "principal"]}
    assert meeting_participants.roles_for(card, "gefen_current") == ["principal", "secretary"]
    assert meeting_participants.roles_for(card, "takuma") == ["principal"]
    assert meeting_participants.roles_for({"current": ["secretary"]}, "gefen_current") == ["secretary"]
    assert meeting_participants.roles_for(card, "district") is None


def test_extra_contact_found_by_name_when_moved_never_guessed_when_gone():
    moved = {**PLAIN, "extra_contacts": [PLAIN["extra_contacts"][1]]}  # "אורי" deleted → index shifted
    assert meeting_participants.resolve_extra(moved, {"extra": 1, "name": "דנה לוי"}) == 0
    gone = {**PLAIN, "extra_contacts": [PLAIN["extra_contacts"][0]]}
    assert meeting_participants.resolve_extra(gone, {"extra": 1, "name": "דנה לוי"}) is None


# ── the booking link ─────────────────────────────────────────────────────────

def test_a_condition_without_the_new_field_is_unchanged():
    card = {"gefen": ["secretary"]}
    assert keys(PLAIN, cond(roles=("principal",)), card) == keys(PLAIN, cond(roles=("principal",))) == [["principal"]]
    assert keys(PLAIN, cond(roles=("principal",), source="roles"), card) == [["principal"]]


def test_card_participants_win_and_fallback_fills_the_rest():
    card = {"gefen": ["secretary", {"extra": 1, "name": "דנה לוי"}]}
    assert keys(PLAIN, cond(source="card"), card) == [["secretary", "extra_1"]]
    assert keys(PLAIN, cond("current", source="card"), card) == [["principal"]]  # nothing set for שוטף
    assert keys(PLAIN, cond(source="card"), None) == [["principal"]]


def test_extra_contact_participant_carries_its_role_label():
    ranges = tasks_router._build_meeting_ranges(
        PLAIN, [cond(source="card")], ADVISORS, DURATIONS, card_participants={"gefen": [{"extra": 1, "name": "דנה לוי"}]})
    assert ranges[0]["participants"] == [
        {"key": "extra_1", "name": "דנה לוי", "email": "d@example.com", "phone": None, "role_label": "רכזת פדגוגית"}]


def test_fixed_extra_that_left_the_card_falls_back_instead_of_dropping_the_meeting():
    card = {"gefen": [{"extra": 5, "name": "מישהי שעזבה"}]}
    roles, info = tasks_router._effective_participant_roles(cond(source="card"), PLAIN, card)
    assert roles == ["principal"] and info == {"source": "fallback", "missing": ["מישהי שעזבה"]}
    assert keys(PLAIN, cond(source="card"), card) == [["principal"]]


def test_six_year_separate_splits_the_card_principal_per_division():
    card = {"gefen": ["principal"]}
    assert keys(SIX_YEAR, cond(roles=("secretary",), source="card", scope="separate"), card) == [
        ["principal"], ["principal_chativa"]]


def test_card_coordinator_resolves_per_type():
    assert keys(PLAIN, cond(source="card"), {"gefen": ["meeting_coordinator"]}) == [["secretary"]]


@pytest.mark.parametrize("bad", ["everyone", 3])
def test_prepare_rejects_unknown_source(bad):
    from fastapi import HTTPException
    crit = {"groups": [{"conditions": [{**cond(), "participant_source": bad}]}]}
    with pytest.raises(HTTPException):
        tasks_router._prepare_meeting_conditions(crit, "org")


def test_prepare_requires_a_fallback_for_card():
    from fastapi import HTTPException
    crit = {"groups": [{"conditions": [{**cond(roles=()), "participant_source": "card"}]}]}
    with pytest.raises(HTTPException):
        tasks_router._prepare_meeting_conditions(crit, "org")


def test_card_participants_with_no_one_left_on_the_card_fall_back_at_send():
    no_secretary = {**PLAIN, "secretary_name": None}
    assert keys(no_secretary, cond(source="card"), {"gefen": ["secretary"]}) == [["principal"]]
