"""Superadmin support mode (support_mode.py): only a superadmin (checked from the DB profile)
may act inside another org through X-Support-Org; inside it they see that org only; and nothing
written in support mode carries the superadmin's id or rings a bell in the org.

The real get_current_user + middleware run here — only the JWT decode and the profile read are
faked, so the header check itself is what's under test."""
import time

import pytest
from fastapi.testclient import TestClient

import auth
import meeting_activity
import school_activity
import support_mode
from auth import get_current_user
from main import app
from supabase_client import get_admin_client

from conftest import ORG_A_ID, ORG_A_SCHOOL_ID, ORG_B_ID

SUPER_ID = "11111111-2222-4333-8444-555555555555"   # not a real profile — nothing is written as it
OWN_ORG = "22222222-3333-4444-8555-666666666666"


def _profile(is_superadmin: bool) -> dict:
    return {
        "role": "owner", "full_name": "Super Admin", "gender": None, "birth_date": None,
        "avatar_storage_key": None, "org_id": OWN_ORG, "status": "active",
        "is_superadmin": is_superadmin, "onboarding_dismissed": {},
        "notification_preferences": {}, "work_phone": None, "control_domains": [],
        "control_domain_levels": {}, "mfa_enabled": False, "_cached_at": time.monotonic(),
    }


@pytest.fixture
def as_caller(monkeypatch):
    """as_caller(is_superadmin) -> a TestClient whose token decodes to SUPER_ID."""
    app.dependency_overrides.pop(get_current_user, None)
    monkeypatch.setattr(auth, "_decode_token", lambda _t: {"sub": SUPER_ID, "email": "x@x"})
    records = []  # (args, kwargs) of every private-log write
    monkeypatch.setattr(support_mode, "record", lambda *a, **k: records.append((a, k)))

    def _make(is_superadmin: bool) -> TestClient:
        monkeypatch.setattr(auth, "_get_profile", lambda _uid: _profile(is_superadmin))
        client = TestClient(app)
        client.headers.update({"Authorization": "Bearer fake"})
        return client
    _make.records = records
    yield _make
    app.dependency_overrides.pop(get_current_user, None)


def test_non_superadmin_header_refused(as_caller):
    client = as_caller(False)
    r = client.get("/schools/users/me", headers={support_mode.HEADER: ORG_B_ID})
    assert r.status_code == 403


def test_unknown_or_malformed_org_refused(as_caller):
    client = as_caller(True)
    assert client.get("/schools/users/me", headers={support_mode.HEADER: "not-a-uuid"}).status_code == 403
    assert client.get("/schools/users/me",
                      headers={support_mode.HEADER: "00000000-0000-4000-8000-000000000000"}).status_code == 403


def test_superadmin_acts_as_owner_of_chosen_org(as_caller):
    client = as_caller(True)
    me = client.get("/schools/users/me", headers={support_mode.HEADER: ORG_B_ID})
    assert me.status_code == 200
    body = me.json()
    assert body["org_id"] == ORG_B_ID
    assert body["role"] == "owner"
    assert body["full_name"] == support_mode.SYSTEM_NAME
    assert body["support_mode"] is True


def test_without_header_superadmin_stays_in_own_org(as_caller):
    client = as_caller(True)
    me = client.get("/schools/users/me")
    assert me.status_code == 200
    assert me.json()["org_id"] == OWN_ORG
    assert not me.json().get("support_mode")


def test_support_mode_sees_only_the_chosen_org(as_caller):
    client = as_caller(True)
    headers = {support_mode.HEADER: ORG_B_ID}
    # Another org's school is out of reach.
    assert client.get(f"/schools/{ORG_A_SCHOOL_ID}", headers=headers).status_code in (403, 404)
    # The school list holds only the chosen org's schools.
    r = client.get("/schools/", headers=headers)
    assert r.status_code == 200
    rows = r.json()
    rows = rows.get("schools", rows) if isinstance(rows, dict) else rows
    ids = [s["id"] for s in rows if isinstance(s, dict) and s.get("id")]
    if ids:
        orgs = {s["org_id"] for s in get_admin_client().table("schools").select("org_id").in_("id", ids).execute().data}
        assert orgs == {ORG_B_ID}
        assert ORG_A_ID not in orgs


