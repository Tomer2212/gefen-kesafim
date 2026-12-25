"""Daily "שעון נוכחות" reminder (attendance_reminders.py): which days are missing (this month only,
before today, the user's working days, work days need both times, locked months), who gets it
(all / roles / users, own org only), one alert per user per day, a failed insert releasing the
claim, clearing once filled, and turning it off.

Fully offline: an in-memory stand-in for the Supabase client.
"""
import sys
import uuid
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import attendance_reminders as ar  # noqa: E402
import work_hours  # noqa: E402

IL = ZoneInfo("Asia/Jerusalem")
ORG, OTHER_ORG = "org-1", "org-2"
OWNER, MANAGER, ADV1, ADV2, STRANGER = "u-owner", "u-manager", "u-adv1", "u-adv2", "u-x"
# Thursday 2026-12-10, 08:05 Israel time — inside the default 08:00–09:00 window.
THU_8 = datetime(2026, 12, 10, 8, 5, tzinfo=IL)
SUN_THU = work_hours.DEFAULT_WEEK


def _get(row, col):
    if "->>" in col:  # a JSON path filter, e.g. data->>month
        base, key = col.split("->>")
        return (row.get(base) or {}).get(key)
    return row.get(col)


class _Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.op, self.payload, self.opts = db, table, [], "select", None, {}

    def select(self, *_a, **_k):
        return self

    def neq(self, col, val):
        # SQL: NULL <> x is not true — a row without the value never matches.
        self.filters.append(lambda r: _get(r, col) is not None and _get(r, col) != val)
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: _get(r, col) == val)
        return self

    def lt(self, col, val):
        self.filters.append(lambda r: _get(r, col) is not None and _get(r, col) < val)
        return self

    def gte(self, col, val):
        self.filters.append(lambda r: _get(r, col) is not None and _get(r, col) >= val)
        return self

    def in_(self, col, vals):
        vals = set(vals)
        self.filters.append(lambda r: _get(r, col) in vals)
        return self

    def is_(self, col, val):
        self.filters.append(lambda r: r.get(col) is None)
        return self

    def limit(self, *_a, **_k):
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def upsert(self, payload, on_conflict="", ignore_duplicates=False):
        self.op, self.payload, self.opts = "upsert", payload, {"keys": on_conflict.split(",")}
        return self

    def delete(self):
        self.op = "delete"
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])
        if self.op in ("insert", "upsert"):
            if self.table == "notifications" and self.db.fail_notification_insert:
                raise RuntimeError("insert failed")
            out = []
            for r in (self.payload if isinstance(self.payload, list) else [self.payload]):
                if self.op == "upsert":
                    key = tuple(r.get(k) for k in self.opts["keys"])
                    if any(tuple(x.get(k) for k in self.opts["keys"]) == key for x in rows):
                        continue
                new = {"id": str(uuid.uuid4()), "read_at": None, "popup_shown_at": None, **r}
                rows.append(new)
                out.append(new)
            return type("R", (), {"data": out})()
        matched = [r for r in rows if all(f(r) for f in self.filters)]
        if self.op == "update":
            for r in matched:
                r.update(self.payload)
        elif self.op == "delete":
            self.db.tables[self.table] = [r for r in rows if r not in matched]
        return type("R", (), {"data": matched})()


class FakeDB:
    def __init__(self, **org):
        self.fail_notification_insert = False
        self.tables = {
            "profiles": [
                {"id": OWNER, "org_id": ORG, "role": "owner"},
                {"id": MANAGER, "org_id": ORG, "role": "manager"},
                {"id": ADV1, "org_id": ORG, "role": "advisor"},
                {"id": ADV2, "org_id": ORG, "role": "advisor"},
                {"id": STRANGER, "org_id": OTHER_ORG, "role": "advisor"},
            ],
            "organizations": [{"id": ORG, "attendance_reminder_enabled": True, "attendance_reminder_hour": 8,
                               "attendance_reminder_audience": {"mode": "roles", "roles": ["advisor"]},
                               "work_hours": None, **org}],
            "attendance_entries": [],
            "attendance_month_locks": [],
            "notifications": [],
            ar.ALERTS_TABLE: [],
        }

    def table(self, name):
        return _Query(self, name)

    def fill(self, user, d, day_type="work_home", start="08:00", end="16:00"):
        self.tables["attendance_entries"].append({"org_id": ORG, "user_id": user, "entry_date": d,
                                                  "day_type": day_type, "start_time": start, "end_time": end})

    def fill_month(self, user, upto="2026-12-10"):
        d = date(2026, 12, 1)  # every day of December 2026 before `upto`
        while d.isoformat() < upto:
            self.fill(user, d.isoformat())
            d = date.fromordinal(d.toordinal() + 1)

    def notes(self, user):
        return [n for n in self.tables["notifications"] if n["recipient_id"] == user]


