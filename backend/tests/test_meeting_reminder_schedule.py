"""When the day-before reminder / file request goes out (2026-12-02, school 414839).

The reminders run every hour; Israel time decides: Sun-Thu 08:00-16:00 only. "Already sent"
is per meeting AND date, so a meeting moved after its reminder is reminded again for its new
date; a meeting of today gets one only when it starts at least 3 hours later; overlapping
runs never send twice (meeting_reminder_claims). Fully offline (FakeDb, fake Resend).
"""
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import task_logic  # noqa: E402
from routers import schools_router  # noqa: E402
from tests.fake_supabase import FakeDb  # noqa: E402

TODAY = date(2026, 12, 2)  # Wednesday
TOMORROW = date(2026, 12, 3)
SECRETARY = "secretary@example.com"
PRINCIPAL = "principal@example.com"


class _FakeRequest:
    headers = {"X-Cron-Secret": "test-secret"}


def _meeting(meeting_date, start_time="10:00", **extra):
    return {
        "id": extra.pop("id", "m1"), "school_id": "s1", "meeting_date": meeting_date.isoformat(),
        "start_time": start_time, "end_time": None, "status": "scheduled",
        "participants": [{"name": "מנהל", "email": PRINCIPAL, "key": "principal"}],
        "advisor_ids": [], "meeting_service_type": "gefen", "meeting_type": None,
        "reminder_enabled": True, "academic_year": None, "requested_upload_years": None,
        "stage_scope": None, **extra,
    }


@pytest.fixture
def run(monkeypatch):
    sent = []

    def _run(meetings, now=datetime(2026, 12, 2, 8, 0), reminders=(), claims=()):
        db = FakeDb({
            "meetings": meetings,
            "schools": [{"id": "s1", "name": "לדוגמא", "org_id": "o1"}],
            "organizations": [{"id": "o1", "secretary_upload_request_enabled": True}],
            "profiles": [],
            "meeting_reminders": list(reminders),
            "meeting_reminder_claims": list(claims),
        })
        monkeypatch.setattr(schools_router, "CRON_SECRET", "test-secret")
        monkeypatch.setattr(schools_router, "get_admin_client", lambda: db)
        monkeypatch.setattr(schools_router, "_reminder_now", lambda: now)
        monkeypatch.setattr(schools_router, "send_resend_email",
                            lambda to, subject, *_a, **_k: sent.append((to, subject)))
        monkeypatch.setattr(schools_router, "_gefen_files_slots_for_meeting", lambda _s, _scope: ["main"])
        monkeypatch.setattr(schools_router, "_resolve_gefen_files_responsible_for_slot",
                            lambda _s, _slot: {"name": "מזכירה", "email": SECRETARY})
        monkeypatch.setattr(schools_router, "resolve_inherited_year_admin", lambda *_a: {"s1": {"client_status": "active"}})
        monkeypatch.setattr(schools_router, "get_or_create_upload_token", lambda *_a, **_k: "tok")
        monkeypatch.setattr(schools_router, "resolve_requested_upload_years", lambda _m: ['תשפ"ז'])
        monkeypatch.setattr(schools_router, "build_upload_checklist", lambda *_a: {"items": [], "no_baseline_this_year": False})
        monkeypatch.setattr(task_logic, "fetch_opted_out_emails", lambda *_a: set())
        sent.clear()
        result = schools_router.send_due_reminders(_FakeRequest())
        return result, list(sent), db

    return _run


def test_main_send_at_eight_reaches_tomorrows_meeting_and_logs_its_date(run):
    result, sent, db = run([_meeting(TOMORROW)])
    assert {to for to, _ in sent} == {PRINCIPAL, SECRETARY}
    assert {r["meeting_date"] for r in db.tables["meeting_reminders"]} == {TOMORROW.isoformat()}
    assert result["sent"] == 2


@pytest.mark.parametrize("now", [
    datetime(2026, 12, 2, 7, 59),   # before the main send
    datetime(2026, 12, 2, 17, 0),   # after the last hourly run (16:00) — never later
    datetime(2026, 12, 4, 10, 0),   # Friday
])
def test_nothing_is_sent_outside_the_window(run, now):
    result, sent, _db = run([_meeting(TOMORROW)], now=now)
    assert result.get("outside_hours") is True and sent == []


def test_the_16_00_run_still_sends(run):
    result, sent, _db = run([_meeting(TOMORROW)], now=datetime(2026, 12, 2, 16, 0))
    assert result.get("outside_hours") is not True and len(sent) == 2


def test_a_later_hourly_run_sends_only_what_is_new(run):
    first, _sent, db = run([_meeting(TOMORROW)])
    result, sent, _ = run([_meeting(TOMORROW)], now=datetime(2026, 12, 2, 9, 0),
                          reminders=db.tables["meeting_reminders"], claims=db.tables["meeting_reminder_claims"])
    assert sent == [] and result["sent"] == 0


