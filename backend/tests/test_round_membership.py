"""A school whose details stop answering its round's filter leaves the round by itself, its creators
are told, and it can be put back exactly as it was (round_membership). Fully offline."""
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import round_membership as rm  # noqa: E402
import school_activity  # noqa: E402

ACTIVE = {"type": "field", "field": "client_status", "op": "eq", "value": "active"}
NOT_BINYAMIN = {"type": "field", "field": "authority", "op": "ne", "value": "בנימין"}
CRITERIA = {"groups": [{"conditions": [ACTIVE, NOT_BINYAMIN]}]}
ROUND = {"id": "r1", "org_id": "o", "name": "דצמבר", "academic_year": "y", "status": "active", "start_date": "2099-12-01",
         "end_date": "2099-12-31", "school_ids": ["s1", "s2"], "excluded_school_ids": [], "physical_school_ids": ["s1"],
         "physical_visitors": {"s1": ["a"]}, "part_exclusions": {"s1": ["gefen"]}, "school_plan": {"s1": {"gefen": {"planned_in": 2}}},
         "advisor_choices": {}, "criteria": CRITERIA, "created_by": "owner", "auto_removed": None}


def school(sid, **over):
    return {"id": sid, "name": f"בית {sid}", "symbol": sid, "authority": "חיפה", **over}


def fields(reasons):
    return None if reasons is None else [(r["field"], r["value"]) for r in reasons]


def test_only_details_of_the_filter_count():
    s = school("s1")
    assert rm.mismatch_reasons(CRITERIA, s, {"client_status": "active"}) is None
    assert fields(rm.mismatch_reasons(CRITERIA, s, {"client_status": "inactive"})) == [("client_status", "לא פעיל")]
    assert fields(rm.mismatch_reasons(CRITERIA, {**s, "authority": "בנימין"}, {"client_status": "active"})) == [("authority", "בנימין")]
    # Progress of the round itself is never a reason to leave it.
    progress = {"groups": [{"conditions": [
        ACTIVE, {"type": "meeting", "negate": True, "meeting_service_type": "gefen"}, {"type": "goal", "goal_key": "x", "value": "yes"},
        {"type": "field", "field": "meetings_completed", "op": "lt", "value": 1}]}]}
    assert rm.mismatch_reasons(progress, {**s, "meetings_completed": 9}, {"client_status": "active"}) is None
    # "או": answering one group is enough; otherwise the closest group explains.
    either = {"groups": [{"conditions": [ACTIVE, NOT_BINYAMIN]}, {"conditions": [{**ACTIVE, "value": "in_progress"}]}]}
    assert rm.mismatch_reasons(either, {**s, "authority": "בנימין"}, {"client_status": "in_progress"}) is None
    assert rm.mismatch_reasons(None, s, {}) is None and rm.mismatch_reasons({"groups": []}, s, {}) is None


class Store:
    def __init__(self, rnd, tasks=()):
        self.tables = {"meeting_rounds": [dict(rnd)], "org_tasks": [dict(t) for t in tasks], "notifications": [],
                       "profiles": [{"id": "owner", "org_id": "o", "role": "owner"}, {"id": "mgr", "org_id": "o", "role": "manager"},
                                    {"id": "adv", "org_id": "o", "role": "advisor"}],
                       "school_activity": []}

    def table(self, name):
        return Query(self.tables.setdefault(name, []))

    @property
    def rnd(self):
        return self.tables["meeting_rounds"][0]


class Query:
    def __init__(self, rows):
        self.rows, self.tests, self.op, self.payload = rows, [], "select", None

    def select(self, *_a):
        return self

    def eq(self, k, v):
        self.tests.append(lambda r: r.get(k) == v)
        return self

    def in_(self, k, vs):
        self.tests.append(lambda r: r.get(k) in vs)
        return self

    def is_(self, k, _v):
        self.tests.append(lambda r: r.get(k) is None)
        return self

    def gte(self, k, v):
        self.tests.append(lambda r: (r.get(k) or "") >= v)
        return self

    def update(self, p):
        self.op, self.payload = "update", p
        return self

    def insert(self, p):
        self.op, self.payload = "insert", p
        return self

    def execute(self):
        if self.op == "insert":
            new = self.payload if isinstance(self.payload, list) else [self.payload]
            for n in new:
                self.rows.append({"id": f"n{len(self.rows)}", **n})
            return type("R", (), {"data": new})
        hit = [r for r in self.rows if all(t(r) for t in self.tests)]
        if self.op == "update":
            for r in hit:
                r.update(self.payload)
        return type("R", (), {"data": [dict(r) for r in hit]})