# ── which days ────────────────────────────────────────────────────────────────

def _missing(entries, week, today, locked=False):
    start, end = ar.month_range(ar.reminder_month(today, week), today)
    return ar.missing_days(entries, week, start, end, locked)


def test_missing_days_this_month_before_today_working_days_only():
    # 1–9 Dec 2026: Tue 1 … Wed 9; Fri 4/Sat 5 are off in the default week.
    days = _missing([], SUN_THU, date(2026, 12, 10))
    assert days == ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09"]
    assert "2026-12-10" not in days


def test_first_of_month_asks_the_whole_previous_month():
    today = date(2026, 12, 1)
    assert ar.reminder_month(today, SUN_THU) == "2026-11" and ar.is_final("2026-11", today)
    days = _missing([{"entry_date": "2026-11-29", "day_type": "sick"}], SUN_THU, today)
    assert days[0] == "2026-11-01" and days[-1] == "2026-11-30"  # Sun 1 … Mon 30, incl. the last day
    assert "2026-11-29" not in days and "2026-11-27" not in days  # filled / Friday
    assert len(days) == 21  # 22 Sun–Thu days in November 2026, one filled
    # January 1st → December of the previous year.
    assert ar.month_range(ar.reminder_month(date(2027, 1, 1), SUN_THU), date(2027, 1, 1)) == (date(2026, 12, 1), date(2027, 1, 1))


def test_valid_month_only_current_or_previous():
    today = date(2026, 12, 3)
    assert ar.valid_month("2026-11", today) == "2026-11"
    assert ar.valid_month("2026-12", today) == "2026-12"
    assert ar.valid_month("2026-09", today) == "2026-12"


def test_work_day_needs_both_times_other_types_dont():
    entries = [
        {"entry_date": "2026-12-01", "day_type": "work_home", "start_time": "08:00", "end_time": None},
        {"entry_date": "2026-12-02", "day_type": "field", "start_time": "08:00", "end_time": "12:00"},
        {"entry_date": "2026-12-03", "day_type": "vacation", "start_time": None, "end_time": None},
    ]
    assert _missing(entries, SUN_THU, date(2026, 12, 4)) == ["2026-12-01"]


def test_user_week_and_locked_month():
    week = {"5": ["08:00", "12:00"]}  # works Fridays only
    assert _missing([], week, date(2026, 12, 10)) == ["2026-12-04"]
    assert _missing([], SUN_THU, date(2026, 12, 10), locked=True) == []


# ── who ───────────────────────────────────────────────────────────────────────

def test_recipients_modes_and_own_org_only():
    profiles = {p["id"]: p for p in FakeDB().tables["profiles"] if p["org_id"] == ORG}
    # Nothing chosen yet → the default: advisors + managers (the roles with the attendance tab).
    assert set(ar.recipients({"attendance_reminder_audience": None}, profiles)) == {MANAGER, ADV1, ADV2}
    assert set(ar.recipients({"attendance_reminder_audience": {"mode": "all"}}, profiles)) == {OWNER, MANAGER, ADV1, ADV2}
    assert set(ar.recipients({"attendance_reminder_audience": {"mode": "roles", "roles": ["manager", "x"]}},
                             profiles)) == {MANAGER}
    assert ar.recipients({"attendance_reminder_audience": {"mode": "users", "user_ids": [ADV2, STRANGER]}},
                         profiles) == [ADV2]


def test_user_who_turned_it_off_gets_nothing_and_pending_closes():
    db = FakeDB()
    ar.run_attendance_reminders(db, THU_8)
    assert ar.popup_due(db, ORG, ADV1, THU_8) == ["2026-12"]
    for p in db.tables["profiles"]:
        if p["id"] == ADV1:
            p["notification_preferences"] = {ar.PREF_KEY: False}
    ar.close_for_user(db, ADV1)
    assert ar.popup_due(db, ORG, ADV1, THU_8) == []
    assert all(n["read_at"] for n in db.notes(ADV1))
    # Next day: ADV1 is skipped, ADV2 still gets it.
    ar.run_attendance_reminders(db, datetime(2026, 12, 13, 8, 5, tzinfo=IL))  # Sunday Dec 13
    assert len(db.notes(ADV1)) == 1 and len(db.notes(ADV2)) == 2
    # Turned back on (key True or removed) → reminded again.
    assert not ar.opted_out({"notification_preferences": {ar.PREF_KEY: True}})
    assert not ar.opted_out({"notification_preferences": {}})


