"""The round's settings always rule its tasks (round_requests). Fully offline."""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_rounds  # noqa: E402
import round_conflicts as rc  # noqa: E402
import round_requests as rr  # noqa: E402
from routers import rounds_router  # noqa: E402

ROUND = {"id": "r1", "org_id": "o", "academic_year": 'תשפ"ז', "status": "active", "start_date": "2099-12-01", "end_date": "2099-12-31",
         "school_ids": ["s1"], "requirement": {"meeting_service_type": "gefen", "stage_scope": "separate"}}
SCHOOL = {"id": "s1", "name": "אלון", "stage": "sheshshnati", "advisor_gefen": ["g"], "advisor_current": [], "advisor_district": []}


def req(**over):
    return {**ROUND, "requirement": {**ROUND["requirement"], **over}}


def rng(key, scope=None, kind="remote", **over):
    return {"key": key, "service_type": "gefen", "stage_scope": scope, "meeting_type": kind, "advisor_ids": ["g"], "label": key,
            "start_date": "2099-12-01", "end_date": "2099-12-31", **over}


def cond(scope):
    return {"groups": [{"conditions": [{"type": "meeting", "meeting_service_type": "gefen", "stage_scope": scope}]}]}


def data(ranges, school=SCHOOL, booked=(), meetings=(), scope="separate", **task):
    return {"tasks": [{"id": "t", "name": "משימה", "status": "active", "is_meeting_task": True, "matched_school_ids": ["s1"],
                       "success_criteria": cond(scope), **task}],
            "links": [{"id": "k", "task_id": "t", "school_id": "s1", "date_ranges": ranges, "booked_ranges": list(booked)}],
            "schools": {"s1": school}, "meetings": {"s1": list(meetings)}, "year": {"s1": {"service_type": "gefen"}},
            "requests": {}, "tokens": {}, "token_ids": {"k"}, "now": "2099-11-01T00:00:00+00:00", "round": ROUND}


def removed(before, after, d):
    return sorted((x["key"], x["why"]) for s in rr.stale_requests(before, after, d) for x in s["ranges"])


def test_every_round_setting_says_how_it_reaches_the_tasks():
    assert set(rounds_router.RoundPatchIn.model_fields) == set(rr.ROUND_SETTINGS)


def test_divisions():
    split = [rng("a", "tichon"), rng("b", "chativa")]
    assert removed(ROUND, req(stage_scope="tichon"), data(split)) == [("b", "not_needed")]
    assert removed(ROUND, req(stage_scope="both"), data(split)) == [("a", "division"), ("b", "division")]
    assert removed(req(stage_scope="both"), req(stage_scope="tichon"), data([rng("a", "both")])) == [("a", "division")]
    assert removed(req(stage_scope="tichon"), req(stage_scope="chativa"), data([rng("a", "tichon")])) == [("a", "not_needed")]
    assert removed(req(stage_scope="tichon"), req(stage_scope="separate"), data([rng("a", "tichon")])) == []
    # Only the customized school.
    assert removed(ROUND, req(stage_scope_by_school={"s1": "tichon"}), data(split)) == [("b", "not_needed")]
    assert removed(ROUND, req(stage_scope_by_school={"s2": "tichon"}), data(split)) == []
    # A booked request stays.
    assert removed(ROUND, req(stage_scope="tichon"), data(split, booked=["b"])) == []


def test_a_booked_meeting_of_the_dropped_division_is_only_shown():
    m = {"id": "m1", "school_id": "s1", "meeting_date": "2099-12-05", "meeting_service_type": "gefen", "status": "scheduled",
         "stage_scope": "chativa", "booking_token_id": "k"}
    out = rr.stale_requests(ROUND, req(stage_scope="tichon"), data([rng("a", "tichon"), rng("b", "chativa")], booked=["b"], meetings=[m]))
    assert [(s["ranges"], [x["id"] for x in s["meetings"]]) for s in out] == [([], ["m1"])]


def test_location():
    plain = {**SCHOOL, "stage": "yesodi"}
    physical = {**ROUND, "physical_school_ids": ["s1"]}
    assert removed(ROUND, physical, data([rng("a")], plain)) == [("a", "location")]
    assert removed(physical, ROUND, data([rng("a", kind="physical")], plain)) == [("a", "location")]
    assert removed(ROUND, physical, data([rng("a", kind="physical")], plain)) == []
    # Its advisor doesn't go out: still remote.
    assert removed(ROUND, {**physical, "field_exempt_advisor_ids": ["g"]}, data([rng("a")], plain)) == []


