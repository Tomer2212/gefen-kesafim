"""Onboarding invitations (2027-01-01): the approved owner must choose a password (the גפני שלו
owner was let in with none — profile status defaulted to 'active'), every invite goes out through
our own email with a scanner-safe link (invite_emails.py), and a user Excel import is checked
before anything is sent. Fully offline: a fake database, nothing is emailed."""
import types

import pytest
from fastapi import HTTPException

import invite_emails
import support_mode
import routers.schools_router as sr
import routers.signup_router as signup


# ── a tiny fake of the supabase client ─────────────────────────────────────────

class _Query:
    def __init__(self, db, table):
        self.db, self.table, self.op, self.payload, self.filters = db, table, "select", None, []

    def select(self, *_a, **_k):
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def upsert(self, payload):
        self.op, self.payload = "upsert", payload
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def __getattr__(self, name):  # eq / ilike / in_ / order / lt / neq / limit …
        def _f(*args, **_k):
            self.filters.append((name, args))
            return self
        return _f

    def execute(self):
        self.db.calls.append((self.table, self.op, self.payload, self.filters))
        data = self.db.answer(self.table, self.op, self.payload, self.filters)
        return types.SimpleNamespace(data=data)


class FakeDB:
    def __init__(self, answers=None, existing_auth=()):
        self.answers = answers or {}
        self.calls = []
        self.existing_auth = set(existing_auth)
        self.links = []
        db = self

        class _Admin:
            def generate_link(self, params):
                db.links.append(params)
                email = params["email"]
                if params["type"] == "invite" and email in db.existing_auth:
                    raise Exception("A user with this email address has already been registered")
                db.existing_auth.add(email)
                return types.SimpleNamespace(
                    user=types.SimpleNamespace(id=f"uid-{email}"),
                    properties=types.SimpleNamespace(hashed_token=f"hash-{email}", verification_type=params["type"],
                                                     action_link="https://x.supabase.co/auth/v1/verify?..."),
                )

        self.auth = types.SimpleNamespace(admin=_Admin())

    def table(self, name):
        return _Query(self, name)

    def answer(self, table, op, payload, filters):
        fn = self.answers.get((table, op))
        if callable(fn):
            return fn(payload, filters)
        if fn is not None:
            return fn
        if op in ("insert", "upsert", "update"):
            return [payload] if isinstance(payload, dict) else payload
        return []

    def writes(self, table, op):
        return [c[2] for c in self.calls if c[0] == table and c[1] == op]


# ── invite_emails ───────────────────────────────────────────────────────────────

def test_create_link_points_at_our_page_with_token_hash(monkeypatch):
    monkeypatch.setenv("APP_URL", "https://gefenai.co.il/")
    db = FakeDB()
    link = invite_emails.create_link(db, "  New@Example.com ", full_name="דנה", role="manager")
    assert link == {"user_id": "uid-new@example.com", "existed": False, "type": "invite",
                    "url": "https://gefenai.co.il/set-password?token_hash=hash-new@example.com&type=invite"}
    assert db.links[0]["options"]["data"] == {"full_name": "דנה", "role": "manager"}


def test_create_link_existing_user_gets_recovery_link():
    db = FakeDB(existing_auth={"a@b.co"})
    link = invite_emails.create_link(db, "a@b.co")
    assert link["existed"] is True and link["type"] == "recovery"
    assert "type=recovery" in link["url"]
    with pytest.raises(invite_emails.EmailAlreadyRegistered):
        invite_emails.create_link(FakeDB(existing_auth={"a@b.co"}), "a@b.co", existing_ok=False)


def test_create_link_other_errors_are_raised():
    db = FakeDB()
    db.auth.admin.generate_link = lambda params: (_ for _ in ()).throw(Exception("network down"))
    with pytest.raises(Exception, match="network down"):
        invite_emails.create_link(db, "a@b.co")


def _gmail(monkeypatch, behaviour):
    monkeypatch.setattr(signup, "GMAIL_USER", "support@gefenai.co.il")
    monkeypatch.setattr(signup, "GMAIL_PASSWORD", "x")
    sent = []

    def fake(to, subject, html, raise_errors=False):
        if behaviour == "fail":
            raise OSError("smtp down")
        if behaviour == "blocked":
            raise support_mode.SupportSendBlocked("user_invites", "email (Gmail)")
        sent.append((to, subject, html))
    monkeypatch.setattr(signup, "_send_simple_email", fake)
    return sent


def test_send_reports_success_and_failure(monkeypatch):
    sent = _gmail(monkeypatch, "ok")
    assert invite_emails.send("X@Y.co", "דנה", "owner_welcome", "https://l/?a=1&b=2") is True
    to, subject, html = sent[0]
    assert to == "x@y.co" and "אושר" in subject
    assert 'href="https://l/?a=1&amp;b=2"' in html and "שלום דנה," in html
    _gmail(monkeypatch, "fail")
    assert invite_emails.send("x@y.co", "", "user_invite", "https://l") is False


