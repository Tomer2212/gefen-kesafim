"""Offline work reported once ("10:00–10:55") is split around the meeting's calls, so call
minutes are never counted twice — now and when calls arrive or move later.

Fully offline: pure functions + the endpoints over tests/fake_supabase.
"""
import contextlib
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import offline_work_split as ows  # noqa: E402
from routers import schools_router  # noqa: E402
from tests.fake_supabase import FakeDb  # noqa: E402

DAY = "2026-12-17"  # winter: Israel = UTC+2
ADV, OTHER = "adv-1", "adv-2"
ORG, SCHOOL, MID, MID2 = "org-1", "school-1", "meeting-1", "meeting-2"
USER = {"id": ADV, "org_id": ORG, "role": "advisor"}


def _call(call_id, il_start, seconds, advisor=ADV, counterpart=None, meeting=MID, day=DAY):
    h, m, *rest = (int(x) for x in il_start.split(":"))
    s = rest[0] if rest else 0
    return {
        "call_id": call_id, "meeting_id": meeting, "school_id": SCHOOL, "source": "auto",
        "call_time": f"{day}T{h - 2:02d}:{m:02d}:{s:02d}Z", "duration_seconds": seconds,
        "advisor_id": advisor, "counterpart_user_id": counterpart, "counterpart_phone": "0501234567",
        "own_key": None, "direction": "outgoing",
    }


def _block(start="10:00", end="10:55", users=(ADV,), bid="b1"):
    return {"id": bid, "start_time": start, "end_time": end, "notes": "עבודה על הדוחות",
            "created_by": ADV, "user_ids": list(users), "created_at": "2026-12-17T08:00:00+00:00"}


def _spans(entries):
    return [(e["start_time"], e["end_time"]) for e in entries]


# ---- pure ----------------------------------------------------------------------------------

def test_users_example_splits_into_three():
    links = [_call("c1", "10:11", 8 * 60), _call("c2", "10:30", 13 * 60)]
    out = ows.rebuild_entries([], [_block()], links, DAY)
    assert _spans(out) == [("10:00", "10:11"), ("10:19", "10:30"), ("10:43", "10:55")]
    assert all(e["block_id"] == "b1" and e["notes"] == "עבודה על הדוחות" for e in out)
    assert [e["id"] for e in out] == ["b1:0", "b1:1", "b1:2"]


def test_seconds_round_away_from_the_offline_part():
    # 10:11:40–10:19:10 → the offline part stops at 10:11 and resumes at 10:20.
    out = ows.rebuild_entries([], [_block()], [_call("c1", "10:11:40", 450)], DAY)
    assert _spans(out) == [("10:00", "10:11"), ("10:20", "10:55")]


def test_call_past_the_block_edges_is_clipped():
    links = [_call("c1", "09:50", 15 * 60), _call("c2", "10:50", 20 * 60)]
    assert _spans(ows.rebuild_entries([], [_block()], links, DAY)) == [("10:05", "10:50")]


def test_call_covering_the_whole_block_leaves_no_part():
    out = ows.rebuild_entries([], [_block("10:00", "10:20")], [_call("c1", "09:58", 30 * 60)], DAY)
    assert out == []


def test_overlapping_and_duplicate_calls_are_merged():
    links = [_call("c1", "10:10", 600), _call("c1m", "10:10", 600), _call("c2", "10:15", 600)]
    assert _spans(ows.rebuild_entries([], [_block()], links, DAY)) == [("10:00", "10:10"), ("10:25", "10:55")]


def test_only_calls_of_the_blocks_users_cut_it():
    links = [_call("c1", "10:11", 480, advisor=OTHER)]
    assert _spans(ows.rebuild_entries([], [_block()], links, DAY)) == [("10:00", "10:55")]
    # ...but a call in which the block's user is the other side (internal call) does.
    links = [_call("c1", "10:11", 480, advisor=OTHER, counterpart=ADV)]
    assert _spans(ows.rebuild_entries([], [_block()], links, DAY)) == [("10:00", "10:11"), ("10:19", "10:55")]


def test_call_of_another_day_is_ignored():
    links = [_call("c1", "10:11", 480, day="2026-12-16")]
    assert _spans(ows.rebuild_entries([], [_block()], links, DAY)) == [("10:00", "10:55")]


