""""הרשאות ניהול" (backend/admin_access.py): an advisor reaches a ניהול tab's endpoints only
with a per-user grant, never another org's data, and managers are unchanged.

Writes happen ONLY in org B (the developer's sandbox), and every grant is removed in `finally`.
"""
import pytest

from tests.security.conftest import (
    ORG_A_MANAGER_USER,
    ORG_A_MEETING_ID,
    ORG_A_SCHOOL_ID,
    ORG_B_ID,
    ORG_B_MANAGER_USER,
    ORG_B_OWNER_USER,
    _user,
)

ADVISOR_ID = "dcfa5043-0e4f-427b-9f5d-d0f6e857e926"  # "קרלוס", advisor in org B
ADVISOR = _user(ADVISOR_ID, ORG_B_ID, "advisor")
# An org-B school restricted to another user — the advisor has no access of their own.
OTHER_SCHOOL_ID = "9e0fdae7-ef35-4d8b-9580-363f80942af6"

WEEK = {"date_from": "2026-12-01", "date_to": "2026-12-07"}


@pytest.fixture
def grant(make_client, admin_db):
    owner = make_client(ORG_B_OWNER_USER)

    def _grant(keys):
        res = owner.put(f"/schools/permissions/admin-access/{ADVISOR_ID}", json={"keys": keys})
        assert res.status_code == 200, res.text
    yield _grant
    owner.put(f"/schools/permissions/admin-access/{ADVISOR_ID}", json={"keys": []})
    # Every grant/revoke notifies the sandbox advisor — don't let test runs pile them up.
    admin_db.table("notifications").delete().eq("recipient_id", ADVISOR_ID).eq("type", "admin_access_changed").execute()


def test_advisor_without_grant_is_refused(make_client, grant):
    grant([])
    adv = make_client(ADVISOR)
    assert adv.get("/schools/meetings/all").status_code == 403
    assert adv.get("/calls/calls", params=WEEK).status_code == 403
    assert adv.get("/performance/offline-work", params={"advisor_id": ADVISOR_ID, **WEEK}).status_code == 403
    assert adv.get("/schools/users/all").status_code == 403
    assert adv.get(f"/schools/{OTHER_SCHOOL_ID}").status_code == 403
    me = adv.get("/schools/users/me").json()
    assert me["admin_tabs"] == []


def test_granted_tabs_open_only_what_was_granted(make_client, grant):
    grant(["admin_tab_performance"])
    adv = make_client(ADVISOR)
    assert adv.get("/performance/offline-work", params={"advisor_id": ADVISOR_ID, **WEEK}).status_code == 200
    assert adv.get("/schools/users/all").status_code == 200
    # Not granted:
    assert adv.get("/schools/meetings/all").status_code == 403
    assert adv.get("/calls/calls/x/transcript").status_code == 403
    assert adv.get("/schools/users/me").json()["admin_tabs"] == ["performance"]


def test_meetings_tab_opens_cards_but_not_manage_others(make_client, grant):
    grant(["admin_tab_meetings"])
    adv = make_client(ADVISOR)
    assert adv.get("/schools/meetings/all").status_code == 200
    assert adv.get(f"/schools/{OTHER_SCHOOL_ID}").status_code == 200
    # scope=admin lists every active school of the org
    assert adv.get("/schools/", params={"scope": "admin", "lite": True}).status_code == 200
    # View only: reassigning / reminding other advisors' meetings stays closed
    assert adv.post("/schools/meetings/00000000-0000-0000-0000-000000000000/send-status-reminder").status_code == 403


def test_granted_advisor_never_reaches_another_org(make_client, grant):
    grant(["admin_tab_meetings", "admin_meetings_manage_others"])
    adv = make_client(ADVISOR)
    assert adv.get(f"/schools/{ORG_A_SCHOOL_ID}").status_code in (403, 404)
    res = adv.get("/schools/meetings/all")
    assert res.status_code == 200
    assert all(m.get("id") != ORG_A_MEETING_ID for m in res.json())
    assert adv.post(f"/schools/meetings/{ORG_A_MEETING_ID}/send-status-reminder").status_code in (403, 404)


