"""יועץ מלווה "טרם הוגדר" (advisor_pending.py / advisor_pending_alerts.py): the rule, the save
check, no booking link for those meetings (task pre-check, round status), and the daily alert to
owners/managers (only when the list isn't empty, one per user per day, cleared when it empties).

Fully offline: in-memory stand-ins for the Supabase client; nothing real is read or written.
"""
import sys
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import advisor_pending  # noqa: E402
import advisor_pending_alerts as apa  # noqa: E402
import meeting_rounds  # noqa: E402
from academic_years import DEFAULT_ACADEMIC_YEAR  # noqa: E402
from routers import schools_router, tasks_router  # noqa: E402

IL = ZoneInfo("Asia/Jerusalem")
YEAR = DEFAULT_ACADEMIC_YEAR


# --- the rule ---

def test_pending_only_while_marked_and_empty():
    assert advisor_pending.pending_types(["gefen"], {"gefen": []}) == ["gefen"]
    assert advisor_pending.pending_types(["gefen"], {"gefen": ["a"]}) == []  # an advisor resolves it
    assert advisor_pending.pending_types(None, {"gefen": []}) == []


def test_required_gaps_split_marked_and_missing():
    gaps = advisor_pending.required_gaps("gefen_current", "active", {"gefen": [], "current": []}, ["gefen"])
    assert gaps == {"pending": ["gefen"], "missing": ["current"]}
    assert advisor_pending.required_gaps("gefen", "in_progress", {}, None) == {"pending": [], "missing": []}
    assert advisor_pending.required_gaps("takuma", "active", {"gefen": []}, ["gefen"])["pending"] == ["gefen"]


def test_blocked_parts_per_meeting():
    lists = {"gefen": [], "current": ["c"], "district": []}
    parts = ["gefen", "current", "gefen_current", "takuma", "district"]
    # Only the marked type blocks — district is empty but unmarked (left to the existing checks).
    assert advisor_pending.blocked_parts(parts, lists, ["gefen"]) == ["gefen", "gefen_current", "takuma"]


def test_clean_types_rejects_unknown():
    assert advisor_pending.clean_types(["gefen", "gefen", "current"]) == ["gefen", "current"]
    with pytest.raises(ValueError):
        advisor_pending.clean_types(["takuma"])


# --- saving ---

def test_onboarding_check_accepts_a_pending_type():
    schools_router._require_onboarding_complete({}, "gefen_current", "active", {"current": ["c"]}, False, pending=["gefen"])
    with pytest.raises(HTTPException) as exc:
        schools_router._require_onboarding_complete({}, "gefen_current", "active", {"current": ["c"]}, False)
    assert exc.value.detail["code"] == "missing_advisor"


def test_school_model_validates_pending_types():
    assert schools_router.SchoolIn(name="x", advisor_pending_types=["current", "current"]).advisor_pending_types == ["current"]
    with pytest.raises(Exception):
        schools_router.SchoolIn(name="x", advisor_pending_types=["nope"])


class _MiniQuery:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.op, self.payload = db, table, [], "select", None

    def select(self, *_a, **_k):
        return self

    def in_(self, col, vals):
        vals = set(vals)
        self.filters.append(lambda r: r.get(col) in vals)
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def execute(self):
        rows = [r for r in self.db.tables.get(self.table, []) if all(f(r) for f in self.filters)]
        if self.op == "update":
            for r in rows:
                r.update(self.payload)
        return type("R", (), {"data": rows})()


class _MiniDb:
    def __init__(self, tables):
        self.tables = tables

    def table(self, name):
        return _MiniQuery(self, name)


def test_assigning_an_advisor_drops_the_mark():
    db = _MiniDb({"schools": [{"id": "s1", "advisor_pending_types": ["gefen", "current"]},
                              {"id": "s2", "advisor_pending_types": ["current"]}]})
    advisor_pending.clear_pending(db, ["s1", "s2"], "gefen")
    assert db.tables["schools"][0]["advisor_pending_types"] == ["current"]
    assert db.tables["schools"][1]["advisor_pending_types"] == ["current"]
    advisor_pending.clear_pending(db, ["s1"], "current")
    assert db.tables["schools"][0]["advisor_pending_types"] is None