def test_parts_under_a_minute_are_dropped():
    links = [_call("c1", "10:00:30", 600)]  # leaves 10:00:00–10:00:30 → rounded to nothing
    assert _spans(ows.rebuild_entries([], [_block("10:00", "10:30")], links, DAY)) == [("10:11", "10:30")]


def test_legacy_entries_are_kept_and_rebuild_is_idempotent():
    legacy = {"id": "old", "start_time": "09:00", "end_time": "09:30", "notes": "ישן", "user_ids": [ADV]}
    links = [_call("c1", "10:11", 480)]
    once = ows.rebuild_entries([legacy], [_block()], links, DAY)
    assert legacy in once
    assert ows.rebuild_entries(once, [_block()], links, DAY) == once


def test_block_of_entry_finds_the_block_of_a_part():
    entries = ows.rebuild_entries([], [_block()], [_call("c1", "10:11", 480)], DAY)
    assert ows.block_of_entry("b1:1", entries, [_block()])["id"] == "b1"
    assert ows.block_of_entry("b1", entries, [_block()])["id"] == "b1"
    assert ows.block_of_entry("nope", entries, [_block()]) is None


# ---- endpoints + the calls hook --------------------------------------------------------------

@pytest.fixture
def db(monkeypatch):
    fake = FakeDb({
        "meetings": [
            {"id": MID, "school_id": SCHOOL, "meeting_date": DAY, "offline_work_entries": [], "offline_work_blocks": None},
            {"id": MID2, "school_id": SCHOOL, "meeting_date": DAY, "offline_work_entries": [], "offline_work_blocks": None},
        ],
        "meeting_call_links": [],
    })
    logged = []
    monkeypatch.setattr(schools_router, "get_admin_client", lambda: fake)
    monkeypatch.setattr(schools_router, "_require_school_access_for_meeting_activity", lambda *a, **k: None)
    monkeypatch.setattr(schools_router, "_maybe_auto_complete_meeting", lambda *a, **k: None)
    monkeypatch.setattr(schools_router.booking_lock, "booking_locks", lambda keys, **k: contextlib.nullcontext())
    monkeypatch.setattr(schools_router.meeting_activity, "log_meeting_activity", lambda *a, **k: logged.append(k))
    fake.logged = logged

    def day_reports(db_, org_id, meeting_date, exclude_meeting_id):
        out = []
        for m in fake.tables["meetings"]:
            if m["meeting_date"] != meeting_date or m["id"] == exclude_meeting_id:
                continue
            items = ows.reported_items(m.get("offline_work_entries"), m.get("offline_work_blocks"))
            if items:
                out.append({"id": m["id"], "school_id": m["school_id"], "school_name": m.get("school_name", "בית ספר א"), "items": items})
        return out
    monkeypatch.setattr(schools_router, "_day_offline_reports", day_reports)
    return fake


def _meeting(db, mid=MID):
    return next(m for m in db.tables["meetings"] if m["id"] == mid)


def _add(start="10:00", end="10:55"):
    return schools_router.add_offline_work(
        SCHOOL, MID, schools_router.OfflineWorkIn(start_time=start, end_time=end, notes="עבודה על הדוחות"), user=USER)


def test_post_splits_against_calls_already_there(db):
    db.tables["meeting_call_links"] = [_call("c1", "10:11", 480), _call("c2", "10:30", 780)]
    res = _add()
    assert _spans(res["offline_work_entries"]) == [("10:00", "10:11"), ("10:19", "10:30"), ("10:43", "10:55")]
    m = _meeting(db)
    assert len(m["offline_work_blocks"]) == 1 and _spans(m["offline_work_blocks"]) == [("10:00", "10:55")]


def test_post_rejects_end_before_start(db):
    with pytest.raises(schools_router.HTTPException) as exc:
        _add("10:55", "10:00")
    assert exc.value.status_code == 400


def test_calls_arriving_later_split_it_and_moving_them_brings_the_time_back(db):
    _add()
    assert _spans(_meeting(db)["offline_work_entries"]) == [("10:00", "10:55")]
    db.tables["meeting_call_links"] = [_call("c1", "10:11", 480)]
    schools_router._recompute_meeting_aggregates(db, MID)
    assert _spans(_meeting(db)["offline_work_entries"]) == [("10:00", "10:11"), ("10:19", "10:55")]
    assert any(k.get("action") == "offline_split" for k in db.logged)
    # The call is moved to another meeting → the time is counted as offline again.
    db.tables["meeting_call_links"][0]["meeting_id"] = MID2
    schools_router._recompute_meeting_aggregates(db, MID)
    assert _spans(_meeting(db)["offline_work_entries"]) == [("10:00", "10:55")]


