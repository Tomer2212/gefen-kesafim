""""מה אם" (stage 3ב-3א): tries changes to a round's "שעות ליועצים" check without saving anything.

clean(...) turns the page's list of changes into a changed copy of the round's school_plan
(`meetings`) — the very fields "להחיל" saves (advisor_swap / lengths / months / physical, read by
meeting_rounds.plan_advisors / plan_length) — plus what is only "as if" (field days, ignored events:
capacity_for(sim=...)). Pure: POST /rounds/{id}/capacity/simulate runs the check before / after and
writes nothing; POST /rounds/{id}/capacity/apply saves the same `meetings`.

Changes (each on the line's advisor and month):
- move_advisor {school_id, part, to_advisor_id} — that part's meetings go to another advisor (this round only)
- length {school_id?, part?, minutes} — that month's meeting length of one part, or (no school) of all the advisor's
- move_month {school_id, part, from, to, count} — meetings to another month of the round
- to_remote {school_id, part, month} — an in-person month becomes remote
- add_field_day {day, from?, to?} — a field day "as if"
- ignore_event {day, from, to} — a calendar event "as if" it were cancelled (by its date and hours)
- reset {school_id, part} — back to the card: drops the round's own advisor and lengths of that part
"""
from __future__ import annotations

import copy
import re

MAX_CHANGES = 20
MIN_LENGTH, MAX_LENGTH = 15, 240
_HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
KINDS = ("move_advisor", "length", "move_month", "to_remote", "add_field_day", "ignore_event", "reset")


def clean(changes: list, *, plan: dict, months: list[str], start: str, end: str, advisor_id: str,
          org_advisor_ids: set[str], line_month: str | None = None,
          line_parts: list[tuple[str, str]] | None = None) -> tuple[dict, dict, list[dict], set[str], list[dict]]:
    """(sim, meetings, kept changes, affected advisors, rejected [{index, reason}]). A change that
    doesn't fit the round (school not in it, another org's advisor, a month or day outside the
    round, a length out of 15–240) is dropped and reported, never guessed. line_parts = the
    (school, part) meetings of the line's advisor and month — "all of the advisor's meetings"."""
    sim: dict = {"contrib": True, "field_days": {}, "ignore_events": {}}
    meetings = copy.deepcopy(plan or {})
    kept, rejected, affected = [], [], {advisor_id}

    def part_entries(c):
        """The plan entries a change of this (school, part) touches — a combined גפן+שוטף meeting
        ("gefen_current", one line of the check: rounds_router._meeting_units) is both of its parts."""
        sid, part = c.get("school_id"), c.get("part")
        if not isinstance(sid, str) or not isinstance(part, str):
            return []
        parts = ["gefen", "current"] if part == "gefen_current" else [part]
        found = [(meetings.get(sid) or {}).get(p) for p in parts]
        return found if all(isinstance(e, dict) for e in found) else []

    def part_entry(c):
        found = part_entries(c)
        return found[0] if found else None

    for i, c in enumerate((changes or [])[:MAX_CHANGES]):
        kind = (c or {}).get("kind")
        reason = None
        if kind not in KINDS:
            reason = "kind"
        elif kind in ("move_advisor", "move_month", "to_remote", "reset") or (kind == "length" and c.get("school_id")):
            if part_entry(c) is None:
                reason = "school"
            elif kind != "reset" and line_parts is not None and (c.get("school_id"), c.get("part")) not in set(line_parts):
                reason = "school"  # not one of this advisor's meetings that month — it would change nothing here
        if reason is None and kind == "move_advisor":
            to = c.get("to_advisor_id")
            if to not in org_advisor_ids or to == advisor_id:
                reason = "advisor"
            else:
                for entry in part_entries(c):
                    entry["advisor_swap"] = {**(entry.get("advisor_swap") or {}), advisor_id: to}
                affected.add(to)
        elif reason is None and kind == "length":
            minutes = c.get("minutes")
            if not isinstance(minutes, int) or not MIN_LENGTH <= minutes <= MAX_LENGTH:
                reason = "minutes"
            elif c.get("school_id"):
                for entry in part_entries(c):
                    entry["lengths"] = {**(entry.get("lengths") or {}), line_month: minutes}
            else:
                for sid, part in line_parts or []:
                    for entry in part_entries({"school_id": sid, "part": part}):
                        entry["lengths"] = {**(entry.get("lengths") or {}), line_month: minutes}
        elif reason is None and kind == "move_month":
            entries, frm, to, count = part_entries(c), c.get("from"), c.get("to"), c.get("count")
            if frm not in months or to not in months or frm == to:
                reason = "month"
            elif not isinstance(count, int) or count < 1 or any(count > int((e.get("months") or {}).get(frm) or 0) for e in entries):
                reason = "count"
            else:
                for entry in entries:  # a combined meeting moves in both of its parts
                    months_now = dict(entry.get("months") or {})
                    months_now[frm] = int(months_now.get(frm) or 0) - count
                    months_now[to] = int(months_now.get(to) or 0) + count
                    entry["months"] = {m: n for m, n in months_now.items() if n}
                    entry["planned_in"] = sum(entry["months"].values())
                    _tidy(entry)
        elif reason is None and kind == "to_remote":
            entries = part_entries(c)
            if not any(c.get("month") in (e.get("physical") or []) for e in entries):
                reason = "month"
            else:
                for entry in entries:
                    entry["physical"] = [m for m in entry.get("physical") or [] if m != c["month"]]
                    _tidy(entry)
        elif reason is None and kind == "add_field_day":
            day, frm, to = c.get("day"), c.get("from"), c.get("to")
            if not (isinstance(day, str) and _DAY.fullmatch(day) and start <= day <= end and day[5:7] in months):
                reason = "day"
            elif (frm or to) and not (isinstance(frm, str) and isinstance(to, str) and _HHMM.fullmatch(frm)
                                      and _HHMM.fullmatch(to) and frm < to):
                reason = "hours"
            else:
                sim["field_days"].setdefault(advisor_id, []).append({"day": day, "from": frm, "to": to})
        elif reason is None and kind == "reset":
            entries = part_entries(c)
            if not any(e.get("advisor_swap") or e.get("lengths") for e in entries):
                reason = "nothing"
            else:
                for entry in entries:
                    affected |= set((entry.get("advisor_swap") or {}).values()) | set(entry.get("advisor_swap") or {})
                    entry.pop("advisor_swap", None)
                    entry.pop("lengths", None)
        elif reason is None and kind == "ignore_event":
            day, frm, to = c.get("day"), c.get("from"), c.get("to")
            if not (isinstance(day, str) and _DAY.fullmatch(day) and isinstance(frm, str) and isinstance(to, str)
                    and _HHMM.fullmatch(frm) and _HHMM.fullmatch(to)):
                reason = "event"
            else:
                sim["ignore_events"].setdefault(advisor_id, []).append((day, frm, to))
        if reason:
            rejected.append({"index": i, "reason": reason})
        else:
            kept.append(c)
    return sim, meetings, kept, affected, rejected