def test_fewer_meetings_in_a_plan_round():
    plain = {**SCHOOL, "stage": "yesodi"}
    plan = lambda n: {**ROUND, "requirement": {"meeting_service_type": "gefen"}, "plan_mode": "plan",
                      "school_plan": {"s1": {"gefen": {"planned_before": 0, "planned_in": n, "manual": True}}}}
    ranges = [rng("a", round_plan_request=True, end_date="2099-12-15"), rng("b", round_plan_request=True, start_date="2099-12-16")]
    assert len(removed(plan(2), plan(1), data(ranges, plain))) == 1
    assert removed(plan(2), plan(0), data(ranges, plain)) == [("a", "not_needed"), ("b", "not_needed")]
    assert removed(plan(1), plan(2), data(ranges[:1], plain)) == []


def test_the_window_lists_it_and_nothing_twice(monkeypatch):
    d = data([rng("a", "tichon"), rng("b", "chativa")])
    monkeypatch.setattr(rc, "load_task_data", lambda *_a: d)
    out = rc.new_conflicts(None, ROUND, req(stage_scope="tichon"))[0]
    assert [(c["kind"], c["school_name"], c["messages"]) for c in out] == [("requests", "אלון", ["b"])]
    assert rc.undecided(out, None) and rc.undecided(out, {out[0]["id"]: "keep"}) and not rc.undecided(out, {out[0]["id"]: "align"})
    assert rc.new_conflicts(None, ROUND, {**ROUND, "name": "x"})[0] == []
    other = rc.new_conflicts(None, ROUND, {**ROUND, "advisor_exclusions": {"g": ["all"]}})[0]
    assert "requests" not in [c["kind"] for c in other] or [c["kind"] for c in other].count("parts") == 0


class Db:
    def __init__(self, rows):
        self.rows, self.patch, self.mode = {r["id"]: r for r in rows}, None, None

    def table(self, _n):
        self.patch = None
        return self

    def select(self, *_a):
        return self

    def in_(self, *_a):
        return self

    def update(self, patch):
        self.patch = patch
        return self

    def eq(self, _c, v):
        self.target = v
        return self

    def execute(self):
        if self.patch is not None:
            self.rows[self.target] = {**self.rows[self.target], **self.patch}
        return type("R", (), {"data": [dict(r) for r in self.rows.values()]})


def test_drop_closes_an_empty_link_and_remembers_what_is_no_longer_asked():
    conflict = {"school_id": "s1", "ranges": [{"token_id": "k", "key": "b"}]}
    db = Db([{"id": "k", "date_ranges": [rng("a", "tichon"), rng("b", "chativa")], "booked_ranges": []}])
    rr.drop(db, [conflict], {"s1": SCHOOL})
    assert [r["key"] for r in db.rows["k"]["date_ranges"]] == ["a"] and db.rows["k"]["dropped_keys"] == [["gefen", "chativa"]]
    assert "closed_message" not in db.rows["k"]
    db = Db([{"id": "k", "date_ranges": [rng("b", "chativa")], "booked_ranges": []}])
    rr.drop(db, [conflict], {"s1": SCHOOL})
    assert db.rows["k"]["closed_message"] == rr.CLOSED_MESSAGE
    # Booked meanwhile → stays.
    db = Db([{"id": "k", "date_ranges": [rng("b", "chativa")], "booked_ranges": ["b"]}])
    rr.drop(db, [conflict], {"s1": SCHOOL})
    assert [r["key"] for r in db.rows["k"]["date_ranges"]] == ["b"]


def test_a_removed_request_is_shown_as_missing():
    msg = {"task_id": "t", "status": "sent", "booking_token_id": "k"}
    task = {"id": "t", "success_criteria": cond("both")}
    token = {"expires_at": "2100-01-01"}
    args = (req(stage_scope="both"), SCHOOL, [], {}, set(), {**msg, "by_task": [msg]})
    needed, asked = meeting_rounds._needed_and_asked(*args, {"k": token}, {"t": task}, "2099-11-01T00:00:00+00:00")
    assert needed == asked
    gone = {**token, "dropped_keys": [["gefen", "tichon"], ["gefen", "chativa"]]}
    assert meeting_rounds._needed_and_asked(*args, {"k": gone}, {"t": task}, "2099-11-01T00:00:00+00:00")[1] == set()


@pytest.mark.parametrize("mine,was,now,expected", [
    ("both", "both", "tichon", "tichon"), ("separate", "both", "tichon", "tichon"), ("tichon", "separate", "both", "tichon"),
    ("tichon", "tichon", "chativa", "chativa"), ("chativa", "separate", "tichon", "chativa"),
])
def test_task_follows_the_rounds_divisions(mine, was, now, expected):
    out = rr.follow_stage_scopes(req(stage_scope=was), req(stage_scope=now), cond(mine))
    assert (out or cond(mine))["groups"][0]["conditions"][0]["stage_scope"] == expected


def test_task_follows_one_customized_school():
    out = rr.follow_stage_scopes(req(stage_scope="both"), req(stage_scope="both", stage_scope_by_school={"s1": "tichon"}), cond("both"))
    assert out["groups"][0]["conditions"][0]["stage_scope_by_school"] == {"s1": "tichon"}
    assert rr.follow_stage_scopes(ROUND, ROUND, cond("both")) is None