def test_send_reraises_support_mode_block(monkeypatch):
    _gmail(monkeypatch, "blocked")
    with pytest.raises(support_mode.SupportSendBlocked):
        invite_emails.send("x@y.co", "", "user_invite", "https://l")


def test_send_without_gmail_config_is_false(monkeypatch):
    monkeypatch.setattr(signup, "GMAIL_USER", "")
    assert invite_emails.send("x@y.co", "", "user_invite", "https://l") is False


def test_email_html_escapes_names():
    html = invite_emails.email_html("user_invite", "<b>x</b>", "https://l", "ארגון & שות'")
    assert "<b>x</b>" not in html and "&lt;b&gt;" in html and "ארגון &amp; שות&#x27;" in html


# ── approving a signup request (bug 1) ─────────────────────────────────────────

REQ = {"id": "req1", "status": "pending", "org_name": "ארגון", "business_number": "1", "owner_name": "דניאל",
       "owner_email": "Daniel@Example.com", "owner_phone": "050", "business_type": None}


def _approve_db(extra=None):
    answers = {
        ("org_signup_requests", "select"): [dict(REQ)],
        ("organizations", "insert"): [{"id": "org-new"}],
    }
    answers.update(extra or {})
    return FakeDB(answers)


def test_approve_creates_pending_owner_and_reports_email(monkeypatch):
    db = _approve_db()
    monkeypatch.setattr(signup, "get_admin_client", lambda: db)
    emails = []
    monkeypatch.setattr(invite_emails, "send", lambda *a, **k: emails.append(a) or True)
    res = signup.approve_request("req1", signup.ApproveRequestIn(trial_days=14), {"is_superadmin": True})
    assert res["welcome_email_sent"] is True and res["org_id"] == "org-new"
    (profile,) = db.writes("profiles", "upsert")
    assert profile["status"] == "pending" and profile["role"] == "owner" and profile["email"] == "daniel@example.com"
    assert emails[0][2] == "owner_welcome" and "token_hash=" in emails[0][3]


def test_approve_tells_when_the_welcome_email_failed(monkeypatch):
    db = _approve_db()
    monkeypatch.setattr(signup, "get_admin_client", lambda: db)
    monkeypatch.setattr(invite_emails, "send", lambda *a, **k: False)
    res = signup.approve_request("req1", signup.ApproveRequestIn(), {"is_superadmin": True})
    assert res["welcome_email_sent"] is False
    assert db.writes("org_signup_requests", "update")[0]["status"] == "approved"


def test_approve_refuses_an_email_of_another_orgs_user(monkeypatch):
    db = _approve_db({("profiles", "select"): [{"id": "u9", "org_id": "org-other"}]})
    monkeypatch.setattr(signup, "get_admin_client", lambda: db)
    with pytest.raises(HTTPException) as e:
        signup.approve_request("req1", signup.ApproveRequestIn(), {"is_superadmin": True})
    assert e.value.status_code == 409
    assert not db.writes("organizations", "insert")


def test_resend_welcome_is_superadmin_only():
    with pytest.raises(HTTPException) as e:
        signup.resend_welcome("req1", {"is_superadmin": False})
    assert e.value.status_code == 403


def test_resend_welcome_only_while_owner_pending(monkeypatch):
    def profiles(status):
        return [{"id": "u1", "email": "daniel@example.com", "status": status}]
    approved = [dict(REQ, status="approved", org_id="org1")]
    for status, expected in (("active", 409), ("pending", None)):
        db = FakeDB({("org_signup_requests", "select"): approved, ("profiles", "select"): profiles(status)})
        monkeypatch.setattr(signup, "get_admin_client", lambda db=db: db)
        monkeypatch.setattr(invite_emails, "send", lambda *a, **k: True)
        if expected:
            with pytest.raises(HTTPException) as e:
                signup.resend_welcome("req1", {"is_superadmin": True})
            assert e.value.status_code == expected
        else:
            assert signup.resend_welcome("req1", {"is_superadmin": True})["welcome_email_sent"] is True


# ── inviting users + the import preview (bug 2) ────────────────────────────────

OWNER = {"id": "me", "role": "owner", "org_id": "org1"}


@pytest.fixture
def invite_env(monkeypatch):
    def make(answers=None, existing_auth=()):
        db = FakeDB(answers, existing_auth)
        monkeypatch.setattr(sr, "get_admin_client", lambda: db)
        monkeypatch.setattr(sr, "_check_permission", lambda *a, **k: True)
        monkeypatch.setattr(sr, "_org_name", lambda org_id: "ארגון")
        return db
    return make


def test_normalize_work_phone():
    assert sr._normalize_work_phone("501234567") == "0501234567"       # Excel dropped the 0
    assert sr._normalize_work_phone("+972-50-123-4567") == "0501234567"
    assert sr._normalize_work_phone("050-1234567") == "0501234567"
    assert sr._normalize_work_phone("") == "" and sr._normalize_work_phone(None) is None


