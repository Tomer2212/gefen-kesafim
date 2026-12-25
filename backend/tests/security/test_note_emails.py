"""שליחת הערת פגישה במייל (routers/note_emails_router.py, note_emails.py).

Cross-org: every endpoint rejects another org's school/meeting/note. Same org: the author drafts,
attaches and sends (Graph mocked — nothing is really emailed); anyone else is refused. Plus the
pure helpers, the bounce check and the note edit/delete org check added with it.
"""
from datetime import datetime, timedelta, timezone

import pytest

import note_emails
from conftest import ORG_A_MEETING_ID, ORG_A_MEETING_SCHOOL_ID, ORG_B_MANAGER_ID, ORG_B_OWNER_ID, ORG_B_SCHOOL_ID


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def test_clean_recipients_validates_and_dedupes():
    out = note_emails.clean_recipients([
        {"email": " Rina@School.org.il ", "name": "רינה", "label": "מזכירה", "kind": "contact"},
        {"email": "rina@school.org.il"},
        {"email": "ext@gmail.com", "kind": "weird"},
    ])
    assert [r["email"] for r in out] == ["Rina@School.org.il", "ext@gmail.com"]
    assert out[1]["kind"] == "free"
    with pytest.raises(ValueError):
        note_emails.clean_recipients([{"email": "rina@gmial"}])
    to = note_emails.clean_recipients([{"email": "a@b.co"}])
    assert note_emails.drop_cc_duplicates(to, note_emails.clean_recipients([{"email": "A@b.co"}, {"email": "c@d.co"}])) == \
        [{"email": "c@d.co", "name": None, "label": None, "kind": "free"}]


def test_email_body_keeps_formatting_and_flattens_tasks():
    html = ('<p style="text-align: right">שלום <strong>רינה</strong> '
            '<span data-type="mention" data-id="x" data-label="דוד">@דוד</span></p><p></p>'
            '<ul data-type="taskList"><li data-checked="true"><label><input type="checkbox" checked></label>'
            '<div><p>להעלות קבצים</p></div></li></ul>')
    out = note_emails.email_body_html(html)
    assert '<strong>רינה</strong>' in out and "@דוד" in out
    assert "☑" in out and "<input" not in out
    assert 'dir="rtl"' in out and "גפן AI" not in out  # the advisor's own email, not branded
    assert "<br /></p>" in out


def test_email_body_highlight_goes_out_as_span():
    """Outlook / Exchange drop <mark> — a highlight must reach the email as a span with a hex
    background (2026-12-25, גפני שלו: the yellow highlight vanished from the sent email)."""
    html = ('<p><strong><mark data-color="#fef08a" style="background-color:rgb(254, 240, 138);color:inherit">חשוב</mark></strong>'
            ' <mark>בלי צבע</mark> <span style="color: rgb(220, 38, 38)">אדום</span></p>')
    out = note_emails.email_body_html(html)
    assert "<mark" not in out and "</mark>" not in out
    assert 'background-color:#fef08a' in out.replace(" ", "")
    assert "rgb(" not in out and "inherit" not in out
    assert "#dc2626" in out
    assert out.count("<span") == out.count("</span>")


def test_render_subject():
    v = {"meeting_type": "גפן", "meeting_date": "22/12/2026", "school_name": "אולפנה", "school_symbol": "210690",
         "city": "", "sender_name": "גל"}
    assert note_emails.render_subject(None, v) == "סיכום פגישת גפן 22/12/2026 - אולפנה 210690"
    assert note_emails.render_subject(None, {**v, "meeting_type": "", "school_symbol": ""}) == "סיכום פגישת 22/12/2026 - אולפנה"
    assert note_emails.render_subject("{city} - {school_name} | {sender_name}", v) == "אולפנה | גל"
    assert note_emails.render_subject("{school_name} {unknown}", v) == "אולפנה {unknown}"
    assert note_emails.clean_subject_template("  " + note_emails.DEFAULT_SUBJECT_TEMPLATE + " ") is None
    with pytest.raises(ValueError):
        note_emails.clean_subject_template("x" * 300)