# --- no booking link: the task pre-check ---

PLAIN = {"id": "plain", "name": "רגיל", "stage": "yesodi", "principal_name": "מ", "principal_email": "m@example.com",
         "principal_phone": "4"}
DURATIONS = {"meeting_duration_gefen": 60, "meeting_duration_current": 90, "meeting_duration_district": 45}


class _StaticQuery:
    def __init__(self, rows):
        self.rows = rows

    def select(self, *a):
        return self

    def eq(self, *a):
        return self

    def in_(self, *a):
        return self

    def execute(self):
        return type("R", (), {"data": self.rows})()


class _StaticDb:
    def __init__(self, tables):
        self.tables = tables

    def table(self, name):
        return _StaticQuery(self.tables.get(name, []))


@pytest.fixture
def run_check(monkeypatch):
    def run(service_type, advisors, pending, advisor_mode="default", restrict=None):
        db = _StaticDb({
            "schools": [{**PLAIN, "advisor_pending_types": pending, "restrict_access_to": restrict}],
            **{f"school_advisors_{t}": [{"school_id": "plain", "advisor_id": a} for a in advisors.get(t, [])]
               for t in ("gefen", "current", "district")},
            "school_year_admin_data": [{"school_id": "plain", "academic_year": YEAR, **DURATIONS}],
        })
        monkeypatch.setattr(tasks_router, "get_admin_client", lambda: db)
        monkeypatch.setattr(tasks_router.task_logic, "find_matching_schools", lambda *a, **k: [{"school_id": "plain"}])
        monkeypatch.setattr(tasks_router.task_logic, "opted_out_recipients", lambda *a, **k: {})
        monkeypatch.setattr(tasks_router, "_resolve_recipient_with_cascade", lambda *a, **k: {"recipient": {}})
        monkeypatch.setattr(tasks_router._schools_router, "_resolve_meeting_coordinator_for_slot",
                            lambda school, slot: {"name": "רכז", "email": "c@example.com"})
        req = tasks_router.MeetingRequirementIn(meeting_service_type=service_type, participant_roles=["principal"],
                                                advisor_mode=advisor_mode, advisor_ids=["x"] if advisor_mode == "manual" else [])
        return tasks_router._check_meeting_problems("org", {}, None, [req], "email_resend", YEAR)
    return run


def test_pending_advisor_blocks_the_meeting(run_check):
    res = run_check("gefen", {}, ["gefen"])
    entry = res["schools"][0]
    assert entry["advisor_pending"] == [{"meeting_service_type": "gefen", "advisor_types": ["gefen"]}]
    # Reported instead of the regular "missing advisor" (which offers "for this meeting only").
    assert entry["meeting_defaults"] == []
    assert tasks_router._has_blocking_meeting_problem(entry) and res["ok_schools"] == 0


def test_pending_blocks_even_with_a_manual_advisor(run_check):
    entry = run_check("gefen", {}, ["gefen"], advisor_mode="manual")["schools"][0]
    assert entry["advisor_pending"] and tasks_router._has_blocking_meeting_problem(entry)


def test_manual_advisor_access_is_checked(run_check):
    # The real access check runs (it used to crash with a 500 — wrong arguments).
    # PLAIN has no restrict_access_to → every advisor of the org has access.
    assert run_check("current", {"current": ["c"]}, None, advisor_mode="manual")["schools"] == []
    # A school restricted to someone else → the chosen advisor ("x") has no access: a problem, not a crash.
    entry = run_check("current", {"current": ["c"]}, None, advisor_mode="manual", restrict=["someone"])["schools"][0]
    assert [a["advisor_id"] for a in entry["advisor_access"]] == ["x"]
    assert tasks_router._has_blocking_meeting_problem(entry)


def test_other_meeting_types_still_go(run_check):
    assert run_check("current", {"current": ["c"]}, ["gefen"])["schools"] == []


