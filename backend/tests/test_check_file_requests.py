"""בקשת קבצים לבדיקה (routers/check_file_requests_router.py): who may receive it, what the
message must keep, the monthly limit (per recipient, Israel calendar month, failed sends free
their slot), expired links, and that only the sender hears about uploaded files.

Fully offline: Supabase is the in-memory FakeDb and Resend is faked."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import booking_lock  # noqa: E402
from routers import check_file_requests_router as cfr  # noqa: E402
from tests.fake_supabase import FakeDb  # noqa: E402

SCHOOL_ID = "school-1"
USER = {"id": "user-1", "email": "advisor@example.com", "role": "advisor", "org_id": "org-1", "full_name": "יועצת"}
SCHOOL = {
    "id": SCHOOL_ID, "org_id": "org-1", "name": "בית ספר לדוגמא", "stage": "yesodi", "symbol": "123456",
    "secretary_name": "רינה", "secretary_email": "rina@school.org",
    "finance_contact_name": "דני", "finance_contact_email": "dani@school.org",
    "principal_name": "מנהלת", "principal_email": None,
    "extra_contacts": [{"name": "יוסי", "role": "אב בית", "email": "yossi@school.org"}],
    "gefen_files_responsible": {"default": "secretary"},
}
BODY = "<p>שלום {recipient_name}</p><p>{files_list}</p><p>{upload_link}</p><p>עד {expires_date}</p>"


@pytest.fixture
def env(monkeypatch):
    db = FakeDb({"schools": [SCHOOL]})
    sent = []
    fail_for = set()

    def fake_send(to, subject, html, reply_to=None, org_id=None, kind=None):
        if to in fail_for:
            raise RuntimeError("resend down")
        sent.append({"to": to, "subject": subject, "html": html, "reply_to": reply_to, "org_id": org_id, "kind": kind})

    monkeypatch.setattr(cfr, "get_admin_client", lambda: db)
    monkeypatch.setattr(booking_lock, "get_admin_client", lambda: db)
    monkeypatch.setattr(cfr, "send_resend_email", fake_send)
    monkeypatch.setattr(cfr, "_require_school_access_for_meeting_activity", lambda _db, _user, _sid: {"id": _sid})
    monkeypatch.setattr(cfr, "_opted_out", lambda _db, _sid, _emails: (set(), True))
    return {"db": db, "sent": sent, "fail_for": fail_for}


def _send(emails, body=BODY):
    return cfr.send_check_file_request(
        SCHOOL_ID,
        cfr.SendRequestIn(academic_year="תשפ\"ז", recipients=[cfr.RecipientIn(email=e) for e in emails], body_html=body),
        USER,
    )


def test_default_recipient_is_the_gefen_files_responsible(env):
    contacts = cfr._school_contacts(SCHOOL)
    # The principal has no email, so isn't offered.
    assert {c["email"] for c in contacts} == {"rina@school.org", "dani@school.org", "yossi@school.org"}
    assert cfr._default_recipients(SCHOOL, []) == [{"email": "rina@school.org", "scope_key": cfr.ALL_SCOPE}]


def test_each_recipient_counts_once(env):
    result = _send(["rina@school.org", "dani@school.org"])
    assert result["sent"] == 2 and result["remaining"] == cfr.MONTHLY_LIMIT - 2
    rows = env["db"].tables["check_file_requests"]
    assert {r["status"] for r in rows} == {"sent"}
    assert len({r["token"] for r in rows}) == 2  # a personal link per recipient
    assert len({r["batch_id"] for r in rows}) == 1
    mail = env["sent"][0]
    assert mail["kind"] == "check_file_request" and mail["org_id"] == "org-1" and mail["reply_to"] == USER["email"]
    assert "/check-upload/" in mail["html"] and "{upload_link}" not in mail["html"]


def test_monthly_limit_blocks_the_sixth_recipient(env):
    _send(["rina@school.org", "dani@school.org"])
    _send(["rina@school.org", "dani@school.org", "yossi@school.org"])
    with pytest.raises(HTTPException) as exc:
        _send(["rina@school.org"])
    assert exc.value.status_code == 429 and exc.value.detail["remaining"] == 0
    assert len(env["sent"]) == 5


def test_more_recipients_than_left_sends_nothing(env):
    _send(["rina@school.org", "dani@school.org", "yossi@school.org"])
    with pytest.raises(HTTPException) as exc:
        _send(["rina@school.org", "dani@school.org", "yossi@school.org"])
    assert exc.value.status_code == 429 and exc.value.detail["remaining"] == 2
    assert len(env["sent"]) == 3


def test_failed_send_frees_its_slot(env):
    env["fail_for"].add("dani@school.org")
    result = _send(["rina@school.org", "dani@school.org"])
    assert result == {**result, "sent": 1, "failed": 1, "remaining": cfr.MONTHLY_LIMIT - 1}


def test_last_month_does_not_count(env):
    last_month = (cfr._month_start_utc() - timedelta(days=2)).isoformat()
    env["db"].tables["check_file_requests"] = [
        {"id": f"old-{i}", "school_id": SCHOOL_ID, "status": "sent", "sent_at": last_month} for i in range(5)
    ]
    assert cfr._used_this_month(env["db"], SCHOOL_ID) == 0
    assert _send(["rina@school.org"])["sent"] == 1


def test_stale_sending_row_stops_counting(env):
    now = datetime.now(timezone.utc)
    env["db"].tables["check_file_requests"] = [
        {"id": "fresh", "school_id": SCHOOL_ID, "status": "sending", "sent_at": now.isoformat()},
        {"id": "stale", "school_id": SCHOOL_ID, "status": "sending", "sent_at": (now - timedelta(minutes=30)).isoformat()},
    ]
    if cfr._month_start_utc(now) > now - timedelta(minutes=30):
        pytest.skip("first half hour of the month")
    assert cfr._used_this_month(env["db"], SCHOOL_ID, now) == 1


def test_month_starts_at_israel_midnight():
    # 1 March 00:30 Israel = 28/29 Feb 22:30 UTC — already the new month.
    now = datetime(2027, 2, 28, 22, 30, tzinfo=timezone.utc)
    assert cfr._month_start_utc(now) == datetime(2027, 2, 28, 22, 0, tzinfo=timezone.utc)


def test_only_school_contacts_can_receive(env):
    with pytest.raises(HTTPException) as exc:
        _send(["stranger@evil.com"])
    assert exc.value.status_code == 400
    assert env["sent"] == []


@pytest.mark.parametrize("token", cfr.REQUIRED_TOKENS)
def test_message_must_keep_required_parts(env, token):
    with pytest.raises(HTTPException) as exc:
        _send(["rina@school.org"], body=BODY.replace("{" + token + "}", ""))
    assert exc.value.status_code == 400


def test_excluded_items_are_not_requested(env):
    cl = cfr.build_upload_checklist(env["db"], SCHOOL, "תשפ\"ז", None)
    dropped = cl["items"][0]["label"]
    cfr.send_check_file_request(SCHOOL_ID, cfr.SendRequestIn(
        academic_year="תשפ\"ז", recipients=[cfr.RecipientIn(email="rina@school.org")],
        excluded_items={cfr.ALL_SCOPE: [dropped]}, body_html=BODY,
    ), USER)
    row = env["db"].tables["check_file_requests"][0]
    assert dropped not in [i["label"] for i in row["requested_items"]["items"]]
    assert dropped not in env["sent"][0]["html"]


def test_expired_link_is_410(env):
    _send(["rina@school.org"])
    row = env["db"].tables["check_file_requests"][0]
    row["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    with pytest.raises(HTTPException) as exc:
        cfr.get_check_upload_checklist(row["token"])
    assert exc.value.status_code == 410


def test_public_page_lists_requested_files(env):
    _send(["rina@school.org"])
    row = env["db"].tables["check_file_requests"][0]
    page = cfr.get_check_upload_checklist(row["token"])
    assert page["school_name"] == SCHOOL["name"]
    assert [i["label"] for i in page["years"][0]["items"]] == [i["label"] for i in row["requested_items"]["items"]]


def test_link_expires_after_seven_days_at_end_of_day():
    now = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    expiry = cfr._link_expiry(now).astimezone(cfr.ISRAEL_TZ)
    assert (expiry.year, expiry.month, expiry.day, expiry.hour, expiry.minute) == (2026, 12, 9, 23, 59)


def test_only_the_sender_is_notified(env):
    _send(["rina@school.org"])
    row = env["db"].tables["check_file_requests"][0]
    cfr._notify_sender_files_arrived(env["db"], row, SCHOOL, all_received=False)
    notes = env["db"].tables["notifications"]
    assert [n["recipient_id"] for n in notes] == [USER["id"]]
    assert notes[0]["type"] == "check_files_arrived" and notes[0]["ref_id"] == row["batch_id"]


def test_request_missing_counts_and_asks_only_missing(env):
    _send(["rina@school.org"])
    original = env["db"].tables["check_file_requests"][0]
    result = cfr.request_missing_check_files(SCHOOL_ID, original["id"], USER)
    assert result["sent"] == 1 and result["remaining"] == cfr.MONTHLY_LIMIT - 2
    followup = env["db"].tables["check_file_requests"][-1]
    assert followup["message_type"] == "followup" and followup["batch_id"] == original["batch_id"]
    assert followup["parent_request_id"] == original["id"] and followup["token"] != original["token"]
    # Asking again from the older row is refused — the newer one is what's live.
    with pytest.raises(HTTPException) as exc:
        cfr.request_missing_check_files(SCHOOL_ID, original["id"], USER)
    assert exc.value.status_code == 409


def test_log_groups_a_send_and_reports_missing(env):
    _send(["rina@school.org", "dani@school.org"])
    log = cfr.list_check_file_requests(SCHOOL_ID, USER)
    assert len(log["batches"]) == 1
    batch = log["batches"][0]
    assert {m["recipient_email"] for m in batch["messages"]} == {"rina@school.org", "dani@school.org"}
    assert batch["missing_items"] and not batch["all_received"] and not batch["can_run_check"]
    assert all(m["can_request_again"] for m in batch["messages"])


def test_failed_followup_does_not_block_asking_again(env):
    _send(["rina@school.org"])
    original = env["db"].tables["check_file_requests"][0]
    env["fail_for"].add("rina@school.org")
    assert cfr.request_missing_check_files(SCHOOL_ID, original["id"], USER)["failed"] == 1
    batch = cfr.list_check_file_requests(SCHOOL_ID, USER)["batches"][0]
    by_id = {m["id"]: m for m in batch["messages"]}
    # The failed follow-up reached no one: the original is still what's asked, and can be asked again.
    assert by_id[original["id"]]["can_request_again"] and batch["missing_items"] and not batch["all_received"]
    env["fail_for"].clear()
    assert cfr.request_missing_check_files(SCHOOL_ID, original["id"], USER)["sent"] == 1


def test_failed_request_cannot_be_asked_again(env):
    env["fail_for"].add("rina@school.org")
    _send(["rina@school.org"])
    row = env["db"].tables["check_file_requests"][0]
    with pytest.raises(HTTPException) as exc:
        cfr.request_missing_check_files(SCHOOL_ID, row["id"], USER)
    assert exc.value.status_code == 400
