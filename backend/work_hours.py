"""Working hours for booking meetings — organizations.work_hours (JSONB):
{"days": {"0": ["08:00", "16:00"], …}, "advisors": {advisor_id: {"0": [...], …}}}.
Weekday keys are "0" = Sunday … "6" = Saturday; a missing day = not working that day. An
advisor's override replaces the whole org week for them. NULL = the hours every link offered
before this existed (booking_token_logic.DIRECT_BOOKING_*: Sun–Thu 08:00–16:00).

Used by: link creation (link_window → the token's scheduling_window), the booking page (each
advisor's time outside their hours is busy — off_hours_blocks, merged like field days in
meeting_booking_router._local_meeting_busy_*) and the round's capacity check (round_capacity).
"""
from __future__ import annotations

from datetime import date, timedelta

import booking_token_logic

STEP = 30  # minutes


def _default_week() -> dict[str, list[str]]:
    start, end = booking_token_logic.DIRECT_BOOKING_START_HOUR, booking_token_logic.DIRECT_BOOKING_END_HOUR
    return {str(d): [f"{start:02d}:00", f"{end:02d}:00"] for d in booking_token_logic.DIRECT_BOOKING_DAYS_OF_WEEK}


DEFAULT_WEEK = _default_week()


def to_min(value) -> int | None:
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":" or not (value[:2] + value[3:]).isdigit():
        return None
    h, m = int(value[:2]), int(value[3:])
    if h > 24 or m > 59 or (h == 24 and m) or m % STEP:
        return None
    return h * 60 + m


def hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def normalize_week(value) -> dict[str, list[str]]:
    """Only weekdays "0".."6" with a valid ["HH:MM", "HH:MM"] (half-hour steps, start < end)."""
    out = {}
    if not isinstance(value, dict):
        return out
    for d in map(str, range(7)):
        pair = value.get(d)
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            lo, hi = to_min(pair[0]), to_min(pair[1])
            if lo is not None and hi is not None and lo < hi:
                out[d] = [hhmm(lo), hhmm(hi)]
    return out


def normalize(value, allowed_advisors: set[str] | None = None) -> dict | None:
    """A stored value, cleaned. None stays None (the default week). Advisors outside
    allowed_advisors (when given — the caller's org) are dropped."""
    if value is None:
        return None
    if not isinstance(value, dict):
        return None
    advisors = {}
    for aid, week in (value.get("advisors") or {}).items():
        if allowed_advisors is not None and aid not in allowed_advisors:
            continue
        if isinstance(week, dict):
            advisors[aid] = normalize_week(week)
    return {"days": normalize_week(value.get("days")), "advisors": advisors}


def org_week(wh: dict | None) -> dict[str, list[str]]:
    return DEFAULT_WEEK if wh is None else (wh.get("days") or {})


def advisor_week(wh: dict | None, advisor_id: str) -> dict[str, list[str]]:
    if wh and advisor_id in (wh.get("advisors") or {}):
        return wh["advisors"][advisor_id]
    return org_week(wh)


def _sunday_based(d: date) -> int:
    return (d.weekday() + 1) % 7


def day_window(week: dict[str, list[str]], day) -> tuple[int, int] | None:
    """(start, end) in minutes of the day, or None when not a working day."""
    if isinstance(day, str):
        day = date.fromisoformat(day[:10])
    pair = week.get(str(_sunday_based(day)))
    return (to_min(pair[0]), to_min(pair[1])) if pair else None


def link_window(wh: dict | None) -> dict:
    """A link's scheduling_window: every day someone works, from the earliest start to the latest
    end (whole hours). Each advisor's own hours are applied on the booking page (off_hours_blocks)."""
    weeks = [org_week(wh), *((wh or {}).get("advisors") or {}).values()]
    pairs = [(int(d), to_min(p[0]), to_min(p[1])) for w in weeks for d, p in w.items()]
    if not pairs:
        return {"days_of_week": list(booking_token_logic.DIRECT_BOOKING_DAYS_OF_WEEK),
                "start_hour": booking_token_logic.DIRECT_BOOKING_START_HOUR, "end_hour": booking_token_logic.DIRECT_BOOKING_END_HOUR}
    return {"days_of_week": sorted({d for d, _lo, _hi in pairs}),
            "start_hour": min(lo for _d, lo, _hi in pairs) // 60,
            "end_hour": -(-max(hi for _d, _lo, hi in pairs) // 60)}


def off_hours_blocks(week: dict[str, list[str]], start: str, end: str) -> list[dict]:
    """The time outside the working hours, as busy blocks ({"start","end"} local ISO, like
    graph_client.get_freebusy), for every day from start to end: a day off whole, a working day
    before its start and after its end."""
    out = []
    d, last = date.fromisoformat(start[:10]), date.fromisoformat(end[:10])
    while d <= last:
        iso = d.isoformat()
        window = day_window(week, d)
        if window is None:
            out.append({"start": f"{iso}T00:00:00", "end": f"{iso}T23:59:59"})
        else:
            lo, hi = window
            if lo > 0:
                out.append({"start": f"{iso}T00:00:00", "end": f"{iso}T{hhmm(lo)}:00"})
            if hi < 24 * 60:
                out.append({"start": f"{iso}T{hhmm(hi)}:00", "end": f"{iso}T23:59:59"})
        d += timedelta(days=1)
    return out


def summary(wh: dict | None) -> str:
    """"א'–ד' 08:00–16:00, ה' 08:00–13:00" — consecutive days with the same hours grouped."""
    names = ["א'", "ב'", "ג'", "ד'", "ה'", "ו'", "ש'"]
    week = org_week(wh)
    groups: list[list] = []
    for d in range(7):
        pair = week.get(str(d))
        if pair and groups and groups[-1][1] == d - 1 and groups[-1][2] == pair:
            groups[-1][1] = d
        elif pair:
            groups.append([d, d, pair])
    return ", ".join(f"{names[a]}{'' if a == b else '–' + names[b]} {p[0]}–{p[1]}" for a, b, p in groups) or "אין ימי עבודה"


def fetch(db, org_id: str) -> dict | None:
    """The org's stored work hours (None = the default week). Non-fatal: a failed read is the
    default week, as every link was before this setting existed."""
    try:
        rows = db.table("organizations").select("work_hours").eq("id", org_id).execute().data or []
        return normalize(rows[0].get("work_hours")) if rows else None
    except Exception:
        return None
