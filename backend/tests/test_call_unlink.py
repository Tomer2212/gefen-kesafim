""""הסר שיוך שיחה" (2026-12-20): undoing a manual call → card link puts everything back as it was
before the link — the row goes (or is hidden again), the "which school?" question it answered
is asked again, the card's meeting stops counting it. An advisor undoes only their own links,
owners/managers any. Fully offline."""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi import BackgroundTasks, HTTPException  # noqa: E402

from routers import calls_router, schools_router as sr  # noqa: E402
from tests import fake_supabase  # noqa: E402

ORG, SCHOOL, OTHER = "org", "s1", "s2"
ADVISOR = {"id": "u-adv", "role": "advisor", "org_id": ORG}
COLLEAGUE = {"id": "u-col", "role": "advisor", "org_id": ORG}
MANAGER = {"id": "u-mgr", "role": "manager", "org_id": ORG}
CALL_TIME = "2026-12-10T08:00:00Z"


class Env:
    def __init__(self, monkeypatch):
        self.db = fake_supabase.FakeDb()
        self.recomputed: list = []
        monkeypatch.setattr(calls_router, "get_admin_client", lambda: self.db)
        monkeypatch.setattr(calls_router, "_mark_call_notifications_read", lambda *a, **k: None)
        monkeypatch.setattr(sr, "_recompute_meeting_aggregates", lambda _db, mid: self.recomputed.append(mid))

    def link(self, cid="c1", school=SCHOOL, by=ADVISOR["id"], **extra):
        self.db.table("calls_call_school_links").insert(
            {"org_id": ORG, "call_id": cid, "school_id": school, "state": "linked", "linked_by": by,
             "call_time": CALL_TIME, **extra}).execute()

    def links(self):
        return self.db.table("calls_call_school_links").select("*").execute().data

    def unlink(self, user, cid="c1", school=SCHOOL, **body):
        tasks = BackgroundTasks()
        res = calls_router.unlink_call_school(cid, calls_router.UnlinkCallSchoolIn(school_id=school, **body), user, tasks)
        return res, tasks


def test_advisor_undoes_own_link(monkeypatch):
    env = Env(monkeypatch)
    env.link()
    res, tasks = env.unlink(ADVISOR)
    assert res == {"ok": True, "prompt_reopened": False, "pending_school_resolution": False, "candidate_schools": []}
    assert env.links() == []
    assert len(tasks.tasks) == 1  # the day's meetings are recomputed after the response


def test_advisor_cannot_undo_a_colleagues_link(monkeypatch):
    env = Env(monkeypatch)
    env.link(by=COLLEAGUE["id"])
    with pytest.raises(HTTPException) as err:
        env.unlink(ADVISOR)
    assert err.value.status_code == 403
    assert len(env.links()) == 1


def test_manager_undoes_any_link(monkeypatch):
    env = Env(monkeypatch)
    env.link(by=COLLEAGUE["id"])
    env.unlink(MANAGER)
    assert env.links() == []


def test_missing_or_excluded_row_is_404(monkeypatch):
    env = Env(monkeypatch)
    with pytest.raises(HTTPException) as err:
        env.unlink(MANAGER)
    assert err.value.status_code == 404
    env.db.table("calls_call_school_links").insert(
        {"org_id": ORG, "call_id": "c1", "school_id": SCHOOL, "state": "excluded", "linked_by": MANAGER["id"]}).execute()
    with pytest.raises(HTTPException) as err:
        env.unlink(MANAGER)
    assert err.value.status_code == 404


def test_link_over_an_exclusion_hides_the_call_again(monkeypatch):
    env = Env(monkeypatch)
    env.db.table("calls_call_school_links").insert(
        {"org_id": ORG, "call_id": "c1", "school_id": SCHOOL, "state": "excluded", "linked_by": MANAGER["id"]}).execute()
    assert calls_router._write_manual_link(env.db, ORG, "c1", SCHOOL, ADVISOR["id"]) == (True, ADVISOR["id"])
    assert env.links()[0]["previous_state"] == "excluded"
    env.unlink(ADVISOR)
    [row] = env.links()
    assert row["state"] == "excluded" and row["previous_state"] is None


def test_relinking_keeps_the_original_linker(monkeypatch):
    env = Env(monkeypatch)
    env.link(by=MANAGER["id"])
    assert calls_router._write_manual_link(env.db, ORG, "c1", SCHOOL, ADVISOR["id"]) == (False, MANAGER["id"])
    assert env.links()[0]["linked_by"] == MANAGER["id"]
    with pytest.raises(HTTPException):
        env.unlink(ADVISOR)