def test_send_error_messages():
    class Resp:
        def __init__(self, status, text):
            self.status_code, self.text = status, text
    class Err(Exception):
        def __init__(self, status, text):
            super().__init__("boom")
            self.response = Resp(status, text)
    assert note_emails.send_error_message(Err(550, "5.7.705 tenant has exceeded threshold"), "a@b.co")[0] == "tenant_blocked"
    assert note_emails.send_error_message(Err(404, "ErrorInvalidUser"), "a@b.co")[0] == "mailbox_not_found"
    assert note_emails.send_error_message(Err(403, "ErrorAccessDenied"), "a@b.co")[0] == "no_permission"
    assert note_emails.send_error_message(Exception("whatever"), None)[0] == "send_failed"


# ---------------------------------------------------------------------------
# Cross-org — Org B's caller against Org A's meeting (read-only for Org A)
# ---------------------------------------------------------------------------

BASE_A = f"/schools/{ORG_A_MEETING_SCHOOL_ID}/meetings/{ORG_A_MEETING_ID}"
FAKE_NOTE = "00000000-0000-0000-0000-000000000000"


def test_note_email_options_cross_org_rejected(org_b_client):
    assert org_b_client.get(f"{BASE_A}/note-email/options", params={"note_id": FAKE_NOTE}).status_code in (403, 404)


def test_note_email_draft_cross_org_rejected(org_b_client):
    r = org_b_client.put(f"{BASE_A}/note-email/draft", json={"note_id": FAKE_NOTE, "subject": "x"})
    assert r.status_code in (403, 404)
    assert org_b_client.delete(f"{BASE_A}/note-email/draft", params={"note_id": FAKE_NOTE}).status_code in (403, 404)


def test_note_email_attachments_cross_org_rejected(org_b_client):
    r = org_b_client.post(f"{BASE_A}/note-email/attachments", data={"note_id": FAKE_NOTE},
                          files={"file": ("a.pdf", b"%PDF-1.4 test", "application/pdf")})
    assert r.status_code in (403, 404)
    r = org_b_client.delete(f"{BASE_A}/note-email/attachments", params={"note_id": FAKE_NOTE, "key": "x"})
    assert r.status_code in (403, 404)


def test_note_email_send_cross_org_rejected(org_b_client):
    r = org_b_client.post(f"{BASE_A}/note-email/send",
                          json={"note_id": FAKE_NOTE, "to": [{"email": "a@b.co"}], "subject": "x", "body_html": "<p>x</p>"})
    assert r.status_code in (403, 404)


def test_sent_note_email_view_cross_org_rejected(org_b_client):
    assert org_b_client.get(f"{BASE_A}/note-emails/{FAKE_NOTE}").status_code in (403, 404)


def test_meeting_note_edit_delete_cross_org_rejected(org_b_client):
    """The note edit/delete endpoints now check the school is the caller's org's."""
    r = org_b_client.patch(f"{BASE_A}/notes/segments/{FAKE_NOTE}", json={"content": "x"})
    assert r.status_code in (403, 404)
    assert org_b_client.delete(f"{BASE_A}/notes/segments/{FAKE_NOTE}").status_code in (403, 404)


# ---------------------------------------------------------------------------
# Same org (Org B sandbox) — the whole flow, Graph mocked
# ---------------------------------------------------------------------------

@pytest.fixture
def sandbox_note(admin_db):
    meeting = admin_db.table("meetings").insert({
        "school_id": ORG_B_SCHOOL_ID, "status": "cancelled", "meeting_date": "2099-12-11",
        "participants": [], "created_via": "import",
    }).execute().data[0]
    note = admin_db.table("meeting_notes").insert({
        "meeting_id": meeting["id"], "school_id": ORG_B_SCHOOL_ID, "group_id": meeting["id"],
        "author_id": ORG_B_OWNER_ID, "content": "סיכום הפגישה", "content_html": "<p>סיכום <strong>הפגישה</strong></p>",
    }).execute().data[0]
    try:
        yield meeting, note
    finally:
        rows = admin_db.table("meeting_note_emails").select("attachments").eq("meeting_id", meeting["id"]).execute().data or []
        for r in rows:
            note_emails.remove_attachment_files(admin_db, r.get("attachments"))
        admin_db.table("meeting_note_emails").delete().eq("meeting_id", meeting["id"]).execute()
        admin_db.table("notifications").delete().eq("type", note_emails.NOTIFICATION_TYPE).eq("ref_id", meeting["id"]).execute()
        admin_db.table("meeting_activity").delete().eq("meeting_id", meeting["id"]).execute()
        admin_db.table("school_activity").delete().eq("school_id", ORG_B_SCHOOL_ID).eq("action", "email_sent").execute()
        admin_db.table("meeting_notes").delete().eq("id", note["id"]).execute()
        admin_db.table("meetings").delete().eq("id", meeting["id"]).execute()


