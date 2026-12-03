"""'למה חסר זמן?' (stage 3ב-2ב): why an advisor's line in a round's "שעות ליועצים" check got short.

The daily check (round_capacity_daily) keeps, per line ("advisor|MM|remote|physical"), a baseline:
the details (rounds_router.capacity_for(with_details=True)) of the last check in which the line was
fine. When the line is at risk / short, explain(baseline, now) tells what changed since then — never
"since yesterday", so a "לבדוק עכשיו" later the same day doesn't wipe the answer.

Pure: no database. Returns data only (the page words it). A private event never has a title here
(capacity_for drops it before anything is stored).
"""
from __future__ import annotations

from datetime import date

import work_hours


def _event_key(e: dict) -> tuple:
    return (e.get("day"), e.get("from"), e.get("to"), e.get("title") or "", bool(e.get("ours")))


def _event_out(e: dict) -> dict:
    return {"day": e.get("day"), "from": e.get("from"), "to": e.get("to"), "title": e.get("title"),
            "private": bool(e.get("private")), "ours": bool(e.get("ours"))}


def _window(week: dict | None, day: str):
    return work_hours.day_window(week if week is not None else work_hours.DEFAULT_WEEK, date.fromisoformat(day))


def _calendar_changes(base_events: list[dict], now_events: list[dict]) -> dict[str, dict]:
    """Per day: events added / removed / moved (same Outlook id, another time)."""
    base_keys = {_event_key(e): e for e in base_events}
    now_keys = {_event_key(e): e for e in now_events}
    removed = [e for k, e in base_keys.items() if k not in now_keys]
    added = [e for k, e in now_keys.items() if k not in base_keys]
    by_day: dict[str, dict] = {}
    moved_ids = {e["id"] for e in removed if e.get("id")} & {e["id"] for e in added if e.get("id")}
    for e in added:
        kind = "moved_in" if e.get("id") in moved_ids else "added"
        by_day.setdefault(e["day"], {"added": [], "removed": [], "moved_in": [], "moved_out": []})[kind].append(_event_out(e))
    for e in removed:
        kind = "moved_out" if e.get("id") in moved_ids else "removed"
        by_day.setdefault(e["day"], {"added": [], "removed": [], "moved_in": [], "moved_out": []})[kind].append(_event_out(e))
    return by_day