def test_invite_new_user_is_pending_and_reports_email(invite_env, monkeypatch):
    db = invite_env()
    monkeypatch.setattr(invite_emails, "send", lambda *a, **k: False)
    res = sr.invite_user(sr.UserInviteIn(email=" Dana@X.co ", full_name="דנה", work_phone="501234567"), OWNER)
    assert res == {"ok": True, "user_id": "uid-dana@x.co", "email_sent": False}
    (profile,) = db.writes("profiles", "upsert")
    assert profile["status"] == "pending" and profile["email"] == "dana@x.co" and profile["work_phone"] == "0501234567"


@pytest.mark.parametrize("existing, message", [
    ({"id": "u1", "email": "dana@x.co", "org_id": "org1", "status": "active"}, "כבר קיים בארגון"),
    ({"id": "u1", "email": "Dana@x.co", "org_id": "org1", "status": "pending"}, "שלוח לו הזמנה שוב"),
    ({"id": "u1", "email": "dana@x.co", "org_id": "org2", "status": "active"}, "בארגון אחר"),
])
def test_invite_existing_email_gets_a_clear_409(invite_env, existing, message):
    invite_env({("profiles", "select"): [existing]})
    with pytest.raises(HTTPException) as e:
        sr.invite_user(sr.UserInviteIn(email="dana@x.co", full_name="דנה"), OWNER)
    assert e.value.status_code == 409 and message in e.value.detail
    assert "org2" not in e.value.detail


def test_invite_takes_over_an_orphan_auth_user(invite_env, monkeypatch):
    """An auth user with no profile (an old failed invite) is invited, not refused with a 503."""
    db = invite_env(existing_auth={"dana@x.co"})
    monkeypatch.setattr(invite_emails, "send", lambda *a, **k: True)
    res = sr.invite_user(sr.UserInviteIn(email="dana@x.co", full_name="דנה"), OWNER)
    assert res["email_sent"] is True and db.links[-1]["type"] == "recovery"


def test_invite_never_takes_over_another_orgs_auth_user(invite_env, monkeypatch):
    def profiles(_payload, filters):
        return [{"org_id": "org2"}] if ("eq", ("id", "uid-dana@x.co")) in filters else []
    invite_env({("profiles", "select"): profiles}, existing_auth={"dana@x.co"})
    with pytest.raises(HTTPException) as e:
        sr.invite_user(sr.UserInviteIn(email="dana@x.co", full_name="דנה"), OWNER)
    assert e.value.status_code == 409


def test_invite_rejects_invalid_email(invite_env):
    invite_env()
    with pytest.raises(HTTPException) as e:
        sr.invite_user(sr.UserInviteIn(email="not-an-email", full_name="x"), OWNER)
    assert e.value.status_code == 400


def test_import_preview_flags_every_problem(invite_env):
    invite_env({("profiles", "select"): [{"id": "u1", "email": "old@x.co", "org_id": "org1", "status": "active"}]})
    rows = [
        {"email": "a@x.co", "full_name": "א", "work_phone": "501234567"},
        {"email": "A@X.co", "full_name": "א2"},
        {"email": "old@x.co", "full_name": "ישן"},
        {"email": "bad", "full_name": "ב"},
        {"email": "", "full_name": "ג"},
        {"email": "c@x.co", "full_name": "ג", "work_phone": "12345"},
        {"email": "d@x.co", "full_name": "ד", "role": "owner"},
    ]
    out = sr.preview_user_import(sr.UserImportPreviewIn(rows=rows), {**OWNER, "role": "manager"})["rows"]
    codes = [[p["code"] for p in r["problems"]] for r in out]
    assert codes == [[], ["duplicate"], ["exists"], ["invalid_email"], ["missing"], ["invalid_phone"], ["role"]]
    assert out[0]["work_phone"] == "0501234567" and out[1]["email"] == "a@x.co"
    assert "שורה 2" in out[1]["problems"][0]["message"]


def test_import_preview_needs_invite_permission(invite_env, monkeypatch):
    invite_env()
    monkeypatch.setattr(sr, "_check_permission", lambda *a, **k: False)
    with pytest.raises(HTTPException) as e:
        sr.preview_user_import(sr.UserImportPreviewIn(rows=[]), {**OWNER, "role": "manager"})
    assert e.value.status_code == 403


def test_profiles_by_email_is_case_insensitive_and_batched():
    """Stored emails aren't all lowercase — the lookup is ilike (never .in_), 40 per request."""
    stored = [{"id": f"u{i}", "email": f"User{i}@X.co", "org_id": "org1", "status": "active"} for i in range(45)]
    db = FakeDB({("profiles", "select"): lambda _p, filters: stored})
    out = sr._profiles_by_email(db, [f"user{i}@x.co" for i in range(45)] + ["USER0@x.co"])
    assert len(out) == 45 and out["user3@x.co"]["id"] == "u3"
    ors = [f for c in db.calls for f in c[3] if f[0] == "or_"]
    assert len(ors) == 2 and ors[0][1][0].count("email.ilike.") == 40
    assert not [f for c in db.calls for f in c[3] if f[0] == "in_"]
