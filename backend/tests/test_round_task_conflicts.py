"""A round's tasks never go beyond it (round_conflicts). Fully offline."""
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_rounds  # noqa: E402
import round_conflicts as rc  # noqa: E402
from routers import rounds_router, tasks_router  # noqa: E402

ROUND = {"id": "r1", "org_id": "o", "academic_year": "y", "status": "active", "start_date": "2026-12-01", "end_date": "2026-12-31",
         "school_ids": ["s1", "s2"], "requirement": {"meeting_service_type": "by_service", "gefen_current_split": "separate"}}
USER = {"id": "u", "org_id": "o", "role": "manager"}


class Db:
    """Answers every query with `rows`; records updates."""
    def __init__(self, rows=None):
        self.rows, self.saved = rows or [ROUND], []

    def table(self, _n):
        return self

    def select(self, *_a):
        return self

    def eq(self, *_a):
        return self

    def update(self, patch):
        self.saved.append(patch)
        return self

    def execute(self):
        return type("R", (), {"data": [{**self.rows[0], **(self.saved[-1] if self.saved else {})}]})


def tree(**over):
    return {"groups": [{"conditions": [{
        "type": "meeting", "meeting_service_type": "by_service", "gefen_current_split": "separate", "stage_scope": "both",
        "date_segments": [{"date_from": "2026-12-01", "date_to": "2026-12-31"}], **over}]}]}


def kinds(rnd=ROUND, exclusions=None, **over):
    return [p["kind"] for p in rc.task_problems(rnd, tree(**over), exclusions)]


def test_a_task_may_narrow_but_not_exceed():
    assert kinds() == []
    assert kinds(date_segments=[{"date_from": "2026-12-03", "date_to": "2026-12-04"}], meeting_service_type="gefen") == []
    assert kinds(date_segments=[{"date_from": "2026-11-30", "date_to": "2026-12-04"}]) == ["dates"]
    gefen = {**ROUND, "requirement": {"meeting_service_type": "gefen", "stage_scope": "tichon"}}
    assert kinds(gefen, meeting_service_type="gefen", stage_scope="tichon") == []
    assert kinds(gefen, stage_scope="tichon") == ["type"]
    assert kinds(gefen, meeting_service_type="gefen") == ["stage"]
    both = {**ROUND, "requirement": {"meeting_service_type": "gefen_current"}}
    assert kinds(both, meeting_service_type="current") == [] and kinds(both, meeting_service_type="district") == ["type"]
    own = {**ROUND, "advisor_exclusions": {"a": ["gefen"]}}
    assert kinds(own) == ["exclusions"]
    assert kinds(own, {"a": ["all"], "b": ["all"]}) == []  # more than the round is allowed


def test_create_is_refused():
    beyond = tree(date_segments=[{"date_from": "2027-01-01", "date_to": "2027-01-02"}])
    with pytest.raises(HTTPException) as exc:
        tasks_router._require_inside_round(Db(), "o", "r1", beyond, {})
    assert exc.value.status_code == 422 and exc.value.detail["code"] == "outside_round"
    with pytest.raises(HTTPException):
        tasks_router._require_inside_round(Db([{**ROUND, "status": "closed"}]), "o", "r1", tree(), {})
    tasks_router._require_inside_round(Db(), "o", "r1", tree(), {})
    tasks_router._require_inside_round(None, "o", None, beyond, {})


def test_scheduled_task_beyond_its_round_is_held(monkeypatch):
    monkeypatch.setattr(tasks_router, "_hold_back_scheduled_task", lambda *_a, **_k: "held")
    monkeypatch.setattr(tasks_router, "_check_meeting_problems", lambda *_a, **_k: (_ for _ in ()).throw(LookupError("went on")))
    task = {"id": "t", "org_id": "o", "round_id": "r1", "is_meeting_task": True,
            "success_criteria": tree(date_segments=[{"date_from": "2027-01-01", "date_to": "2027-01-02"}])}
    assert tasks_router._try_activate_scheduled_task(Db(), task) == "held"
    for ok in ({**task, "round_exceptions": {"*": {"scheduled": True}}}, {**task, "success_criteria": tree()}):
        with pytest.raises(LookupError):
            tasks_router._try_activate_scheduled_task(Db(), ok)


