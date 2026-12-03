""""זמן נסיעה" between meetings on a field day (stage 4ב, advisor_field_days.travel_minutes).
Fully offline."""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from routers import meeting_booking_router as mbr  # noqa: E402
from tests.fake_supabase import FakeDb  # noqa: E402

DAY = "2099-12-07"


def db(travel=30, meetings=None):
    return FakeDb({
        "meetings": meetings if meetings is not None else [
            {"id": "m1", "meeting_date": DAY, "start_time": "09:00", "end_time": "10:00", "advisor_ids": ["a1"], "status": "scheduled"}],
        "advisor_field_days": [{"id": "f1", "advisor_id": "a1", "day": DAY, "travel_minutes": travel}],
    })


def blocks(d, remote):
    return mbr._local_meeting_busy_by_advisor(d, ["a1"], f"{DAY}T00:00:00", f"{DAY}T23:59:59", remote)["a1"]


def test_an_in_person_request_keeps_the_travel_time_around_the_advisors_meetings():
    assert {"start": f"{DAY}T08:30:00", "end": f"{DAY}T10:30:00"} in blocks(db(), remote=False)
    # The union version (one range, several advisors) does the same.
    assert {"start": f"{DAY}T08:30:00", "end": f"{DAY}T10:30:00"} in mbr._local_meeting_busy_blocks(
        db(), ["a1"], f"{DAY}T00:00:00", f"{DAY}T23:59:59", remote=False)


def test_remote_requests_and_days_without_travel_are_unchanged():
    assert {"start": f"{DAY}T09:00:00", "end": f"{DAY}T10:00:00"} in blocks(db(), remote=True)
    assert {"start": f"{DAY}T09:00:00", "end": f"{DAY}T10:00:00"} in blocks(db(travel=None), remote=False)


def test_a_shared_meeting_takes_the_largest_travel_time_of_its_advisors():
    d = FakeDb({
        "meetings": [{"id": "m1", "meeting_date": DAY, "start_time": "09:00", "end_time": "10:00", "advisor_ids": ["a1", "a2"], "status": "scheduled"}],
        "advisor_field_days": [{"id": "f1", "advisor_id": "a1", "day": DAY, "travel_minutes": 15},
                               {"id": "f2", "advisor_id": "a2", "day": DAY, "travel_minutes": 45}],
    })
    out = mbr._local_meeting_busy_blocks(d, ["a1", "a2"], f"{DAY}T00:00:00", f"{DAY}T23:59:59", remote=False)
    assert {"start": f"{DAY}T08:15:00", "end": f"{DAY}T10:45:00"} in out


def test_padding_stays_inside_the_day():
    assert mbr._padded({"meeting_date": DAY, "start_time": "00:10", "end_time": "23:50"}, 30) == \
        {"start": f"{DAY}T00:00:00", "end": f"{DAY}T23:59:00"}