def explain(baseline: dict | None, now: dict | None, kind: str = "remote") -> dict | None:
    """{since, first, supply_delta_min, demand_delta_min, items: [...]} — items sorted by their
    effect, biggest loss first. minutes < 0 = less free time (or more demand: see demand items).
    baseline None = the line was never fine: a summary of what takes the time instead."""
    if not now:
        return None
    if not baseline or not baseline.get("details"):
        busy = sum(_minutes(e) for e in now.get("events") or [] if e.get("day") in (now.get("days") or {}))
        return {"since": None, "first": True, "busy_min": busy, "items": []}
    base = baseline["details"]
    items: list[dict] = []
    b_days, n_days = base.get("days") or {}, now.get("days") or {}
    today = now.get("today") or ""
    week_changed = (base.get("week") or None) != (now.get("week") or None)
    # A meeting of the round booked since then takes calendar time AND lowers what is asked — it
    # changes nothing, so it is not a reason: its event leaves the calendar changes and both sides
    # are evened out (listed once, as "booked").
    base_ids = {b.get("id") for b in base.get("booked") or []}
    newly_booked = [b for b in now.get("booked") or [] if b.get("id") not in base_ids]
    now_events, neutral, neutral_min = list(now.get("events") or []), {}, 0
    base_keys = {_event_key(e) for e in base.get("events") or []}
    for b in newly_booked:
        for e in now_events:
            if (e.get("ours") and e.get("day") == b.get("date") and e.get("title") in (b.get("school"), None)
                    and _event_key(e) not in base_keys):
                now_events.remove(e)
                neutral[e["day"]] = neutral.get(e["day"], 0) + _minutes(e)
                neutral_min += _minutes(e)
                break
    cal = _calendar_changes(base.get("events") or [], now_events) if kind == "remote" else {}
    supply_adjust = 0
    passed_days, passed_min, other_min = 0, 0, 0
    new_blocked = set(now.get("blocked") or []) - set(base.get("blocked") or [])
    new_field = set(now.get("field_days") or []) - set(base.get("field_days") or [])
    for d in sorted(set(b_days) | set(n_days)):
        diff = (n_days.get(d) or 0) - (b_days.get(d) or 0)
        if neutral.get(d) and diff < 0:
            back = min(neutral[d], -diff)
            diff += back
            supply_adjust += back
        if d < today or (d == today and d in b_days and diff < 0 and not cal.get(d)):
            if d in b_days and diff < 0:
                passed_days += 1 if d < today else 0
                passed_min += diff
            continue
        if not diff and not cal.get(d):
            continue
        if kind == "physical":
            items.append({"kind": "field_day_removed" if d not in n_days else "field_day_added" if d not in b_days
                          else "field_day_hours", "day": d, "minutes": diff})
        elif d in new_blocked and diff <= 0:
            items.append({"kind": "blocked", "day": d, "minutes": diff})
        elif d in new_field and diff <= 0:
            items.append({"kind": "field_day", "day": d, "minutes": diff})
        elif week_changed and _window(base.get("week"), d) != _window(now.get("week"), d) and not cal.get(d):
            items.append({"kind": "work_hours", "day": d, "minutes": diff,
                          "hours": _window(now.get("week"), d)})
        elif cal.get(d):
            items.append({"kind": "calendar", "day": d, "minutes": diff, **cal[d]})
        else:
            other_min += diff
    if passed_min:
        items.append({"kind": "passed", "days": passed_days, "minutes": passed_min})
    if other_min:
        items.append({"kind": "other", "minutes": other_min})

    # Demand side: more asked = a negative effect (minutes < 0 means "less time left").
    now_ids = {b.get("id") for b in now.get("booked") or []}
    cancelled = [b for b in base.get("booked") or [] if b.get("id") not in now_ids]
    for b in cancelled:
        items.append({"kind": "cancelled", "school": b.get("school"), "date": b.get("date")})
    demand_adjust = neutral_min if kind == "remote" else 0
    if newly_booked and kind == "remote":  # in person a booking only lowers what is asked (a gain, listed as such)
        items.append({"kind": "booked", "count": len(newly_booked), "minutes": 0,
                      "schools": sorted({b.get("school") or "" for b in newly_booked} - {""})})
    for key, item_kind in (("round_min", "round_demand"), ("self_min", "self_demand"), ("other_min", "other_requests"),
                           ("travel_min", "travel")):
        diff = (now.get(key) or 0) - (base.get(key) or 0)
        if item_kind == "round_demand":
            diff += demand_adjust
        if diff:
            item = {"kind": item_kind, "minutes": -diff}
            if item_kind == "round_demand" and cancelled:
                item["cancelled"] = len(cancelled)  # part of it is the cancelled meetings listed apart
            items.append(item)

    supply_delta = sum(n_days.values()) - sum(b_days.values()) + supply_adjust
    demand_delta = sum((now.get(k) or 0) - (base.get(k) or 0) for k in ("round_min", "self_min", "other_min", "travel_min")) + demand_adjust
    items.sort(key=lambda i: (i.get("minutes") is None, i.get("minutes") or 0))
    return {"since": baseline.get("at"), "first": False, "supply_delta_min": supply_delta,
            "demand_delta_min": demand_delta, "items": items}


def _minutes(e: dict) -> int:
    try:
        return max(0, (int(e["to"][:2]) * 60 + int(e["to"][3:5])) - (int(e["from"][:2]) * 60 + int(e["from"][3:5])))
    except (KeyError, ValueError, TypeError):
        return 0


def main_reason(why: dict | None) -> str | None:
    """One short Hebrew reason for the bell notification — never an event's title."""
    if not why:
        return None
    if why.get("first"):
        return "היומן היה כמעט מלא כבר בבדיקה הראשונה" if why.get("status") == "risk" else "היה חסר זמן כבר בבדיקה הראשונה"
    losses = [i for i in why["items"] if (i.get("minutes") or 0) < 0 or i["kind"] == "cancelled"]
    if not losses:
        return None
    top = losses[0]
    hours = lambda m: f"{round(abs(m) / 60, 1):g}"
    return {
        "calendar": f"נוספו אירועים ביומן ({hours(top.get('minutes') or 0)} שעות)",
        "passed": "עברו ימי עבודה בלי שנקבעו פגישות",
        "blocked": "נוסף תאריך חסום",
        "field_day": "נוסף יום שטח",
        "work_hours": "שעות העבודה השתנו",
        "cancelled": "פגישה שנקבעה בוטלה או הוזזה",
        "round_demand": "נוספו פגישות שצריך לקבוע",
        "self_demand": "נוספו פגישות שהיועץ קובע לעצמו",
        "other_requests": "נוספו בקשות פתוחות ממשימות אחרות",
        "travel": "נוסף זמן נסיעה בין פגישות",
        "field_day_removed": "נמחק יום שטח",
        "field_day_hours": "השעות של יום שטח קוצרו",
    }.get(top["kind"])