def test_grant_rules(make_client, grant):
    owner = make_client(ORG_B_OWNER_USER)
    url = f"/schools/permissions/admin-access/{ADVISOR_ID}"
    # An action without its tab
    assert owner.put(url, json={"keys": ["admin_meetings_manage_others"]}).status_code == 400
    # A tab that is never granted to an advisor / an unknown key
    assert owner.put(url, json={"keys": ["can_view_org_settings"]}).status_code == 400
    # Only to an advisor
    assert owner.put(f"/schools/permissions/admin-access/{ORG_B_MANAGER_USER['id']}",
                     json={"keys": ["admin_tab_calls"]}).status_code == 400
    # Another org's manager can't grant to our advisor
    assert make_client(ORG_A_MANAGER_USER).put(url, json={"keys": ["admin_tab_calls"]}).status_code in (403, 404)
    # An advisor can't grant to themselves
    assert make_client(ADVISOR).put(url, json={"keys": ["admin_tab_calls"]}).status_code == 403
    # The generic override endpoint refuses these keys
    assert owner.put(f"/schools/permissions/overrides/{ADVISOR_ID}",
                     json={"permission": "admin_tab_calls", "allowed": True}).status_code == 400


def test_manager_unchanged(make_client):
    mgr = make_client(ORG_B_MANAGER_USER)
    assert mgr.get("/schools/meetings/all").status_code == 200
    assert mgr.get("/calls/calls", params=WEEK).status_code in (200, 400, 502, 503)  # provider may be off in sandbox
    assert mgr.get("/schools/users/me").json()["admin_tabs"] == []


def test_manager_cannot_invite_owner(make_client):
    mgr = make_client(ORG_B_MANAGER_USER)
    res = mgr.post("/schools/users/invite", json={"email": "never-sent@example.invalid", "role": "owner"})
    assert res.status_code == 403


def test_users_list_for_advisor_has_work_fields_only(make_client, grant):
    grant(["admin_tab_performance"])
    users = make_client(ADVISOR).get("/schools/users/all").json()
    assert users and all("birth_date" not in u and "notification_preferences" not in u
                         and "mfa_enabled" not in u for u in users)
    # A manager still gets the full profile
    full = make_client(ORG_B_MANAGER_USER).get("/schools/users/all").json()
    assert any("notification_preferences" in u for u in full)


def test_temp_access_needs_manage_others(make_client, grant):
    grant(["admin_tab_meetings"])
    adv = make_client(ADVISOR)
    body = {"starts_at": "2030-01-01T00:00:00.000Z", "expires_at": "2030-01-02T00:00:00.000Z", "source": "meeting_date"}
    assert adv.post(f"/schools/{OTHER_SCHOOL_ID}/advisors/{ADVISOR_ID}/grant-temp-access", json=body).status_code == 403
    # Permanent access stays manager-only even with the action
    grant(["admin_tab_meetings", "admin_meetings_manage_others"])
    assert adv.post(f"/schools/{OTHER_SCHOOL_ID}/advisors", json={"advisor_id": ADVISOR_ID}).status_code == 403


def test_direct_coordination_needs_manage_others(make_client, grant):
    grant(["admin_tab_meetings"])
    adv = make_client(ADVISOR)
    # Refused before any validation (empty ranges would otherwise be a 400)
    assert adv.post(f"/schools/{OTHER_SCHOOL_ID}/meetings/direct-coordination", json={"ranges": []}).status_code == 403
    grant(["admin_tab_meetings", "admin_meetings_manage_others"])
    assert adv.post(f"/schools/{OTHER_SCHOOL_ID}/meetings/direct-coordination", json={"ranges": []}).status_code == 400