@pytest.fixture
def fake_mailbox(monkeypatch):
    import booking_logic
    import graph_client
    import routers.tasks_router as t
    sent = []
    monkeypatch.setattr(booking_logic, "get_org_mailbox_capability", lambda org_id: {"connected": True, "provider": "microsoft"})
    monkeypatch.setattr(t, "_outlook_daily_count_ok_and_increment", lambda org_id: True)
    monkeypatch.setattr(graph_client, "send_mail_as_advisor", lambda *a, **kw: sent.append((a, kw)))
    return sent


def test_note_email_flow_same_org(org_b_client, org_b_manager_client, sandbox_note, fake_mailbox, admin_db):
    meeting, note = sandbox_note
    base = f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting['id']}"

    r = org_b_client.get(f"{base}/note-email/options", params={"note_id": note["id"]})
    assert r.status_code == 200, r.text
    opts = r.json()
    assert opts["default_subject"].startswith("סיכום פגישת ") and opts["draft"] is None
    assert opts["provider"] == "microsoft" and opts["signature"]["source"] == "app"
    assert opts["limits"]["max_attachments_bytes"] == note_emails.MAX_ATTACHMENTS_BYTES
    assert all("email" in c and "label" in c for c in opts["contacts"])

    # Only the note's author.
    assert org_b_manager_client.get(f"{base}/note-email/options", params={"note_id": note["id"]}).status_code == 403

    # Draft + attachment (a forbidden type and too big are refused).
    r = org_b_client.put(f"{base}/note-email/draft", json={
        "note_id": note["id"], "to": [{"email": "school@example.com", "name": "רינה", "label": "מזכירה", "kind": "contact"}],
        "subject": "סיכום", "body_html": "<p>שלום</p><script>x</script>"})
    assert r.status_code == 200, r.text
    assert "<script" not in (r.json()["draft"]["body_html"] or "")
    assert org_b_client.put(f"{base}/note-email/draft", json={"note_id": note["id"], "to": [{"email": "bad@"}]}).status_code == 400
    r = org_b_client.post(f"{base}/note-email/attachments", data={"note_id": note["id"]},
                          files={"file": ("run.exe", b"MZ", "application/octet-stream")})
    assert r.status_code == 400
    r = org_b_client.post(f"{base}/note-email/attachments", data={"note_id": note["id"]},
                          files={"file": ("big.pdf", b"0" * (note_emails.MAX_ATTACHMENTS_BYTES + 1), "application/pdf")})
    assert r.status_code == 400
    r = org_b_client.post(f"{base}/note-email/attachments", data={"note_id": note["id"]},
                          files={"file": ("סיכום.pdf", b"%PDF-1.4 test", "application/pdf")})
    assert r.status_code == 200, r.text

    # The notes list shows the caller's draft.
    summary = org_b_client.get(f"{base}/notes").json()["note_email"]
    assert summary["by_note"][note["id"]]["draft"]

    # Send: needs a recipient and a subject; then goes out once, with the attachment and CC.
    r = org_b_client.post(f"{base}/note-email/send", json={"note_id": note["id"], "to": [], "subject": "x"})
    assert r.status_code == 400
    r = org_b_client.post(f"{base}/note-email/send", json={
        "note_id": note["id"], "to": [{"email": "school@example.com"}], "cc": [{"email": "SCHOOL@example.com"}, {"email": "cc@example.com"}],
        "subject": "סיכום הפגישה", "body_html": "<p>שלום <strong>רינה</strong></p>"})
    assert r.status_code == 200, r.text
    assert len(fake_mailbox) == 1
    args, kw = fake_mailbox[0]
    assert args[5] == ["school@example.com"] and kw["cc_emails"] == ["cc@example.com"]
    assert kw["attachments"][0]["filename"] == "סיכום.pdf"
    assert "<strong>רינה</strong>" in args[4]

    row = admin_db.table("meeting_note_emails").select("*").eq("id", r.json()["id"]).execute().data[0]
    assert row["status"] == "sent" and row["bounce_check_status"] == "pending" and row["provider"] == "microsoft"
    summary = org_b_client.get(f"{base}/notes").json()["note_email"]["by_note"][note["id"]]
    assert summary["draft"] is None and len(summary["sent"]) == 1
    view = org_b_manager_client.get(f"{base}/note-emails/{row['id']}")
    assert view.status_code == 200 and view.json()["subject"] == "סיכום הפגישה"
    acts = admin_db.table("meeting_activity").select("action").eq("meeting_id", meeting["id"]).execute().data
    assert any(a["action"] == "note_emailed" for a in acts)


