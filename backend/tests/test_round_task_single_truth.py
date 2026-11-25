"""One truth for a round and its tasks (meeting_rounds.school_rule / needed_keys): December 2026,
school 415372 — a גפן meeting booked through the task's link and moved to a date of the round the
task never offered read as missing in the task, so the school was reminded. Fully offline."""
import itertools
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_rounds  # noqa: E402
import task_logic  # noqa: E402
from routers import meeting_booking_router as mbr  # noqa: E402
from routers import tasks_router  # noqa: E402

SCHOOL = {"id": "s1", "name": "א", "stage": "yesodi", "advisor_gefen": ["g"], "advisor_current": ["c"],
          "advisor_district": [], "advisor_gefen_current_same": False}
SIX = {**SCHOOL, "stage": "sheshshnati"}
YEAR = {"service_type": "gefen_current"}
ROUND = {"id": "r1", "org_id": "o", "academic_year": "תשפ\"ז", "start_date": "2026-12-01", "end_date": "2026-12-31",
         "school_ids": ["s1"], "status": "active",
         "requirement": {"meeting_service_type": "by_service", "gefen_current_split": "separate", "count_per_school": 1}}


def ctx(**over):
    rnd = {**ROUND, **over}
    return {"round": rnd, "token_ids": {"k"}, "members": set(meeting_rounds.round_school_ids(rnd))}


def cond(**over):
    return {"type": "meeting", "meeting_service_type": "by_service", "gefen_current_split": "separate", "meeting_type": "physical",
            "stage_scope": None, "explicit_stage_scope_only": True,
            "date_segments": [{"date_from": "2026-12-03", "date_to": "2026-12-03"}], **over}


def meeting(service_type="gefen", day="2026-12-24", mid="m1", **over):
    return {"id": mid, "school_id": "s1", "meeting_date": day, "meeting_service_type": service_type, "status": "scheduled",
            "stage_scope": None, "meeting_type": "remote", "booking_token_id": None, **over}


def progress(c, meetings=(), round_ctx=None, school=SCHOOL, year=YEAR, exceptions=None):
    task = {"id": "t", "round_id": "r1", "matched_school_ids": ["s1"], "success_criteria": {"groups": [{"conditions": [c]}]},
            "round_exceptions": exceptions}
    return task_logic.compute_task_progress("o", task, "y", ([school], list(meetings), {"s1": year}, {}, {}), {"k"},
                                            round_ctx or ctx())


def test_meeting_moved_to_another_date_of_the_round_counts():
    moved = [meeting("gefen", booking_token_id="k"), meeting("current", "2026-12-03", "m2", meeting_type="physical")]
    out = progress(cond(require_additional_meeting=True), moved)
    assert out["schools"][0]["done"] and (out["completed"], out["total"]) == (1, 1)
    assert out["action_progress"] == {"completed": 2, "required": 2, "pct": 100.0}
    # Nothing is asked of it by a reminder either.
    rule = meeting_rounds.school_rule(ctx(), {}, SCHOOL, moved, YEAR)
    plain = [meeting_rounds.apply_round_rule(rule, cond(meeting_service_type=t)) for t in ("gefen", "current")]
    assert tasks_router._still_missing_conditions(plain, SCHOOL, moved, {"k"}) == []


def test_only_the_part_the_round_still_needs_is_asked():
    held = [meeting("current", "2026-12-20")]
    out = progress(cond(), held)["schools"][0]
    assert not out["done"]
    assert (out["condition_results"][0]["actual_count"], out["condition_results"][0]["required_count"]) == (1, 2)
    rule = meeting_rounds.school_rule(ctx(), {}, SCHOOL, held, YEAR)
    plain = [meeting_rounds.apply_round_rule(rule, cond(meeting_service_type=t)) for t in ("gefen", "current")]
    assert [c["meeting_service_type"] for c in tasks_router._still_missing_conditions(plain, SCHOOL, held, set())] == ["gefen"]


