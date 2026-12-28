"""An advisor with "can_edit_school_directly" edits the card's "פרטי ליווי" + "יועצים מלווים"
(2026-12-28) — on any school they have access to (not only one they accompany), only those
fields, never another org's school or user."""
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
ME = ORG_B_MANAGER_USER["id"]
LIVUI = {"client_status": "active", "service_type": "gefen", "order_method": ["private"],
         "meeting_allocation_gefen": 6, "meeting_duration_gefen": 50}


@pytest.fixture
def direct_edit(admin_db):
    def clear():
        admin_db.table("user_permission_overrides").delete().eq("user_id", ME).eq("permission", "can_edit_school_directly").execute()
        schools_router.invalidate_permission_cache()

    def set_allowed(allowed: bool):
        clear()
        admin_db.table("user_permission_overrides").insert({
            "user_id": ME, "owner_id": ORG_B_OWNER_USER["id"], "permission": "can_edit_school_directly", "allowed": allowed,
        }).execute()
        schools_router.invalidate_permission_cache()
    try:
        yield set_allowed
    finally:
        clear()


@pytest.fixture
def school(admin_db):
    sym = str(900000 + uuid.uuid4().int % 99999)
    row = admin_db.table("schools").insert({
        "org_id": ORG_B_ID, "name": f"בדיקת ליווי {sym}", "symbol": sym, "status": "active",
    }).execute().data[0]
    try:
        yield row
    finally:
        for table in ("school_activity", "school_year_admin_data", "notifications", "advisor_schools",
                      "school_advisors_gefen", "school_advisors_current", "school_advisors_district"):
            try:
                admin_db.table(table).delete().eq("school_id", row["id"]).execute()
            except Exception:
                pass
        admin_db.table("schools").delete().eq("id", row["id"]).execute()


def _assign(admin_db, school_id):
    admin_db.table("advisor_schools").insert({"advisor_id": ME, "school_id": school_id}).execute()


def test_direct_edit_advisor_saves_livui_fields(make_client, direct_edit, school, admin_db):
    _assign(admin_db, school["id"])
    direct_edit(True)
    res = make_client(ORG_B_AS_ADVISOR).put(f"/schools/{school['id']}/year-admin-data", json=LIVUI)
    assert res.status_code == 200, res.text
    row = admin_db.table("school_year_admin_data").select("client_status, meeting_allocation_gefen").eq("school_id", school["id"]).execute().data
    assert row and row[0]["client_status"] == "active" and row[0]["meeting_allocation_gefen"] == 6


def test_direct_edit_advisor_still_cannot_write_admin_only_fields(make_client, direct_edit, school, admin_db):
    _assign(admin_db, school["id"])
    direct_edit(True)
    res = make_client(ORG_B_AS_ADVISOR).put(f"/schools/{school['id']}/year-admin-data", json={"rate": 100})
    assert res.status_code == 403


def test_direct_edit_advisor_cannot_bulk_edit(make_client, direct_edit, school, admin_db):
    _assign(admin_db, school["id"])
    direct_edit(True)
    res = make_client(ORG_B_AS_ADVISOR).put("/schools/year-admin-data/bulk", json={
        "field": "client_status", "academic_year": "תשפ\"ז", "items": [{"school_id": school["id"], "value": "active"}]})
    assert res.status_code == 200 and not res.json()["updated"]


def test_without_permission_refused(make_client, direct_edit, school, admin_db):
    client = make_client(ORG_B_AS_ADVISOR)
    direct_edit(False)
    _assign(admin_db, school["id"])
    assert client.put(f"/schools/{school['id']}/year-admin-data", json={"client_status": "active"}).status_code == 403
    assert client.post(f"/schools/{school['id']}/advisors/gefen", json={"advisor_id": ME}).status_code == 403
    assert client.put(f"/schools/{school['id']}", json={"name": school["name"]}).status_code == 403


def test_direct_edit_on_an_open_school_without_assignment(make_client, direct_edit, school, admin_db):
    """Access is enough — the advisor doesn't have to accompany the school."""
    direct_edit(True)
    client = make_client(ORG_B_AS_ADVISOR)
    assert client.put(f"/schools/{school['id']}/year-admin-data", json={"client_status": "active"}).status_code == 200
    assert client.get(f"/schools/{school['id']}/advisors/gefen").status_code == 200
    res = client.put(f"/schools/{school['id']}", json={"name": school["name"], "city": "עיר בדיקה"})
    assert res.status_code == 200, res.text