def test_scrub_removes_support_user_everywhere():
    token = support_mode.begin(SUPER_ID, ORG_B_ID)
    try:
        payload = {"author_id": SUPER_ID, "advisor_ids": [SUPER_ID, "other"],
                   "meta": {"by": SUPER_ID, "list": [{"user_id": SUPER_ID}]}, "name": "x"}
        assert support_mode.scrub("meetings", payload) == {
            "author_id": None, "advisor_ids": ["other"],
            "meta": {"by": None, "list": [{"user_id": None}]}, "name": "x"}
        assert support_mode.scrub("run_states", payload) == payload  # private table untouched
        assert support_mode.actor(SUPER_ID) is None
        assert support_mode.actor("other") == "other"
        assert support_mode.is_silent("notifications")
    finally:
        support_mode.end(token)
    assert support_mode.scrub("meetings", {"a": SUPER_ID}) == {"a": SUPER_ID}  # outside support mode
    assert not support_mode.is_silent("notifications")


def test_activity_logs_record_system_not_the_superadmin():
    token = support_mode.begin(SUPER_ID, ORG_B_ID)
    try:
        ev = school_activity.build_event(school_id="s", org_id=ORG_B_ID, actor_id=SUPER_ID,
                                         source="school_card", action="deleted")
        assert ev["actor_id"] is None and ev["actor_type"] == "system"
        mev = meeting_activity.build_event(meeting_id="m", school_id="s", org_id=ORG_B_ID,
                                           actor_id=SUPER_ID, actor_type="user", source="admin", action="deleted")
        assert mev["actor_id"] is None and mev["actor_type"] == "system"
    finally:
        support_mode.end(token)


def test_no_bell_notification_written_in_support_mode():
    token = support_mode.begin(SUPER_ID, ORG_B_ID)
    try:
        res = get_admin_client().table("notifications").insert({"type": "support_mode_test"}).execute()
    finally:
        support_mode.end(token)
    assert res.data == []  # never sent to the DB
    left = get_admin_client().table("notifications").select("id").eq("type", "support_mode_test").execute().data
    assert left == []


def test_write_in_support_mode_has_no_author_and_stays_in_org(as_caller):
    """A real write through the API: the note lands in the chosen org with no author
    (SUPER_ID isn't even a profile — the insert would fail on its FK if the id got through),
    and the other org's school can't be written to."""
    from conftest import ORG_B_SCHOOL_ID
    client = as_caller(True)
    headers = {support_mode.HEADER: ORG_B_ID}
    denied = client.post(f"/schools/{ORG_A_SCHOOL_ID}/notes", headers=headers,
                         json={"note_type": "general", "content": "support-mode test"})
    assert denied.status_code in (403, 404)
    r = client.post(f"/schools/{ORG_B_SCHOOL_ID}/notes", headers=headers,
                    json={"note_type": "general", "content": "support-mode test"})
    assert r.status_code == 200, r.text
    note_id = r.json()["id"]
    try:
        row = get_admin_client().table("school_notes").select("author_id, school_id").eq("id", note_id).execute().data[0]
        assert row["author_id"] is None
        assert row["school_id"] == ORG_B_SCHOOL_ID
    finally:
        get_admin_client().table("school_notes").delete().eq("id", note_id).execute()


# --- outward sends: asked before anything runs ---------------------------------------------

def test_send_routes_mapping():
    uuid_ = "07dd3331-0197-4ce0-8aae-ed1f3590c302"
    assert support_mode.route_categories("PUT", f"/schools/{uuid_}/meetings/abc") == {support_mode.ADVISOR_CALENDARS}
    assert support_mode.route_categories("POST", "/tasks/") == {support_mode.SCHOOL_MESSAGES}
    assert support_mode.route_categories("POST", "/schools/users/invite") == {support_mode.USER_INVITES}
    assert support_mode.route_categories("PUT", "/schools/bulk-field") == set()
    assert support_mode.route_categories("GET", f"/schools/{uuid_}/meetings") == set()