def _tidy(entry: dict) -> None:
    """In person only in months that still have a meeting (never more of them than the month has);
    field days only of in-person months."""
    months = entry.get("months") or {}
    have = {m for m, n in months.items() if n}
    if isinstance(entry.get("physical"), list):
        entry["physical"] = [m for m in entry["physical"] if m in have]
    keep = set(entry.get("physical") or [])
    if isinstance(entry.get("physical_counts"), dict):
        entry["physical_counts"] = {m: min(int(k), int(months[m])) for m, k in entry["physical_counts"].items() if m in keep}
        if not entry["physical_counts"]:
            entry.pop("physical_counts")
    for field in ("field_days", "field_day_offer", "field_day_hours", "field_day_offer_hours"):
        if isinstance(entry.get(field), dict):
            entry[field] = {m: v for m, v in entry[field].items() if m in keep}


def changed_parts(before: dict, after: dict) -> list[tuple[str, str]]:
    """(school, part) whose entry "להחיל" changes."""
    return [(sid, part) for sid, parts in (after or {}).items() for part, e in (parts or {}).items()
            if ((before or {}).get(sid) or {}).get(part) != e]


def advisors_with_access(schools: list[dict], links: list[dict], advisor_ids: list[str]) -> dict[str, list[str]]:
    """{school_id: [advisor ids who can see it]} — the same rule as
    schools_router._advisor_has_access_to_school_row (restrict_access_to null / listed, or an
    advisor_schools row), for many schools and advisors at once."""
    linked: dict[str, set[str]] = {}
    for r in links:
        linked.setdefault(r["school_id"], set()).add(r["advisor_id"])
    out = {}
    for s in schools:
        rat = s.get("restrict_access_to")
        out[s["id"]] = [a for a in advisor_ids if rat is None or a in (rat or []) or a in linked.get(s["id"], set())]
    return out
