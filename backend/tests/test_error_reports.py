"""Error reports to support (error_reports.py, routers/support_errors_router.py).

Pure parts (fingerprint, redaction, titles) run offline. The rest writes real rows in the live
project — every test cleans up the groups it created (fingerprints carry a random marker) and the
email send is always faked."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

import error_reports
from auth import get_current_user
from main import app
from supabase_client import get_admin_client

ORG_B_ID = "b716cf8c-7b35-44f8-98ff-e0a1cc584d72"
ORG_B_OWNER = {"id": "616b3e32-b981-4cf9-a448-ef18cf7e475f", "org_id": ORG_B_ID, "role": "owner",
               "notification_preferences": {}}
ORG_B_MANAGER = {"id": "c2de1a78-c807-41c2-90d3-0f6f191f7171", "org_id": ORG_B_ID, "role": "manager",
                 "notification_preferences": {"show_error_popup": False}}

TB = '''Traceback (most recent call last):
  File "/opt/venv/lib/python3.11/site-packages/starlette/routing.py", line 5, in app
  File "/app/backend/routers/schools_router.py", line 120, in list_schools
KeyError: 'name'
'''


# ---------------------------------------------------------------------------
# Pure
# ---------------------------------------------------------------------------

def test_fingerprint_ignores_ids_and_numbers():
    a = {"source": "server", "kind": "server_exception", "server_traceback": TB,
         "http": {"path": f"/schools/{uuid.uuid4()}/meetings/12"}}
    b = {"source": "server", "kind": "server_exception", "server_traceback": TB.replace("line 120", "line 133"),
         "http": {"path": f"/schools/{uuid.uuid4()}/meetings/99"}}
    assert error_reports.fingerprint(a) == error_reports.fingerprint(b)
    assert "schools_router.list_schools" in error_reports.fingerprint(a)


def test_http_fingerprint_by_route_and_status():
    a = {"source": "frontend", "kind": "http", "http": {"method": "post", "path": f"/analyze/result/{uuid.uuid4()}", "status": 500}}
    b = {"source": "frontend", "kind": "http", "http": {"method": "POST", "path": f"/analyze/result/{uuid.uuid4()}", "status": 500}}
    c = {**b, "http": {**b["http"], "status": 502}}
    assert error_reports.fingerprint(a) == error_reports.fingerprint(b) != error_reports.fingerprint(c)


def test_js_fingerprint_drops_build_hash():
    s1 = "TypeError: x\n    at MeetingRow (https://gefenai.co.il/assets/index-Bq3kZ9xY.js:12:34)"
    s2 = "TypeError: x\n    at MeetingRow (https://gefenai.co.il/assets/index-Zz81LmQq.js:99:1)"
    r1 = {"source": "frontend", "kind": "js", "message": "Cannot read 'a' of undefined (row 5)", "stack": s1}
    r2 = {"source": "frontend", "kind": "js", "message": "Cannot read 'b' of undefined (row 7)", "stack": s2}
    assert error_reports.fingerprint(r1) == error_reports.fingerprint(r2)


def test_redact_hides_secrets():
    out = error_reports.redact({
        "Authorization": "Bearer abc.def",
        "body": "password=123&x=1",
        "nested": [{"api_key": "k"}, "token: zzz", "eyJhbGciOiJ.eyJzdWIiOiJhYmMi.c2lnbmF0dXJlMTI"],
        "ok": "שלום",
    })
    text = json.dumps(out, ensure_ascii=False)
    assert "abc.def" not in text and "123" not in text and "zzz" not in text and "eyJhbGciOiJ" not in text
    assert out["ok"] == "שלום" and out["nested"][0]["api_key"] == error_reports.HIDDEN


def test_email_contains_the_essentials():
    report = {"id": str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat(), "kind": "http",
              "route_label": "כרטיס בית ספר", "url": "https://x/school/1", "message": "Request failed",
              "user_visible": True,
              "http": {"method": "POST", "path": "/analyze/upload", "status": 500, "duration_ms": 1200},
              "breadcrumbs": [{"t": 1000, "type": "click", "text": "לחץ על 'הרץ בדיקה'"},
                              {"t": 3000, "type": "req", "text": "POST /analyze/upload → 500"}],
              "console": [{"level": "error", "text": "boom"}],
              "context": {"browser": "Chrome 120", "stale_version": True}}
    group = {"title": "בקשה לשרת נכשלה: POST /analyze/upload (500)", "count": 3, "user_ids": ["a", "b"], "org_ids": ["o"]}
    people = {"user": {"full_name": "דנה", "email": "d@x.co", "role": "advisor", "work_phone": "050"},
              "org": {"name": "ארגון"}, "school": {"name": "בית ספר", "symbol": "123"}}
    subject, body = error_reports.build_email(report, group, people)
    assert "דנה" in subject and "ארגון" in subject
    for needed in ("הרץ בדיקה", "/analyze/upload", "boom", "Chrome 120", "לשונית ישנה", "050", "בית ספר 123"):
        assert needed in body


# ---------------------------------------------------------------------------
# Live DB (faked send)
# ---------------------------------------------------------------------------

@pytest.fixture
def sent(monkeypatch):
    mails = []
    monkeypatch.setattr(error_reports, "_send", lambda subject, body, attachments=None: mails.append((subject, body, attachments)))
    # A delayed flush (waiting for the browser's side) is left to the test; an immediate one runs now.
    monkeypatch.setattr(error_reports, "flush_async", lambda rid, delay=0: None if delay else error_reports.flush(rid))
    monkeypatch.setattr(error_reports, "send_note_email_async", lambda rid: error_reports.send_note_email(rid))
    monkeypatch.setattr(error_reports, "_notify_superadmins", lambda *a, **k: None)
    return mails


@pytest.fixture
def cleanup():
    group_ids = []
    yield group_ids
    db = get_admin_client()
    for gid in group_ids:
        try:
            rows = db.table("error_reports").select("screenshot_key, user_files").eq("group_id", gid).execute().data or []
            keys = [r["screenshot_key"] for r in rows if r.get("screenshot_key")]
            keys += [f["key"] for r in rows for f in r.get("user_files") or []]
            if keys:
                db.storage.from_(error_reports.BUCKET).remove(keys)
            db.table("error_groups").delete().eq("id", gid).execute()
        except Exception:
            pass


def _client(user):
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app, raise_server_exceptions=False)


def _marker() -> str:
    return "zz" + "".join(chr(ord("a") + (b % 26)) for b in uuid.uuid4().bytes[:10])


@pytest.mark.real_error_reports
def test_first_occurrence_emails_repeat_waits_for_summary(sent, cleanup):
    m = _marker()
    report = {"source": "frontend", "kind": "js", "message": f"boom {m}", "user_id": ORG_B_OWNER["id"], "org_id": ORG_B_ID}
    first = error_reports.record(report)
    cleanup.append(first["group_id"])
    assert first["email"] is True
    assert error_reports.flush(first["id"]) is True
    assert len(sent) == 1
    second = error_reports.record(report)
    assert second["group_id"] == first["group_id"] and second["email"] is False
    group = get_admin_client().table("error_groups").select("count").eq("id", first["group_id"]).execute().data[0]
    assert group["count"] == 2

    # The hourly summary: pretend the first email went out over an hour ago.
    db = get_admin_client()
    db.table("error_groups").update({"last_emailed_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()}) \
        .eq("id", first["group_id"]).execute()
    assert error_reports._digest(db, datetime.now(timezone.utc)) >= 1
    assert any("סיכום" in s for s, _, _ in sent)


@pytest.mark.real_error_reports
def test_resolved_group_emails_again_when_it_recurs(sent, cleanup):
    m = _marker()
    report = {"source": "frontend", "kind": "js", "message": f"boom {m}", "user_id": ORG_B_OWNER["id"], "org_id": ORG_B_ID}
    first = error_reports.record(report)
    cleanup.append(first["group_id"])
    get_admin_client().table("error_groups").update({"status": "resolved"}).eq("id", first["group_id"]).execute()
    again = error_reports.record(report)
    assert again["email"] is True
    status = get_admin_client().table("error_groups").select("status").eq("id", first["group_id"]).execute().data[0]
    assert status["status"] == "new"


@pytest.mark.real_error_reports
def test_daily_cap_moves_email_to_summary(sent, cleanup, monkeypatch):
    monkeypatch.setattr(error_reports, "DAILY_EMAIL_CAP", 0)
    res = error_reports.record({"source": "frontend", "kind": "js", "message": f"x {_marker()}", "org_id": ORG_B_ID})
    cleanup.append(res["group_id"])
    assert error_reports.flush(res["id"]) is False and not sent
    row = get_admin_client().table("error_reports").select("email_state").eq("id", res["id"]).execute().data[0]
    assert row["email_state"] == "grouped"


@pytest.mark.real_error_reports
def test_server_crash_and_browser_report_become_one(sent, cleanup):
    m = _marker()

    def _crash(request: Request):
        # What auth.get_current_user records (the override below bypasses it); proves the
        # handler sees the endpoint's request state.
        request.state.error_user = {"id": ORG_B_OWNER["id"], "org_id": ORG_B_ID}
        raise RuntimeError(f"test crash {m}")

    app.add_api_route(f"/__test_crash_{m}", _crash, methods=["GET"])
    try:
        resp = _client(ORG_B_OWNER).get(f"/__test_crash_{m}", headers={"Origin": "http://localhost:5173"})
    finally:
        app.router.routes = [r for r in app.router.routes if getattr(r, "path", "") != f"/__test_crash_{m}"]
    assert resp.status_code == 503
    request_id = resp.json()["request_id"]
    assert request_id and resp.headers.get("X-Request-Id") == request_id

    db = get_admin_client()
    server = db.table("error_reports").select("*").eq("correlation_key", f"req:{request_id}").execute().data
    assert len(server) == 1 and "RuntimeError" in server[0]["server_traceback"]
    cleanup.append(server[0]["group_id"])
    assert server[0]["email_state"] == "pending" and not sent  # waits for the browser's side
    assert server[0]["user_id"] == ORG_B_OWNER["id"] and server[0]["org_id"] == ORG_B_ID

    payload = {"kind": "http", "correlation_key": f"req:{request_id}", "user_visible": True,
               "route_label": "דף הבית", "http": {"method": "GET", "path": f"/__test_crash_{m}", "status": 503},
               "breadcrumbs": [{"t": 1, "type": "click", "text": "לחיצה"}], "console": [{"level": "error", "text": "x"}],
               "context": {"browser": "Chrome"}}
    res = _client(ORG_B_OWNER).post("/support-errors/report", data={"payload": json.dumps(payload)},
                                    files={"screenshot": ("s.jpg", b"\xff\xd8\xff" + b"0" * 100, "image/jpeg")})
    assert res.status_code == 200 and res.json()["report_id"] == server[0]["id"]
    assert res.json()["show_popup"] is True
    merged = db.table("error_reports").select("*").eq("id", server[0]["id"]).execute().data[0]
    assert merged["breadcrumbs"] and merged["user_visible"] and merged["screenshot_key"]
    assert merged["email_state"] == "sent" and len(sent) == 1
    assert sent[0][2] and sent[0][2][0][0].endswith(".jpg")  # the screenshot is attached


@pytest.mark.real_error_reports
def test_popup_respects_the_users_choice(sent, cleanup):
    payload = {"kind": "js", "message": f"x {_marker()}", "user_visible": True}
    res = _client(ORG_B_MANAGER).post("/support-errors/report", data={"payload": json.dumps(payload)})
    assert res.status_code == 200 and res.json()["show_popup"] is False
    cleanup.append(get_admin_client().table("error_reports").select("group_id").eq("id", res.json()["report_id"]).execute().data[0]["group_id"])


@pytest.mark.real_error_reports
def test_note_only_by_its_owner_and_emails_again(sent, cleanup):
    payload = {"kind": "js", "message": f"x {_marker()}", "user_visible": True}
    rid = _client(ORG_B_OWNER).post("/support-errors/report", data={"payload": json.dumps(payload)}).json()["report_id"]
    cleanup.append(get_admin_client().table("error_reports").select("group_id").eq("id", rid).execute().data[0]["group_id"])
    other = _client(ORG_B_MANAGER).post(f"/support-errors/{rid}/note", data={"text": "לא שלי"})
    assert other.status_code == 404
    before = len(sent)
    own = _client(ORG_B_OWNER).post(f"/support-errors/{rid}/note", data={"text": "ניסיתי להעלות קובץ"},
                                    files=[("files", ("a.png", b"\x89PNG" + b"0" * 50, "image/png"))])
    assert own.status_code == 200
    assert len(sent) == before + 1 and "הוסיף/ה פרטים" in sent[-1][0]
    row = get_admin_client().table("error_reports").select("user_note, user_files").eq("id", rid).execute().data[0]
    assert row["user_note"] == "ניסיתי להעלות קובץ" and len(row["user_files"]) == 1


def test_superadmin_endpoints_refuse_others():
    client = _client({**ORG_B_OWNER, "is_superadmin": False})
    assert client.get("/support-errors/groups").status_code == 403
    assert client.get(f"/support-errors/reports/{uuid.uuid4()}").status_code == 403
    assert client.patch(f"/support-errors/groups/{uuid.uuid4()}", json={"status": "resolved"}).status_code == 403


def test_business_kind_is_not_accepted():
    res = _client(ORG_B_OWNER).post("/support-errors/report", data={"payload": json.dumps({"kind": "conflict"})})
    assert res.status_code == 200 and res.json()["report_id"] is None


@pytest.fixture(autouse=True)
def _drop_override():
    yield
    app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.real_error_reports
def test_browser_report_of_a_retried_crash_joins_the_waiting_email(sent, cleanup):
    # main.jsx retries a crashed read: the server stores one report per attempt (new request ids);
    # the browser names the LAST one, yet the email waits on the first — it must get the browser's side.
    m = _marker()
    base = {"source": "server", "kind": "server_exception", "server_traceback": TB.replace("KeyError", f"KeyError{m}"),
            "user_id": ORG_B_OWNER["id"], "org_id": ORG_B_ID, "http": {"method": "GET", "path": "/x"}}
    first = error_reports.record({**base, "correlation_key": f"req:{m}aaaa1111"})
    cleanup.append(first["group_id"])
    last = error_reports.record({**base, "correlation_key": f"req:{m}bbbb2222"})
    assert first["email"] and not last["email"]
    joined = error_reports.record({"source": "frontend", "kind": "http", "correlation_key": f"req:{m}bbbb2222",
                                   "user_id": ORG_B_OWNER["id"], "org_id": ORG_B_ID, "user_visible": True,
                                   "breadcrumbs": [{"t": 1, "type": "click", "text": "x"}]})
    assert joined["id"] == first["id"] and joined["email"] is True
    row = get_admin_client().table("error_reports").select("breadcrumbs").eq("id", first["id"]).execute().data[0]
    assert row["breadcrumbs"]


@pytest.mark.real_error_reports
def test_no_summary_while_the_first_email_waits(sent, cleanup):
    db = get_admin_client()
    report = {"source": "frontend", "kind": "js", "message": f"x {_marker()}", "org_id": ORG_B_ID}
    first = error_reports.record(report)           # pending (not flushed yet)
    cleanup.append(first["group_id"])
    error_reports.record(report)                   # a repeat → count 2 > count_at_last_email 0
    error_reports._digest(db, datetime.now(timezone.utc))
    assert not any("סיכום" in s for s, _, _ in sent)


@pytest.mark.real_error_reports
def test_emergency_email_when_nothing_can_be_stored(monkeypatch):
    # The database is what's failing: the report can't be stored, so support is emailed directly —
    # once per EMERGENCY_EVERY per worker, never a flood.
    mails = []
    monkeypatch.setattr(error_reports, "_send", lambda subject, body, attachments=None: mails.append(subject))
    monkeypatch.setattr(error_reports, "record", lambda *_a, **_k: None)
    monkeypatch.setattr(error_reports, "_last_emergency", 0.0)

    class _Now:
        def __init__(self, target, daemon=None, **_k):
            self.target = target
        def start(self):
            self.target()
    monkeypatch.setattr(error_reports.threading, "Thread", _Now)
    crash = {"source": "server", "kind": "server_exception", "server_traceback": TB}
    assert error_reports.record_and_schedule(crash, wait_for_browser=True) is None
    error_reports.record_and_schedule(crash, wait_for_browser=True)
    assert len(mails) == 1 and "דחופה" in mails[0]
