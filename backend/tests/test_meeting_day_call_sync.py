"""A meeting logged for a day that already passed gets that day's calls with nobody opening its
row, and a meeting moved to another day/school leaves its old day's calls behind (school
961003, 2026-11-29). Fully offline."""
import sys
from datetime import date, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_activity  # noqa: E402
from routers import calls_router, schools_router as sr  # noqa: E402
from tests import fake_supabase  # noqa: E402

ORG, SCHOOL, OTHER_SCHOOL = "org", "s1", "s2"
TODAY = date.today()
DAY = (TODAY - timedelta(days=10)).isoformat()
DAY2 = (TODAY - timedelta(days=9)).isoformat()
TOMORROW = (TODAY + timedelta(days=1)).isoformat()


def call(cid, day=DAY, seconds=600, school_id=SCHOOL):
    return {"call_id": cid, "school_id": school_id, "start_time": f"{day}T08:00:00Z", "duration_seconds": seconds,
            "advisor_id": "adv", "counterpart_phone": "0501234567", "direction": "outgoing"}


class Env:
    """Fake DB + provider: `calls` maps (school_id, day) -> that school's calls of the day."""

    def __init__(self, monkeypatch, provider="exm", enabled=True):
        self.db = fake_supabase.FakeDb()
        self.calls: dict = {}
        self.school_pulls: list = []
        self.org_pulls: list = []
        self.completed_checks: list = []
        monkeypatch.setattr(sr, "get_admin_client", lambda: self.db)
        monkeypatch.setattr(meeting_activity, "log_meeting_activity", lambda *a, **k: None)
        monkeypatch.setattr(sr, "_maybe_auto_complete_meeting", lambda _db, _org, mid: self.completed_checks.append(mid))
        monkeypatch.setattr(calls_router, "_get_integration_config",
                            lambda _org: {"provider": provider, "enabled": enabled, "config": {}})

        def pull_school(_org, school_id, date_from, _to):
            self.school_pulls.append((school_id, date_from[:10]))
            return list(self.calls.get((school_id, date_from[:10]), []))

        def pull_org(_org, date_from, _to):
            self.org_pulls.append(date_from[:10])
            return {"calls": [c for (_s, d), cs in self.calls.items() if d == date_from[:10] for c in cs]}

        monkeypatch.setattr(calls_router, "_pull_school_calls", pull_school)
        monkeypatch.setattr(calls_router, "_pull_org_calls", pull_org)

    def meeting(self, mid, day=DAY, school_id=SCHOOL, **extra):
        self.db.table("meetings").insert({"id": mid, "school_id": school_id, "meeting_date": day,
                                          "status": "scheduled", "advisor_ids": ["adv"], **extra}).execute()

    def link(self, mid, cid, day=DAY, source="auto", school_id=SCHOOL):
        self.db.table("meeting_call_links").insert({
            "org_id": ORG, "meeting_id": mid, "school_id": school_id, "call_id": cid,
            "call_time": f"{day}T08:00:00Z", "duration_seconds": 600, "source": source}).execute()

    def links(self):
        return {r["call_id"]: r["meeting_id"] for r in self.db.table("meeting_call_links").select("*").execute().data}

    def seconds(self, mid):
        return self.db.table("meetings").select("*").eq("id", mid).execute().data[0].get("calls_duration_seconds")


# --- the day sync ------------------------------------------------------------------------------

def test_meeting_logged_for_a_past_day_gets_its_calls(monkeypatch):
    env = Env(monkeypatch)
    env.calls[(SCHOOL, DAY)] = [call("a")]
    env.meeting("m1")
    sr._resync_meeting_calls_after_move(ORG, "m1")
    assert env.links() == {"a": "m1"}
    assert env.seconds("m1") == 600
    assert env.completed_checks == ["m1"]
    assert env.school_pulls == [(SCHOOL, DAY)]


def test_future_day_asks_the_provider_nothing(monkeypatch):
    env = Env(monkeypatch)
    env.meeting("m1", day=TOMORROW)
    sr._resync_meeting_calls_after_move(ORG, "m1")
    assert env.school_pulls == [] and env.org_pulls == []