def test_note_email_failed_send_becomes_draft(org_b_client, sandbox_note, fake_mailbox, monkeypatch, admin_db):
    import graph_client
    meeting, note = sandbox_note
    base = f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting['id']}"

    def refuse(*a, **kw):
        raise RuntimeError("5.7.705 tenant has exceeded threshold")
    monkeypatch.setattr(graph_client, "send_mail_as_advisor", refuse)
    r = org_b_client.post(f"{base}/note-email/send", json={
        "note_id": note["id"], "to": [{"email": "school@example.com"}], "subject": "נושא", "body_html": "<p>x</p>"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "tenant_blocked"
    rows = admin_db.table("meeting_note_emails").select("status, subject, error").eq("meeting_id", meeting["id"]).execute().data
    assert len(rows) == 1 and rows[0]["status"] == "draft" and rows[0]["subject"] == "נושא" and rows[0]["error"]


def test_no_mailbox_is_refused(org_b_client, sandbox_note, monkeypatch):
    import booking_logic
    meeting, note = sandbox_note
    monkeypatch.setattr(booking_logic, "get_org_mailbox_capability", lambda org_id: {"connected": False, "provider": None})
    resp = org_b_client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting['id']}/note-email/send", json={
        "note_id": note["id"], "to": [{"email": "a@b.co"}], "subject": "x", "body_html": "<p>x</p>"})
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "no_mailbox"


def test_bounce_checks(sandbox_note, monkeypatch, admin_db):
    import graph_client
    meeting, note = sandbox_note
    now = datetime.now(timezone.utc)

    def row(subject, minutes_ago):
        return admin_db.table("meeting_note_emails").insert({
            "org_id": "b716cf8c-7b35-44f8-98ff-e0a1cc584d72", "school_id": ORG_B_SCHOOL_ID, "meeting_id": meeting["id"],
            "note_id": note["id"], "author_id": ORG_B_OWNER_ID, "status": "sent", "subject": subject,
            "sent_at": (now - timedelta(minutes=minutes_ago)).isoformat(), "bounce_check_status": "pending",
        }).execute().data[0]["id"]

    bounced = row("בדיקת החזרה 1", 15)
    too_early = row("בדיקת החזרה 2", 3)
    ok = row("בדיקת החזרה 3", 70)
    unknown = row("בדיקת החזרה 4", 70)
    twin_a, twin_b = row("כפול", 20), row("כפול", 25)
    answers = {"בדיקת החזרה 1": True, "בדיקת החזרה 3": False, "בדיקת החזרה 4": None}
    monkeypatch.setattr(graph_client, "find_bounce_for_subject", lambda db, org, adv, subject, since: answers.get(subject))
    note_emails.run_bounce_checks(admin_db, now)
    status = {r["id"]: r["bounce_check_status"] for r in
              admin_db.table("meeting_note_emails").select("id, bounce_check_status").eq("meeting_id", meeting["id"]).execute().data}
    assert status[bounced] == "bounced" and status[too_early] == "pending"
    assert status[ok] == "ok" and status[unknown] == "unknown"
    assert status[twin_a] == "unknown" and status[twin_b] == "unknown"
    notes = admin_db.table("notifications").select("recipient_id").eq("type", note_emails.NOTIFICATION_TYPE).eq("ref_id", meeting["id"]).execute().data
    assert [n["recipient_id"] for n in notes] == [ORG_B_OWNER_ID]
    # Never twice.
    note_emails.run_bounce_checks(admin_db, now)
    assert len(admin_db.table("notifications").select("id").eq("type", note_emails.NOTIFICATION_TYPE).eq("ref_id", meeting["id"]).execute().data) == 1