def test_additional_meeting_in_a_round_of_two():
    two = ctx(requirement={"meeting_service_type": "gefen", "count_per_school": 2})
    c = cond(meeting_service_type="gefen", require_additional_meeting=True,
             date_segments=[{"date_from": "2026-12-01", "date_to": "2026-12-31"}], meeting_type=None)
    assert not progress(c, [meeting()], two)["schools"][0]["done"]  # the first never closes the request for another
    assert progress(c, [meeting(), meeting(mid="m2", day="2026-12-28")], two)["schools"][0]["done"]


@pytest.mark.parametrize("over", [
    {"part_exclusions": {"s1": ["gefen", "current"]}}, {"advisor_exclusions": {"g": ["all"], "c": ["all"]}},
])
def test_what_the_round_does_not_need_is_never_asked(over):
    assert progress(cond(), [], ctx(**over))["schools"][0]["done"]


def test_advisor_who_books_alone_in_the_round_only():
    assert progress(cond(), [meeting("current")], ctx(advisor_exclusions={"g": ["all"]}))["schools"][0]["done"]


def test_combined_task_in_a_separate_round_and_the_other_way():
    combined = cond(meeting_service_type="gefen_current")
    assert not progress(combined, [meeting("gefen")])["schools"][0]["done"]
    assert progress(combined, [meeting("gefen"), meeting("current", mid="m2")])["schools"][0]["done"]
    one = ctx(requirement={"meeting_service_type": "gefen_current", "count_per_school": 1})
    assert progress(cond(), [meeting("gefen_current")], one)["schools"][0]["done"]


def test_six_year_divisions():
    six = ctx(requirement={"meeting_service_type": "gefen", "count_per_school": 1, "stage_scope": "separate"})
    c = cond(meeting_service_type="gefen", stage_scope="separate")
    tichon = meeting(stage_scope="tichon")
    res = progress(c, [tichon], six, SIX)["schools"][0]
    assert not res["done"] and res["condition_results"][0]["actual_count"] == 1
    assert [r["condition_results"][0]["ok"] for r in res["stage_rows"]] == [True, False]
    rule = meeting_rounds.school_rule(six, {}, SIX, [tichon], YEAR)
    asked = tasks_router._still_missing_conditions([meeting_rounds.apply_round_rule(rule, c)], SIX, [tichon], set())
    assert asked[0]["skip_split_scopes"] == ["tichon"]
    assert progress(c, [tichon, meeting(mid="m2", stage_scope="chativa")], six, SIX)["schools"][0]["done"]


def test_meeting_marked_additional_never_counts_in_either():
    extra = meeting(request_resolutions=[{"token_id": "k", "service_type": "gefen", "decision": "additional", "stage_scope": None}])
    assert ("gefen", None) in meeting_rounds.needed_keys(ROUND, SCHOOL, [extra], YEAR, {"k"})
    assert not progress(cond(), [extra, meeting("current", mid="m2")])["schools"][0]["done"]


def test_plan_round_uses_the_schools_own_numbers():
    entry = {"planned_before": 0, "planned_in": 2, "offer": True, "manual": True}
    plan = ctx(plan_mode="plan", school_plan={"s1": {"gefen": entry, "current": {**entry, "planned_in": 0}}})
    assert meeting_rounds.needed_keys(plan["round"], SCHOOL, [meeting()], YEAR, set()) == {("gefen", None)}
    assert meeting_rounds.needed_keys(plan["round"], SCHOOL, [meeting(), meeting(mid="m2", day="2026-12-28")], YEAR, set()) == set()
    # No numbers yet / no service type: unknown, the task's own rule decides.
    assert meeting_rounds.needed_keys(ctx(plan_mode="plan", school_plan={})["round"], SCHOOL, [], YEAR, set()) is None
    assert meeting_rounds.needed_keys(ROUND, SCHOOL, [], {}, set()) is None


def test_school_out_of_the_round_and_back():
    out = progress(cond(), [], ctx(school_ids=[]))
    assert out["schools"][0]["out_of_round"] and out["schools"][0]["done"]
    assert (out["total"], out["completed"], out["action_progress"]) == (0, 0, None)
    assert progress(cond(), [], ctx(excluded_school_ids=["s1"]))["schools"][0]["out_of_round"]
    back = progress(cond(), [])
    assert not back["schools"][0]["out_of_round"] and not back["schools"][0]["done"] and back["total"] == 1
    kept = progress(cond(), [], ctx(school_ids=[]), exceptions={"s1": {"school": True}})
    assert not kept["schools"][0]["out_of_round"] and kept["schools"][0]["round_exception"] and kept["total"] == 1


