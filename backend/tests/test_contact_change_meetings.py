"""A contact whose email left the card is still a participant of a future meeting (school 541268,
2026-12-21: the replaced principal got the day-before reminder, the new one didn't). Fully offline."""
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import contact_change_meetings as ccm  # noqa: E402
from routers import schools_router as sr  # noqa: E402
from tests import fake_supabase  # noqa: E402

ORG, SCHOOL = "org", "s1"
TODAY = date.today()
FUTURE = (TODAY + timedelta(days=5)).isoformat()
PAST = (TODAY - timedelta(days=5)).isoformat()

OLD_PRINCIPAL = {"key": "principal", "name": "ירושלמי עירן", "email": "eiran@x.com", "phone": "0523221344", "role_label": "מנהל/ת"}
SECRETARY = {"key": "secretary", "name": "אורית", "email": "orit@x.com", "phone": "0507911557", "role_label": "מנהלנ/ית"}


def card(**over):
    base = {"stage": "tikkon", "principal_name": "ירושלמי עירן", "principal_email": "eiran@x.com", "principal_phone": "0523221344",
            "secretary_name": "אורית", "secretary_email": "orit@x.com", "secretary_phone": "0507911557",
            "finance_contact_name": "", "finance_contact_email": "", "extra_contacts": []}
    return {**base, **over}


NEW_CARD = card(principal_name="קובי יצחק", principal_email="kobi@x.com", principal_phone="0523638819")


def meeting(mid, day=FUTURE, status="scheduled", participants=None, **over):
    return {"id": mid, "school_id": SCHOOL, "meeting_date": day, "status": status, "start_time": "10:00",
            "meeting_service_type": "gefen", "participants": participants if participants is not None else [OLD_PRINCIPAL],
            "primary_contact_key": "principal", "reminder_enabled": True, **over}


# ── detection ────────────────────────────────────────────────────────────────

def test_replaced_cleared_and_deleted_emails_are_removed():
    assert ccm.removed_emails(card(), NEW_CARD) == {"eiran@x.com"}
    assert ccm.removed_emails(card(), card(secretary_email="")) == {"orit@x.com"}
    before = card(extra_contacts=[{"name": "דני", "email": "Dani@x.com"}])
    assert ccm.removed_emails(before, card()) == {"dani@x.com"}


def test_email_that_moved_to_another_contact_is_not_removed():
    after = card(principal_email="orit@x.com", secretary_email="eiran@x.com")
    assert ccm.removed_emails(card(), after) == set()


def test_hidden_chativa_row_does_not_keep_an_email_on_the_card():
    # Not six-year: the chativa row is hidden, its stale value doesn't count.
    after = card(principal_email="kobi@x.com", principal_chativa_email="eiran@x.com")
    assert ccm.removed_emails(card(), after) == {"eiran@x.com"}


def test_affected_meetings_only_open_future_ones():
    db = fake_supabase.FakeDb({"meetings": [
        meeting("m1"),
        meeting("m2", day=PAST),
        meeting("m3", status="cancelled"),
        meeting("m4", participants=[SECRETARY]),
        meeting("m5", status="postponed"),
    ]})
    items = ccm.preview(db, SCHOOL, card(), NEW_CARD)
    assert [i["meeting_id"] for i in items] == ["m1", "m5"]
    assert items[0]["participant"]["email"] == "eiran@x.com"
    assert items[0]["replacement"]["name"] == "קובי יצחק"
    assert items[0]["replacement"]["key"] == "principal"


def test_preview_never_takes_stage_from_a_draft():
    # A draft claiming six-year must not make a hidden chativa row "hold" the old email.
    before = card()
    changes = {"stage": "sheshshnati", "principal_email": "kobi@x.com", "principal_chativa_email": "eiran@x.com"}
    db = fake_supabase.FakeDb({"meetings": [meeting("m1")]})
    assert [i["meeting_id"] for i in ccm.preview(db, SCHOOL, before, changes)] == ["m1"]


def test_no_replacement_for_an_extra_contact_or_an_empty_role():
    assert ccm.replacement_for(NEW_CARD, {"key": "extra_0", "email": "a@x.com"}) is None
    assert ccm.replacement_for(card(secretary_email=""), SECRETARY) is None


# ── decisions ────────────────────────────────────────────────────────────────

def test_remove_last_participant_turns_reminder_off_and_clears_primary():
    patch = ccm.apply_decision(meeting("m1"), "EIRAN@x.com", "remove", NEW_CARD)
    assert patch == {"participants": [], "reminder_enabled": False, "primary_contact_key": None}


def test_replace_puts_the_new_contact_in_place():
    patch = ccm.apply_decision(meeting("m1", participants=[OLD_PRINCIPAL, SECRETARY]), "eiran@x.com", "replace", NEW_CARD)
    assert [p["email"] for p in patch["participants"]] == ["kobi@x.com", "orit@x.com"]
    assert patch["participants"][0]["role_label"] == "מנהל/ת"
    assert "reminder_enabled" not in patch and "primary_contact_key" not in patch