def test_recompute_without_change_writes_no_split_log(db):
    _add()
    schools_router._recompute_meeting_aggregates(db, MID)
    assert not any(k.get("action") == "offline_split" for k in db.logged)


def test_patch_on_a_part_edits_the_whole_block(db):
    db.tables["meeting_call_links"] = [_call("c1", "10:11", 480)]
    _add()
    res = schools_router.update_offline_work(SCHOOL, MID, f"{_meeting(db)['offline_work_blocks'][0]['id']}:1",
                                             schools_router.OfflineWorkPatchIn(end_time="11:00"), user=USER)
    assert _spans(res["offline_work_blocks"]) == [("10:00", "11:00")]
    assert _spans(res["offline_work_entries"]) == [("10:00", "10:11"), ("10:19", "11:00")]


def test_patch_on_a_legacy_entry_turns_it_into_a_block(db):
    _meeting(db)["offline_work_entries"] = [{"id": "old", "start_time": "10:00", "end_time": "10:30",
                                             "notes": "ישן ישן ישן", "created_by": ADV, "user_ids": [ADV]}]
    db.tables["meeting_call_links"] = [_call("c1", "10:11", 480)]
    res = schools_router.update_offline_work(SCHOOL, MID, "old", schools_router.OfflineWorkPatchIn(notes="חדש חדש חדש"), user=USER)
    assert [b["id"] for b in res["offline_work_blocks"]] == ["old"]
    assert _spans(res["offline_work_entries"]) == [("10:00", "10:11"), ("10:19", "10:30")]
    assert all(e["notes"] == "חדש חדש חדש" for e in res["offline_work_entries"])


def test_delete_removes_every_part(db):
    db.tables["meeting_call_links"] = [_call("c1", "10:11", 480)]
    _add()
    bid = _meeting(db)["offline_work_blocks"][0]["id"]
    res = schools_router.delete_offline_work(SCHOOL, MID, f"{bid}:0", user=USER)
    assert res["offline_work_entries"] == [] and res["offline_work_blocks"] == []


def test_delete_of_a_legacy_entry_works_as_before(db):
    _meeting(db)["offline_work_entries"] = [{"id": "old", "start_time": "09:00", "end_time": "09:30", "notes": "ישן"}]
    res = schools_router.delete_offline_work(SCHOOL, MID, "old", user=USER)
    assert res["offline_work_entries"] == []


def test_old_tab_editing_a_middle_part_moves_only_the_edges_it_owns(db):
    # A tab loaded before parts existed edits a part's hours inline: the 2nd part's start
    # (10:19) is not the span's start, so the span keeps 10:00; its end is the span's end.
    db.tables["meeting_call_links"] = [_call("c1", "10:11", 480)]
    _add()
    bid = _meeting(db)["offline_work_blocks"][0]["id"]
    res = schools_router.update_offline_work(SCHOOL, MID, f"{bid}:1",
                                             schools_router.OfflineWorkPatchIn(start_time="10:25"), user=USER)
    assert _spans(res["offline_work_blocks"]) == [("10:00", "10:55")]
    res = schools_router.update_offline_work(SCHOOL, MID, f"{bid}:0",
                                             schools_router.OfflineWorkPatchIn(start_time="09:50"), user=USER)
    assert _spans(res["offline_work_blocks"]) == [("09:50", "10:55")]


def test_times_are_stored_normalized(db):
    res = _add("9:5", "9:45")
    assert _spans(res["offline_work_blocks"]) == [("09:05", "09:45")]


# ---- "רק השורה הזו" — one row of a split span (holes) -----------------------------------------

def _users_meeting(db):
    """The user's example: 08:00–09:00 with calls 08:10–08:20 and 08:45–08:50 → three rows."""
    db.tables["meeting_call_links"] = [_call("c1", "08:10", 600), _call("c2", "08:45", 300)]
    _add("08:00", "09:00")
    return _meeting(db)["offline_work_blocks"][0]["id"]