def test_meeting_moved_after_its_reminder_is_reminded_for_the_new_date(run):
    # Reminded for 25/11, then postponed to tomorrow: the old row must not block the new date.
    old = {"meeting_id": "m1", "meeting_date": "2026-11-25", "sent_at": "2026-11-24T12:00:00+00:00",
           "recipient_email": PRINCIPAL, "status": "sent"}
    _result, sent, _db = run([_meeting(TOMORROW)], reminders=[old])
    assert {to for to, _ in sent} == {PRINCIPAL, SECRETARY}


def test_legacy_row_without_date_blocks_only_when_sent_just_before(run):
    recent = {"meeting_id": "m1", "meeting_date": None, "sent_at": "2026-12-02T06:00:00+00:00", "status": "sent"}
    _r, sent, _ = run([_meeting(TOMORROW)], reminders=[recent])
    assert sent == []
    weeks_ago = {**recent, "sent_at": "2026-11-10T06:00:00+00:00"}
    _r, sent, _ = run([_meeting(TOMORROW)], reminders=[weeks_ago])
    assert {to for to, _ in sent} == {PRINCIPAL, SECRETARY}


def test_meeting_brought_forward_to_today_gets_a_today_request_with_three_hours_left(run):
    # Moved at 10:00 to 13:00 today → exactly 3 hours ahead: sent, worded "היום".
    _r, sent, db = run([_meeting(TODAY, start_time="13:00")], now=datetime(2026, 12, 2, 10, 0))
    assert {to for to, _ in sent} == {PRINCIPAL, SECRETARY}
    assert all("היום" in subject for _, subject in sent)
    assert {r["meeting_date"] for r in db.tables["meeting_reminders"]} == {TODAY.isoformat()}


@pytest.mark.parametrize("start_time", ["13:00", None])
def test_today_meeting_too_close_or_without_hour_is_not_sent(run, start_time):
    # 414839: moved at 12:30 to 13:00 the same day — 30 minutes is too late to ask for files.
    _r, sent, _ = run([_meeting(TODAY, start_time=start_time)], now=datetime(2026, 12, 2, 12, 30))
    assert sent == []


def test_a_meeting_claimed_by_a_running_run_is_not_sent_twice(run):
    fresh = {"meeting_id": "m1", "meeting_date": TOMORROW.isoformat(),
             "claimed_at": datetime.now(timezone.utc).isoformat()}
    result, sent, _ = run([_meeting(TOMORROW)], claims=[fresh])
    assert sent == [] and result["skipped_meetings"] == 1


def test_a_claim_left_by_a_dead_run_is_taken_over(run):
    stale = {"meeting_id": "m1", "meeting_date": TOMORROW.isoformat(),
             "claimed_at": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()}
    _r, sent, _ = run([_meeting(TOMORROW)], claims=[stale])
    assert {to for to, _ in sent} == {PRINCIPAL, SECRETARY}


def test_current_meeting_with_reminder_off_is_dropped_before_any_lookup(run):
    _r, sent, _ = run([_meeting(TOMORROW, meeting_service_type="current", reminder_enabled=False)])
    assert sent == []


def test_a_finished_claim_is_never_taken_over_even_when_its_rows_were_not_logged(run):
    # The email went out but logging its rows failed: an hourly run must not resend it.
    done = {"meeting_id": "m1", "meeting_date": TOMORROW.isoformat(),
            "claimed_at": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(),
            "finished_at": (datetime.now(timezone.utc) - timedelta(minutes=29)).isoformat()}
    _r, sent, _ = run([_meeting(TOMORROW)], claims=[done])
    assert sent == []


def test_a_send_marks_its_claim_finished(run):
    _r, _sent, db = run([_meeting(TOMORROW)])
    assert [c.get("finished_at") is not None for c in db.tables["meeting_reminder_claims"]] == [True]


def test_reused_upload_link_is_extended_to_a_postponed_meetings_new_date():
    from meeting_upload_logic import get_or_create_upload_token

    # Link sent for 01/12 (valid until 04/12); the meeting was postponed to 04/12.
    old_expiry = (datetime.now(timezone.utc) + timedelta(hours=12)).replace(microsecond=0)
    db = FakeDb({"meeting_upload_tokens": [{
        "token": "t1", "meeting_id": "m1", "expires_at": old_expiry.isoformat(),
        "recipient_email": SECRETARY, "division_scope": None, "created_at": "2026-11-30T08:00:00+00:00",
    }]})
    new_date = (old_expiry + timedelta(days=1)).date().isoformat()
    assert get_or_create_upload_token(db, "m1", new_date, recipient_email=SECRETARY) == "t1"
    expires = datetime.fromisoformat(db.tables["meeting_upload_tokens"][0]["expires_at"])
    assert expires.date() > old_expiry.date() + timedelta(days=1)