def test_replace_when_new_contact_already_invited_just_removes():
    new_p = {**OLD_PRINCIPAL, "name": "קובי יצחק", "email": "kobi@x.com"}
    patch = ccm.apply_decision(meeting("m1", participants=[OLD_PRINCIPAL, new_p]), "eiran@x.com", "replace", NEW_CARD)
    assert [p["email"] for p in patch["participants"]] == ["kobi@x.com"]


def test_replace_without_a_new_contact_is_refused():
    with pytest.raises(ValueError):
        ccm.apply_decision(meeting("m1", participants=[SECRETARY]), "orit@x.com", "replace", card(secretary_email=""))


# ── endpoint ─────────────────────────────────────────────────────────────────

MANAGER = {"id": "u1", "role": "manager", "org_id": ORG}


@pytest.fixture
def env(monkeypatch):
    db = fake_supabase.FakeDb({
        "schools": [{"id": SCHOOL, "org_id": ORG, "client_type": "school", **NEW_CARD}],
        "meetings": [meeting("m1"), meeting("m2", day=PAST)],
    })
    patches = []

    def fake_patch(_db, org_id, school_id, meeting_id, patch, **kw):
        patches.append((meeting_id, patch, kw.get("source")))
        _db.table("meetings").update(patch).eq("id", meeting_id).execute()

    monkeypatch.setattr(sr, "get_admin_client", lambda: db)
    monkeypatch.setattr(sr, "_apply_meeting_patch", fake_patch)
    monkeypatch.setattr(sr, "_can_complete_directory_copy", lambda *a: False)
    return db, patches


def body(*decisions):
    return sr.ContactChangeDecisionsIn(decisions=[sr.ContactChangeDecisionIn(**d) for d in decisions])


def test_endpoint_replaces_through_meeting_patch(env):
    db, patches = env
    res = sr.apply_contact_change_decisions(SCHOOL, body({"meeting_id": "m1", "email": "eiran@x.com", "action": "replace"}), MANAGER)
    assert res["updated"] == 1
    assert patches[0][2] == "contact_change"
    m1 = next(m for m in db.tables["meetings"] if m["id"] == "m1")
    assert m1["participants"][0]["email"] == "kobi@x.com"


def test_endpoint_refuses_a_past_meeting_and_an_email_still_on_card(env):
    with pytest.raises(HTTPException) as e:
        sr.apply_contact_change_decisions(SCHOOL, body({"meeting_id": "m2", "email": "eiran@x.com", "action": "remove"}), MANAGER)
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:
        sr.apply_contact_change_decisions(SCHOOL, body({"meeting_id": "m1", "email": "kobi@x.com", "action": "remove"}), MANAGER)
    assert e.value.detail["code"] == "email_on_card"


def test_preview_endpoint_writes_nothing(monkeypatch):
    db = fake_supabase.FakeDb({
        "schools": [{"id": SCHOOL, "org_id": ORG, "client_type": "school", **card()}],
        "meetings": [meeting("m1")],
    })
    monkeypatch.setattr(sr, "get_admin_client", lambda: db)
    res = sr.preview_contact_change_meetings(SCHOOL, sr.ContactChangePreviewIn(changes={"principal_email": "kobi@x.com",
                                                                                   "principal_name": "קובי יצחק"}), MANAGER)
    assert [i["meeting_id"] for i in res["items"]] == ["m1"]
    assert res["items"][0]["replacement"]["email"] == "kobi@x.com"
    assert db.tables["schools"][0]["principal_email"] == "eiran@x.com"
    assert db.tables["meetings"][0]["participants"] == [OLD_PRINCIPAL]


def test_endpoint_other_org_is_404(env):
    with pytest.raises(HTTPException) as e:
        sr.apply_contact_change_decisions(SCHOOL, body({"meeting_id": "m1", "email": "eiran@x.com", "action": "remove"}),
                                          {**MANAGER, "org_id": "other"})
    assert e.value.status_code == 404


def test_a_meeting_of_today_that_already_started_is_not_asked(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now = datetime(2026, 12, 21, 12, 0, tzinfo=ZoneInfo("Asia/Jerusalem"))
    monkeypatch.setattr(ccm, "_israel_now", lambda: now)
    db = fake_supabase.FakeDb({"meetings": [
        meeting("early", day="2026-12-21", start_time="09:00"),
        meeting("later", day="2026-12-21", start_time="15:00"),
        meeting("no_time", day="2026-12-21", start_time=None),
        meeting("tomorrow", day="2026-12-22", start_time="08:00"),
    ]})
    items = ccm.preview(db, SCHOOL, card(), NEW_CARD)
    assert [i["meeting_id"] for i in items] == ["later", "no_time", "tomorrow"]


def test_a_refused_decision_changes_no_meeting(env):
    db, patches = env
    with pytest.raises(HTTPException):
        sr.apply_contact_change_decisions(SCHOOL, body(
            {"meeting_id": "m1", "email": "eiran@x.com", "action": "remove"},
            {"meeting_id": "m2", "email": "eiran@x.com", "action": "remove"},
        ), MANAGER)
    assert patches == []
    m1 = next(m for m in db.tables["meetings"] if m["id"] == "m1")
    assert m1["participants"] == [OLD_PRINCIPAL]