def test_hole_is_cut_like_a_call():
    block = ows.with_hole(_block("08:00", "09:00"), "08:20", "08:45")
    assert _spans(ows.split_block(block, [])) == [("08:00", "08:20"), ("08:45", "09:00")]
    assert ows.split_block(ows.with_hole(block, "08:00", "09:00"), []) == []


def test_delete_only_one_row_keeps_the_others(db):
    bid = _users_meeting(db)
    assert _spans(_meeting(db)["offline_work_entries"]) == [("08:00", "08:10"), ("08:20", "08:45"), ("08:50", "09:00")]
    res = schools_router.delete_offline_work(SCHOOL, MID, f"{bid}:1", user=USER, scope="part")
    assert _spans(res["offline_work_entries"]) == [("08:00", "08:10"), ("08:50", "09:00")]
    assert _spans(res["offline_work_blocks"]) == [("08:00", "09:00")]
    # A call arriving later still re-splits what is left, and the deleted row stays deleted.
    db.tables["meeting_call_links"].append(_call("c3", "08:53", 120))
    schools_router._recompute_meeting_aggregates(db, MID)
    assert _spans(_meeting(db)["offline_work_entries"]) == [("08:00", "08:10"), ("08:50", "08:53"), ("08:55", "09:00")]


def test_deleting_every_row_one_by_one_removes_the_span(db):
    bid = _users_meeting(db)
    for _ in range(3):
        first = _meeting(db)["offline_work_entries"][0]["id"]
        schools_router.delete_offline_work(SCHOOL, MID, first, user=USER, scope="part")
    assert _meeting(db)["offline_work_blocks"] in ([], None)
    assert _meeting(db)["offline_work_entries"] == []
    assert bid


def test_edit_only_one_row_makes_it_a_span_of_its_own(db):
    bid = _users_meeting(db)
    res = schools_router.update_offline_work(
        SCHOOL, MID, f"{bid}:1", schools_router.OfflineWorkPatchIn(start_time="08:25", end_time="08:40", scope="part"), user=USER)
    assert _spans(res["offline_work_entries"]) == [("08:00", "08:10"), ("08:25", "08:40"), ("08:50", "09:00")]
    assert len(res["offline_work_blocks"]) == 2
    new = next(b for b in res["offline_work_blocks"] if b["id"] != bid)
    assert (new["start_time"], new["end_time"], new["notes"]) == ("08:25", "08:40", "עבודה על הדוחות")


def test_edit_notes_of_one_row_only(db):
    bid = _users_meeting(db)
    res = schools_router.update_offline_work(
        SCHOOL, MID, f"{bid}:2", schools_router.OfflineWorkPatchIn(notes="הכנת סיכום לפגישה", scope="part"), user=USER)
    notes = [(e["start_time"], e["notes"]) for e in res["offline_work_entries"]]
    assert notes == [("08:00", "עבודה על הדוחות"), ("08:20", "עבודה על הדוחות"), ("08:50", "הכנת סיכום לפגישה")]


def test_part_scope_on_a_row_that_no_longer_exists_is_409(db):
    bid = _users_meeting(db)
    with pytest.raises(schools_router.HTTPException) as exc:
        schools_router.delete_offline_work(SCHOOL, MID, f"{bid}:7", user=USER, scope="part")
    assert exc.value.status_code == 409


def test_whole_span_edit_keeps_its_holes(db):
    bid = _users_meeting(db)
    schools_router.delete_offline_work(SCHOOL, MID, f"{bid}:1", user=USER, scope="part")
    res = schools_router.update_offline_work(SCHOOL, MID, f"{bid}:0",
                                             schools_router.OfflineWorkPatchIn(notes="עודכן לכל הדיווח"), user=USER)
    assert _spans(res["offline_work_entries"]) == [("08:00", "08:10"), ("08:50", "09:00")]
    assert all(e["notes"] == "עודכן לכל הדיווח" for e in res["offline_work_entries"])


# ---- "רק שיחות" before the calls arrived — the first call of the advisor completes it --------

