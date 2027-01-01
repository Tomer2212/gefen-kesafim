"""A call enters a meeting by itself only when one of its sides performs a meeting of the day
(meeting_call_questions, decided 2026-12-31)."""

import meeting_call_questions as mcq
from routers.schools_router import _attribute_calls_to_meetings

X, Y = "user-x", "user-y"


def _meeting(mid, advisors, status="scheduled", start="10:00", end="11:00"):
    return {"id": mid, "advisor_ids": advisors, "status": status, "start_time": start, "end_time": end,
            "stage_scope": None}


def _call(cid, advisor, **kw):
    return {"call_id": cid, "advisor_id": advisor, "start_time": "2026-12-31T08:30:00Z", **kw}


def test_performing_advisor_call_is_regular():
    regular, legacy, _lm, questions, _k = mcq.split_calls([_call("c1", X)], [_meeting("m1", [X])])
    assert [c["call_id"] for c in regular] == ["c1"] and not legacy and not questions


def test_other_users_call_becomes_a_question():
    regular, legacy, _lm, questions, _k = mcq.split_calls([_call("c1", Y)], [_meeting("m1", [X])])
    assert not regular and not legacy
    assert questions == {"c1": ["m1"]}


def test_existing_link_is_kept():
    # Linked before the rule: stays exactly in its meeting, even when another one fits its time better.
    meetings = [_meeting("m1", [X], start="08:00", end="09:00"), _meeting("m2", [X], start="10:00", end="11:00")]
    regular, _l, _lm, questions, kept = mcq.split_calls([_call("c1", Y)], meetings, current={"c1": "m2"})
    assert not regular and not questions and kept == {"c1": "m2"}


def test_existing_link_of_a_cancelled_meeting_becomes_a_question():
    meetings = [_meeting("m1", [X], status="cancelled"), _meeting("m2", ["z"])]
    regular, _l, _lm, questions, kept = mcq.split_calls([_call("c1", Y)], meetings, current={"c1": "m1"})
    assert not regular and not kept and questions == {"c1": ["m2"]}


def test_a_yes_whose_link_is_gone_is_asked_again():
    from tests import fake_supabase
    db = fake_supabase.FakeDb()
    row = db.table(mcq.TABLE).insert({"school_id": "s", "meeting_date": "2026-12-31", "call_id": "c1",
                                      "status": "linked", "linked_meeting_id": "m1",
                                      "candidate_meeting_ids": ["m1"]}).execute().data[0]
    # The call was unlinked from the card and linked again: its manual meeting link is gone.
    mcq.sync_questions(db, "org", "s", "2026-12-31", {"c1": _call("c1", Y)}, {"c1": ["m1"]}, set(),
                       {"c1": dict(row)}, [_meeting("m1", [X])])
    assert db.tables[mcq.TABLE][0]["status"] == "pending"


def test_meeting_without_advisors_keeps_old_rule():
    meetings = [_meeting("m1", [X]), _meeting("m0", [])]
    regular, legacy, legacy_meetings, questions, _k = mcq.split_calls([_call("c1", Y)], meetings)
    assert not regular and not questions and [c["call_id"] for c in legacy] == ["c1"]
    assert _attribute_calls_to_meetings(legacy, legacy_meetings) == {"c1": "m0"}


def test_cancelled_meetings_are_not_candidates():
    meetings = [_meeting("m1", [X], status="cancelled"), _meeting("m2", [X])]
    _r, _l, _lm, questions, _k = mcq.split_calls([_call("c1", Y)], meetings)
    assert questions == {"c1": ["m2"]}


def test_only_cancelled_meetings_ask_nothing():
    _r, _l, _lm, questions, _k = mcq.split_calls([_call("c1", Y)], [_meeting("m1", [X], status="cancelled")])
    assert questions == {}


def test_office_line_handler_performing_is_regular():
    call = _call("c1", None, handler_ids=[X])
    regular, _l, _lm, _q, _k = mcq.split_calls([call], [_meeting("m1", [X])])
    assert [c["call_id"] for c in regular] == ["c1"]
    assert mcq.asked_users(_call("c2", None, handler_ids=[Y, X])) == sorted([X, Y])


def test_asked_users_is_the_line_user():
    assert mcq.asked_users(_call("c1", Y)) == [Y]


def test_a_stale_sync_never_overwrites_a_fresh_answer():
    from tests import fake_supabase
    db = fake_supabase.FakeDb()
    row = db.table(mcq.TABLE).insert({"school_id": "s", "meeting_date": "2026-12-31", "call_id": "c1",
                                      "status": "pending", "candidate_meeting_ids": ["m1"]}).execute().data[0]
    stale = {"c1": dict(row)}  # read before Y answered
    db.table(mcq.TABLE).update({"status": "not_related"}).eq("id", row["id"]).execute()
    # The meeting list changed meanwhile — the refresh must not bring the answered row back to pending.
    mcq.sync_questions(db, "org", "s", "2026-12-31", {"c1": _call("c1", Y)}, {"c1": ["m1", "m2"]}, set(),
                       stale, [_meeting("m1", [X]), _meeting("m2", [X])])
    assert db.tables[mcq.TABLE][0]["status"] == "not_related"


def _sync(db, existing, calls, day="2026-12-31"):
    mcq.sync_questions(db, "org", "s", day, {c["call_id"]: c for c in calls},
                       {c["call_id"]: ["m1"] for c in calls}, set(), existing, [_meeting("m1", [X])])


def test_a_day_wide_no_answers_the_next_calls_of_that_day_silently(monkeypatch):
    from tests import fake_supabase
    sent = []
    monkeypatch.setattr(mcq, "_notify", lambda db, school_id, rows, *a: sent.extend(rows))
    db = fake_supabase.FakeDb()
    rule = db.table(mcq.TABLE).insert({"school_id": "s", "meeting_date": "2026-12-31", "call_id": "c1",
                                       "status": "not_related", "applies_to_day": True, "asked_user_ids": [Y],
                                       "candidate_meeting_ids": ["m1"]}).execute().data[0]
    now = "2026-12-31T09:00:00Z"
    _sync(db, {"c1": rule}, [{**_call("c2", Y), "start_time": now}, {**_call("c3", "z"), "start_time": now}])
    by_call = {r["call_id"]: r for r in db.tables[mcq.TABLE]}
    assert by_call["c2"]["status"] == "not_related" and by_call["c2"]["answered_by"] == Y
    # Someone else's call that day is still asked.
    assert by_call["c3"]["status"] == "pending"
    # No bell / popup for the call already answered by the day-wide "no".
    assert "c2" not in [r["call_id"] for r in sent]


def test_a_day_wide_no_does_not_reach_another_day():
    from tests import fake_supabase
    db = fake_supabase.FakeDb()
    # existing_for_day reads one day only — another day's rule is never passed in.
    _sync(db, {}, [_call("c2", Y)], day="2027-01-01")
    assert db.tables[mcq.TABLE][0]["status"] == "pending"
