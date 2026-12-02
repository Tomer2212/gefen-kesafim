"""יועץ מלווה "טרם הוגדר" — a school saved as a client before its accompanying advisor is known.

`schools.advisor_pending_types` (TEXT[] of gefen/current/district; takuma uses the גפן list) marks
the types the org deliberately left without an advisor. A type is pending only while it is marked
AND its typed advisor list is empty — adding an advisor resolves it at once (and every assign path
also drops the mark, `clear_pending`). Mirrored by frontend/src/constants/advisorPending.js.

A pending (or simply missing) type blocks every booking link for the meeting parts it serves: the
link offers that advisor's calendar, and the school has no advisor yet.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

ADVISOR_TYPES = ("gefen", "current", "district")

# Card meeting part → the typed advisor list it is booked on (takuma uses the גפן list).
PART_ADVISOR_TYPE = {"gefen": "gefen", "current": "current", "district": "district", "takuma": "gefen"}

PENDING_LABEL = "יועץ מלווה טרם הוגדר"
TYPE_LABELS = {"gefen": "גפן", "current": "שוטף", "district": "מחוז"}


def required_types(service_type: str | None) -> list[str]:
    """Typed advisor lists an active client must have (mirrors the frontend's activeServiceTypes)."""
    return {
        "gefen": ["gefen"], "current": ["current"], "district": ["district"],
        "gefen_current": ["gefen", "current"], "takuma": ["gefen"],
    }.get(service_type or "", [])


def clean_types(values) -> list[str]:
    """Validated, deduped list of advisor types; raises ValueError on an unknown type."""
    out: list[str] = []
    for v in values or []:
        if v not in ADVISOR_TYPES:
            raise ValueError(f"unknown advisor type: {v}")
        if v not in out:
            out.append(v)
    return out


def pending_types(marked, lists: dict[str, list]) -> list[str]:
    """Types marked "טרם הוגדר" whose advisor list is still empty."""
    return [t for t in ADVISOR_TYPES if t in (marked or []) and not (lists.get(t) or [])]


def required_gaps(service_type: str | None, client_status: str | None, lists: dict[str, list],
                  marked=None) -> dict[str, list[str]]:
    """{"pending": [...], "missing": [...]} for an active client: required types with no advisor,
    split by whether they were marked "טרם הוגדר". Not active → nothing is required."""
    if client_status != "active":
        return {"pending": [], "missing": []}
    empty = [t for t in required_types(service_type) if not (lists.get(t) or [])]
    return {
        "pending": [t for t in empty if t in (marked or [])],
        "missing": [t for t in empty if t not in (marked or [])],
    }


def blocked_parts(parts, lists: dict[str, list], marked=None) -> list[str]:
    """Meeting parts (gefen/current/district/takuma, or gefen_current = both) that can't get a
    booking link because the school has no advisor of that type and it is marked "טרם הוגדר".
    An unmarked empty list is left to the existing checks (e.g. the task pre-check's
    missing_advisor), which offer to fix it."""
    pend = set(pending_types(marked, lists))
    if not pend:
        return []
    out: list[str] = []
    for p in parts or []:
        sub = ["gefen", "current"] if p == "gefen_current" else [p]
        if any(PART_ADVISOR_TYPE.get(s) in pend for s in sub) and p not in out:
            out.append(p)
    return out


def school_blocked_parts(school: dict, parts) -> list[str]:
    """blocked_parts for a school dict carrying advisor_gefen/current/district lists (task_logic's
    shape) or advisors_gefen/... (list_schools' shape) and advisor_pending_types."""
    lists = {}
    for t in ADVISOR_TYPES:
        val = school.get(f"advisor_{t}")
        if val is None:
            val = school.get(f"advisors_{t}")
        lists[t] = val or []
    return blocked_parts(parts, lists, school.get("advisor_pending_types"))


def clear_pending(db, school_ids, advisor_type: str) -> None:
    """Drops `advisor_type` from the schools' "טרם הוגדר" marks — called after an advisor of that
    type was assigned. Non-fatal: the mark is ignored anyway once the list isn't empty."""
    ids = [i for i in dict.fromkeys(school_ids or []) if i]
    if not ids or advisor_type not in ADVISOR_TYPES:
        return
    try:
        rows = db.table("schools").select("id, advisor_pending_types").in_("id", ids).execute().data or []
        for r in rows:
            marked = r.get("advisor_pending_types") or []
            if advisor_type not in marked:
                continue
            left = [t for t in marked if t != advisor_type]
            db.table("schools").update({"advisor_pending_types": left or None}).eq("id", r["id"]).execute()
    except Exception as exc:
        logger.warning("clear advisor_pending_types failed (non-fatal): %s", exc)