# ---------------------------------------------------------------------------
# The card's "אנשי קשר" (context 'school')
# ---------------------------------------------------------------------------

BASE_A_CARD = f"/schools/{ORG_A_MEETING_SCHOOL_ID}"


def test_school_email_endpoints_cross_org_rejected(org_b_client):
    fake = FAKE_NOTE
    calls = [
        ("get", f"{BASE_A_CARD}/school-email/options", {}),
        ("get", f"{BASE_A_CARD}/school-email/drafts/{fake}", {}),
        ("post", f"{BASE_A_CARD}/school-email/drafts", {"json": {"subject": "x"}}),
        ("put", f"{BASE_A_CARD}/school-email/drafts/{fake}", {"json": {"subject": "x"}}),
        ("delete", f"{BASE_A_CARD}/school-email/drafts/{fake}", {}),
        ("post", f"{BASE_A_CARD}/school-email/attachments", {"files": {"file": ("a.pdf", b"%PDF-1.4", "application/pdf")}}),
        ("delete", f"{BASE_A_CARD}/school-email/attachments", {"params": {"draft_id": fake, "key": "x"}}),
        ("post", f"{BASE_A_CARD}/school-email/send", {"json": {"to": [{"email": "a@b.co"}], "subject": "x", "body_html": "<p>x</p>"}}),
        ("get", f"{BASE_A_CARD}/emails/{fake}", {}),
    ]
    for method, url, kw in calls:
        r = getattr(org_b_client, method)(url, **kw)
        assert r.status_code in (403, 404), (method, url, r.status_code, r.text)


@pytest.fixture
def card_cleanup(admin_db):
    yield
    rows = (admin_db.table("meeting_note_emails").select("id, attachments").eq("school_id", ORG_B_SCHOOL_ID)
            .eq("context", "school").execute().data or [])
    for r in rows:
        note_emails.remove_attachment_files(admin_db, r.get("attachments"))
    if rows:
        admin_db.table("meeting_note_emails").delete().in_("id", [r["id"] for r in rows]).execute()
    admin_db.table("school_activity").delete().eq("school_id", ORG_B_SCHOOL_ID).eq("action", "email_sent").execute()