TASKS = [{"id": "t", "round_id": "r1", "name": "משימה", "status": "active", "created_by": "mgr", "matched_school_ids": ["s1", "s2"],
          "round_exceptions": {"s1": {"school": True}}}]


@pytest.fixture
def world(monkeypatch):
    def make(rnd=ROUND, tasks=TASKS, **statuses):
        store = Store(rnd, tasks)
        state = {"s1": {"client_status": "active"}, "s2": {"client_status": "active"}, **statuses}
        reads = []

        def fetch(_org, _year, only_school_ids=None):
            reads.append(list(only_school_ids))
            return [school(s) for s in state if s in only_school_ids], [], {s: dict(v) for s, v in state.items()}, {}, {}
        monkeypatch.setattr(rm.task_logic, "_fetch_schools_and_meetings", fetch)
        monkeypatch.setattr(rm, "get_admin_client", lambda: store)
        monkeypatch.setattr(rm.booking_lock, "booking_locks", lambda *_a: nullcontext())
        monkeypatch.setattr(rm.time, "sleep", lambda _s: None)
        store.state, store.reads = state, reads
        return store
    return make


def test_leaves_is_told_and_put_back_exactly_as_it_was(world):
    w = world(s1={"client_status": "inactive"})
    assert rm.check_round(w, w.rnd)
    r = w.rnd
    assert r["school_ids"] == ["s2"] and r["physical_school_ids"] == [] and r["physical_visitors"] == {}
    assert r["part_exclusions"] == {} and r["school_plan"] == {}
    entry = r["auto_removed"]["s1"]
    assert entry["state"] == "removed" and fields(entry["reasons"]) == [("client_status", "לא פעיל")]
    # The round's and the task's creators, once each; the "keep in the task" of an earlier leaving is over.
    assert sorted(n["recipient_id"] for n in w.tables["notifications"]) == ["mgr", "owner"]
    assert "סטטוס לקוח: לא פעיל" in w.tables["notifications"][0]["data"]["text"]
    ex = w.tables["org_tasks"][0]["round_exceptions"]["s1"]
    assert ex["school"] is False and ex["aligned"] == ["t|school|s1"]
    # Nothing new → nothing more is written or sent.
    assert not rm.check_round(w, w.rnd) and len(w.tables["notifications"]) == 2

    rm.decide(w, w.rnd, ["s1"], True, "mgr")
    back = w.rnd
    assert sorted(back["school_ids"]) == ["s1", "s2"]
    for col in ("physical_school_ids", "physical_visitors", "part_exclusions", "school_plan"):
        assert back[col] == ROUND[col]
    assert all(n["read_at"] for n in w.tables["notifications"])
    # Put back on purpose: it stays although it still doesn't answer the filter…
    assert not rm.check_round(w, w.rnd)
    # …until another detail changes too.
    w.state["s1"] = {"client_status": "inactive"}
    other = {"groups": [{"conditions": [ACTIVE, {**ACTIVE, "field": "service_type", "value": "gefen"}]}]}
    w.rnd["criteria"] = other
    assert rm.check_round(w, w.rnd) and w.rnd["auto_removed"]["s1"]["state"] == "removed"


def test_confirmed_stays_out(world):
    w = world(s1={"client_status": "former"})
    rm.check_round(w, w.rnd)
    rm.decide(w, w.rnd, ["s1"], False, "owner")
    assert w.rnd["school_ids"] == ["s2"] and w.rnd["auto_removed"]["s1"]["state"] == "confirmed"
    assert rm.undecided(w.rnd) == [] and all(n["read_at"] for n in w.tables["notifications"])
    # The manager can still change their mind.
    rm.decide(w, w.rnd, ["s1"], True, "owner")
    assert "s1" in w.rnd["school_ids"]


@pytest.mark.parametrize("decide", [None, False])
def test_a_wrong_edit_undone_returns_it(world, decide):
    w = world(s1={"client_status": "inactive"})
    rm.check_round(w, w.rnd)
    if decide is not None:
        rm.decide(w, w.rnd, ["s1"], decide, "owner")
    w.state["s1"] = {"client_status": "active"}
    assert rm.check_round(w, w.rnd)
    assert sorted(w.rnd["school_ids"]) == ["s1", "s2"] and w.rnd["physical_visitors"] == {"s1": ["a"]}
    assert w.rnd["auto_removed"] is None
    assert [n["type"] for n in w.tables["notifications"]].count("round_school_returned") == 2
    assert all(n.get("read_at") for n in w.tables["notifications"] if n["type"] == rm.NOTIFICATION_TYPE)


