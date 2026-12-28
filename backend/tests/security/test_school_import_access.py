"""The schools Excel import from the home screen / an advisor (2026-12-25): who may import
(can_add_school + can_import_schools), what the preview reveals of an existing school, and the
allocation / meeting length an advisor may set while adding."""
import uuid

import pytest

from routers import schools_router
from tests.security.conftest import (
    ORG_A_ID,
    ORG_B_ID,
    ORG_B_MANAGER_USER,
    ORG_B_OWNER_USER,
)

ORG_B_AS_ADVISOR = {**ORG_B_MANAGER_USER, "role": "advisor"}
PERMS = ("can_add_school", "can_import_schools", "can_edit_school_directly")


@pytest.fixture
def overrides(admin_db):
    """Per-user permission overrides for the org B user the tests act as (as an advisor)."""
    def clear():
        admin_db.table("user_permission_overrides").delete().eq("user_id", ORG_B_MANAGER_USER["id"]).in_("permission", list(PERMS)).execute()
        schools_router.invalidate_permission_cache()

    def set_perms(**allowed):
        clear()
        admin_db.table("user_permission_overrides").insert([
            {"user_id": ORG_B_MANAGER_USER["id"], "owner_id": ORG_B_OWNER_USER["id"], "permission": k, "allowed": v}
            for k, v in allowed.items()
        ]).execute()
        schools_router.invalidate_permission_cache()  # written straight to the DB, not via the app
    try:
        yield set_perms
    finally:
        clear()


@pytest.fixture
def temp_schools(admin_db):
    created = []

    def make(**fields):
        sym = str(900000 + uuid.uuid4().int % 99999)
        row = admin_db.table("schools").insert({
            "org_id": ORG_B_ID, "name": f"בדיקת ייבוא {sym}", "symbol": sym, "status": "active",
            "principal_name": "מנהלת בדיקה", **fields,
        }).execute().data[0]
        created.append(row["id"])
        return row
    try:
        yield make, created
    finally:
        for sid in created:
            for table in ("school_activity", "school_directory_links", "gefen_accounts", "school_year_admin_data",
                          "notifications", "advisor_schools", "school_advisors_gefen"):
                try:
                    admin_db.table(table).delete().eq("school_id", sid).execute()
                except Exception:
                    pass
            admin_db.table("schools").delete().eq("id", sid).execute()


def test_advisor_without_import_permission_is_refused(make_client, overrides):
    overrides(can_add_school=True)  # adding alone is not importing
    client = make_client(ORG_B_AS_ADVISOR)
    assert client.post("/schools/import/preview", json={"symbols": ["123456"]}).status_code == 403
    assert client.get("/schools/import/users").status_code == 403


def test_import_permission_needs_add_permission_too(make_client, overrides):
    overrides(can_add_school=False, can_import_schools=True)
    client = make_client(ORG_B_AS_ADVISOR)
    assert client.post("/schools/import/preview", json={"symbols": ["123456"]}).status_code == 403


def test_users_me_reports_import_permission(make_client, overrides):
    overrides(can_add_school=True, can_import_schools=True)
    assert make_client(ORG_B_AS_ADVISOR).get("/schools/users/me").json()["can_import_schools"] is True
    overrides(can_add_school=True)
    assert make_client(ORG_B_AS_ADVISOR).get("/schools/users/me").json()["can_import_schools"] is False


def test_preview_hides_a_school_the_advisor_cannot_see(make_client, overrides, temp_schools):
    make, _ = temp_schools
    hidden = make(restrict_access_to=[])           # restricted, advisor not assigned
    open_school = make(restrict_access_to=None)    # open to all advisors
    overrides(can_add_school=True, can_import_schools=True)
    res = make_client(ORG_B_AS_ADVISOR).post("/schools/import/preview", json={"symbols": [hidden["symbol"], open_school["symbol"]]})
    assert res.status_code == 200, res.text
    items = res.json()["symbols"]
    h = items[hidden["symbol"]]
    assert h["no_access"] is True
    assert h["school_id"] is None and h["school_name"] is None and not h["contacts"] and "current" not in h
    o = items[open_school["symbol"]]
    assert o["school_id"] == open_school["id"]
    # No direct-edit permission → the advisor's changes go as an update request.
    assert o["edit_mode"] == "request"
    assert o["current"]["school"]["name"] == open_school["name"]


def test_preview_direct_edit_for_every_school_the_advisor_can_see(make_client, overrides, temp_schools):
    """Direct edit covers any school the advisor has access to, not only one they accompany (2026-12-28)."""
    make, _ = temp_schools
    open_school = make(restrict_access_to=None)   # not assigned
    hidden = make(restrict_access_to=[])
    overrides(can_add_school=True, can_import_schools=True, can_edit_school_directly=True)
    items = make_client(ORG_B_AS_ADVISOR).post("/schools/import/preview", json={"symbols": [open_school["symbol"], hidden["symbol"]]}).json()["symbols"]
    assert items[open_school["symbol"]]["edit_mode"] == "direct"
    assert items[hidden["symbol"]]["no_access"] is True


def test_manager_preview_returns_current_values(make_client, temp_schools):
    make, _ = temp_schools
    school = make(restrict_access_to=[], city="עיר בדיקה")
    item = make_client(ORG_B_MANAGER_USER).post("/schools/import/preview", json={"symbols": [school["symbol"]]}).json()["symbols"][school["symbol"]]
    assert item["edit_mode"] == "direct" and item["current"]["school"]["city"] == "עיר בדיקה"