def test_tasks_tab_view_and_manage(make_client, grant):
    adv = make_client(ADVISOR)
    grant([])
    assert adv.get("/tasks/").status_code == 403
    assert adv.get("/rounds/").status_code == 403
    assert adv.get("/person-tasks/").status_code == 403

    grant(["admin_tab_tasks"])
    assert adv.get("/tasks/").status_code == 200
    assert adv.get("/rounds/").status_code == 200
    assert adv.get("/person-tasks/").status_code == 200
    assert adv.get("/rounds/drafts").status_code == 200
    # The tasks tab opens every school's card too, and the full school list
    assert adv.get(f"/schools/{OTHER_SCHOOL_ID}").status_code == 200
    assert adv.get("/schools/", params={"scope": "admin", "lite": True}).status_code == 200
    # View only: writes are refused (paths without a body — FastAPI validates a body first)
    fake = "00000000-0000-0000-0000-000000000000"
    assert adv.delete(f"/tasks/{fake}").status_code == 403
    assert adv.delete(f"/rounds/{fake}").status_code == 403
    assert adv.delete(f"/rounds/drafts/{fake}").status_code == 403
    assert adv.post(f"/person-tasks/{fake}/remind/{ADVISOR_ID}").status_code == 403
    assert adv.get("/tasks/twilio-settings").status_code == 403  # אינטגרציות — never granted

    grant(["admin_tab_tasks", "admin_tasks_manage"])
    # Past the permission gate now: the fake id is simply not found
    assert adv.delete(f"/tasks/{fake}").status_code == 404
    assert adv.delete(f"/rounds/{fake}").status_code == 404
    assert adv.get("/tasks/twilio-settings").status_code == 403


def test_tasks_grant_never_reaches_another_org(make_client, grant):
    grant(["admin_tab_tasks", "admin_tasks_manage"])
    adv = make_client(ADVISOR)
    tasks = adv.get("/tasks/").json()
    org_a_task_ids = {t["id"] for t in (make_client(ORG_A_MANAGER_USER).get("/tasks/").json() or [])}
    assert not ({t["id"] for t in tasks} & org_a_task_ids)
    for tid in list(org_a_task_ids)[:2]:
        assert adv.get(f"/tasks/{tid}").status_code in (403, 404)
    rounds_a = make_client(ORG_A_MANAGER_USER).get("/rounds/", params={"academic_year": "תשפ\"ז"}).json() or []
    for r in rounds_a[:2]:
        assert adv.get(f"/rounds/{r['id']}").status_code in (403, 404)


OTHER_ADVISOR_ID = "6e4eb868-a4af-4869-a87d-813da1ff2d9b"  # "תומר - יועץ", advisor in org B
MONEY_FIELDS = {"order_amount_gefen", "requested_price", "hours_ordered", "rate", "payment_received",
                "amount_paid", "contract_file_storage_key", "invoice_numbers", "gefen_programs"}


def test_schools_tab_without_money(make_client, grant):
    adv = make_client(ADVISOR)
    grant([])
    assert adv.get("/schools/year-admin-data").status_code == 403
    grant(["admin_tab_schools"])
    res = adv.get("/schools/year-admin-data")
    assert res.status_code == 200
    assert res.json(), "org B should have year data"
    for row in res.json().values():
        assert not (set(row) & MONEY_FIELDS), set(row) & MONEY_FIELDS
    # The manager still gets everything
    full = make_client(ORG_B_MANAGER_USER).get("/schools/year-admin-data").json()
    assert any(set(r) & MONEY_FIELDS for r in full.values())
    assert adv.get(f"/schools/{OTHER_SCHOOL_ID}").status_code == 200


def test_users_tab_edits_other_advisors_only(make_client, grant, admin_db):
    adv = make_client(ADVISOR)
    grant(["admin_tab_users"])
    assert adv.get("/schools/users/all").status_code == 200
    # View only: no edits
    assert adv.patch(f"/schools/users/{OTHER_ADVISOR_ID}", json={"work_phone": None}).status_code == 403

    grant(["admin_tab_users", "admin_users_manage"])
    assert adv.patch(f"/schools/users/{ORG_B_MANAGER_USER['id']}", json={"full_name": "x"}).status_code == 403
    assert adv.patch(f"/schools/users/{ADVISOR_ID}", json={"full_name": "x"}).status_code == 403
    assert adv.patch(f"/schools/users/{OTHER_ADVISOR_ID}", json={"birth_date": "1990-01-01"}).status_code == 403
    before = admin_db.table("profiles").select("full_name").eq("id", OTHER_ADVISOR_ID).execute().data[0]["full_name"]
    try:
        assert adv.patch(f"/schools/users/{OTHER_ADVISOR_ID}", json={"full_name": before + " "}).status_code == 200
    finally:
        admin_db.table("profiles").update({"full_name": before}).eq("id", OTHER_ADVISOR_ID).execute()
    # Never another role, a role change or another org
    assert adv.post("/schools/users/invite", json={"email": "never-sent@example.invalid", "role": "manager"}).status_code == 403
    assert adv.patch(f"/schools/users/{OTHER_ADVISOR_ID}/role", json={"role": "manager"}).status_code == 403
    assert adv.patch(f"/schools/users/{ORG_A_MANAGER_USER['id']}", json={"full_name": "x"}).status_code in (403, 404)