def test_meeting_waiting_for_calls_is_completed_by_the_first_own_call(db, monkeypatch):
    _meeting(db).update(status="scheduled", auto_complete_blocked=False)
    db.tables["meeting_end_prompts"] = [{"id": "p1", "org_id": ORG, "meeting_id": MID, "user_id": ADV, "answer": "calls_pending"}]
    patched = []
    monkeypatch.setattr(schools_router, "_apply_meeting_patch", lambda *a, **k: patched.append((a, k)))
    # A call of another advisor doesn't answer for this one.
    db.tables["meeting_call_links"] = [_call("c1", "10:11", 120, advisor=OTHER)]
    schools_router._recompute_meeting_aggregates(db, MID)
    assert patched == [] and db.tables["meeting_end_prompts"][0]["answer"] == "calls_pending"
    # Their own call (2 minutes — under the auto-completion minimum) completes it.
    db.tables["meeting_call_links"].append(_call("c2", "10:20", 120))
    schools_router._recompute_meeting_aggregates(db, MID)
    assert len(patched) == 1 and patched[0][0][4] == {"status": "completed"}
    assert db.tables["meeting_end_prompts"][0]["answer"] == "calls_only"


def test_edit_one_row_over_another_row_of_its_span_counts_it_once(db):
    bid = _users_meeting(db)
    res = schools_router.update_offline_work(
        SCHOOL, MID, f"{bid}:1", schools_router.OfflineWorkPatchIn(start_time="08:00", end_time="08:45", scope="part"), user=USER)
    # 08:00–08:10 now belongs to the edited row only (the calls 08:10–08:20 still cut it).
    assert _spans(res["offline_work_entries"]) == [("08:00", "08:10"), ("08:20", "08:45"), ("08:50", "09:00")]


def test_popup_report_skips_time_already_reported_by_hand(db):
    _add("08:00", "08:30")
    schools_router._add_offline_block(db, USER, SCHOOL, MID, "08:00", "09:00", "דווח מחלונית סוף פגישה",
                                      source="status_popup", skip_own_reported=True)
    assert _spans(_meeting(db)["offline_work_entries"]) == [("08:00", "08:30"), ("08:30", "09:00")]
    # Everything already reported: nothing is added, no empty "covered" span.
    schools_router._add_offline_block(db, USER, SCHOOL, MID, "08:10", "08:50", "דווח מחלונית סוף פגישה",
                                      source="status_popup", skip_own_reported=True)
    assert len(_meeting(db)["offline_work_blocks"]) == 2


# ---- one minute of offline work is reported once (any meeting of the day) ------------------

def _add_to(mid, start, end, user=USER):
    return schools_router.add_offline_work(
        SCHOOL, mid, schools_router.OfflineWorkIn(start_time=start, end_time=end, notes="עבודה על הדוחות"), user=user)


def _overlap(fn):
    with pytest.raises(schools_router.HTTPException) as exc:
        fn()
    assert exc.value.status_code == 409 and exc.value.detail["code"] == "offline_overlap"
    return exc.value.detail


def test_overlap_in_another_meeting_is_refused_with_its_place_and_hours(db):
    _meeting(db, MID2)["school_name"] = "קול אליהו"
    _add_to(MID2, "10:00", "10:55")
    d = _overlap(lambda: _add_to(MID, "10:30", "11:30"))
    assert (d["own"], d["school_name"], d["start_time"], d["end_time"]) == (True, "קול אליהו", "10:00", "10:55")
    assert "כבר דיווחת" in d["message"] and "קול אליהו" in d["message"]
    # Its end inside the other report — refused too; nothing was saved.
    _overlap(lambda: _add_to(MID, "09:00", "10:01"))
    assert _meeting(db)["offline_work_blocks"] is None


def test_touching_spans_and_other_days_are_fine(db):
    _add_to(MID2, "10:00", "10:55")
    _add_to(MID, "10:55", "11:30")
    _add_to(MID, "09:00", "10:00")
    _meeting(db, MID2)["meeting_date"] = "2026-12-18"
    _add_to(MID, "10:10", "10:20")


def test_overlap_in_the_same_meeting_is_refused(db):
    _add_to(MID, "10:00", "10:55")
    d = _overlap(lambda: _add_to(MID, "10:50", "11:10"))
    assert d["same_meeting"] is True and "בפגישה הזו" in d["message"]


def test_time_covered_by_calls_still_counts_as_reported(db):
    db.tables["meeting_call_links"] = [_call("c1", "10:10", 1200)]
    _add_to(MID, "10:00", "10:55")
    _overlap(lambda: _add_to(MID2, "10:15", "10:25"))


