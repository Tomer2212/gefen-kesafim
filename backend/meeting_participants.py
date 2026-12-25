"""משתתפים קבועים — who from the school attends each type of meeting, set in the school card's work
plan ("תוכנית העבודה"). Stored inside school_year_admin_data.meeting_plan as
    "participants": {"gefen": ["principal", "secretary"],
                     "current": ["finance_contact", {"extra": 2, "name": "דנה לוי"}],
                     "district": ["meeting_coordinator"]}
Roles use the tasks' keys (tasks_router._ROLE_CONTACT_FIELDS / MEETING_COORDINATOR_PARTICIPANT);
an extra contact is {extra: index in schools.extra_contacts, name} and is found by its NAME when
the index moved (a deleted contact shifts the indexes) — never guessed when the name is gone.

Unlike the plan's months, the participants carry forward: a year whose plan has no "participants"
key uses the latest earlier year's (a present key — even {} — is that year's own answer).

Used when a booking link's question "משתתפים מצד בית הספר" is answered "לפי כרטיס בית הספר"
(condition participant_source = "card"; tasks_router._effective_participant_roles), and to pre-mark
participants in direct coordination / a new staff meeting (GET /schools/{id}/meeting-participants).
Mirrored by frontend/src/constants/meetingParticipants.js — keep the two in sync.
"""
from __future__ import annotations

from academic_years import ACADEMIC_YEARS

KEY = "participants"
PLAN_TYPES = ("gefen", "current", "district")
ROLES = ("principal", "secretary", "finance_contact", "meeting_coordinator")

# Which card types a meeting service type reads (takuma = גפן, like its advisors and length).
_TYPES_FOR_SERVICE = {
    "gefen": ("gefen",), "current": ("current",), "district": ("district",),
    "takuma": ("gefen",), "gefen_current": ("gefen", "current"),
}


def _clean_list(items) -> list:
    if not isinstance(items, list):
        raise ValueError("participants must be a list")
    out, seen = [], set()
    for item in items:
        if isinstance(item, str):
            if item in ROLES and item not in seen:
                seen.add(item)
                out.append(item)
        elif isinstance(item, dict):
            name = " ".join(str(item.get("name") or "").split())
            try:
                idx = int(item.get("extra"))
            except (TypeError, ValueError):
                continue
            if name and idx >= 0 and ("extra", name) not in seen:
                seen.add(("extra", name))
                out.append({"extra": idx, "name": name})
    return out


def normalize(value) -> dict | None:
    """Cleans the "participants" value of a plan: known types, known roles, extras with a name,
    no duplicates. None → None (the key is dropped → the year inherits). A dict, even empty after
    cleaning, is kept as {} = "this year's own answer: none"."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("participants must be an object")
    out = {}
    for t in PLAN_TYPES:
        if t in value and value[t] is not None:
            items = _clean_list(value[t])
            if items:
                out[t] = items
    return out


def effective_for_schools(db, school_ids, academic_year: str) -> dict[str, dict]:
    """{school_id: {"participants": {...}, "from_year": year}} — the year's own value, else the
    latest earlier year's. Schools with nothing anywhere are left out. Raises on a failed query:
    a send must never quietly fall back to "nothing set" for every school."""
    school_ids = list(dict.fromkeys(s for s in school_ids if s))
    if not school_ids:
        return {}
    try:
        idx = ACADEMIC_YEARS.index(academic_year)
        years = ACADEMIC_YEARS[: idx + 1]
    except ValueError:
        years = [academic_year]
    rows = (
        db.table("school_year_admin_data").select("school_id, academic_year, meeting_plan")
        .in_("school_id", school_ids).in_("academic_year", years).execute().data or []
    )
    by_school: dict[str, dict] = {}
    for r in rows:
        plan = r.get("meeting_plan")
        if isinstance(plan, dict) and isinstance(plan.get(KEY), dict):
            by_school.setdefault(r["school_id"], {})[r["academic_year"]] = plan[KEY]
    out = {}
    for sid, per_year in by_school.items():
        for y in reversed(years):
            if y in per_year:
                out[sid] = {"participants": per_year[y], "from_year": y}
                break
    return out


def roles_for(participants: dict | None, service_type: str | None) -> list | None:
    """The card's participants for a meeting of `service_type` (גפן+שוטף = both, deduped), or None
    when the card sets none for it (→ the link's fallback roles)."""
    types = _TYPES_FOR_SERVICE.get(service_type or "", ())
    out, seen = [], set()
    for t in types:
        for item in (participants or {}).get(t) or []:
            key = item if isinstance(item, str) else ("extra", item.get("name"))
            if key not in seen:
                seen.add(key)
                out.append(item)
    return out or None


def resolve_extra(school: dict, entry: dict) -> int | None:
    """Index of the extra contact `entry` refers to: its index when the name still matches, else
    the single contact of that name. None when it left the card (never another person)."""
    extras = school.get("extra_contacts") or []
    name = " ".join(str(entry.get("name") or "").split())

    def _name(c):
        return " ".join(str((c or {}).get("name") or "").split())

    idx = entry.get("extra")
    if isinstance(idx, int) and 0 <= idx < len(extras) and _name(extras[idx]) == name:
        return idx
    matches = [i for i, c in enumerate(extras) if name and _name(c) == name]
    return matches[0] if len(matches) == 1 else None