def test_meeting_create_needs_confirmation_before_running(as_caller):
    from conftest import ORG_B_SCHOOL_ID
    client = as_caller(True)
    before = get_admin_client().table("meetings").select("id", count="exact").eq("school_id", ORG_B_SCHOOL_ID).execute().count
    r = client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings", headers={support_mode.HEADER: ORG_B_ID},
                    json={"meeting_date": "2027-03-01", "meeting_type": "gefen"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "support_confirm_send"
    assert r.json()["detail"]["categories"] == [support_mode.ADVISOR_CALENDARS]
    after = get_admin_client().table("meetings").select("id", count="exact").eq("school_id", ORG_B_SCHOOL_ID).execute().count
    assert after == before  # nothing ran


def test_unconfirmed_outward_call_is_blocked(monkeypatch):
    import httpx
    recorded = []
    monkeypatch.setattr(support_mode, "record", lambda *a, **k: recorded.append(a))
    token = support_mode.begin(SUPER_ID, ORG_B_ID)
    try:
        with pytest.raises(support_mode.SupportSendBlocked):
            httpx.Client().post("https://api.resend.com/emails", json={})
        with pytest.raises(support_mode.SupportSendBlocked):
            httpx.Client().patch("https://graph.microsoft.com/v1.0/users/x/events/y", json={})
    finally:
        support_mode.end(token)
    assert [a[2] for a in recorded] == ["blocked_send", "blocked_send"]
    # Confirmed → passes the guard (no network: the guard is the only thing under test).
    token = support_mode.begin(SUPER_ID, ORG_B_ID, confirmed=frozenset({support_mode.SCHOOL_MESSAGES}))
    try:
        support_mode.outward_guard(support_mode.SCHOOL_MESSAGES, "email")
        with pytest.raises(support_mode.SupportSendBlocked):
            support_mode.outward_guard(support_mode.ADVISOR_CALENDARS, "event")
    finally:
        support_mode.end(token)
    support_mode.outward_guard(support_mode.ADVISOR_CALENDARS, "event")  # outside support mode: nothing


# --- views write nothing -------------------------------------------------------------------

def test_view_request_writes_nothing():
    fake_school = "00000000-0000-4000-8000-0000000000aa"
    token = support_mode.begin(SUPER_ID, ORG_B_ID, view=True)
    try:
        res = get_admin_client().table("school_notes").insert(
            {"school_id": fake_school, "note_type": "general", "content": "view"}).execute()
    finally:
        support_mode.end(token)
    assert res.data and res.data[0]["content"] == "view"  # answered as if written…
    assert get_admin_client().table("school_notes").select("id").eq("school_id", fake_school).execute().data == []  # …not written


def test_view_adopt_creates_nothing(as_caller):
    client = as_caller(True)
    headers = {support_mode.HEADER: ORG_B_ID}
    r = client.post("/clients/adopt", headers=headers, params={"view": "true"},
                    json={"type": "district", "key": "מחוז שלא קיים"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "support_view_only"
    r = client.post("/directory/schools/00000000-0000-4000-8000-0000000000bb/adopt", headers=headers,
                    params={"view": "true"})
    assert r.status_code in (403, 409)  # 403 only when the org has the directory turned off


def test_confirmed_meeting_create_runs_and_names_no_one(as_caller):
    """After the superadmin confirms, the action runs — and its meeting + activity log carry
    no user (SUPER_ID isn't a profile: an id that got through would fail the FK)."""
    from conftest import ORG_B_SCHOOL_ID
    client = as_caller(True)
    headers = {support_mode.HEADER: ORG_B_ID, support_mode.CONFIRM_HEADER: support_mode.ADVISOR_CALENDARS}
    r = client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings", headers=headers,
                    json={"meeting_date": "2027-03-01", "meeting_type": "gefen", "advisor_ids": []})
    assert r.status_code == 200, r.text
    meeting_id = r.json()["id"]
    db = get_admin_client()
    try:
        row = db.table("meetings").select("created_by, school_id").eq("id", meeting_id).execute().data[0]
        assert row["created_by"] is None and row["school_id"] == ORG_B_SCHOOL_ID
        acts = db.table("meeting_activity").select("actor_id, actor_type").eq("meeting_id", meeting_id).execute().data
        assert acts and all(a["actor_id"] is None and a["actor_type"] == "system" for a in acts)
    finally:
        db.table("meeting_activity").delete().eq("meeting_id", meeting_id).execute()
        db.table("meetings").delete().eq("id", meeting_id).execute()



# --- the private log: one visit, only real changes ------------------------------------------

def _wait_for(predicate, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_request_that_writes_nothing_is_not_logged(as_caller):
    client = as_caller(True)
    headers = {support_mode.HEADER: ORG_B_ID, support_mode.VISIT_HEADER: "33333333-4444-4555-8666-777777777777"}
    r = client.post("/sessions/register", headers=headers, json={"device_id": "44444444-5555-4666-8777-888888888888"})
    assert r.status_code == 200
    assert client.get("/schools/users/me", headers=headers).status_code == 200
    time.sleep(0.3)
    assert [a for a, _ in as_caller.records if a[2] == "action"] == []
    # …and the device was not registered in the client org (it would list the superadmin under "חיבורים").
    assert get_admin_client().table("user_sessions").select("id").eq("device_id", "44444444-5555-4666-8777-888888888888").execute().data == []


def test_write_is_logged_with_its_tables_and_visit(as_caller):
    from conftest import ORG_B_SCHOOL_ID
    client = as_caller(True)
    visit = "33333333-4444-4555-8666-777777777777"
    r = client.post(f"/schools/{ORG_B_SCHOOL_ID}/notes",
                    headers={support_mode.HEADER: ORG_B_ID, support_mode.VISIT_HEADER: visit},
                    json={"note_type": "general", "content": "support-mode log test"})
    assert r.status_code == 200, r.text
    try:
        assert _wait_for(lambda: any(a[2] == "action" for a, _ in as_caller.records))
        args, kwargs = next((a, k) for a, k in as_caller.records if a[2] == "action")
        assert kwargs["visit_id"] == visit
        assert "school_notes" in kwargs["tables"]
        assert args[4] == f"/schools/{ORG_B_SCHOOL_ID}/notes"
    finally:
        get_admin_client().table("school_notes").delete().eq("id", r.json()["id"]).execute()


def test_own_attendance_refused_in_support_mode(as_caller):
    client = as_caller(True)
    r = client.get("/attendance/my", headers={support_mode.HEADER: ORG_B_ID})
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "support_mode"


def test_write_after_the_answer_joins_the_same_action(monkeypatch):
    """A write made by the request's background work after the answer went out (e.g. a check saved
    by _process) is added to that request's one action row — or creates it."""
    rows = []
    monkeypatch.setattr(support_mode, "record", lambda *a, **k: rows.append((a, k)))
    token = support_mode.begin("u", ORG_B_ID, visit_id="v")
    ctx = support_mode.current()
    try:
        assert support_mode.finish_request(ctx, "POST", "/analyze/upload", 200) is False
        support_mode.note_write("check_logs")
        support_mode.note_write("check_logs")  # nothing new — no rewrite
        support_mode.note_write("school_activity")
    finally:
        support_mode.end(token)
    assert len(rows) == 2
    (a1, k1), (a2, k2) = rows
    assert a1[2] == "action" and a1[4] == "/analyze/upload" and k1["visit_id"] == "v"
    assert k1["row_id"] == k2["row_id"]
    assert k2["tables"] == {"check_logs", "school_activity"}


def test_visits_list_groups_one_visit(make_client):
    """GET /signup/support/visits: one row per entry, with its actions / blocked sends counted
    (rows written straight to the log under the real superadmin, removed afterwards)."""
    db = get_admin_client()
    supers = db.table("profiles").select("id, org_id").eq("is_superadmin", True).limit(1).execute().data
    if not supers:
        pytest.skip("no superadmin profile")
    me = supers[0]
    import uuid as _uuid
    visit = str(_uuid.uuid4())
    rows = [
        {"id": visit, "visit_id": visit, "kind": "enter"},
        {"id": str(_uuid.uuid4()), "visit_id": visit, "kind": "action", "method": "POST",
         "path": "/schools/x/notes", "tables": ["school_notes"]},
        {"id": str(_uuid.uuid4()), "visit_id": visit, "kind": "action", "method": "PUT",
         "path": "/schools/x", "tables": ["schools"]},
        {"id": str(_uuid.uuid4()), "visit_id": visit, "kind": "blocked_send", "path": "school_messages: email"},
        {"id": str(_uuid.uuid4()), "visit_id": visit, "kind": "exit"},
    ]
    db.table("support_access_log").insert([{**r, "user_id": me["id"], "org_id": ORG_B_ID} for r in rows]).execute()
    try:
        client = make_client({"id": me["id"], "org_id": me["org_id"], "role": "owner", "is_superadmin": True})
        data = client.get("/signup/support/visits").json()
        v = next(x for x in data["visits"] if x["visit_id"] == visit)
        assert v["action_count"] == 2 and v["blocked_count"] == 1 and v["exited_at"]
        actions = client.get(f"/signup/support/visits/{visit}/actions").json()["actions"]
        assert [a["kind"] for a in actions].count("action") == 2
        # Another user's visit id is never readable.
        other = make_client({"id": SUPER_ID, "org_id": ORG_B_ID, "role": "owner", "is_superadmin": True})
        assert other.get(f"/signup/support/visits/{visit}/actions").status_code == 404
    finally:
        db.table("support_access_log").delete().eq("visit_id", visit).execute()
