"""Deleting a field day that sent links offer (field_day_links.py). Fully offline."""
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import booking_lock  # noqa: E402
import field_day_links as fdl  # noqa: E402
import round_requests  # noqa: E402
from tests.fake_supabase import FakeDb  # noqa: E402


def seg(day):
    return {"start_date": day, "end_date": day}


def rng(key, days, meeting_type="physical", advisors=("a",), service="gefen"):
    return {"key": key, "label": f"פגישת גפן {key}", "service_type": service, "meeting_type": meeting_type,
            "advisor_ids": list(advisors), "segments": [seg(d) for d in days], "start_date": days[0], "end_date": days[-1]}


def link(lid, ranges, booked=(), school="s1"):
    return {"id": lid, "org_id": "org", "task_id": "t", "school_id": school, "advisor_ids": ["a"], "date_ranges": ranges,
            "booked_ranges": list(booked), "dropped_keys": [], "closed_message": None, "expires_at": "2999-01-01T00:00:00+00:00"}


@contextmanager
def _no_lock(*_a, **_k):
    yield


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(booking_lock, "booking_locks", _no_lock)
    return FakeDb({
        "meeting_booking_tokens": [
            link("L1", [rng("r1", ["2099-12-14", "2099-12-21"]), rng("r2", ["2099-12-14"])]),   # two days / only that day
            link("L2", [rng("r3", ["2099-12-14"])], booked=["r3"]),                              # already booked
            link("L3", [rng("r4", ["2099-12-14"], meeting_type="remote"), rng("r5", ["2099-12-14"], advisors=("b",))]),
            link("L4", [rng("r6", ["2099-12-14"])], school="s2"),                                 # the link's only request
        ],
        "schools": [{"id": "s1", "name": "אלון", "stage": "yesodi"}, {"id": "s2", "name": "ברוש", "stage": "yesodi"}],
        "org_tasks": [{"id": "t", "name": "סבב דצמבר"}],
    })


def test_affected_lists_only_open_physical_requests_of_that_advisor_and_day(db):
    hits = fdl.affected(db, "org", "a", "2099-12-14")
    assert {(h["token_id"], h["key"], h["last_day"]) for h in hits} == {("L1", "r1", False), ("L1", "r2", True), ("L4", "r6", True)}
    assert {h["school_name"] for h in hits} == {"אלון", "ברוש"} and hits[0]["task_name"] == "סבב דצמבר"


def test_remove_takes_the_day_out_and_drops_a_request_left_without_days(db):
    assert fdl.remove(db, "org", "a", "2099-12-14") == 3
    links = {x["id"]: x for x in db.tables["meeting_booking_tokens"]}
    l1 = {r["key"]: r for r in links["L1"]["date_ranges"]}
    assert set(l1) == {"r1"} and [s["start_date"] for s in l1["r1"]["segments"]] == ["2099-12-21"] and l1["r1"]["start_date"] == "2099-12-21"
    # r2 had only that day: gone, but its part is still asked by r1 → not "dropped".
    assert links["L1"]["dropped_keys"] == [] and links["L1"]["closed_message"] is None
    # L4's only request is gone: the round sees it as dropped, the link is closed.
    assert links["L4"]["date_ranges"] == [] and links["L4"]["dropped_keys"] == [["gefen", None]]
    assert links["L4"]["closed_message"] == round_requests.CLOSED_MESSAGE
    # Booked, remote and another advisor's requests are untouched.
    assert links["L2"]["date_ranges"][0]["segments"] == [seg("2099-12-14")]
    assert [r["key"] for r in links["L3"]["date_ranges"]] == ["r4", "r5"]
    assert fdl.affected(db, "org", "a", "2099-12-14") == []


def test_another_org_is_never_touched(db):
    assert fdl.affected(db, "other", "a", "2099-12-14") == []
    assert fdl.remove(db, "other", "a", "2099-12-14") == 0


def test_delete_needs_the_managers_ok_when_links_offer_the_day(db):
    from fastapi import HTTPException
    from routers import rounds_router as rr
    db.tables["advisor_field_days"] = [{"id": "fd1", "org_id": "org", "advisor_id": "a", "day": "2099-12-14"}]
    user = {"id": "u", "org_id": "org", "role": "manager"}
    with pytest.raises(HTTPException) as exc:
        rr._delete_field_day(db, user, "fd1", confirm_links=False)
    assert exc.value.status_code == 409 and exc.value.detail["code"] == "field_day_in_links" and len(exc.value.detail["links"]) == 3
    assert db.tables["advisor_field_days"]  # nothing deleted
    assert rr._delete_field_day(db, user, "fd1", confirm_links=True) == {"ok": True, "links_updated": 3}
    assert db.tables["advisor_field_days"] == []
    assert fdl.affected(db, "org", "a", "2099-12-14") == []
