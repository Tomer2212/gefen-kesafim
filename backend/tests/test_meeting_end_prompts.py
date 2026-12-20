"""The end-of-meeting popup: when it is due under each org setting (meeting_end_prompts.is_due),
and that an org with no setting behaves exactly as before (1 h after the end with
auto-completion on, right away otherwise, shown for 2 hours, once)."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import meeting_end_prompts as mep  # noqa: E402

ADV = "adv-1"
IL = mep.IL


def _m(status="scheduled", end="10:00", **extra):
    return {"id": "m1", "meeting_date": "2026-12-20", "start_time": "09:00", "end_time": end,
            "status": status, "advisor_ids": [ADV], **extra}


def _at(hm, day=20):
    h, m = (int(x) for x in hm.split(":"))
    return datetime(2026, 12, day, h, m, tzinfo=IL)


def _due(m, now, org=None, state=None):
    return mep.is_due(m, state, mep.settings_of(org), ADV, now)


def test_defaults_match_the_old_behavior():
    assert mep.settings_of({}) == {"scope": "scheduled", "delay_minutes": 0, "mode": "times", "dismiss": "allow", "since": None}
    assert mep.settings_of({"auto_complete_meetings_from_activity_enabled": True})["delay_minutes"] == 60
    # Auto-completion off: from the end, for two hours.
    assert not _due(_m(), _at("09:59"))
    assert _due(_m(), _at("10:00")) and _due(_m(), _at("12:00"))
    assert not _due(_m(), _at("12:01"))
    # On: from one hour after, for two hours.
    auto = {"auto_complete_meetings_from_activity_enabled": True}
    assert not _due(_m(), _at("10:59"), auto) and _due(_m(), _at("11:00"), auto) and not _due(_m(), _at("13:01"), auto)


def test_shown_once_unless_until_answered():
    state = {"meeting_key": mep.meeting_key(_m()), "shown_at": "2026-12-20T08:01:00+00:00"}
    assert not _due(_m(), _at("10:30"), state=state)


def test_completed_only_with_scope_always_and_until_offline_reported():
    assert not _due(_m("completed"), _at("10:05"))
    org = {"end_prompt_scope": "always"}
    assert _due(_m("completed"), _at("10:05"), org)
    reported = _m("completed", offline_work_blocks=[{"user_ids": [ADV], "created_by": ADV}])
    assert not _due(reported, _at("10:05"), org)
    # Another advisor's report doesn't answer for this one.
    other = _m("completed", offline_work_blocks=[{"user_ids": ["adv-2"], "created_by": "adv-2"}])
    assert _due(other, _at("10:05"), org)
    assert not _due(_m("cancelled"), _at("10:05"), org)


def test_delay_setting():
    org = {"end_prompt_delay_minutes": 30}
    assert not _due(_m(), _at("10:29"), org) and _due(_m(), _at("10:30"), org)


def test_until_answered_returns_after_snooze_for_a_week_since_turned_on():
    org = {"end_prompt_dismiss": "until_answered", "end_prompt_since": "2026-12-19T00:00:00+00:00"}
    key = mep.meeting_key(_m())
    snoozed = {"meeting_key": key, "shown_at": "x", "snoozed_until": (_at("11:00") + timedelta(minutes=30)).isoformat()}
    assert not _due(_m(), _at("11:10"), org, snoozed)
    assert _due(_m(), _at("11:31"), org, snoozed)
    assert _due(_m(), _at("10:00", day=26), org)
    assert not _due(_m(), _at("10:01", day=27), org)
    # A meeting that ended before the setting was turned on is never asked about.
    assert not _due({**_m(), "meeting_date": "2026-12-18"}, _at("10:00"), org)
    assert not _due(_m(), _at("11:00"), org, {"meeting_key": key, "answered_at": "x"})


def test_moved_meeting_is_asked_again():
    state = {"meeting_key": mep.meeting_key(_m()), "answered_at": "x"}
    assert _due(_m(end="11:00"), _at("11:05"), state=state)