def test_closed_round_keeps_the_tasks_progress():
    closed = ctx(status="closed")
    out = progress(cond(), [meeting("current")], closed)
    assert out["round_closed"] and not out["schools"][0]["out_of_round"] and (out["total"], out["completed"]) == (1, 0)
    assert not progress(cond(), [], closed, exceptions={"*": {"closed": True}})["round_closed"]


@pytest.mark.parametrize("status", ["archived", "active"])
@pytest.mark.parametrize("over", [{"status": "closed"}, {"school_ids": []}])
def test_closing_or_emptying_a_round_never_flips_its_tasks(status, over):
    saved = []

    class Db:
        def table(self, _n): return self
        def update(self, p): saved.append(p); return self
        def eq(self, *_a): return self
        def execute(self): return self
    meetings = [meeting(), meeting("current", mid="m2")] if status == "archived" else []
    task = {"id": "t", "round_id": "r1", "status": status, "matched_school_ids": ["s1"],
            "success_criteria": {"groups": [{"conditions": [cond()]}]}}
    task_logic.recompute_task_status_and_cache(Db(), "o", task, ([SCHOOL], meetings, {"s1": YEAR}, {}, {}), {"k"}, round_ctx=ctx(**over))
    assert saved[0]["status"] == status


def test_kept_part_follows_the_round_again_once_it_asks_for_it():
    ex = {"s1": {"parts": ["gefen"]}}
    moved = [meeting(), meeting("current", mid="m2")]
    assert progress(cond(), moved, exceptions=ex)["schools"][0]["done"]
    # While the round doesn't ask it, the task's own rule (its own dates) decides.
    off = ctx(part_exclusions={"s1": ["gefen"]})
    assert not progress(cond(), moved, off, exceptions=ex)["schools"][0]["done"]


def test_task_outside_a_round_is_unchanged():
    task = {"id": "t", "round_id": None, "matched_school_ids": ["s1"], "success_criteria": {"groups": [{"conditions": [cond()]}]}}
    out = task_logic.compute_task_progress("o", task, "y", ([SCHOOL], [meeting()], {"s1": YEAR}, {}, {}), set())
    assert not out["schools"][0]["done"]


def test_round_lookup_failure(monkeypatch):
    def fail(*_a):
        raise RuntimeError("db")
    monkeypatch.setattr(task_logic, "get_admin_client", lambda: None)
    monkeypatch.setattr(meeting_rounds, "load_context", fail)
    task = {"id": "t", "round_id": "r1", "matched_school_ids": ["s1"], "success_criteria": {"groups": [{"conditions": [cond()]}]}}
    data = ([SCHOOL], [meeting()], {"s1": YEAR}, {}, {})
    assert not task_logic.compute_task_progress("o", task, "y", data, set())["schools"][0]["done"]  # the screen
    with pytest.raises(RuntimeError):  # a send or the cron never acts on the task's own rule
        task_logic.compute_task_progress("o", task, "y", data, set(), strict_round=True)
    with pytest.raises(tasks_router.HTTPException) as exc:
        tasks_router._progress_for_send("o", task)
    assert exc.value.status_code == 503


# --- the rule itself: whenever the round needs nothing, no task of it is red ---

@pytest.mark.parametrize("school", [SCHOOL, SIX])
def test_nothing_needed_means_never_red(school):
    kinds = ["gefen", "current", "gefen_current"]
    for split, scope, n in itertools.product(["separate", "combined"], [None, "both", "separate", "tichon"], [0, 1, 2, 3]):
        rnd = ctx(requirement={"meeting_service_type": "by_service", "gefen_current_split": split, "stage_scope": scope, "count_per_school": 1})
        for held in itertools.combinations(kinds, n):
            for div in ("both", "tichon", None):
                meetings = [meeting(k, mid=k, stage_scope=div) for k in held]
                needed = meeting_rounds.needed_keys(rnd["round"], school, meetings, YEAR, {"k"})
                for tsplit, extra in itertools.product(["separate", "combined"], [True, None]):
                    done = progress(cond(gefen_current_split=tsplit, stage_scope=scope, require_additional_meeting=extra),
                                    meetings, rnd, school)["schools"][0]["done"]
                    assert done or needed, (split, scope, held, div, tsplit, extra)