def test_org_without_calls_integration_is_left_alone(monkeypatch):
    env = Env(monkeypatch, enabled=False)
    env.meeting("m1")
    assert sr._sync_school_days_calls(ORG, [(SCHOOL, DAY)]) == 0
    assert env.school_pulls == [] and env.org_pulls == []


def test_other_providers_pull_once_per_day_for_all_schools(monkeypatch):
    env = Env(monkeypatch, provider="voicenter")
    env.calls[(SCHOOL, DAY)] = [call("a")]
    env.calls[(OTHER_SCHOOL, DAY)] = [call("b", school_id=OTHER_SCHOOL)]
    env.meeting("m1")
    env.meeting("m2", school_id=OTHER_SCHOOL)
    env.meeting("m3", day=DAY2)
    assert sr._sync_school_days_calls(ORG, [(SCHOOL, DAY), (OTHER_SCHOOL, DAY), (SCHOOL, DAY2)]) == 3
    assert sorted(env.org_pulls) == [DAY, DAY2] and env.school_pulls == []
    assert env.links() == {"a": "m1", "b": "m2"}


# --- moving a meeting ----------------------------------------------------------------------------

def test_moved_meeting_leaves_its_old_day_calls_to_that_day(monkeypatch):
    env = Env(monkeypatch)
    env.calls[(SCHOOL, DAY)] = [call("old")]
    env.calls[(SCHOOL, DAY2)] = [call("new", day=DAY2, seconds=300)]
    env.meeting("m1", day=DAY2)          # was on DAY, just moved to DAY2
    env.meeting("m2")                    # another meeting still on DAY
    env.link("m1", "old")
    sr._resync_meeting_calls_after_move(ORG, "m1")
    assert env.links() == {"old": "m2", "new": "m1"}
    assert env.seconds("m1") == 300 and env.seconds("m2") == 600


def test_moved_meeting_alone_on_its_old_day_just_drops_the_old_calls(monkeypatch):
    env = Env(monkeypatch)
    env.calls[(SCHOOL, DAY)] = [call("old")]
    env.meeting("m1", day=TOMORROW)
    env.link("m1", "old")
    sr._resync_meeting_calls_after_move(ORG, "m1")
    assert env.links() == {}
    assert env.seconds("m1") == 0


def test_manual_link_stays_when_the_meeting_moves(monkeypatch):
    env = Env(monkeypatch)
    env.meeting("m1", day=DAY2)
    env.link("m1", "chosen", source="manual")
    sr._resync_meeting_calls_after_move(ORG, "m1")
    assert env.links() == {"chosen": "m1"}


def test_meeting_moved_to_another_school_leaves_the_old_schools_calls(monkeypatch):
    env = Env(monkeypatch)
    env.calls[(OTHER_SCHOOL, DAY)] = [call("theirs", school_id=OTHER_SCHOOL)]
    env.meeting("m1")                                  # now at SCHOOL
    env.meeting("m2", school_id=OTHER_SCHOOL)          # the old school's other meeting that day
    env.link("m1", "theirs", school_id=OTHER_SCHOOL)
    sr._resync_meeting_calls_after_move(ORG, "m1")
    assert env.links() == {"theirs": "m2"}


def test_two_quick_date_edits_keep_the_latest_days_calls(monkeypatch):
    # DAY -> DAY2 -> DAY3 queues two jobs; the first (DAY2) runs after the second (DAY3).
    env = Env(monkeypatch)
    day3 = (TODAY - timedelta(days=8)).isoformat()
    env.calls[(SCHOOL, day3)] = [call("c3", day=day3)]
    env.meeting("m1", day=day3)
    env.link("m1", "c3", day=day3)  # what the second job already attached
    sr._resync_meeting_calls_after_move(ORG, "m1")  # the late first job
    assert env.links() == {"c3": "m1"}


def test_deleted_meeting_is_ignored(monkeypatch):
    env = Env(monkeypatch)
    sr._resync_meeting_calls_after_move(ORG, "gone")
    assert env.school_pulls == []


# --- contact change: the whole academic year ---------------------------------------------------