def _resolution(env, kind="unknown", resolved=SCHOOL, by=ADVISOR["id"], candidates=None):
    return env.db.table("calls_call_contact_resolutions").insert({
        "org_id": ORG, "call_id": "c1", "kind": kind, "resolved_school_id": resolved, "resolved_by": by,
        "resolved_at": CALL_TIME, "candidate_schools": candidates or [],
    }).execute().data[0]


def test_unknown_number_question_is_asked_again(monkeypatch):
    env = Env(monkeypatch)
    res = _resolution(env)
    env.link(answered_resolution_id=res["id"])
    out, _ = env.unlink(ADVISOR)
    assert out["prompt_reopened"] is True
    assert out["pending_school_resolution"] is False  # an unknown number shows nothing; its popup asks again
    row = env.db.table("calls_call_contact_resolutions").select("*").execute().data[0]
    assert row["resolved_school_id"] is None and row["resolved_by"] is None


def test_legacy_unknown_link_reopens_its_question_too(monkeypatch):
    env = Env(monkeypatch)
    _resolution(env)
    env.link()  # made before answered_resolution_id existed
    out, _ = env.unlink(ADVISOR)
    assert out["prompt_reopened"] is True


def test_question_stays_closed_while_another_link_answers_it(monkeypatch):
    env = Env(monkeypatch)
    res = _resolution(env)
    env.link(answered_resolution_id=res["id"])
    env.link(school=OTHER)
    out, _ = env.unlink(ADVISOR)
    assert out["prompt_reopened"] is False
    assert env.db.table("calls_call_contact_resolutions").select("*").execute().data[0]["resolved_school_id"] == SCHOOL


def test_question_answered_in_the_popup_is_not_reopened_by_another_users_link(monkeypatch):
    env = Env(monkeypatch)
    _resolution(env, kind="ambiguous", by=COLLEAGUE["id"], candidates=[{"id": SCHOOL}, {"id": OTHER}])
    env.link()  # legacy link by ADVISOR; the colleague answered the question in the popup
    out, _ = env.unlink(ADVISOR)
    assert out["prompt_reopened"] is False


def test_legacy_ambiguous_link_that_closed_its_question_reopens_it(monkeypatch):
    env = Env(monkeypatch)
    candidates = [{"id": SCHOOL, "name": "א"}, {"id": OTHER, "name": "ב"}]
    _resolution(env, kind="ambiguous", candidates=candidates)  # resolved_at = CALL_TIME
    env.link(linked_at="2026-12-10T08:00:02Z")  # the link closed it two seconds later
    out, _ = env.unlink(ADVISOR)
    assert out["prompt_reopened"] is True and out["pending_school_resolution"] is True
    assert out["candidate_schools"] == candidates


def test_answer_given_in_the_popup_before_the_link_stays(monkeypatch):
    env = Env(monkeypatch)
    _resolution(env, kind="ambiguous", candidates=[{"id": SCHOOL}, {"id": OTHER}])
    env.link(linked_at="2026-12-11T09:00:00Z")  # linked a day after answering in the popup
    out, _ = env.unlink(ADVISOR)
    assert out["prompt_reopened"] is False


def test_one_school_with_several_people_is_a_certain_school():
    m = [{"name": "נטלי", "role": "מזכיר/ה", "school_id": SCHOOL, "school_name": "א"},
         {"name": "בת אל", "role": "אחראי/ת כספים", "school_id": SCHOOL, "school_name": "א"}]
    resolutions = {"c1": {"resolved_school_id": SCHOOL}}
    out = calls_router._resolve_contact_for_call({"509999999": m}, {}, resolutions, "c1", "0509999999")
    assert out["school_id"] == SCHOOL and out["school_from_resolution"] is False
    m2 = [m[0], {**m[1], "school_id": OTHER, "school_name": "ב"}]
    out = calls_router._resolve_contact_for_call({"509999999": m2}, {}, resolutions, "c1", "0509999999")
    assert out["school_from_resolution"] is True


def test_link_reply_says_whether_the_user_may_undo_it(monkeypatch):
    env = Env(monkeypatch)
    env.db.table("schools").insert({"id": SCHOOL, "org_id": ORG}).execute()
    env.link(by=COLLEAGUE["id"])
    monkeypatch.setattr(calls_router, "_find_call_on_day", lambda *_a: ({"call_id": "c1", "advisor_id": ADVISOR["id"]}, []))
    out = calls_router.link_call_school("c1", calls_router.LinkCallSchoolIn(school_id=SCHOOL, call_time=CALL_TIME), ADVISOR, BackgroundTasks())
    assert out["can_unlink"] is False  # the colleague's link stays theirs
    out = calls_router.link_call_school("c1", calls_router.LinkCallSchoolIn(school_id=SCHOOL), MANAGER, BackgroundTasks())
    assert out["can_unlink"] is True


