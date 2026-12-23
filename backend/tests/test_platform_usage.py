"""Superadmin capacity monitoring: every Resend send is counted per org with Resend's own monthly
quota header, the daily check alerts once per level, and the weekly manual check reminds at
09/12/15 on work days until Claude records it. Fully offline."""
import sys
from datetime import datetime
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import email_resend  # noqa: E402
import supabase_client  # noqa: E402
from fake_supabase import FakeDb  # noqa: E402
from routers import platform_usage_router as pu  # noqa: E402


class _Resp:
    def __init__(self, status=200, headers=None):
        self.status_code, self.headers = status, headers or {}

    def json(self):
        return {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("err", request=httpx.Request("POST", "https://x"), response=None)


@pytest.fixture
def resend_ok(monkeypatch):
    monkeypatch.setattr(email_resend, "RESEND_API_KEY", "k")

    def install(resp):
        monkeypatch.setattr(email_resend.httpx, "post", lambda *a, **k: resp)
    return install


@pytest.mark.real_record_send
def test_send_is_logged_with_org_kind_and_resend_quota(resend_ok, monkeypatch):
    db = FakeDb({"email_send_log": []})
    monkeypatch.setattr(supabase_client, "get_admin_client", lambda: db)
    resend_ok(_Resp(200, {"x-resend-monthly-quota": "1234"}))
    email_resend.send_resend_email("a@x.com", "s", "h", org_id="o1", kind="reminder")
    rows = db.tables["email_send_log"]
    assert len(rows) == 1
    assert (rows[0]["org_id"], rows[0]["kind"], rows[0]["resend_monthly_used"]) == ("o1", "reminder", 1234)


@pytest.mark.real_record_send
def test_log_failure_never_fails_the_send(resend_ok, monkeypatch):
    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(supabase_client, "get_admin_client", boom)
    resend_ok(_Resp(200))
    email_resend.send_resend_email("a@x.com", "s", "h", org_id="o1", kind="task")  # must not raise


@pytest.mark.real_record_send
def test_failed_send_is_not_logged(resend_ok, monkeypatch):
    db = FakeDb({"email_send_log": []})
    monkeypatch.setattr(supabase_client, "get_admin_client", lambda: db)
    resend_ok(_Resp(500))
    with pytest.raises(httpx.HTTPStatusError):
        email_resend.send_resend_email("a@x.com", "s", "h", org_id="o1", kind="task")
    assert db.tables["email_send_log"] == []


def _il(y, m, d, h=10):
    return datetime(y, m, d, h, tzinfo=pu.IL_TZ)


@pytest.mark.parametrize("now,start,end", [
    (_il(2026, 11, 16), "2026-11-12", "2026-12-12"),
    (_il(2026, 11, 12, 0), "2026-11-12", "2026-12-12"),
    (_il(2026, 11, 11), "2026-10-12", "2026-11-12"),
    (_il(2027, 1, 5), "2026-12-12", "2027-01-12"),
])
def test_cycle_bounds_follow_the_billing_day(now, start, end):
    s, e = pu._cycle_bounds(12, now)
    assert (s.date().isoformat(), e.date().isoformat()) == (start, end)


def _resend(pct, projected=0, limit=50000):
    return {"pct": pct, "used": int(limit * pct / 100), "limit": limit, "cycle_start": "2026-11-12",
            "renews_on": "2026-12-12", "projected": projected, "daily_rate": 1}


def test_evaluate_resend_levels_and_projection():
    assert pu._evaluate(_resend(10), {}, {}) == []
    assert pu._evaluate(_resend(72), {}, {})[0]["level"] == 70
    assert pu._evaluate(_resend(96), {}, {})[0]["level"] == 95
    proj = pu._evaluate(_resend(20, projected=60000), {}, {})
    assert proj[0]["key"].startswith("resend-projection")


def test_evaluate_memory_severe_matches_supabase_rule():
    total = 428_351_488
    severe_at = 0.9 * total + 1024 ** 3
    mem = {"committed_bytes": severe_at + 1, "severe_at_bytes": severe_at, "commit_pct_of_severe": 101}
    issues = pu._evaluate({}, {"memory": mem}, {})
    assert issues and issues[0]["key"] == "supabase-memory" and issues[0]["level"] == 100


def test_daily_check_alerts_each_level_once(monkeypatch):
    db = FakeDb({"platform_settings": [{"id": 1, "alert_state": {}}], "profiles": [], "notifications": []})
    emails = []
    monkeypatch.setattr(pu, "_send_simple_email", lambda to, subj, html, **_k: emails.append(to))
    monkeypatch.setattr(pu, "_resend_section", lambda *_a: _resend(72))
    monkeypatch.setattr(pu, "_supabase_section", lambda *_a: {})
    monkeypatch.setattr(pu, "_render_section", lambda *_a: {})
    pu._run_daily_check(db)
    pu._run_daily_check(db)
    assert emails == [pu.ALERT_EMAIL]
    monkeypatch.setattr(pu, "_resend_section", lambda *_a: _resend(90))
    pu._run_daily_check(db)
    assert len(emails) == 2


def test_manual_reminder_only_at_set_hours_on_workdays_until_done(monkeypatch):
    db = FakeDb({"platform_manual_checks": []})
    sent = []
    monkeypatch.setattr(pu, "_send_simple_email", lambda to, subj, html, **_k: sent.append(to))
    sunday_9, sunday_10, friday_9 = _il(2026, 11, 15, 9), _il(2026, 11, 15, 10), _il(2026, 11, 20, 9)
    assert pu._run_manual_reminder(db, sunday_10)["reason"] == "not_due"
    assert pu._run_manual_reminder(db, friday_9)["reason"] == "not_due"
    assert pu._run_manual_reminder(db, sunday_9)["sent"] is True
    assert pu._run_manual_reminder(db, sunday_9)["reason"] == "already_sent"
    assert sent == [pu.MANUAL_REMINDER_EMAIL]
    db.tables["platform_manual_checks"][0]["status"] = "ok"
    assert pu._run_manual_reminder(db, _il(2026, 11, 15, 12))["reason"] == "done"


def test_week_start_is_sunday():
    assert pu._week_start(_il(2026, 11, 19)).isoformat() == "2026-11-15"   # Thursday
    assert pu._week_start(_il(2026, 11, 15)).isoformat() == "2026-11-15"   # Sunday
    assert pu._week_start(_il(2026, 11, 21)).isoformat() == "2026-11-15"   # Saturday


def test_failed_alert_email_is_retried_not_marked_sent(monkeypatch):
    db = FakeDb({"platform_settings": [{"id": 1, "alert_state": {}}], "profiles": [], "notifications": []})
    monkeypatch.setattr(pu, "_resend_section", lambda *_a: _resend(72))
    monkeypatch.setattr(pu, "_supabase_section", lambda *_a: {})
    monkeypatch.setattr(pu, "_render_section", lambda *_a: {})

    def smtp_down(*_a, **_k):
        raise OSError("smtp down")
    monkeypatch.setattr(pu, "_send_simple_email", smtp_down)
    with pytest.raises(OSError):
        pu._run_daily_check(db)
    assert db.tables["platform_settings"][0]["alert_state"] == {}
    assert not db.tables["platform_settings"][0].get("last_daily_check_at")
    sent = []
    monkeypatch.setattr(pu, "_send_simple_email", lambda to, *_a, **_k: sent.append(to))
    pu._run_daily_check(db)
    assert sent == [pu.ALERT_EMAIL]


def test_render_timestamps_use_z_suffix():
    # Render's metrics API answers 400 to "+00:00" offsets.
    assert pu._render_ts(_il(2026, 11, 1, 0)) == "2026-10-31T22:00:00Z"


# --- Database memory: hourly samples, trend, evening check -----------------------------------

SEVERE = 2_800_000_000


def _sample(iso, pct):
    return {"taken_at": iso, "committed_bytes": int(SEVERE * pct / 100), "severe_at_bytes": SEVERE}


def _mem(pct, trend=None):
    return {"committed_bytes": SEVERE * pct / 100, "severe_at_bytes": SEVERE,
            "commit_pct_of_severe": pct, "trend": trend or {}}


def test_memory_trend_rate_today_and_days_to_severe():
    samples = [_sample("2026-12-20T05:00:00+00:00", 85), _sample("2026-12-23T05:00:00+00:00", 88),
               _sample("2026-12-23T17:00:00+00:00", 88.5)]
    t = pu.memory_trend(samples, datetime(2026, 12, 23, 18, tzinfo=pu.timezone.utc))
    assert t["current_pct"] == 88.5 and t["today_change_pct"] == 0.5
    assert t["rate_per_day"] == pytest.approx(1.0)   # 85 → 88.5 in 3.5 days
    assert t["days_to_severe"] == pytest.approx(11.5)
    assert t["last_restart_at"] is None


def test_memory_trend_starts_over_after_a_restart():
    samples = [_sample("2026-12-21T05:00:00+00:00", 80), _sample("2026-12-23T19:00:00+00:00", 88),
               _sample("2026-12-23T20:00:00+00:00", 55), _sample("2026-12-23T21:00:00+00:00", 64),  # warm-up
               _sample("2026-12-24T02:00:00+00:00", 65), _sample("2026-12-25T02:00:00+00:00", 66)]
    t = pu.memory_trend(samples, datetime(2026, 12, 25, 3, tzinfo=pu.timezone.utc))
    assert t["last_restart_at"] == "2026-12-23T20:00:00+00:00"
    assert t["rate_per_day"] == pytest.approx(1.0) and t["history_days"] == 1.0   # from 6 h after the restart


def test_memory_trend_has_no_rate_during_warmup():
    samples = [_sample("2026-12-23T17:00:00+00:00", 88), _sample("2026-12-23T18:03:00+00:00", 57),
               _sample("2026-12-23T18:18:00+00:00", 66.5)]
    t = pu.memory_trend(samples, datetime(2026, 12, 23, 18, 20, tzinfo=pu.timezone.utc))
    assert "rate_per_day" not in t and "days_to_severe" not in t and t["current_pct"] == 66.5


def test_memory_daily_max_by_israel_day():
    rows = pu.memory_daily_max([_sample("2026-12-22T22:30:00+00:00", 80),   # 23/12 00:30 Israel
                                _sample("2026-12-22T20:00:00+00:00", 70),
                                _sample("2026-12-22T10:00:00+00:00", 75)])
    assert rows == [{"date": "2026-12-22", "max_pct": 75.0}, {"date": "2026-12-23", "max_pct": 80.0}]


@pytest.mark.parametrize("pct,level", [(70, None), (76, 75), (88, 85), (97, 95), (101, 100)])
def test_memory_alert_levels(pct, level):
    issues = [i for i in pu._memory_issues(_mem(pct)) if i["key"] == "supabase-memory"]
    assert (issues[0]["level"] if issues else None) == level


def test_memory_projection_needs_history_and_a_close_date():
    close = {"rate_per_day": 4, "days_to_severe": 2, "history_days": 4}
    assert any(i["key"] == "supabase-memory-projection" for i in pu._memory_issues(_mem(70, close)))
    young = dict(close, history_days=1)
    assert not any(i["key"] == "supabase-memory-projection" for i in pu._memory_issues(_mem(70, young)))
    far = dict(close, days_to_severe=10)
    assert not any(i["key"] == "supabase-memory-projection" for i in pu._memory_issues(_mem(70, far)))


def test_evening_and_morning_share_alerts_and_a_restart_rearms_them(monkeypatch):
    db = FakeDb({"platform_settings": [{"id": 1, "alert_state": {}}], "profiles": [], "notifications": []})
    emails = []
    monkeypatch.setattr(pu, "_send_simple_email", lambda to, subj, html, **_k: emails.append(html))
    monkeypatch.setattr(pu, "_resend_section", lambda *_a: {})
    monkeypatch.setattr(pu, "_render_section", lambda *_a: {})
    monkeypatch.setattr(pu, "_supabase_section", lambda *_a: {"memory": _mem(88), "db_bytes": 7 * 1024 ** 3})
    pu._run_evening_check(db)
    assert len(emails) == 1 and "בדיקת הערב" in emails[0] and "8GB" not in emails[0]   # memory only
    pu._run_daily_check(db)   # same memory level next morning: only the new DB-size issue
    assert len(emails) == 2 and "SEVERE" not in emails[1]
    monkeypatch.setattr(pu, "_supabase_section", lambda *_a: {"memory": _mem(55)})
    pu._run_evening_check(db)   # restarted → cleared
    monkeypatch.setattr(pu, "_supabase_section", lambda *_a: {"memory": _mem(86)})
    pu._run_evening_check(db)
    assert len(emails) == 3


def test_failed_memory_read_does_not_rearm_the_alert(monkeypatch):
    db = FakeDb({"platform_settings": [{"id": 1, "alert_state": {}}], "profiles": [], "notifications": []})
    emails = []
    monkeypatch.setattr(pu, "_send_simple_email", lambda to, subj, html, **_k: emails.append(html))
    monkeypatch.setattr(pu, "_supabase_section", lambda *_a: {"memory": _mem(88)})
    pu._run_evening_check(db)
    monkeypatch.setattr(pu, "_supabase_section", lambda *_a: {})   # metrics endpoint failed
    pu._run_evening_check(db)
    monkeypatch.setattr(pu, "_supabase_section", lambda *_a: {"memory": _mem(88)})
    pu._run_evening_check(db)
    assert len(emails) == 1
