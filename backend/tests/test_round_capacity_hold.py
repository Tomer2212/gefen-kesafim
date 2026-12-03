"""3ב-2א: new request emails wait while their advisor is short of time that month in the round
("שעות ליועצים", round_capacity_daily.short_keys / blocked_range). Fully offline."""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import round_capacity_daily as rcd  # noqa: E402
from routers import tasks_router  # noqa: E402


def snapshot(*rows):
    """(advisor, month, kind, status) rows."""
    advisors = {}
    for aid, m, k, st in rows:
        advisors.setdefault(aid, []).append({"month": m, "kind": k, "demand_min": 600, "other_demand_min": 0,
                                             "supply_min": 300 if st == "short" else 900, "status": st})
    return {"months": [], "advisors": [{"id": a, "name": a, "rows": r} for a, r in advisors.items()]}


def rng(advisors, month, kind="remote", key="r1"):
    return {"key": key, "advisor_ids": advisors, "round_month": month, "meeting_type": kind,
            "start_date": f"2026-{month}-01" if month == "12" else f"2027-{month}-01", "end_date": f"2026-{month}-28" if month == "12" else f"2027-{month}-28",
            "meeting_service_type": "gefen", "stage_scope": None, "label": "פגישת גפן"}


# --- the rule ---

def test_short_keys_skip_unknown_ok_and_allowed_lines():
    rnd = {"capacity_snapshot": snapshot(("a1", "12", "remote", "short"), ("a1", "01", "remote", "unknown"),
                                         ("a2", "12", "remote", "ok"), ("a3", "12", "physical", "short")),
           "capacity_overrides": {"a3|12|physical": {"by": "m"}}}
    assert rcd.short_keys(rnd) == {"a1|12|remote"}
    assert rcd.short_keys({"capacity_snapshot": None}) == set() and rcd.short_keys(None) == set()


def test_a_request_is_held_only_in_its_month_and_kind():
    short = {"a1|12|remote"}
    assert rcd.blocked_range(rng(["a1"], "12"), short) == ["a1"]
    assert rcd.blocked_range(rng(["a1"], "01"), short) == []
    assert rcd.blocked_range(rng(["a1"], "12", "physical"), short) == []
    assert rcd.blocked_range(rng(["a2"], "12"), short) == []
    # A request with no round month (not a round-plan request) is never held.
    assert rcd.blocked_range({**rng(["a1"], "12"), "round_month": None}, short) == []


def test_pre_check_lists_the_schools_planned_meetings_of_a_short_advisor():
    rnd = {"school_plan": {"s1": {"gefen": {"months": {"12": 1, "01": 1}, "physical": ["01"]},
                                  "current": {"months": {"12": 1}}}}}
    short = {"a1|12|remote", "a1|01|remote"}
    out = rcd.school_short_lines(rnd, "s1", {"gefen": ["a1"], "current": ["a2"]}, short)
    # January is in person for this school — its remote shortage doesn't concern it.
    assert out == [{"advisor_id": "a1", "month": "12", "kind": "remote"}]
    assert rcd.school_short_lines(rnd, "s1", {"gefen": ["a2"]}, short) == []
    # a1 books its own גפן meetings in this round — no request of it waits.
    assert rcd.school_short_lines({**rnd, "advisor_exclusions": {"a1": ["gefen"]}}, "s1", {"gefen": ["a1"]}, short) == []


# --- the send path ---

class _Db:
    """Serves `schools`, records message inserts and skip-note upserts; other tables are empty."""
    def __init__(self, schools):
        self.schools, self.inserted, self.notes, self._table = schools, [], [], None

    def table(self, name):
        self._table = name
        return self

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def insert(self, rows):
        self.inserted.extend(rows)
        return self

    def upsert(self, row, **_k):
        if self._table == "org_task_school_notes":
            self.notes.append(row)
        return self

    def execute(self):
        return type("R", (), {"data": self.schools if self._table == "schools" else []})()


SCHOOL = {"id": "s1", "name": "אלון", "stage": "yesodi", "principal_name": "מ", "principal_email": "m@example.com",
          "principal_phone": "1"}