# --- links ---

def link(round_ctx, meetings=(), segments=None, service_type="gefen", exceptions=None):
    rule = meeting_rounds.school_rule(round_ctx, {"round_exceptions": exceptions}, SCHOOL, list(meetings), YEAR)
    segs = segments or [{"start_date": "2026-12-03", "end_date": "2026-12-03"}]
    rng = {"key": "r0", "service_type": service_type, "stage_scope": None, "require_additional_meeting": True,
           "segments": meeting_rounds.trim_segments(segs, rule["window"], "start_date", "end_date")}
    return mbr._round_blocking({"_round_rule": {**rule, "school": SCHOOL, "task": {}}}, rng), rng


def test_old_link_never_books_twice_or_outside_the_round():
    assert link(ctx(), [meeting()])[0]  # booked, then moved to a date the link never offered
    assert not link(ctx())[0]
    assert not link(ctx(), [meeting()], service_type="current")[0]
    assert link(ctx(school_ids=[]))[0] and link(ctx(status="closed"))[0]
    assert not link(ctx(school_ids=[]), exceptions={"s1": {"school": True}})[0]
    assert link(ctx(part_exclusions={"s1": ["gefen"]}))[0]
    assert not link(ctx(part_exclusions={"s1": ["gefen"]}), exceptions={"s1": {"parts": ["gefen"]}})[0]


def test_link_dates_follow_the_round():
    segs = [{"start_date": "2026-12-01", "end_date": "2026-12-31"}]
    short = ctx(end_date="2026-12-10")
    assert link(short, segments=segs)[1]["segments"] == [{"start_date": "2026-12-01", "end_date": "2026-12-10"}]
    assert link(short, segments=[{"start_date": "2026-12-20", "end_date": "2026-12-22"}])[0]
    assert link(short, segments=segs, exceptions={"s1": {"dates": True}})[1]["segments"] == segs


def test_link_lookup_failure_keeps_the_link_as_sent():
    class Broken:
        def table(self, _n):
            raise RuntimeError("db")
    token = {"id": "k", "task_id": "t", "date_ranges": [{"key": "r0", "start_date": "2026-12-03", "end_date": "2026-12-03"}]}
    before = [dict(r) for r in token["date_ranges"]]
    mbr._limit_to_round(Broken(), token)
    assert token["date_ranges"] == before and not mbr._round_blocking(token, before[0])


# --- "an open request" ---

def test_a_used_up_link_is_not_a_request_for_the_other_part():
    sent = {"task_id": "t", "status": "sent", "booking_token_id": "k", "sent_at": "2026-12-01"}
    tokens = {"k": {"expires_at": "2027-01-01"}}
    now = "2026-12-05T00:00:00+00:00"
    task = {"success_criteria": {"groups": [{"conditions": [cond(advisor_exclusions={"g": ["all"]})]}]}}

    def row(meetings, t):
        needed, asked = meeting_rounds._needed_and_asked(ROUND, SCHOOL, meetings, YEAR, {"k"}, sent, tokens, {"t": t}, now)
        return meeting_rounds.school_status(meeting_rounds.round_condition(ROUND), SCHOOL, meetings, YEAR, {"k"}, sent, tokens["k"],
                                            None, now, needed=needed, asked=asked)
    part = row([meeting("current")], task)
    assert (part["status"], part["needs_request"], part["request"]["open"]) == ("partial", True, False)
    # Asked for שוטף only, nothing booked: the request is open, but גפן was never asked.
    none = row([], task)
    assert (none["status"], none["needs_request"], none["request"]["open"]) == ("requested", True, True)
    full = row([meeting("current")], {"success_criteria": {"groups": [{"conditions": [cond()]}]}})
    assert (full["needs_request"], full["request"]["open"]) == (False, True)