# ── the run ───────────────────────────────────────────────────────────────────

def test_sends_once_per_day_and_only_to_missing_users():
    db = FakeDB()
    db.fill_month(ADV2)
    assert ar.run_attendance_reminders(db, THU_8)["sent"] == 1
    assert ar.run_attendance_reminders(db, THU_8.replace(minute=40))["sent"] == 0  # overlapping/later run
    assert len(db.notes(ADV1)) == 1 and db.notes(ADV1)[0]["data"]["count"] == 7
    assert db.notes(ADV1)[0]["data"]["final"] is False
    assert db.notes(ADV2) == [] and db.notes(MANAGER) == []
    assert ar.popup_due(db, ORG, ADV1, THU_8) == ["2026-12"]
    ar.mark_popup_shown(db, ORG, ADV1)
    assert not ar.popup_due(db, ORG, ADV1, THU_8)


def test_outside_hour_or_off_day_sends_nothing():
    db = FakeDB()
    assert ar.run_attendance_reminders(db, THU_8.replace(hour=7))["sent"] == 0  # before the hour
    assert ar.run_attendance_reminders(db, THU_8.replace(hour=9, minute=40))["sent"] == 0  # not a catch-up tick
    assert ar.run_attendance_reminders(db, THU_8.replace(hour=20, minute=2))["sent"] == 0  # too late
    assert ar.run_attendance_reminders(db, datetime(2026, 12, 11, 8, 5, tzinfo=IL))["sent"] == 0  # Friday


def test_missed_hour_is_caught_up_once():
    db = FakeDB()
    assert ar.run_attendance_reminders(db, THU_8.replace(hour=11, minute=3))["sent"] == 2
    assert ar.run_attendance_reminders(db, THU_8.replace(hour=12, minute=3))["sent"] == 0


def test_user_who_joined_mid_month_is_asked_only_from_that_day():
    db = FakeDB()
    for p in db.tables["profiles"]:
        if p["id"] == ADV1:
            p["created_at"] = "2026-12-07T22:30:00+00:00"  # Tuesday Dec 8, Israel time
    ar.run_attendance_reminders(db, THU_8)
    assert db.notes(ADV1)[0]["data"]["count"] == 2  # Dec 8, 9
    assert db.notes(ADV2)[0]["data"]["count"] == 7
    assert ar.fetch_user_missing(db, ORG, ADV1, date(2026, 12, 10))["days"] == ["2026-12-08", "2026-12-09"]


def test_failed_insert_releases_claim():
    db = FakeDB()
    db.fail_notification_insert = True
    assert ar.run_attendance_reminders(db, THU_8)["failed_orgs"] == 1
    assert db.tables[ar.ALERTS_TABLE] == []
    db.fail_notification_insert = False
    assert ar.run_attendance_reminders(db, THU_8)["sent"] == 2


def test_clears_once_filled():
    db = FakeDB()
    ar.run_attendance_reminders(db, THU_8)
    db.fill_month(ADV1)
    ar.run_attendance_reminders(db, THU_8.replace(hour=11, minute=2))  # an hourly clearing tick
    assert db.notes(ADV1)[0]["read_at"] is not None
    assert not ar.popup_due(db, ORG, ADV1, THU_8)
    assert db.notes(ADV2)[0]["read_at"] is None


def test_close_pending():
    db = FakeDB()
    ar.run_attendance_reminders(db, THU_8)
    ar.close_pending(db, ORG)
    assert all(n["read_at"] for n in db.tables["notifications"])
    assert not ar.popup_due(db, ORG, ADV1, THU_8)


def test_fetch_user_missing_matches_rule():
    db = FakeDB()
    db.fill(ADV1, "2026-12-01")
    res = ar.fetch_user_missing(db, ORG, ADV1, date(2026, 12, 3))
    assert res == {"month": "2026-12", "final": False, "days": ["2026-12-02"], "locked": False}
    prev = ar.fetch_user_missing(db, ORG, ADV1, date(2027, 1, 1))
    assert prev["month"] == "2026-12" and prev["final"] and prev["days"][0] == "2026-12-02"