def test_connections_and_attendance_act_on_other_advisors_only(make_client, grant):
    adv = make_client(ADVISOR)
    fake = "00000000-0000-0000-0000-000000000000"
    grant(["admin_tab_connections", "admin_tab_attendance"])
    assert adv.get("/sessions/users/counts").status_code == 200
    assert adv.get("/attendance/admin/all", params={"month": "2026-12"}).status_code == 200
    # View only
    assert adv.delete(f"/sessions/users/{OTHER_ADVISOR_ID}/{fake}").status_code == 403
    assert adv.post("/attendance/admin/lock", json={"user_id": OTHER_ADVISOR_ID, "month": "2026-12"}).status_code == 403
    assert adv.put("/sessions/automations", json={"session_auto_disconnect_hours": None}).status_code == 403

    grant(["admin_tab_connections", "admin_connections_manage", "admin_tab_attendance", "admin_attendance_manage"])
    # A manager's devices / attendance, or their own through the admin path: refused
    assert adv.delete(f"/sessions/users/{ORG_B_MANAGER_USER['id']}/{fake}").status_code == 403
    assert adv.delete(f"/sessions/users/{ADVISOR_ID}/{fake}").status_code == 403
    # (refused before anything is written)
    assert adv.post("/attendance/admin/lock", json={"user_id": ADVISOR_ID, "month": "2026-12"}).status_code == 403
    assert adv.post("/attendance/admin/lock", json={"user_id": ORG_B_MANAGER_USER["id"], "month": "2026-12"}).status_code == 403
    assert adv.put(f"/attendance/admin/{ORG_B_MANAGER_USER['id']}/2026-12-01", json={}).status_code in (403, 422)
    # Another advisor: past the gate (the fake session simply isn't there)
    assert adv.delete(f"/sessions/users/{OTHER_ADVISOR_ID}/{fake}").status_code == 404
    # The org-wide automatic disconnection stays with managers
    assert adv.put("/sessions/automations", json={"session_auto_disconnect_hours": None}).status_code == 403


def test_advisor_is_notified_of_an_added_action(make_client, grant, admin_db):
    grant(["admin_tab_meetings"])
    since = admin_db.table("notifications").select("created_at").eq("recipient_id", ADVISOR_ID) \
        .eq("type", "admin_access_changed").order("created_at", desc=True).limit(1).execute().data
    grant(["admin_tab_meetings", "admin_meetings_manage_others"])
    rows = admin_db.table("notifications").select("data, created_at").eq("recipient_id", ADVISOR_ID) \
        .eq("type", "admin_access_changed").order("created_at", desc=True).limit(1).execute().data
    assert rows and (not since or rows[0]["created_at"] > since[0]["created_at"])
    assert "נוספה לך הרשאה" in rows[0]["data"]["title"]
    assert rows[0]["data"].get("deeplink") == "/admin"


def test_schools_tab_full_edit_without_money(make_client, grant, admin_db):
    adv = make_client(ADVISOR)
    yad = admin_db.table("school_year_admin_data").select("academic_year, service_type, order_amount_gefen") \
        .eq("school_id", OTHER_SCHOOL_ID).limit(1).execute().data
    year = yad[0]["academic_year"] if yad else "תשפ\"ו"
    service_type = yad[0]["service_type"] if yad else None
    edu = admin_db.table("schools").select("education_authority").eq("id", OTHER_SCHOOL_ID).execute().data[0]["education_authority"]
    bulk_service = {"field": "service_type", "academic_year": year,
                    "items": [{"school_id": OTHER_SCHOOL_ID, "value": service_type}]}

    # View only: no grid edits, no direct card edit
    grant(["admin_tab_schools"])
    assert adv.get("/schools/users/me").json()["can_edit_school_directly"] is False
    assert adv.put("/schools/bulk-field", json={"field": "education_authority", "items": [
        {"school_id": OTHER_SCHOOL_ID, "value": edu}]}).status_code == 403
    res = adv.put("/schools/year-admin-data/bulk", json=bulk_service)
    assert res.status_code == 200 and not res.json()["updated"] and res.json()["failed"]

    # "עריכה מלאה": the grid (single + bulk) and the card edit directly — the same value written back
    grant(["admin_tab_schools", "admin_schools_edit"])
    assert adv.get("/schools/users/me").json()["can_edit_school_directly"] is True
    assert adv.put("/schools/bulk-field", json={"field": "education_authority", "items": [
        {"school_id": OTHER_SCHOOL_ID, "value": edu}]}).status_code == 200
    res = adv.put("/schools/year-admin-data/bulk", json=bulk_service)
    assert res.status_code == 200 and not res.json()["failed"], res.json()
    # ...but never a financial field, in bulk
    res = adv.put("/schools/year-admin-data/bulk", json={"field": "hours_ordered", "academic_year": year,
                                                          "items": [{"school_id": OTHER_SCHOOL_ID, "value": None}]})
    assert res.status_code == 200 and not res.json()["updated"] and res.json()["failed"]
    # ...and never another org's school
    res = adv.put("/schools/year-admin-data/bulk", json={**bulk_service, "items": [
        {"school_id": ORG_A_SCHOOL_ID, "value": None}]})
    assert res.status_code == 200 and not res.json()["updated"]