def test_unmarked_empty_advisor_keeps_the_old_problem(run_check):
    entry = run_check("gefen", {}, None)["schools"][0]
    assert entry["advisor_pending"] is None and entry["meeting_defaults"][0]["missing_advisor"] is True


# --- the round ---

NOW = "2026-12-05T10:00:00+00:00"
ROUND = {"id": "r1", "org_id": "o", "academic_year": YEAR, "start_date": "2026-12-01", "end_date": "2026-12-31",
         "requirement": {"meeting_service_type": "gefen", "count_per_school": 1}}


def _round_status(school):
    cond = meeting_rounds.round_condition(ROUND)
    return meeting_rounds.school_status(cond, school, [], None, set(), None, None, None, NOW)


def test_round_status_waits_for_an_advisor():
    school = {"id": "s1", "name": "א", "stage": "yesodi", "advisor_gefen": [], "advisor_current": [], "advisor_district": [],
              "advisor_gefen_current_same": False, "advisor_pending_types": ["gefen"]}
    row = _round_status(school)
    assert row["status"] == "advisor_pending" and row["needs_request"] is False
    assert row["advisor_pending_parts"] == ["gefen"]
    # Once an advisor is set it is an ordinary school again.
    row = _round_status({**school, "advisor_gefen": ["g"]})
    assert row["status"] == "untouched" and row["needs_request"] is True


# --- the daily alert ---

ORG, OTHER = "org-1", "org-2"
OWNER, MANAGER, ADVISOR, STRANGER = "u-owner", "u-manager", "u-adv", "u-x"
SUNDAY_8 = datetime(2026, 11, 22, 8, 2, tzinfo=IL)  # the first tick of the hour


class _Q:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.op, self.payload, self.opts = db, table, [], "select", None, {}

    def select(self, *_a, **_k):
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def gte(self, col, val):
        self.filters.append(lambda r: r.get(col) is not None and r.get(col) >= val)
        return self

    def in_(self, col, vals):
        vals = set(vals)
        self.filters.append(lambda r: r.get(col) in vals)
        return self

    def is_(self, col, val):
        self.filters.append(lambda r: r.get(col) is None)
        return self

    def limit(self, *_a):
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
            if self.table == "notifications" and self.db.fail_insert:
                raise RuntimeError("insert failed")
            out = []
            for r in (self.payload if isinstance(self.payload, list) else [self.payload]):
                if self.op == "upsert" and any(all(x.get(k) == r.get(k) for k in self.opts["keys"]) for x in rows):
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


class AlertDb:
    def __init__(self, pending=True):
        self.fail_insert = False
        self.tables = {
            "organizations": [{"id": ORG}, {"id": OTHER}],
            "profiles": [
                {"id": OWNER, "org_id": ORG, "role": "owner"}, {"id": MANAGER, "org_id": ORG, "role": "manager"},
                {"id": ADVISOR, "org_id": ORG, "role": "advisor"}, {"id": STRANGER, "org_id": OTHER, "role": "owner"},
            ],
            "schools": [
                {"id": "s1", "org_id": ORG, "name": "ב", "status": "active", "client_type": "school",
                 "advisor_pending_types": ["gefen"] if pending else None},
                {"id": "s2", "org_id": ORG, "name": "א", "status": "active", "client_type": "school"},
                {"id": "s3", "org_id": ORG, "name": "מאגר", "status": "directory", "client_type": "school",
                 "advisor_pending_types": ["gefen"]},
            ],
            "school_year_admin_data": [
                {"school_id": "s1", "academic_year": YEAR, "client_status": "active", "service_type": "gefen"},
                {"school_id": "s2", "academic_year": YEAR, "client_status": "active", "service_type": "gefen"},
                {"school_id": "s3", "academic_year": YEAR, "client_status": "active", "service_type": "gefen"},
            ],
            "school_advisors_gefen": [{"school_id": "s2", "advisor_id": "a"}] + ([] if pending else [{"school_id": "s1", "advisor_id": "a"}]),
            "school_advisors_current": [], "school_advisors_district": [],
            "notifications": [], apa.ALERTS_TABLE: [],
        }

    def table(self, name):
        return _Q(self, name)

    def notes(self, user):
        return [n for n in self.tables["notifications"] if n["recipient_id"] == user and n["type"] == apa.NOTIFICATION_TYPE]