def test_import_users_never_lists_another_orgs_users(make_client, admin_db):
    res = make_client(ORG_B_MANAGER_USER).get("/schools/import/users")
    assert res.status_code == 200, res.text
    ids = {u["id"] for u in res.json()}
    org_a_ids = {p["id"] for p in admin_db.table("profiles").select("id").eq("org_id", ORG_A_ID).execute().data}
    assert ids and not (ids & org_a_ids)


def test_advisor_add_sets_allocation_and_meeting_length(make_client, overrides, temp_schools, admin_db):
    _, created = temp_schools
    overrides(can_add_school=True)
    sym = str(800000 + uuid.uuid4().int % 99999)
    res = make_client(ORG_B_AS_ADVISOR).post("/schools/", json={
        "name": f"הוספת יועץ {sym}", "symbol": sym, "principal_name": "מנהלת",
        "meeting_coordinators": {"gefen": "principal"},
        "onboarding": {"client_status": "in_progress", "service_type": "gefen",
                       "meeting_allocation_gefen": 7, "meeting_duration_gefen": 45},
    })
    assert res.status_code == 200, res.text
    created.append(res.json()["id"])
    year = admin_db.table("school_year_admin_data").select("meeting_allocation_gefen, meeting_duration_gefen").eq("school_id", res.json()["id"]).execute().data
    assert year and year[0]["meeting_allocation_gefen"] == 7 and year[0]["meeting_duration_gefen"] == 45


def test_advisor_add_sets_order_method_and_price(make_client, overrides, temp_schools, admin_db):
    _, created = temp_schools
    overrides(can_add_school=True)
    sym = str(800000 + uuid.uuid4().int % 99999)
    res = make_client(ORG_B_AS_ADVISOR).post("/schools/", json={
        "name": f"הוספת יועץ {sym}", "symbol": sym, "principal_name": "מנהלת",
        "meeting_coordinators": {"gefen": "principal"},
        "onboarding": {"client_status": "in_progress", "service_type": "gefen",
                       "order_method": ["private", "other"], "order_method_other_text": "עמותה",
                       "order_amount_gefen": 12500},
    })
    assert res.status_code == 200, res.text
    created.append(res.json()["id"])
    year = admin_db.table("school_year_admin_data").select("order_method, order_method_other_text, order_amount_gefen")         .eq("school_id", res.json()["id"]).execute().data
    assert year and year[0]["order_method"] == ["private", "other"]
    assert year[0]["order_method_other_text"] == "עמותה" and year[0]["order_amount_gefen"] == 12500


def test_add_rejects_an_unknown_order_method(make_client, overrides):
    overrides(can_add_school=True)
    res = make_client(ORG_B_AS_ADVISOR).post("/schools/", json={
        "name": "x", "symbol": "800001", "meeting_coordinators": {"gefen": "principal"},
        "onboarding": {"order_method": ["bank"]},
    })
    assert res.status_code == 422


def test_add_rejects_an_impossible_meeting_length(make_client, overrides):
    overrides(can_add_school=True)
    res = make_client(ORG_B_AS_ADVISOR).post("/schools/", json={
        "name": "x", "symbol": "800001", "meeting_coordinators": {"gefen": "principal"},
        "onboarding": {"meeting_duration_gefen": 0},
    })
    assert res.status_code == 422


def test_update_request_only_for_a_school_the_advisor_can_see(make_client, temp_schools, admin_db):
    """The saved request holds the card's current values of the requested fields — an advisor
    must not be able to read a school he can't see through it."""
    make, _ = temp_schools
    hidden = make(restrict_access_to=[])
    open_school = make(restrict_access_to=None)
    client = make_client(ORG_B_AS_ADVISOR)
    try:
        res = client.post(f"/schools/{hidden['id']}/update-requests", json={"proposed_changes": {"principal_name": "x"}})
        assert res.status_code == 403, res.text
        assert not admin_db.table("school_update_requests").select("id").eq("school_id", hidden["id"]).execute().data
        res = client.post(f"/schools/{open_school['id']}/update-requests", json={"proposed_changes": {"principal_name": "x"}})
        assert res.status_code == 200, res.text
    finally:
        for sid in (hidden["id"], open_school["id"]):
            admin_db.table("school_update_requests").delete().eq("school_id", sid).execute()


def test_duplicate_symbol_hides_a_school_the_advisor_cannot_see(make_client, overrides, temp_schools):
    make, _ = temp_schools
    hidden = make(restrict_access_to=[])
    open_school = make(restrict_access_to=None)
    overrides(can_add_school=True)
    client = make_client(ORG_B_AS_ADVISOR)
    body = {"name": "x", "meeting_coordinators": {"gefen": "principal"}}
    detail = client.post("/schools/", json={**body, "symbol": hidden["symbol"]}).json()["detail"]
    assert detail["code"] == "duplicate_symbol"
    assert detail["existing_school_id"] is None and detail["existing_school_name"] is None
    detail = client.post("/schools/", json={**body, "symbol": open_school["symbol"]}).json()["detail"]
    assert detail["existing_school_id"] == open_school["id"]