def test_another_users_report_doesnt_block_but_a_shared_user_does(db):
    db.tables["profiles"] = [{"id": OTHER, "full_name": "דנה כהן"}]
    _add_to(MID2, "10:00", "10:55", user={"id": OTHER, "org_id": ORG, "role": "advisor"})
    _add_to(MID, "10:00", "10:55")
    bid = _meeting(db)["offline_work_blocks"][0]["id"]
    d = _overlap(lambda: schools_router.update_offline_work(
        SCHOOL, MID, bid, schools_router.OfflineWorkPatchIn(user_ids=[ADV, OTHER]), user=USER))
    assert d["own"] is False and "דנה כהן" in d["message"]


def test_edit_is_checked_without_its_own_span_and_notes_only_never_refused(db):
    _add_to(MID, "10:00", "10:55")
    bid = _meeting(db)["offline_work_blocks"][0]["id"]
    schools_router.update_offline_work(SCHOOL, MID, bid, schools_router.OfflineWorkPatchIn(end_time="11:00"), user=USER)
    # An overlap saved before this rule: editing the notes still works, moving into it doesn't.
    _meeting(db, MID2)["offline_work_entries"] = [{"id": "old", "start_time": "11:30", "end_time": "12:00", "user_ids": [ADV]}]
    _meeting(db)["offline_work_blocks"][0]["end_time"] = "11:45"
    schools_router.update_offline_work(SCHOOL, MID, bid, schools_router.OfflineWorkPatchIn(notes="עדכון הערה בלבד"), user=USER)
    _overlap(lambda: schools_router.update_offline_work(
        SCHOOL, MID, bid, schools_router.OfflineWorkPatchIn(end_time="11:50"), user=USER))


def test_deleted_row_frees_its_time(db):
    bid = _users_meeting(db)  # 08:00–09:00, rows 08:00–08:10, 08:20–08:45, 08:50–09:00
    schools_router.delete_offline_work(SCHOOL, MID, f"{bid}:1", user=USER, scope="part")
    _add_to(MID2, "08:25", "08:40")


def test_end_popup_refuses_overlap_elsewhere_before_changing_the_status(db, monkeypatch):
    _add_to(MID2, "10:00", "10:55")
    _meeting(db).update(status="scheduled", start_time="10:30", end_time="11:30", advisor_ids=[ADV])
    monkeypatch.setattr(schools_router, "_end_prompt_meeting", lambda db_, u, mid, sid=None: _meeting(db))
    patched = []
    monkeypatch.setattr(schools_router, "_apply_meeting_patch", lambda *a, **k: patched.append(a))
    _overlap(lambda: schools_router.report_meeting_end(SCHOOL, MID, schools_router.EndReportIn(kind="yes"), user=USER))
    assert patched == [] and _meeting(db)["offline_work_blocks"] is None


def test_kind_is_kept_on_the_span_and_every_row_of_it(db):
    db.tables["meeting_call_links"] = [_call("c1", "10:11", 480)]
    res = schools_router.add_offline_work(SCHOOL, MID, schools_router.OfflineWorkIn(
        start_time="10:00", end_time="10:55", notes="עבודה על הדוחות", kind="zoom"), user=USER)
    assert [e["kind"] for e in res["offline_work_entries"]] == ["zoom", "zoom"]
    assert res["offline_work_blocks"][0]["kind"] == "zoom"
    part = res["offline_work_entries"][1]
    res = schools_router.update_offline_work(
        SCHOOL, MID, part["id"], schools_router.OfflineWorkPatchIn(notes="הכנת סיכום לפגישה", scope="part"), user=USER)
    assert {b["kind"] for b in res["offline_work_blocks"]} == {"zoom"}


def test_no_kind_is_offline_and_an_unknown_kind_is_refused(db):
    assert _add()["offline_work_blocks"][0]["kind"] == "offline"
    with pytest.raises(schools_router.HTTPException) as exc:
        schools_router.add_offline_work(SCHOOL, MID, schools_router.OfflineWorkIn(
            start_time="11:00", end_time="11:30", notes="עבודה על הדוחות", kind="fax"), user=USER)
    assert exc.value.status_code == 400
