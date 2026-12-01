"""Planning a round's field days ("ימי שטח"): which in-person meetings each advisor has in each
month, where (city) and for how long; a suggested set of days grouped by advisor and city; and
the check that every in-person meeting is assigned at least one day on which all of its visiting
advisors are in the field. Pure functions — rounds_router feeds them, tests call them directly.

A "meeting" here = one school + part + month of the round (its count may be > 1; they share days):
{key, school_id, school_name, city, part, month, advisor_ids (visiting), minutes (all of them), count}.
A school books such a meeting only on the days assigned to it (school_plan[sid][part].field_days).
"""
from __future__ import annotations

from datetime import date, timedelta

DEFAULT_HOURS_PER_DAY = 6
# Python weekday(): Monday=0 … Sunday=6. Field days are suggested Sunday–Thursday.
WORK_WEEKDAYS = {6, 0, 1, 2, 3}


def meeting_key(school_id: str, part: str, month: str) -> str:
    return f"{school_id}|{part}|{month}"


def summarize(meetings: list[dict]) -> dict:
    """Totals of one period: all, per city and per advisor (a meeting with two visiting advisors
    counts for each of them)."""
    by_city: dict[str, dict] = {}
    by_advisor: dict[str, dict] = {}
    for m in meetings:
        city = m.get("city") or ""
        c = by_city.setdefault(city, {"city": city, "meetings": 0, "minutes": 0, "schools": []})
        c["meetings"] += m["count"]
        c["minutes"] += m["minutes"]
        if m["school_name"] not in c["schools"]:
            c["schools"].append(m["school_name"])
        for aid in m["advisor_ids"] or ["__none__"]:
            a = by_advisor.setdefault(aid, {"advisor_id": aid, "meetings": 0, "minutes": 0, "cities": []})
            a["meetings"] += m["count"]
            a["minutes"] += m["minutes"]
            if city not in a["cities"]:
                a["cities"].append(city)
    return {
        "meetings": sum(m["count"] for m in meetings), "minutes": sum(m["minutes"] for m in meetings),
        "by_city": sorted(by_city.values(), key=lambda c: -c["minutes"]),
        "by_advisor": sorted(by_advisor.values(), key=lambda a: -a["minutes"]),
    }


def days_needed(minutes: int, hours_per_day: float) -> int:
    per_day = max(60, int(round((hours_per_day or DEFAULT_HOURS_PER_DAY) * 60)))
    return -(-int(minutes) // per_day) if minutes else 0


def _candidate_dates(start: date, end: date, taken: set[str]) -> list[str]:
    out, d = [], start
    while d <= end:
        if d.weekday() in WORK_WEEKDAYS and d.isoformat() not in taken:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _spread(candidates: list[str], n: int) -> list[str]:
    """n dates picked evenly over the candidates (fewer when there aren't enough)."""
    if n <= 0 or not candidates:
        return []
    if n >= len(candidates):
        return list(candidates)
    if n == 1:
        return [candidates[len(candidates) // 2]]
    return [candidates[round(i * (len(candidates) - 1) / (n - 1))] for i in range(n)]


def suggest(meetings: list[dict], existing_days: dict[str, list[str]], start: date, end: date,
            hours_per_day: float = DEFAULT_HOURS_PER_DAY, today: date | None = None) -> list[dict]:
    """Suggested field days of one period: per group of visiting advisors and city, as many days as
    their meetings' hours need, on Sun–Thu dates spread over the period from today on, never on a
    day one of them already has. Each day lists the meetings it would take (filled in order, up to
    the hours of a day). [{date, advisor_ids, city, meeting_keys, minutes}] — nothing is saved."""
    today = today or date.today()
    start = max(start, today)
    capacity = max(60, int(round((hours_per_day or DEFAULT_HOURS_PER_DAY) * 60)))
    groups: dict[tuple, list[dict]] = {}
    for m in meetings:
        if not m["advisor_ids"]:
            continue
        groups.setdefault((tuple(sorted(m["advisor_ids"])), m.get("city") or ""), []).append(m)
    proposed: dict[str, set[str]] = {aid: set(days) for aid, days in existing_days.items()}
    out: list[dict] = []
    for (advisors, city), items in sorted(groups.items(), key=lambda g: (g[0][0], -sum(m["minutes"] for m in g[1]))):
        n = days_needed(sum(m["minutes"] for m in items), hours_per_day)
        taken = set().union(*(proposed.get(aid, set()) for aid in advisors))
        dates = _spread(_candidate_dates(start, end, taken), n)
        if not dates:
            continue
        days = [{"date": d, "advisor_ids": list(advisors), "city": city, "meeting_keys": [], "minutes": 0} for d in dates]
        i = 0
        for m in sorted(items, key=lambda m: -m["minutes"]):
            # Next day with room; the last day takes the rest (over capacity is only warned about).
            while i < len(days) - 1 and days[i]["minutes"] + m["minutes"] > capacity and days[i]["meeting_keys"]:
                i += 1
            days[i]["meeting_keys"].append(m["key"])
            days[i]["minutes"] += m["minutes"]
        for d in days:
            for aid in advisors:
                proposed.setdefault(aid, set()).add(d["date"])
        out += days
    return sorted(out, key=lambda d: (d["date"], d["city"]))


def _span(hours) -> int | None:
    try:
        (h1, m1), (h2, m2) = (map(int, hours[0].split(":")), map(int, hours[1].split(":")))
    except (TypeError, ValueError, IndexError, AttributeError):
        return None
    return (h2 * 60 + m2) - (h1 * 60 + m1)


def validate(meetings: list[dict], assignments: dict[str, list[str]], field_days: dict[str, list[str]]) -> list[dict]:
    """Meetings a school couldn't book: no day assigned ("none"), every assigned day misses a
    field day of one of its visiting advisors ("not_field_day"), or every such day's hours
    (m["day_hours"]) are shorter than the meeting ("short_hours")."""
    problems = []
    for m in meetings:
        days = assignments.get(m["key"]) or []
        if not days:
            problems.append({"key": m["key"], "reason": "none"})
            continue
        usable = [d for d in days if all(d in set(field_days.get(aid) or []) for aid in m["advisor_ids"])]
        if not usable:
            problems.append({"key": m["key"], "reason": "not_field_day"})
            continue
        hours = m.get("day_hours") or {}
        length = m.get("length") or 0
        if all(d in hours and (_span(hours[d]) or 0) < length for d in usable):
            problems.append({"key": m["key"], "reason": "short_hours"})
    return problems