def test_list_has_only_active_clients_missing_an_advisor():
    rows = apa.schools_without_advisor(AlertDb(), ORG)
    assert [(r["school_id"], r["pending"], r["missing"]) for r in rows] == [("s1", ["gefen"], [])]


def test_unmarked_missing_advisor_is_listed_too():
    db = AlertDb(pending=False)
    db.tables["school_advisors_gefen"] = []
    rows = apa.schools_without_advisor(db, ORG)
    assert {(r["school_id"], tuple(r["missing"])) for r in rows} == {("s1", ("gefen",)), ("s2", ("gefen",))}


def test_daily_alert_to_owners_and_managers_once():
    db = AlertDb()
    first = apa.run_advisor_pending_alerts(db, SUNDAY_8)
    assert first["sent"] == 2
    assert len(db.notes(OWNER)) == 1 and len(db.notes(MANAGER)) == 1
    assert db.notes(ADVISOR) == [] and db.notes(STRANGER) == []
    apa.run_advisor_pending_alerts(db, SUNDAY_8.replace(minute=7))  # the hour's second tick
    assert len(db.notes(OWNER)) == 1
    assert apa.popup_due(db, ORG, OWNER, SUNDAY_8)
    apa.mark_popup_shown(db, ORG, OWNER)
    assert not apa.popup_due(db, ORG, OWNER, SUNDAY_8)


def test_no_alert_when_the_list_is_empty():
    db = AlertDb(pending=False)
    assert apa.run_advisor_pending_alerts(db, SUNDAY_8)["sent"] == 0
    assert db.tables["notifications"] == [] and db.tables[apa.ALERTS_TABLE] == []


def test_only_sunday_to_thursday_from_eight():
    assert apa.run_advisor_pending_alerts(AlertDb(), SUNDAY_8.replace(hour=7))["sent"] == 0
    friday = datetime(2026, 11, 27, 9, 0, tzinfo=IL)
    assert apa.run_advisor_pending_alerts(AlertDb(), friday)["sent"] == 0
    # A tick missed at 08:00 is caught up later the same day.
    assert apa.run_advisor_pending_alerts(AlertDb(), SUNDAY_8.replace(hour=13))["sent"] == 2


def test_mid_hour_ticks_do_nothing():
    db = AlertDb()
    calls = []
    real_table = db.table
    db.table = lambda name: calls.append(name) or real_table(name)
    assert apa.run_advisor_pending_alerts(db, SUNDAY_8.replace(minute=25)) == {"orgs": 0, "sent": 0, "cleared": 0, "failed_orgs": 0}
    assert calls == []  # not even the org list


def test_next_day_replaces_the_old_alert():
    db = AlertDb()
    apa.run_advisor_pending_alerts(db, SUNDAY_8)
    apa.run_advisor_pending_alerts(db, datetime(2026, 11, 23, 8, 5, tzinfo=IL))
    notes = db.notes(OWNER)
    assert len(notes) == 2 and sum(1 for n in notes if n["read_at"] is None) == 1


def test_cleared_when_the_list_empties():
    db = AlertDb()
    apa.run_advisor_pending_alerts(db, SUNDAY_8)
    db.tables["school_advisors_gefen"].append({"school_id": "s1", "advisor_id": "a"})
    apa.run_advisor_pending_alerts(db, SUNDAY_8.replace(hour=9))
    assert all(n["read_at"] for n in db.notes(OWNER) + db.notes(MANAGER))
    assert not apa.popup_due(db, ORG, OWNER, SUNDAY_8)


def test_failed_notification_releases_the_claim():
    db = AlertDb()
    db.fail_insert = True
    assert apa.run_advisor_pending_alerts(db, SUNDAY_8)["failed_orgs"] == 1
    assert db.tables[apa.ALERTS_TABLE] == []
    db.fail_insert = False
    assert apa.run_advisor_pending_alerts(db, SUNDAY_8.replace(minute=7))["sent"] == 2