def meeting(sid, service_type, day, mid):
    return {"id": mid, "school_id": sid, "meeting_date": day, "meeting_service_type": service_type, "status": "scheduled",
            "stage_scope": None, "meeting_type": "remote", "booking_token_id": None}


def school(sid):
    return {"id": sid, "name": sid, "symbol": sid, "stage": "yesodi", "advisor_gefen": ["g"], "advisor_current": ["c"],
            "advisor_district": [], "advisor_gefen_current_same": False}


def data(tasks=None, meetings=(), sent=("s1", "s2")):
    by: dict = {}
    for m in meetings:
        by.setdefault(m["school_id"], []).append(m)
    msg = {"task_id": "t", "status": "sent", "booking_token_id": "k"}
    return {"round": ROUND, "links": [], "tasks": tasks or [{"id": "t", "name": "משימה", "status": "active", "is_meeting_task": True,
                                "matched_school_ids": ["s1", "s2"], "success_criteria": tree()}],
            "schools": {s: school(s) for s in ("s1", "s2")}, "meetings": by,
            "year": {s: {"service_type": "gefen_current"} for s in ("s1", "s2")},
            "requests": {s: {**msg, "by_task": [msg]} for s in sent}, "tokens": {"k": {"expires_at": "2027-01-01"}},
            "token_ids": {"k"}, "now": "2026-11-25T00:00:00+00:00"}


@pytest.fixture
def check(monkeypatch):
    def run(change, d=None):
        monkeypatch.setattr(rc, "load_task_data", lambda *_a: d or data())
        return rc.new_conflicts(None, ROUND, {**ROUND, **change})[0]
    return run


def brief(conflicts):
    return sorted((c["kind"], c["school_id"], c["open_request"], len(c["meetings"])) for c in conflicts)


def test_every_kind(check):
    booked = data(meetings=[meeting("s1", "gefen", "2026-12-24", "m1"), meeting("s1", "current", "2026-12-03", "m2")])
    assert brief(check({"name": "x"}, booked)) == []
    assert brief(check({"school_ids": ["s1"]}, booked)) == [("school", "s2", True, 0)]
    assert brief(check({"excluded_school_ids": ["s1"]}, booked)) == [("school", "s1", False, 2)]
    assert brief(check({"end_date": "2026-12-20"}, booked)) == [("dates", "s1", False, 1), ("dates", "s2", True, 0)]
    assert brief(check({"requirement": {"meeting_service_type": "current"}}, booked)) == [("parts", "s1", False, 1), ("parts", "s2", True, 0)]
    assert brief(check({"part_exclusions": {"s2": ["current"]}}, booked)) == [("parts", "s2", True, 0)]
    assert brief(check({"advisor_exclusions": {"g": ["all"]}}, booked)) == [("parts", "s1", False, 1), ("parts", "s2", True, 0)]
    assert brief(check({"status": "closed"}, booked)) == [("closed", None, False, 0)]
    # A school with nothing asked or booked of the part isn't bothered about.
    assert brief(check({"part_exclusions": {"s2": ["current"]}}, data(sent=()))) == []
    # Widening the round is never a conflict.
    assert brief(check({"end_date": "2027-01-31", "school_ids": ["s1", "s2", "s3"]}, booked)) == []


