"""אזור אישי → שיחות, "שיוך לפגישה": /my-calls marks each call with the meeting it counts in
(meeting_call_links), through the other side's record for an internal call. Fully offline."""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from routers import calls_router as cr  # noqa: E402
from tests import fake_supabase  # noqa: E402

ORG = "org-1"
DAY = "2026-11-23"


def _call(cid, own, other, direction="outgoing", start="10:00:00"):
    return {"call_id": cid, "own_key": f"user:{own}", "other_key": f"user:{other}", "advisor_id": own,
            "counterpart_user_id": other, "direction": direction, "start_time": f"{DAY}T{start}Z",
            "duration_seconds": 300, "advisor_profile": {"full_name": f"name-{own}"}}


def _db(monkeypatch, meeting_org=ORG):
    db = fake_supabase.FakeDb()
    db.table("profiles").insert({"id": "u1", "full_name": "יועצת א"}).execute()
    # The fake ignores the selected columns: the embedded school is stored on the row itself.
    db.table("meetings").insert({
        "id": "m1", "school_id": "s1", "meeting_date": DAY, "status": "completed", "advisor_ids": ["u1"],
        "schools": {"name": "בית ספר", "org_id": meeting_org}, "schools.org_id": meeting_org,
    }).execute()
    monkeypatch.setattr(cr, "get_admin_client", lambda: db)
    return db


def _link(db, call_id, org=ORG):
    db.table("meeting_call_links").insert({"org_id": org, "call_id": call_id, "meeting_id": "m1"}).execute()


def test_linked_call_gets_its_meeting_and_unlinked_gets_none(monkeypatch):
    db = _db(monkeypatch)
    _link(db, "a")
    a, b = {"call_id": "a"}, {"call_id": "b"}
    out = {c["call_id"]: c["linked_meeting"] for c in cr._with_linked_meetings(ORG, [a, b], [a, b])}
    assert out["b"] is None
    m = out["a"]
    assert m["id"] == "m1" and m["school_name"] == "בית ספר" and m["advisor_names"] == ["יועצת א"]
    assert m["via_mirror"] is False and "schools" not in m


def test_internal_call_shows_the_meeting_its_other_side_was_linked_to(monkeypatch):
    db = _db(monkeypatch)
    mine = _call("mine", "u2", "u1")
    theirs = _call("theirs", "u1", "u2", direction="incoming", start="10:00:01")
    _link(db, "theirs")
    m = cr._with_linked_meetings(ORG, [mine], [mine, theirs])[0]["linked_meeting"]
    assert m["id"] == "m1" and m["via_mirror"] is True and m["mirror_advisor_name"] == "name-u1"


def test_another_orgs_link_or_meeting_is_never_shown(monkeypatch):
    db = _db(monkeypatch, meeting_org="org-2")
    _link(db, "a")
    assert cr._with_linked_meetings(ORG, [{"call_id": "a"}], [])[0]["linked_meeting"] is None
    db = _db(monkeypatch)
    _link(db, "a", org="org-2")
    assert cr._with_linked_meetings(ORG, [{"call_id": "a"}], [])[0]["linked_meeting"] is None


def test_a_failure_leaves_the_calls_unchanged(monkeypatch):
    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(cr, "get_admin_client", boom)
    assert cr._with_linked_meetings(ORG, [{"call_id": "a"}], []) == [{"call_id": "a", "linked_meeting": None}]


# ניהול → שיחות (/calls/calls) — the same column, only when asked (ביצועים doesn't ask).
MANAGER = {"id": "mgr", "org_id": ORG, "role": "manager"}


def _admin_calls(monkeypatch, calls):
    monkeypatch.setattr(cr, "_require_manager", lambda user: None)
    monkeypatch.setattr(cr, "_pull_org_calls", lambda org_id, f, t: {"calls": [dict(c) for c in calls]})


def test_admin_list_adds_linked_meeting_only_when_asked(monkeypatch):
    db = _db(monkeypatch)
    _link(db, "a")
    _admin_calls(monkeypatch, [{"call_id": "a", "advisor_id": "u1"}])
    plain = cr.list_calls(MANAGER, f"{DAY}T00:00:00", f"{DAY}T23:59:59")
    assert "linked_meeting" not in plain["calls"][0]
    out = cr.list_calls(MANAGER, f"{DAY}T00:00:00", f"{DAY}T23:59:59", include_meetings=True)
    assert out["calls"][0]["linked_meeting"]["id"] == "m1"


def test_admin_advisor_filter_still_finds_the_colleagues_linked_record(monkeypatch):
    db = _db(monkeypatch)
    mine = _call("mine", "u2", "u1")
    theirs = _call("theirs", "u1", "u2", direction="incoming", start="10:00:01")
    _link(db, "theirs")
    _admin_calls(monkeypatch, [mine, theirs])
    out = cr.list_calls(MANAGER, f"{DAY}T00:00:00", f"{DAY}T23:59:59", advisor_id="u2", include_meetings=True)
    assert [c["call_id"] for c in out["calls"]] == ["mine"]
    assert out["calls"][0]["linked_meeting"]["via_mirror"] is True
