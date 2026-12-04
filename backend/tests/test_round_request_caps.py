"""'צור משימה לסבב': a task may ask a school for fewer meetings of a type in a month than the round
(meeting_overrides[sid]["request_caps"]) — never more, and never with a malformed value."""
from routers.tasks_router import _apply_request_caps, _clean_request_caps


def test_clean_keeps_only_well_formed_caps_and_other_overrides():
    cleaned = _clean_request_caps({"s1": {
        "request_caps": {"12|gefen": 1, "*|current": 0, "x|gefen": 1, "01|bogus": 2, "02|current": "3", "03|district": True,
                         "04|takuma": 999},
        "gefen": {"advisor_ids": ["a"]},
    }})
    assert cleaned == {"s1": {"gefen": {"advisor_ids": ["a"]}, "request_caps": {"12|gefen": 1, "*|current": 0}}}


def test_clean_without_caps_is_unchanged():
    assert _clean_request_caps(None) is None
    assert _clean_request_caps({"s1": {"gefen": {"advisor_ids": ["a"]}}}) == {"s1": {"gefen": {"advisor_ids": ["a"]}}}


def test_cap_keeps_the_first_of_each_month_and_type():
    ranges = [
        {"key": "p", "round_month": "12", "service_type": "current", "meeting_type": "physical"},
        {"key": "r", "round_month": "12", "service_type": "current", "meeting_type": "remote"},
        {"key": "g", "round_month": "01", "service_type": "gefen", "meeting_type": "remote"},
        {"key": "w", "round_month": None, "service_type": "gefen", "meeting_type": "remote"},
    ]
    # The in-person request comes first in its month, so it is the one kept.
    assert [r["key"] for r in _apply_request_caps(ranges, {"12|current": 1})] == ["p", "g", "w"]
    assert [r["key"] for r in _apply_request_caps(ranges, {"*|gefen": 0, "01|gefen": 0})] == ["p", "r"]
    assert _apply_request_caps(ranges, None) == ranges