def test_school_email_flow_same_org(org_b_client, org_b_manager_client, fake_mailbox, card_cleanup, admin_db):
    base = f"/schools/{ORG_B_SCHOOL_ID}"
    opts = org_b_client.get(f"{base}/school-email/options")
    assert opts.status_code == 200, opts.text
    assert opts.json()["drafts"] == []

    # Two drafts; the list shows both, only to their author.
    d1 = org_b_client.post(f"{base}/school-email/drafts", json={"subject": "ראשונה", "to": [{"email": "a@example.com"}]}).json()["draft"]
    up = org_b_client.post(f"{base}/school-email/attachments", files={"file": ("x.pdf", b"%PDF-1.4", "application/pdf")})
    assert up.status_code == 200, up.text
    d2_id = up.json()["draft_id"]  # a file attached before saving creates the draft
    assert d2_id != d1["id"]
    r = org_b_client.put(f"{base}/school-email/drafts/{d2_id}", json={"subject": "שנייה"})
    assert r.status_code == 200 and r.json()["draft"]["attachments"][0]["filename"] == "x.pdf"
    drafts = org_b_client.get(f"{base}/school-email/options").json()["drafts"]
    assert {d["subject"] for d in drafts} == {"ראשונה", "שנייה"}
    assert org_b_manager_client.get(f"{base}/school-email/options").json()["drafts"] == []
    assert org_b_manager_client.get(f"{base}/school-email/drafts/{d1['id']}").status_code == 404
    assert org_b_manager_client.delete(f"{base}/school-email/drafts/{d1['id']}").status_code == 404

    # Send the second (with its file); logged in תיעוד פעולות.
    r = org_b_client.post(f"{base}/school-email/send", headers={"X-Client-Surface": "school_card"}, json={
        "draft_id": d2_id, "to": [{"email": "school@example.com", "name": "רינה", "label": "מזכירה", "kind": "contact"}],
        "subject": "שנייה", "body_html": "<p>שלום</p>"})
    assert r.status_code == 200, r.text
    assert fake_mailbox[0][1]["attachments"][0]["filename"] == "x.pdf"
    assert org_b_client.get(f"{base}/school-email/drafts/{d2_id}").status_code == 404  # no longer a draft
    acts = (admin_db.table("school_activity").select("source, changes").eq("school_id", ORG_B_SCHOOL_ID)
            .eq("action", "email_sent").execute().data)
    assert len(acts) == 1 and acts[0]["source"] == "school_card"
    logged = acts[0]["changes"]["email"]["to"]
    assert logged["origin"] == "card" and logged["subject"] == "שנייה" and logged["attachments"] == ["x.pdf"]
    activity = org_b_client.get(f"{base}/activity").json()
    ev = [e for e in activity["events"] if e["kind"] == "email_sent"]
    assert ev and ev[0]["bounced"] is False
    view = org_b_manager_client.get(f"{base}/emails/{r.json()['id']}")
    assert view.status_code == 200 and view.json()["subject"] == "שנייה"

    # Sent without a draft (a new email straight away).
    r = org_b_client.post(f"{base}/school-email/send", json={"to": [{"email": "b@example.com"}], "subject": "ישיר", "body_html": "<p>x</p>"})
    assert r.status_code == 200, r.text
    org_b_client.delete(f"{base}/school-email/drafts/{d1['id']}")


def test_note_email_is_logged_in_school_activity(org_b_client, sandbox_note, fake_mailbox, card_cleanup, admin_db):
    meeting, note = sandbox_note
    r = org_b_client.post(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting['id']}/note-email/send", json={
        "note_id": note["id"], "to": [{"email": "school@example.com"}], "subject": "מהערה", "body_html": "<p>x</p>"})
    assert r.status_code == 200, r.text
    acts = (admin_db.table("school_activity").select("changes").eq("school_id", ORG_B_SCHOOL_ID)
            .eq("action", "email_sent").execute().data)
    assert any(a["changes"]["email"]["to"]["origin"] == "note" and a["changes"]["email"]["to"]["meeting_id"] == meeting["id"] for a in acts)