# ── 2026-12-28: what the tasks / meetings tabs use beyond their own routers ──

def test_tasks_tab_reads_work_hours_and_rule_preview(make_client, grant):
    adv = make_client(ADVISOR)
    grant([])
    assert adv.get("/org-settings/work-hours").status_code == 403
    assert adv.post("/org-settings/meeting-rules/preview", json={"rule": None}).status_code == 403
    grant(["admin_tab_tasks"])
    res = adv.get("/org-settings/work-hours")
    assert res.status_code == 200, res.text
    assert res.json()["can_edit"] is False  # seen, never edited
    assert adv.put("/org-settings/work-hours", json={"work_hours": None}).status_code == 403
    assert adv.post("/org-settings/meeting-rules/preview", json={"rule": None}).status_code == 200


def test_tasks_manage_adds_and_removes_blocked_dates(make_client, grant):
    adv = make_client(ADVISOR)
    body = {"start_date": "2099-01-01", "end_date": "2099-01-01", "reason": "בדיקה אוטומטית — נמחק מיד"}
    grant(["admin_tab_tasks"])
    assert adv.post("/schools/blocked-dates", json=body).status_code == 403
    assert adv.delete("/schools/blocked-dates/00000000-0000-0000-0000-000000000000").status_code == 403
    grant(["admin_tab_tasks", "admin_tasks_manage"])
    res = adv.post("/schools/blocked-dates", json=body)
    assert res.status_code == 200, res.text
    assert adv.delete(f"/schools/blocked-dates/{res.json()['id']}").status_code == 200


def test_tasks_manage_writes_only_plan_and_length(make_client, grant):
    adv = make_client(ADVISOR)
    owner = make_client(ORG_B_OWNER_USER)
    year = "תשפ\"ז"
    url = f"/schools/{OTHER_SCHOOL_ID}/year-admin-data"
    before = owner.get(url, params={"academic_year": year}).json() or {}
    grant(["admin_tab_tasks"])
    assert adv.put(url, params={"academic_year": year}, json={"meeting_duration_gefen": 60}).status_code == 403
    grant(["admin_tab_tasks", "admin_tasks_manage"])
    try:
        res = adv.put(url, params={"academic_year": year}, json={"meeting_duration_gefen": 60})
        assert res.status_code == 200, res.text
        # The round setup's "כמה פגישות" saves the work plan
        res = adv.put(url, params={"academic_year": year}, json={"meeting_plan": {"gefen": {"01": 1}}})
        assert res.status_code == 200, res.text
        # Service type stays with the card's own edit permissions
        assert adv.put(url, params={"academic_year": year}, json={"service_type": "gefen"}).status_code == 403
    finally:
        owner.put(url, params={"academic_year": year},
                  json={"meeting_duration_gefen": before.get("meeting_duration_gefen"),
                        "meeting_plan": before.get("meeting_plan")})


def test_own_call_transcript_needs_no_recordings_grant(make_client, grant):
    grant(["admin_tab_calls"])
    adv = make_client(ADVISOR)
    # Without a call time an advisor's own call can't be confirmed → refused, as before
    assert adv.get("/calls/calls/x/transcript").status_code == 403
