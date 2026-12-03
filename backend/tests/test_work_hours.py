"""Working hours for booking meetings (work_hours.py). Fully offline."""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import work_hours as wh  # noqa: E402


def test_normalize_keeps_only_valid_half_hours_and_org_advisors():
    raw = {"days": {"0": ["08:00", "16:00"], "4": ["08:00", "13:00"], "5": ["10:00", "09:00"], "6": ["08:15", "12:00"], "9": ["08:00", "10:00"]},
           "advisors": {"a1": {"1": ["09:00", "14:30"]}, "stranger": {"1": ["09:00", "10:00"]}}}
    out = wh.normalize(raw, {"a1"})
    assert out == {"days": {"0": ["08:00", "16:00"], "4": ["08:00", "13:00"]}, "advisors": {"a1": {"1": ["09:00", "14:30"]}}}
    assert wh.normalize(None) is None


def test_weeks_and_day_window():
    stored = {"days": {"4": ["08:00", "13:00"]}, "advisors": {"a1": {"0": ["09:00", "12:00"]}}}
    assert wh.org_week(None) == wh.DEFAULT_WEEK
    assert wh.day_window(wh.org_week(stored), "2099-12-03") == (480, 780)  # a Thursday
    assert wh.day_window(wh.org_week(stored), "2099-12-01") is None        # Tuesday: off
    assert wh.advisor_week(stored, "a1") == {"0": ["09:00", "12:00"]}
    assert wh.advisor_week(stored, "a2") == {"4": ["08:00", "13:00"]}


def test_link_window_covers_everyone():
    assert wh.link_window(None) == {"days_of_week": [0, 1, 2, 3, 4], "start_hour": 8, "end_hour": 16}
    stored = {"days": {"0": ["08:30", "15:00"]}, "advisors": {"a1": {"5": ["07:00", "16:30"]}}}
    assert wh.link_window(stored) == {"days_of_week": [0, 5], "start_hour": 7, "end_hour": 17}


def test_off_hours_blocks():
    week = {"4": ["08:00", "13:00"]}
    blocks = wh.off_hours_blocks(week, "2099-12-02", "2099-12-03")  # Wed off, Thu 08-13
    assert blocks == [
        {"start": "2099-12-02T00:00:00", "end": "2099-12-02T23:59:59"},
        {"start": "2099-12-03T00:00:00", "end": "2099-12-03T08:00:00"},
        {"start": "2099-12-03T13:00:00", "end": "2099-12-03T23:59:59"},
    ]


def test_summary_groups_days():
    assert wh.summary(None) == "א'–ה' 08:00–16:00"
    assert wh.summary({"days": {"0": ["08:00", "16:00"], "1": ["08:00", "16:00"], "4": ["08:00", "13:00"]}}) == "א'–ב' 08:00–16:00, ה' 08:00–13:00"
