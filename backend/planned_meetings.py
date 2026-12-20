"""The "מתוכנן" column of a calendar day card (אזור אישי → ראשי, ניהול → ביצועים): which Outlook
events are our meetings and in what status, plus the advisor's meetings Outlook doesn't return.

A meeting's block is colored by its status, so a past meeting still "נקבעה" stands out. Outlook
alone can't show that: a cancelled meeting's event is marked free (`calendar_status_label`) and
is filtered out with every free event, and a meeting whose sync failed has no event at all — so
those meetings are added from our own table. Never fatal: a failure leaves the events as they are.
"""
import logging

logger = logging.getLogger(__name__)


def meetings_of_events(db, event_ids: list[str]) -> dict[str, dict] | None:
    """{external_event_id: {meeting_id, status}} for the events that belong to a meeting.
    None = the lookup failed: then no meeting may be added from our table (`missing_meetings`),
    or every meeting would show twice — its Outlook event and its row."""
    ids = [i for i in event_ids if i]
    if not ids:
        return {}
    try:
        idx = db.table("calendar_event_index").select("external_event_id, meeting_id").in_("external_event_id", ids).execute().data or []
        if not idx:
            return {}
        rows = db.table("meetings").select("id, status").in_("id", list({r["meeting_id"] for r in idx})).execute().data or []
        status_of = {r["id"]: r.get("status") for r in rows}
        return {
            r["external_event_id"]: {"meeting_id": r["meeting_id"], "status": status_of.get(r["meeting_id"])}
            for r in idx if r["meeting_id"] in status_of
        }
    except Exception as exc:
        logger.warning("planned_meetings: event → meeting lookup failed (non-fatal): %s", exc)
        return None


def advisor_meetings(db, org_id: str, advisor_id: str, date_from: str, date_to: str) -> list[dict] | None:
    """The advisor's meetings with a start time in [date_from, date_to], any status, of the org's
    cards. Each: {id, date, start, end, status, school_name}. None = the query failed."""
    from datetime import datetime, timedelta
    try:
        rows = (
            db.table("meetings").select("id, meeting_date, start_time, end_time, status, schools!inner(name, org_id)")
            .eq("schools.org_id", org_id)
            .filter("advisor_ids", "cs", f'["{advisor_id}"]')
            .gte("meeting_date", date_from).lte("meeting_date", date_to)
            .execute().data or []
        )
    except Exception as exc:
        logger.warning("planned_meetings: advisor meetings lookup failed (non-fatal): %s", exc)
        return None
    out = []
    for m in rows:
        start = (m.get("start_time") or "")[:5]
        if not start:
            continue
        end = (m.get("end_time") or "")[:5]
        if not end or end <= start:
            end = (datetime.strptime(start, "%H:%M") + timedelta(hours=1)).strftime("%H:%M")
        out.append({
            "id": m["id"], "date": m["meeting_date"], "start": start, "end": end,
            "status": m.get("status"), "school_name": (m.get("schools") or {}).get("name") or "",
        })
    return out


def missing_meetings(db, org_id: str, advisor_id: str, date_from: str, date_to: str, meeting_of: dict | None) -> list[dict]:
    """The advisor's meetings that none of the shown Outlook events belongs to."""
    if meeting_of is None:
        return []
    shown = {m["meeting_id"] for m in meeting_of.values()}
    return [m for m in advisor_meetings(db, org_id, advisor_id, date_from, date_to) or [] if m["id"] not in shown]


def meeting_subject(m: dict) -> str:
    return f"פגישה - {m['school_name']}".strip(" -")