def test_contact_change_reaches_meetings_older_than_a_month(monkeypatch):
    env = Env(monkeypatch)
    year_start, _ = sr.get_academic_year_date_range(sr.DEFAULT_ACADEMIC_YEAR)
    old_day = max(year_start, TODAY - timedelta(days=45)).isoformat()
    env.calls[(SCHOOL, old_day)] = [call("a", day=old_day)]
    env.meeting("m1", day=old_day)
    env.meeting("m2", day=TOMORROW)
    if old_day >= TODAY.isoformat():  # academic year just started — nothing old enough to test
        return
    assert sr._resync_school_meetings_after_contact_change(ORG, SCHOOL) == 1
    assert env.links() == {"a": "m1"}


# --- the endpoints schedule it only when the day changed ----------------------------------------

def _put(monkeypatch, env, before, body):
    def no_calendar(*_a, **_k):
        raise RuntimeError("calendar sync is out of scope here (non-fatal in the endpoint)")

    env.db.table("schools").insert({"id": SCHOOL, "org_id": ORG, "client_type": "school"}).execute()
    monkeypatch.setattr(sr.meeting_activity, "fetch_tracked", lambda *a, **k: before)
    monkeypatch.setattr(sr, "_enforce_advisor_ids_for_role", lambda _db, _user, ids, _ctx: ids)
    monkeypatch.setattr(sr.graph_client, "calendar_sync_lock", no_calendar)
    monkeypatch.setattr(sr.shared_meetings, "notify_moved", lambda *a, **k: None)
    monkeypatch.setattr(sr.booking_requests, "open_requests_for_meeting", lambda *a, **k: [])
    monkeypatch.setattr(sr.meeting_overlaps, "overlapping_meetings", lambda *a, **k: [])
    tasks = sr.BackgroundTasks()
    sr.update_meeting(SCHOOL, "m1", body, {"id": "u1", "role": "owner", "org_id": ORG}, tasks)
    return [(t.func.__name__, t.args) for t in tasks.tasks]


def test_put_with_a_new_date_schedules_the_call_resync(monkeypatch):
    env = Env(monkeypatch)
    env.meeting("m1", day=DAY)
    before = {"meeting_date": DAY, "school_id": SCHOOL, "meeting_service_type": None}
    tasks = _put(monkeypatch, env, before, sr.MeetingIn(meeting_date=DAY2))
    assert tasks == [("_resync_meeting_calls_after_move", (ORG, "m1"))]


def test_put_without_a_date_or_hours_change_schedules_nothing(monkeypatch):
    env = Env(monkeypatch)
    env.meeting("m1", day=DAY, end_time="12:00")
    before = {"meeting_date": DAY, "school_id": SCHOOL, "meeting_service_type": None, "end_time": "12:00"}
    assert _put(monkeypatch, env, before, sr.MeetingIn(meeting_type="physical")) == []


def test_new_hours_on_a_past_day_schedule_the_resync(monkeypatch):
    # A past meeting's date is often set before its hours; "בוצעה" needs the start time.
    env = Env(monkeypatch)
    env.meeting("m1", day=DAY)
    before = {"meeting_date": DAY, "school_id": SCHOOL, "meeting_service_type": None}
    tasks = _put(monkeypatch, env, before, sr.MeetingIn(start_time="13:30", end_time="14:00"))
    assert tasks == [("_resync_meeting_calls_after_move", (ORG, "m1"))]


def test_new_hours_on_a_future_day_schedule_nothing(monkeypatch):
    env = Env(monkeypatch)
    env.meeting("m1", day=TOMORROW)
    before = {"meeting_date": TOMORROW, "school_id": SCHOOL, "meeting_service_type": None}
    assert _put(monkeypatch, env, before, sr.MeetingIn(start_time="13:30")) == []


def test_call_moving_to_another_school_meeting_leaves_the_old_total(monkeypatch):
    # A call linked to two cards (district + school) sits in one meeting; when it moves, the
    # meeting it left must not keep showing its minutes (2026-12-01, ברל כצנלסון / מחוז צפון).
    env = Env(monkeypatch)
    env.meeting("m_other", school_id=OTHER_SCHOOL)
    env.link("m_other", "a", school_id=OTHER_SCHOOL)
    sr._recompute_meeting_aggregates(env.db, "m_other")
    assert env.seconds("m_other") == 600
    env.calls[(SCHOOL, DAY)] = [call("a")]
    env.meeting("m1")
    sr._resync_meeting_calls_after_move(ORG, "m1")
    assert env.links() == {"a": "m1"}
    assert env.seconds("m1") == 600
    assert env.seconds("m_other") == 0
