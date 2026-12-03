"""Supply vs. demand of a round ("היצע מול ביקוש"): per advisor and month, the meeting hours the
round asks of them against the time they have — free calendar time for remote meetings, field-day
hours for in-person ones. Pure functions; rounds_router.capacity_preview gathers the data.

- Remote supply: the advisor's working days and hours (work_hours.py — the org's week or their
  own override, the hours the booking links offer) from today, minus org-wide blocked dates; busy = Outlook + our scheduled meetings + field
  days (an advisor in the field takes no remote meeting, as on the booking page). Only a free gap
  a meeting fits in counts (3 hours + a 5-minute hole = 3 hours).
- In-person supply: the advisor's field days in the month — the hours set for a day on the board
  (field_day_offer_hours, the union over its rows), else hours_per_day.
- A calendar that couldn't be read is "unknown", never free.
"""
from __future__ import annotations

from datetime import date, timedelta

import slot_policy
import work_hours

RISK_SHARE = 0.85  # more than this share of the time asked = "risk"


def working_dates(start: date, end: date, today: date, blocked: set[str], week: dict | None = None) -> list[str]:
    """The days a remote meeting can be booked on: the advisor's working days (week — none = the
    default week), from today, not blocked."""
    week = work_hours.DEFAULT_WEEK if week is None else week
    out, d = [], max(start, today)
    while d <= end:
        if work_hours.day_window(week, d) and d.isoformat() not in blocked:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def free_minutes(day_iso: str, blocks: list[dict], min_len: int, now_min: int | None = None,
                 work_start: int = 8 * 60, work_end: int = 16 * 60) -> int:
    """Free working time of one day in gaps of at least min_len minutes. now_min (today only):
    the time already gone is busy."""
    busy = slot_policy.day_intervals(day_iso, blocks)
    if now_min is not None:
        busy.append((0, now_min))
    return sum(e - s for s, e in slot_policy._free_gaps(busy, work_start, work_end) if e - s >= max(1, min_len))


def free_by_day(dates: list[str], blocks: list[dict], min_len: int, today_iso: str, now_min: int,
                week: dict | None = None) -> dict[str, int]:
    """remote_supply per day ({date: free minutes}) — what "למה?" compares day by day."""
    week = work_hours.DEFAULT_WEEK if week is None else week
    out = {}
    for d in dates:
        window = work_hours.day_window(week, d)
        if window:
            out[d] = free_minutes(d, blocks, min_len, now_min if d == today_iso else None, *window)
    return out


def remote_supply(dates: list[str], blocks: list[dict], min_len: int, today_iso: str, now_min: int,
                  week: dict | None = None) -> int:
    return sum(free_by_day(dates, blocks, min_len, today_iso, now_min, week).values())


def _hhmm(value: str) -> int:
    return int(value[:2]) * 60 + int(value[3:5])


def union_minutes(ranges: list[list[str]]) -> int:
    """Total length of the union of ["HH:MM", "HH:MM"] ranges."""
    spans = sorted((_hhmm(a), _hhmm(b)) for a, b in ranges if _hhmm(b) > _hhmm(a))
    total, cur_s, cur_e = 0, None, None
    for s, e in spans:
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    return total + ((cur_e - cur_s) if cur_e is not None else 0)


def physical_supply(field_days: list[str], hours_by_day: dict[str, list[list[str]]], hours_per_day: float) -> int:
    default = int(round((hours_per_day or 6) * 60))
    return sum(union_minutes(hours_by_day[d]) if hours_by_day.get(d) else default for d in field_days)


def spread_over_months(start: str, end: str, minutes: int, windows: dict[str, tuple[date, date]]) -> dict[str, int]:
    """A request's minutes split over the round's months by the share of its days in each."""
    try:
        a, b = date.fromisoformat(start[:10]), date.fromisoformat(end[:10])
    except (TypeError, ValueError):
        return {}
    total = (b - a).days + 1
    if total <= 0:
        return {}
    out = {}
    for month, (lo, hi) in windows.items():
        days = (min(b, hi) - max(a, lo)).days + 1
        if days > 0:
            out[month] = round(minutes * days / total)
    return out


def status(demand: int, supply: int | None) -> str:
    """ok / risk (over 85% of the time) / short (more than the time) / unknown (no calendar)."""
    if demand <= 0:
        return "ok"
    if supply is None:
        return "unknown"
    if demand > supply:
        return "short"
    if demand > supply * RISK_SHARE:
        return "risk"
    return "ok"