def test_link_answer_is_recorded_on_the_link(monkeypatch):
    env = Env(monkeypatch)
    env.db.table("schools").insert({"id": SCHOOL, "org_id": ORG}).execute()
    res = _resolution(env, resolved=None)
    calls_router.link_call_school("c1", calls_router.LinkCallSchoolIn(school_id=SCHOOL), MANAGER, BackgroundTasks())
    assert env.links()[0]["answered_resolution_id"] == res["id"]


def test_the_cards_meeting_stops_counting_the_call(monkeypatch):
    env = Env(monkeypatch)
    env.link()
    env.db.table("meeting_call_links").insert({"org_id": ORG, "call_id": "c1", "school_id": SCHOOL, "meeting_id": "m1"}).execute()
    env.db.table("meeting_call_links").insert({"org_id": ORG, "call_id": "c9", "school_id": SCHOOL, "meeting_id": "m1"}).execute()
    env.unlink(ADVISOR)
    assert [r["call_id"] for r in env.db.table("meeting_call_links").select("*").execute().data] == ["c9"]
    assert env.recomputed == ["m1"]


def test_card_is_recomputed_so_the_other_sides_link_keeps_counting(monkeypatch):
    # An internal call: A's record "c1" and B's record "c2" are both linked to the card; the
    # meeting counted it through c1. Undoing A's link must give the meeting c2 instead.
    seen = []
    day = [{"call_id": "c1", "school_id": None, "linked_school_ids": [], "excluded_school_ids": []},
           {"call_id": "c2", "school_id": None, "linked_school_ids": [SCHOOL], "excluded_school_ids": []}]
    monkeypatch.setattr(calls_router, "_pull_org_calls", lambda *_a: {"calls": day})
    monkeypatch.setattr(calls_router, "_after_manual_school_attribution", lambda _o, sid, _t, calls: seen.append(sid))
    calls_router._after_unlink(ORG, ["c1"], SCHOOL, CALL_TIME)
    assert seen == [SCHOOL]


def test_mirror_records_are_undone_together(monkeypatch):
    env = Env(monkeypatch)
    env.link("c1")
    env.link("c2")
    env.unlink(ADVISOR, mirror_call_ids=["c2"])
    assert env.links() == []


# --- who sees the option ------------------------------------------------------------------------

def _call(cid, **kw):
    return {"call_id": cid, "school_id": None, "school_from_resolution": False, "link_owners": {}, "linked_schools": [], **kw}


def test_card_tab_offers_only_undoable_links():
    own = _call("a", link_owners={SCHOOL: ADVISOR["id"]})
    theirs = _call("b", link_owners={SCHOOL: COLLEAGUE["id"]})
    certain = _call("c", school_id=SCHOOL, link_owners={SCHOOL: ADVISOR["id"]})
    answered = _call("d", school_id=SCHOOL, school_from_resolution=True, link_owners={SCHOOL: ADVISOR["id"]})
    auto = _call("e", school_id=SCHOOL)
    calls = [own, theirs, certain, answered, auto]
    out = calls_router.mark_school_unlinkable([dict(c, mirror_call_ids=[]) for c in calls], calls, ADVISOR, SCHOOL)
    assert {c["call_id"]: c["unlink_call_ids"] for c in out} == {"a": ["a"], "b": [], "c": [], "d": ["d"], "e": []}
    out = calls_router.mark_school_unlinkable([dict(c, mirror_call_ids=[]) for c in calls], calls, MANAGER, SCHOOL)
    assert out[1]["unlink_call_ids"] == ["b"]


def test_card_tab_row_with_a_mirror():
    kept = _call("a", mirror_call_ids=["b"])
    twin = _call("b", link_owners={SCHOOL: ADVISOR["id"]})
    [row] = calls_router.mark_school_unlinkable([kept], [kept, twin], ADVISOR, SCHOOL)
    assert row["unlink_call_ids"] == ["b"]
    twin_certain = _call("b", school_id=SCHOOL)
    kept = _call("a", mirror_call_ids=["b"], link_owners={SCHOOL: ADVISOR["id"]})
    [row] = calls_router.mark_school_unlinkable([kept], [kept, twin_certain], ADVISOR, SCHOOL)
    assert row["unlink_call_ids"] == []


def test_personal_area_marks_each_linked_card():
    c = _call("a", school_id=OTHER, link_owners={SCHOOL: ADVISOR["id"], OTHER: ADVISOR["id"], "s3": COLLEAGUE["id"]},
              linked_schools=[{"id": SCHOOL}, {"id": OTHER}, {"id": "s3"}])
    [out] = calls_router.mark_unlinkable([c], ADVISOR)
    assert [s["can_unlink"] for s in out["linked_schools"]] == [True, False, False]