def test_first_working_day():
    assert ar.first_working_day(SUN_THU, date(2027, 1, 20)) == date(2027, 1, 3)  # Fri 1, Sat 2 → Sun 3
    assert ar.first_working_day(SUN_THU, date(2026, 12, 20)) == date(2026, 12, 1)  # Tue 1
    assert ar.first_working_day({"5": ["08:00", "12:00"]}, date(2027, 1, 20)) == date(2027, 1, 1)  # works Fridays
    # Up to and including the first working day → the previous month; after it → the current one.
    assert ar.reminder_month(date(2027, 1, 2), SUN_THU) == "2026-12"
    assert ar.reminder_month(date(2027, 1, 3), SUN_THU) == "2026-12"
    assert ar.reminder_month(date(2027, 1, 4), SUN_THU) == "2027-01"


def test_final_reminder_waits_for_the_first_working_day_then_never_again():
    db = FakeDB()
    db.fill_month(ADV2, upto="2027-01-01")
    # Friday Jan 1 / Saturday Jan 2 — not working days: nothing.
    assert ar.run_attendance_reminders(db, datetime(2027, 1, 1, 8, 5, tzinfo=IL))["sent"] == 0
    assert ar.run_attendance_reminders(db, datetime(2027, 1, 2, 8, 5, tzinfo=IL))["sent"] == 0
    assert db.notes(ADV1) == []
    # Sunday Jan 3 — the first working day: the final reminder of December.
    sun_jan_3 = datetime(2027, 1, 3, 8, 5, tzinfo=IL)
    assert ar.run_attendance_reminders(db, sun_jan_3)["sent"] == 1
    note = db.notes(ADV1)[0]["data"]
    assert note["final"] and note["month"] == "2026-12" and "תזכורת אחרונה" in note["title"]
    assert ar.popup_due(db, ORG, ADV1, sun_jan_3) == ["2026-12"]
    # Monday Jan 4: a regular reminder of January (Sunday the 3rd) — never a new December one.
    ar.mark_popup_shown(db, ORG, ADV1)
    assert ar.run_attendance_reminders(db, datetime(2027, 1, 4, 8, 5, tzinfo=IL))["sent"] == 2
    new = [n["data"] for n in db.notes(ADV1)][-1]
    assert new["month"] == "2027-01" and not new["final"]
    assert ar.popup_due(db, ORG, ADV1, datetime(2027, 1, 4, 8, 5, tzinfo=IL)) == ["2027-01"]


def test_final_reminder_missed_by_an_absent_user_still_shows_next_day():
    db = FakeDB()
    ar.run_attendance_reminders(db, datetime(2027, 1, 3, 8, 5, tzinfo=IL))  # ADV1 absent — never logged in
    mon = datetime(2027, 1, 4, 8, 5, tzinfo=IL)
    ar.run_attendance_reminders(db, mon)  # January's regular reminder
    # Both popups open on Monday's login, December's final one first; both stay in the bell.
    assert ar.popup_due(db, ORG, ADV1, mon) == ["2026-12", "2027-01"]
    unread = sorted(n["data"]["month"] for n in db.notes(ADV1) if n["read_at"] is None)
    assert unread == ["2026-12", "2027-01"]
    # Filling January clears only January's alert — December's final reminder stays.
    db.fill(ADV1, "2027-01-03")
    ar.run_attendance_reminders(db, datetime(2027, 1, 4, 21, 2, tzinfo=IL))
    unread = [n["data"]["month"] for n in db.notes(ADV1) if n["read_at"] is None]
    assert unread == ["2026-12"]
    assert ar.popup_due(db, ORG, ADV1, mon) == ["2026-12"]


def test_final_alert_cleared_only_when_that_month_is_filled():
    db = FakeDB()
    ar.run_attendance_reminders(db, datetime(2027, 1, 3, 8, 5, tzinfo=IL))  # Sunday — first working day
    # 21:02 (a clearing-only tick): December still missing → the final alert stays.
    ar.run_attendance_reminders(db, datetime(2027, 1, 3, 21, 2, tzinfo=IL))
    assert db.notes(ADV1)[0]["read_at"] is None
    db.fill_month(ADV1, upto="2027-01-01")
    ar.run_attendance_reminders(db, datetime(2027, 1, 3, 22, 2, tzinfo=IL))
    assert db.notes(ADV1)[0]["read_at"] is not None