def test_meeting_the_round_already_counts_is_not_an_open_request(check):
    # Booked through the task and moved to a date of the round the task never offered.
    narrow = {"id": "t", "name": "x", "status": "active", "is_meeting_task": True, "matched_school_ids": ["s1"],
              "success_criteria": tree(date_segments=[{"date_from": "2026-12-03", "date_to": "2026-12-03"}])}
    d = data([narrow], [meeting("s1", "gefen", "2026-12-24", "m1"), meeting("s1", "current", "2026-12-03", "m2")])
    assert [c["open_request"] for c in check({"school_ids": ["s2"]}, d)] == [False]


def test_scheduled_task_of_a_closed_round_is_asked_about(check):
    task = {"id": "t", "name": "x", "status": "scheduled", "is_meeting_task": True, "matched_school_ids": [], "success_criteria": tree()}
    assert [c["kind"] for c in check({"status": "closed"}, data([task]))] == ["closed"]
    closed = {**ROUND, "status": "closed"}
    assert rc.round_problems(closed, task) and not rc.round_problems(closed, {**task, "round_exceptions": {"*": {"closed": True}}})


def test_scheduled_task(check):
    task = {"id": "t", "name": "מתוזמנת", "status": "scheduled", "is_meeting_task": True, "matched_school_ids": [],
            "success_criteria": tree(), "advisor_exclusions": None}
    change = {"end_date": "2026-12-20", "advisor_exclusions": {"g": ["all"]}}
    assert [c["kind"] for c in check(change, data([task]))] == ["scheduled"]
    fitted = rc.fit_scheduled_task({**ROUND, **change}, task)
    assert rc.task_problems({**ROUND, **change}, fitted["success_criteria"], fitted["advisor_exclusions"]) == []
    assert task["success_criteria"] == tree()  # the original is untouched


@pytest.mark.parametrize("change,kind", [
    ({"school_ids": ["s1"]}, "school"), ({"end_date": "2026-12-20"}, "dates"),
    ({"requirement": {"meeting_service_type": "current"}}, "parts"), ({"status": "closed"}, "closed"),
])
@pytest.mark.parametrize("decision", ["align"])
def test_a_decision_settles_the_conflict(check, change, kind, decision):
    d = data()
    found = check(change, d)
    assert {c["kind"] for c in found} == {kind}
    after = {**ROUND, **change}
    members = set(meeting_rounds.round_school_ids(after))
    ex = rc.exceptions_after(d["tasks"][0], found, {c["id"]: decision for c in found}, "u", members)
    d["tasks"][0]["round_exceptions"] = ex
    assert rc.unresolved(after, d) == []
    assert all(e["by"] == "u" and e["at"] for e in ex.values())
    assert bool(rc.exception_list(d["tasks"], members)) == (decision == "keep")
    ctx = {"round": after, "members": members, "token_ids": set()}
    if kind == "school":
        assert meeting_rounds.is_out_of_round(ctx, d["tasks"][0], "s2") == (decision == "align")
    if kind == "closed":
        assert meeting_rounds.is_round_closed(ctx, d["tasks"][0]) == (decision == "align")


def test_school_that_returns_is_asked_about_again(check):
    task = data()["tasks"][0]
    task["round_exceptions"] = {"s2": {"aligned": ["t|school|s2"], "school": True}}
    assert rc.unresolved({**ROUND, "school_ids": ["s1"]}, data([task])) == []
    # It is back in the round (ROUND) and leaves again.
    assert [c["school_id"] for c in check({"school_ids": ["s1"]}, data([task]))] == ["s2"]


@pytest.mark.parametrize("decided", [{"closed": True}, {"aligned": ["t|closed|*"]}])
def test_a_round_closed_again_is_asked_about_again(check, decided):
    task = data()["tasks"][0]
    task["round_exceptions"] = {"*": decided}
    assert rc.unresolved({**ROUND, "status": "closed"}, data([task])) == []
    assert [c["kind"] for c in check({"status": "closed"}, data([task]))] == ["closed"]