def test_bounce_without_meeting_links_to_card(monkeypatch, card_cleanup, admin_db):
    import graph_client
    row = admin_db.table("meeting_note_emails").insert({
        "org_id": "b716cf8c-7b35-44f8-98ff-e0a1cc584d72", "school_id": ORG_B_SCHOOL_ID, "context": "school",
        "author_id": ORG_B_OWNER_ID, "status": "sent", "subject": "חזרה מכרטיס",
        "sent_at": (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat(), "bounce_check_status": "pending",
    }).execute().data[0]
    monkeypatch.setattr(graph_client, "find_bounce_for_subject", lambda *a: True)
    try:
        note_emails.run_bounce_checks(admin_db)
        n = admin_db.table("notifications").select("id, data, ref_id").eq("type", note_emails.NOTIFICATION_TYPE).eq("ref_id", ORG_B_SCHOOL_ID).execute().data
        assert n and n[0]["data"]["deeplink"] == f"/school/{ORG_B_SCHOOL_ID}?tab=info"
    finally:
        admin_db.table("notifications").delete().eq("type", note_emails.NOTIFICATION_TYPE).eq("ref_id", ORG_B_SCHOOL_ID).execute()
        admin_db.table("meeting_note_emails").delete().eq("id", row["id"]).execute()


def test_cleanup_removes_only_empty_old_drafts(card_cleanup, admin_db):
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    base = {"org_id": "b716cf8c-7b35-44f8-98ff-e0a1cc584d72", "school_id": ORG_B_SCHOOL_ID, "context": "school",
            "author_id": ORG_B_OWNER_ID, "status": "draft", "updated_at": old}
    empty = admin_db.table("meeting_note_emails").insert({**base, "body_html": "<p></p>"}).execute().data[0]["id"]
    written = admin_db.table("meeting_note_emails").insert({**base, "subject": "חשוב"}).execute().data[0]["id"]
    note_emails.cleanup_stale_drafts(admin_db)
    left = {r["id"] for r in admin_db.table("meeting_note_emails").select("id").in_("id", [empty, written]).execute().data}
    assert left == {written}



# ---------------------------------------------------------------------------
# אזור אישי — email settings (subject template, signature) + text templates
# ---------------------------------------------------------------------------

@pytest.fixture
def email_prefs_cleanup(admin_db):
    before = admin_db.table("profiles").select("email_subject_template, email_signature_html, email_signature_auto") \
        .eq("id", ORG_B_OWNER_ID).execute().data[0]
    yield
    admin_db.table("profiles").update(before).eq("id", ORG_B_OWNER_ID).execute()
    admin_db.table("user_email_templates").delete().in_("user_id", [ORG_B_OWNER_ID, ORG_B_MANAGER_ID]).execute()


def test_email_settings_and_templates_own_only(org_b_client, org_b_manager_client, org_a_client, email_prefs_cleanup,
                                               sandbox_note, fake_mailbox):
    r = org_b_client.put("/personal/email-settings", json={
        "subject_template": "{school_name} {school_symbol} - {meeting_type}",
        "signature_html": "<p><strong>גל</strong> יועצת</p><script>x</script>", "signature_auto": False})
    assert r.status_code == 200, r.text
    got = org_b_client.get("/personal/email-settings").json()
    assert got["subject_template"] == "{school_name} {school_symbol} - {meeting_type}"
    assert "<script" not in got["signature_html"] and got["signature_auto"] is False
    # Only what was sent changes.
    org_b_client.put("/personal/email-settings", json={"signature_auto": True})
    assert org_b_client.get("/personal/email-settings").json()["subject_template"] == got["subject_template"]
    # Another user never sees it.
    assert org_b_manager_client.get("/personal/email-settings").json()["signature_html"] != got["signature_html"]

    # The window uses the user's template and signature.
    meeting, note = sandbox_note
    opts = org_b_client.get(f"/schools/{ORG_B_SCHOOL_ID}/meetings/{meeting['id']}/note-email/options",
                            params={"note_id": note["id"]}).json()
    assert opts["subject_template"] == got["subject_template"] and "<strong>גל</strong>" in opts["signature"]["html"]

    # Templates: own only — another user (same org) and another org get 404.
    assert org_b_client.post("/personal/email-templates", json={"name": "ריקה", "body_html": "<p></p>"}).status_code == 400
    t = org_b_client.post("/personal/email-templates", json={"name": "תודה", "body_html": "<p>תודה רבה</p>"})
    assert t.status_code == 200, t.text
    tid = t.json()["template"]["id"]
    assert [x["id"] for x in org_b_client.get("/personal/email-templates").json()["templates"]] == [tid]
    assert org_b_manager_client.get("/personal/email-templates").json()["templates"] == []
    for client in (org_b_manager_client, org_a_client):
        assert client.put(f"/personal/email-templates/{tid}", json={"name": "x", "body_html": "<p>x</p>"}).status_code == 404
        assert client.delete(f"/personal/email-templates/{tid}").status_code == 404
    r = org_b_client.put(f"/personal/email-templates/{tid}", json={"name": "תודה רבה", "body_html": "<p>תודה!</p>"})
    assert r.status_code == 200 and r.json()["template"]["name"] == "תודה רבה"
    assert org_b_client.delete(f"/personal/email-templates/{tid}").status_code == 200
    assert org_b_client.get("/personal/email-templates").json()["templates"] == []