def test_direct_edit_needs_access(make_client, direct_edit, school, admin_db):
    """A restricted school the advisor can't open stays closed, permission or not."""
    admin_db.table("schools").update({"restrict_access_to": []}).eq("id", school["id"]).execute()
    direct_edit(True)
    client = make_client(ORG_B_AS_ADVISOR)
    assert client.put(f"/schools/{school['id']}/year-admin-data", json={"client_status": "active"}).status_code == 403
    assert client.get(f"/schools/{school['id']}/advisors/gefen").status_code == 403
    assert client.put(f"/schools/{school['id']}", json={"name": school["name"]}).status_code == 403
    # Given access by name (restrict_access_to) — no assignment needed.
    admin_db.table("schools").update({"restrict_access_to": [ME]}).eq("id", school["id"]).execute()
    assert client.put(f"/schools/{school['id']}/year-admin-data", json={"client_status": "active"}).status_code == 200


def test_direct_edit_advisor_assigns_and_removes_typed_advisors(make_client, direct_edit, school, admin_db):
    _assign(admin_db, school["id"])
    direct_edit(True)
    client = make_client(ORG_B_AS_ADVISOR)
    owner = ORG_B_OWNER_USER["id"]
    assert client.post(f"/schools/{school['id']}/advisors/current", json={"advisor_id": owner}).status_code == 200
    assert {a["id"] for a in client.get(f"/schools/{school['id']}/advisors/current").json()} == {owner}
    assert client.delete(f"/schools/{school['id']}/advisors/current/{owner}").status_code == 200
    assert client.get(f"/schools/{school['id']}/advisors/current").json() == []


def test_typed_advisor_from_another_org_refused(make_client, school, admin_db):
    other = admin_db.table("profiles").select("id").eq("org_id", ORG_A_ID).limit(1).execute().data[0]["id"]
    res = make_client(ORG_B_MANAGER_USER).post(f"/schools/{school['id']}/advisors/gefen", json={"advisor_id": other})
    assert res.status_code == 404
    assert not admin_db.table("school_advisors_gefen").select("advisor_id").eq("school_id", school["id"]).execute().data


def test_direct_edit_advisor_sets_work_plan_right_after_adding(make_client, direct_edit, admin_db):
    """AddSchoolPage: an advisor who edits directly saves the work plan just after the add
    (the add gives them access); one without direct edit can't."""
    admin_db.table("user_permission_overrides").delete().eq("user_id", ME).eq("permission", "can_add_school").execute()
    admin_db.table("user_permission_overrides").insert({
        "user_id": ME, "owner_id": ORG_B_OWNER_USER["id"], "permission": "can_add_school", "allowed": True,
    }).execute()
    schools_router.invalidate_permission_cache()
    client = make_client(ORG_B_AS_ADVISOR)
    created = []
    try:
        for allowed in (False, True):
            direct_edit(allowed)
            sym = str(800000 + uuid.uuid4().int % 99999)
            res = client.post("/schools/", json={
                "name": f"הוספה {sym}", "symbol": sym, "principal_name": "מנהלת",
                "meeting_coordinators": {"gefen": "principal"},
                "onboarding": {"client_status": "in_progress", "service_type": "gefen",
                               "order_method": ["private"]},
            })
            assert res.status_code == 200, res.text
            sid = res.json()["id"]
            created.append(sid)
            put = client.put(f"/schools/{sid}/year-admin-data", json={"meeting_plan": {"gefen": {"09": 1}}})
            assert put.status_code == (200 if allowed else 403), put.text
    finally:
        admin_db.table("user_permission_overrides").delete().eq("user_id", ME).eq("permission", "can_add_school").execute()
        schools_router.invalidate_permission_cache()
        for sid in created:
            for table in ("school_activity", "school_directory_links", "gefen_accounts", "school_year_admin_data",
                          "notifications", "advisor_schools", "school_advisors_gefen"):
                try:
                    admin_db.table(table).delete().eq("school_id", sid).execute()
                except Exception:
                    pass
            admin_db.table("schools").delete().eq("id", sid).execute()