def test_kept_school_that_answers_again_is_asked_about_next_time(world):
    w = world(s1={"client_status": "inactive"})
    rm.check_round(w, w.rnd)
    rm.decide(w, w.rnd, ["s1"], True, "owner")
    w.state["s1"] = {"client_status": "active"}
    rm.check_round(w, w.rnd)
    assert w.rnd["auto_removed"] is None and "s1" in w.rnd["school_ids"]
    w.state["s1"] = {"client_status": "inactive"}
    assert rm.check_round(w, w.rnd) and w.rnd["school_ids"] == ["s2"]


def test_a_save_caught_half_way_never_moves_a_school(world, monkeypatch):
    w = world(s1={"client_status": None})
    first = rm.task_logic._fetch_schools_and_meetings

    def settles(*a, **k):
        out = first(*a, **k)
        w.state["s1"] = {"client_status": "active"}
        return out
    monkeypatch.setattr(rm.task_logic, "_fetch_schools_and_meetings", settles)
    assert not rm.check_round(w, w.rnd)
    assert w.rnd["school_ids"] == ["s1", "s2"] and w.tables["notifications"] == []


@pytest.mark.parametrize("over", [{"status": "closed"}, {"end_date": "2020-01-01", "start_date": "2020-01-01"}])
def test_a_round_that_is_over_is_left_alone(world, over):
    w = world({**ROUND, **over}, s1={"client_status": "inactive"})
    assert not rm.check_round(w, w.rnd) and w.reads == []


def test_excluded_school_is_not_asked_about(world):
    w = world({**ROUND, "excluded_school_ids": ["s1"]}, s1={"client_status": "inactive"})
    assert not rm.check_round(w, w.rnd)


def test_hand_picked_round(world):
    w = world({**ROUND, "criteria": None, "created_at": "2099-01-01"}, s1={"client_status": "inactive"}, s2={"client_status": "inactive"})
    # Picked although not active: no change since the round was made.
    assert not rm.check_round(w, w.rnd)
    w.tables["school_activity"].append({"school_id": "s1", "created_at": "2099-02-01", "changes": {"client_status": {"from": "active", "to": "inactive"}}})
    assert rm.check_round(w, w.rnd) and w.rnd["school_ids"] == ["s2"]


def test_creators_who_left_fall_back_to_the_staff(world):
    w = world({**ROUND, "created_by": "gone"}, [{**TASKS[0], "created_by": "adv"}], s1={"client_status": "inactive"})
    rm.check_round(w, w.rnd)
    assert sorted(n["recipient_id"] for n in w.tables["notifications"]) == ["mgr", "owner"]


def test_manual_list_changes():
    rnd = {**ROUND, "auto_removed": {"s1": {"state": "confirmed"}, "s2": {"state": "kept"}}}
    assert rm.entries_after_manual_change(rnd, ["s2"], False) == rnd["auto_removed"]
    assert rm.entries_after_manual_change(rnd, ["s1"], False) is None  # added by hand / taken out by hand
    assert rm.entries_after_manual_change(rnd, ["s1", "s2"], True) is None


def test_a_saved_detail_schedules_one_check(monkeypatch):
    asked = []
    monkeypatch.setattr(rm, "schedule_check", asked.append)
    monkeypatch.setattr(school_activity, "change_listeners", [rm.on_school_changed])
    db = Store(ROUND)
    args = {"school_id": "s1", "org_id": "o", "actor_id": "u", "source": "school_card", "action": "updated"}
    school_activity.log_school_activity(db, **args, before={"authority": "א"}, after={"authority": "ב"})
    assert asked == ["o"]
    school_activity.log_school_activity(db, **args, before={"authority": "א"}, after={"authority": "א"})  # no real change
    school_activity.log_school_activity(db, **{**args, "action": "deleted"})
    assert asked == ["o"]
    monkeypatch.setattr(school_activity, "change_listeners", [lambda _e: 1 / 0])
    school_activity.log_school_activity(db, **args, before={"authority": "א"}, after={"authority": "ג"})  # never raises