def test_the_server_never_saves_undecided(monkeypatch):
    db = Db()
    monkeypatch.setattr(rounds_router.booking_lock, "booking_locks", lambda *_a: nullcontext())
    monkeypatch.setattr(rounds_router, "get_admin_client", lambda: db)
    monkeypatch.setattr(rounds_router, "_get_round", lambda *_a: ROUND)
    monkeypatch.setattr(rounds_router, "_refresh_round_tasks", lambda *_a: None)
    monkeypatch.setattr(rc, "with_names", lambda _d, _o, c: c)
    monkeypatch.setattr(rc, "load_task_data", lambda *_a: data())
    applied = []
    monkeypatch.setattr(rc, "apply_decisions", lambda *a: applied.append(a[4]))
    for bad in (None, {}, {"t|school|s2": "other"}):
        with pytest.raises(HTTPException) as exc:
            rounds_router._save_round(db, USER, ROUND, {"school_ids": ["s1"]}, bad)
        assert exc.value.status_code == 409 and exc.value.detail["code"] == "round_task_conflicts"
    assert db.saved == []
    rounds_router._save_round(db, USER, ROUND, {"school_ids": ["s1"]}, {"t|school|s2": "align"})
    assert db.saved == [{"school_ids": ["s1"]}] and applied == [{"t|school|s2": "align"}]
    # A conflict that appeared meanwhile is asked about too.
    with pytest.raises(HTTPException):
        rounds_router._save_round(db, USER, ROUND, {"school_ids": []}, {"t|school|s2": "align"})

    # A failed check never saves.
    def fail(*_a):
        raise RuntimeError("db")
    monkeypatch.setattr(rc, "load_task_data", fail)
    with pytest.raises(HTTPException) as exc:
        rounds_router._save_round(db, USER, ROUND, {"school_ids": ["s1"]}, {})
    assert exc.value.status_code == 503 and len(db.saved) == 1


# "התאמה אישית" of the round's six-year schools
CUSTOM = {**ROUND, "requirement": {**ROUND["requirement"], "stage_scope": "both", "stage_scope_by_school": {"s1": "tichon"}}}


def test_task_follows_the_rounds_division_choice_per_school():
    t = tree()
    rc.fit_stage_scopes(CUSTOM, t)
    cond = t["groups"][0]["conditions"][0]
    assert cond["stage_scope_by_school"] == {"s1": "tichon"}
    assert rc.task_problems(CUSTOM, t, None) == []
    # Its own choice beyond the round's is refused, and fixed only when a manager decided so.
    t = tree(stage_scope_by_school={"s1": "both"})
    rc.fit_stage_scopes(CUSTOM, t)
    assert [p["kind"] for p in rc.task_problems(CUSTOM, t, None)] == ["stage"]
    rc.fit_stage_scopes(CUSTOM, t, force=True)
    assert rc.task_problems(CUSTOM, t, None) == []
    # A task narrower than the round stays narrower.
    wide = {**ROUND, "requirement": {**ROUND["requirement"], "stage_scope": "both", "stage_scope_by_school": {"s1": "separate"}}}
    t = tree(stage_scope="tichon")
    rc.fit_stage_scopes(wide, t)
    assert "stage_scope_by_school" not in t["groups"][0]["conditions"][0]


def test_a_customized_school_is_done_after_its_own_division():
    school = {"id": "s1", "stage": "sheshshnati", "advisor_gefen": [], "advisor_current": [], "advisor_district": []}
    rnd = {**CUSTOM, "requirement": {**CUSTOM["requirement"], "meeting_service_type": "gefen"}}
    held = [{"id": "m1", "school_id": "s1", "meeting_date": "2026-12-05", "meeting_service_type": "gefen", "status": "scheduled", "stage_scope": "tichon"}]
    assert meeting_rounds.needed_keys(rnd, school, held, {}, set()) == set()
    assert meeting_rounds.needed_keys(rnd, {**school, "id": "s2"}, held, {}, set()) != set()