def run_queue(monkeypatch, ranges, short_rows, mode="wait"):
    rnd = {"id": "R", "capacity_snapshot": snapshot(*short_rows), "capacity_overrides": {}}
    minted = []
    monkeypatch.setattr(tasks_router.meeting_rounds, "load_context", lambda *a: {"round": rnd})
    monkeypatch.setattr(tasks_router.meeting_rounds, "is_round_closed", lambda *a: False)
    monkeypatch.setattr(tasks_router.meeting_rounds, "is_out_of_round", lambda *a: False)
    monkeypatch.setattr(tasks_router, "_booked_meetings_for_send", lambda *a: ({}, {}, {}, {}))
    monkeypatch.setattr(tasks_router, "_still_missing_conditions", lambda conds, *a: conds)
    monkeypatch.setattr(tasks_router, "_build_meeting_ranges", lambda *a: [dict(r) for r in ranges])
    monkeypatch.setattr(tasks_router, "_mint_meeting_booking_link",
                        lambda db, org, sid, rs, tid: minted.append([r["key"] for r in rs]) or ("https://link", "tok"))
    monkeypatch.setattr(tasks_router, "resolve_inherited_year_admin", lambda *a: {})
    monkeypatch.setattr(tasks_router, "_fetch_school_notes_map", lambda *a: {})
    monkeypatch.setattr(tasks_router.task_logic, "opted_out_recipients", lambda *a: {})
    c = {"type": "meeting", "meeting_service_type": "gefen", "advisor_mode": "manual", "advisor_ids": ["a1"],
         "date_segments": [{"date_from": "2026-12-01", "date_to": "2027-01-31"}], "participant_roles": ["principal"],
         "meeting_type": "remote"}
    task = {"id": "t", "org_id": "org", "round_id": "R", "is_meeting_task": True,
            "success_criteria": {"groups": [{"conditions": [c]}]},
            "message_config": {"recipient_role": "principal", "channel": "email_outlook", "subject": "s",
                               "body_template": "{meetings_list} {booking_link}"}}
    db = _Db([SCHOOL])
    held = []
    missing, _ = tasks_router._queue_messages_for_schools(db, task, "org", ["s1"], capacity_mode=mode, capacity_held=held)
    return db, held, minted, missing


def test_a_school_whose_advisor_is_short_gets_nothing_and_is_marked(monkeypatch):
    db, held, minted, missing = run_queue(monkeypatch, [rng(["a1"], "12")], [("a1", "12", "remote", "short")])
    assert minted == [] and db.inserted == [] and missing == []
    assert held[0]["school_id"] == "s1" and held[0]["months"] == ["12"] and not held[0]["partial"]
    assert db.notes == [{"task_id": "t", "school_id": "s1", "skip_reason": "capacity_short"}]


def test_a_mixed_school_waits_by_default_and_gets_the_rest_with_send_rest(monkeypatch):
    ranges = [rng(["a1"], "12", key="dec"), rng(["a1"], "01", key="jan")]
    short = [("a1", "12", "remote", "short")]
    db, held, minted, _ = run_queue(monkeypatch, ranges, short)
    assert minted == [] and held[0]["partial"] and not held[0]["sent_rest"]

    db, held, minted, _ = run_queue(monkeypatch, ranges, short, mode="send_rest")
    assert minted == [["jan"]] and held[0]["sent_rest"] and db.notes == [] and len(db.inserted) == 1


def test_nothing_is_held_without_a_shortage(monkeypatch):
    db, held, minted, _ = run_queue(monkeypatch, [rng(["a1"], "12")], [("a1", "12", "remote", "unknown")])
    assert held == [] and minted == [["r1"]] and len(db.inserted) == 1


def test_a_queued_message_is_held_when_its_link_asks_a_short_advisor():
    class Db(_Db):
        def execute(self):
            if self._table == "meeting_rounds":
                return type("R", (), {"data": [{"id": "R", "capacity_snapshot": snapshot(("a1", "12", "remote", "short")),
                                                "capacity_overrides": {}}]})()
            if self._table == "meeting_booking_tokens":
                return type("R", (), {"data": [{"date_ranges": [rng(["a1"], "12", key="dec"), rng(["a1"], "01", key="jan")],
                                                "booked_ranges": booked}]})()
            return super().execute()

    booked = []
    assert tasks_router._held_for_capacity(Db([]), "R", "org", "tok")
    booked = ["dec"]  # the December meeting was already booked — nothing waits
    assert not tasks_router._held_for_capacity(Db([]), "R", "org", "tok")


def test_the_pre_check_note_never_blocks_creating_the_task():
    entry = {"coordinator": None, "participants": None, "meeting_defaults": [], "advisor_access": [],
             "capacity_short": [{"advisor_id": "a1", "month": "12", "kind": "remote"}]}
    assert not tasks_router._has_blocking_meeting_problem(entry)


def test_an_allowed_shortage_is_forgotten_once_it_is_over():
    over = {"a1|12|remote": {"by": "m"}, "a1|01|remote": {"by": "m"}, "a2|12|remote": {"by": "m"}}
    now = rcd.lines(snapshot(("a1", "12", "remote", "short"), ("a1", "01", "remote", "ok"), ("a2", "12", "remote", "unknown")))
    assert set(rcd.kept_overrides(over, now)) == {"a1|12|remote", "a2|12|remote"}

