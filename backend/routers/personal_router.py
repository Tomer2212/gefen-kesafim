"""אזור אישי → "ראשי": the user's own notes and calendar.

Everything here is about the CALLER only — the user id always comes from the JWT, every query is
filtered by user_id + org_id, and a row of another user (or org) answers 404.

- Notes (`personal_notes`): at most NOTES_LIMIT per user at once, done ones included (the point is
  to delete what's finished, not to hoard it). Counted under a booking lock so two quick adds can't
  both pass. A note may carry one reminder (`remind_at`): a bell notification sent by the 5-minute
  cron (personal_note_reminders.py — hence "a few minutes late"); marking the note done cancels it,
  and deleting the note deletes it with the row.
- Calendar (`personal_calendar_events`):
  kind 'general'     = a plain calendar event ("חופשה", "ארוחת צהריים"). With an Outlook connection it
                       is written to the user's own calendar and shown FROM Outlook (the row only links
                       it); without one it lives here and is shown from here.
  kind 'office_work' = "עבודה כללית": work done outside a meeting. Never written to Outlook; shown in
                       "בפועל" here and in ניהול → ביצועים (`/performance/office-work`).
- Outlook events the user made directly in Outlook can be edited from here (title + time) unless
  recurring / with attendees / an event of one of our meetings (those change only through the meeting).
- Email settings (the meeting-note / card email, NoteEmailComposer): the user's subject template
  (`profiles.email_subject_template`, tags → note_emails.render_subject), signature
  (`email_signature_html` / `email_signature_auto` — Microsoft has no API for Outlook signatures)
  and text templates (`user_email_templates`, at most EMAIL_TEMPLATES_LIMIT) inserted into a body.
"""
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator

import graph_client
import note_emails
import planned_meetings
from auth import get_current_user
from booking_lock import booking_locks
from rich_html import sanitize_rich_html
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

NOTES_LIMIT = 20
NOTE_MAX_CHARS = 2000
TITLE_MAX_CHARS = 200
DETAILS_MIN_CHARS = 10
DETAILS_MAX_CHARS = 5000
CALENDAR_MAX_SPAN_DAYS = 31

_HM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_TEMP_ERROR = "שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות"


def _db_call(label: str, fn):
    """Runs fn(db) with the project's one-retry pattern (fresh client on every attempt)."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            return fn(db)
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("%s attempt 1 failed: %s — resetting and retrying", label, exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("%s failed after 2 attempts: %s", label, exc, exc_info=True)
                raise HTTPException(status_code=503, detail=_TEMP_ERROR)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check_date(value: str | None, field: str = "תאריך") -> str | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        raise ValueError(f"{field} לא תקין")


# ---------------------------------------------------------------------------
# Notes
# ---------------------------------------------------------------------------

def _clean_note_content(v: str) -> str:
    v = (v or "").strip()
    if not v:
        raise ValueError("יש לכתוב את תוכן הפתק")
    if len(v) > NOTE_MAX_CHARS:
        raise ValueError(f"פתק יכול להכיל עד {NOTE_MAX_CHARS} תווים")
    return v


class NoteIn(BaseModel):
    content: str
    due_date: str | None = None

    @field_validator("content")
    @classmethod
    def _content(cls, v: str) -> str:
        return _clean_note_content(v)

    @field_validator("due_date")
    @classmethod
    def _due(cls, v):
        return _check_date(v, "תאריך יעד")


def _check_remind_at(v):
    """A future moment (ISO with an offset, as the browser sends it); None = no reminder."""
    if v in (None, ""):
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("מועד התזכורת לא תקין")
    if dt.tzinfo is None:
        raise ValueError("מועד התזכורת לא תקין")
    if dt < datetime.now(timezone.utc) - timedelta(minutes=1):
        raise ValueError("מועד התזכורת כבר עבר — בחרו מועד עתידי")
    return dt.astimezone(timezone.utc).isoformat()


class NotePatch(BaseModel):
    content: str | None = None
    due_date: str | None = None
    done: bool | None = None
    remind_at: str | None = None  # sent as null = remove the reminder

    @field_validator("remind_at")
    @classmethod
    def _remind(cls, v):
        return _check_remind_at(v)

    @field_validator("content")
    @classmethod
    def _content(cls, v):
        return v if v is None else _clean_note_content(v)

    @field_validator("due_date")
    @classmethod
    def _due(cls, v):
        return _check_date(v, "תאריך יעד")


class NotesOrderIn(BaseModel):
    ids: list[str]


_NOTE_COLUMNS = "id, content, due_date, done_at, sort_order, created_at, updated_at, remind_at, reminded_at"


def _list_notes(db, user: dict) -> list[dict]:
    rows = (
        db.table("personal_notes").select(_NOTE_COLUMNS)
        .eq("user_id", user["id"]).eq("org_id", user["org_id"])
        .order("sort_order").order("created_at", desc=True).execute().data or []
    )
    # Active notes in the user's order, then the done ones (most recently done first).
    active = [r for r in rows if not r.get("done_at")]
    done = sorted((r for r in rows if r.get("done_at")), key=lambda r: r["done_at"], reverse=True)
    return active + done


def _require_note(db, user: dict, note_id: str) -> dict:
    rows = (
        db.table("personal_notes").select(_NOTE_COLUMNS)
        .eq("id", note_id).eq("user_id", user["id"]).eq("org_id", user["org_id"]).execute().data
    )
    if not rows:
        raise HTTPException(status_code=404, detail="הפתק לא נמצא")
    return rows[0]


@router.get("/notes")
def list_notes(user: Annotated[dict, Depends(get_current_user)]):
    return {"notes": _db_call("list_notes", lambda db: _list_notes(db, user)), "limit": NOTES_LIMIT}


@router.post("/notes")
def create_note(body: NoteIn, user: Annotated[dict, Depends(get_current_user)]):
    with booking_locks([f"notes:{user['id']}"]):
        def run(db):
            rows = (
                db.table("personal_notes").select("id, sort_order")
                .eq("user_id", user["id"]).eq("org_id", user["org_id"]).execute().data or []
            )
            if len(rows) >= NOTES_LIMIT:
                raise HTTPException(status_code=409, detail={
                    "code": "notes_limit",
                    "message": f"אפשר לשמור עד {NOTES_LIMIT} פתקים בו-זמנית. מחקו פתק שהושלם או מיותר כדי להוסיף חדש.",
                })
            # A new note goes on top of the list.
            top = min((r.get("sort_order") or 0 for r in rows), default=1) - 1
            res = db.table("personal_notes").insert({
                "org_id": user["org_id"], "user_id": user["id"],
                "content": body.content, "due_date": body.due_date, "sort_order": top,
            }).execute()
            return res.data[0]
        note = _db_call("create_note", run)
    return {"note": {k: note.get(k) for k in _NOTE_COLUMNS.split(", ")}}


# Declared before /notes/{note_id} so "done" is never read as an id.
@router.delete("/notes/done")
def delete_done_notes(user: Annotated[dict, Depends(get_current_user)]):
    def run(db):
        res = (
            db.table("personal_notes").delete()
            .eq("user_id", user["id"]).eq("org_id", user["org_id"]).not_.is_("done_at", "null").execute()
        )
        return len(res.data or [])
    return {"deleted": _db_call("delete_done_notes", run)}


@router.put("/notes/order")
def reorder_notes(body: NotesOrderIn, user: Annotated[dict, Depends(get_current_user)]):
    ids = list(dict.fromkeys(body.ids))

    def run(db):
        rows = (
            db.table("personal_notes").select("id")
            .eq("user_id", user["id"]).eq("org_id", user["org_id"]).execute().data or []
        )
        mine = {r["id"] for r in rows}
        if any(i not in mine for i in ids):
            raise HTTPException(status_code=404, detail="הפתק לא נמצא")
        for index, note_id in enumerate(ids):
            db.table("personal_notes").update({"sort_order": index}).eq("id", note_id).eq("user_id", user["id"]).execute()
        return _list_notes(db, user)
    return {"notes": _db_call("reorder_notes", run)}


@router.patch("/notes/{note_id}")
def update_note(note_id: str, body: NotePatch, user: Annotated[dict, Depends(get_current_user)]):
    sent = body.model_fields_set

    def run(db):
        note = _require_note(db, user, note_id)
        patch: dict = {}
        if "content" in sent and body.content is not None:
            patch["content"] = body.content
        if "due_date" in sent:
            patch["due_date"] = body.due_date
        if "remind_at" in sent and body.remind_at and note.get("done_at"):
            raise HTTPException(status_code=409, detail="אי אפשר לקבוע תזכורת לפתק שסומן כבוצע")
        if "remind_at" in sent:
            # A new (or removed) reminder: whatever was sent before no longer counts.
            patch["remind_at"], patch["reminded_at"] = body.remind_at, None
        if "done" in sent and body.done is not None:
            if body.done and not note.get("done_at"):
                patch["done_at"] = _now_iso()
                # A done note needs no reminder (decided 2026-12-20; un-marking doesn't bring it back).
                patch["remind_at"], patch["reminded_at"] = None, None
            elif not body.done and note.get("done_at"):
                patch["done_at"] = None
                # Back to the active list — at its top, where the user will look for it.
                rows = (
                    db.table("personal_notes").select("sort_order")
                    .eq("user_id", user["id"]).eq("org_id", user["org_id"]).is_("done_at", "null").execute().data or []
                )
                patch["sort_order"] = min((r.get("sort_order") or 0 for r in rows), default=1) - 1
        if not patch:
            return note
        patch["updated_at"] = _now_iso()
        res = db.table("personal_notes").update(patch).eq("id", note_id).eq("user_id", user["id"]).execute()
        return res.data[0] if res.data else {**note, **patch}
    note = _db_call("update_note", run)
    return {"note": {k: note.get(k) for k in _NOTE_COLUMNS.split(", ")}}


@router.delete("/notes/{note_id}")
def delete_note(note_id: str, user: Annotated[dict, Depends(get_current_user)]):
    def run(db):
        _require_note(db, user, note_id)
        db.table("personal_notes").delete().eq("id", note_id).eq("user_id", user["id"]).execute()
        return True
    _db_call("delete_note", run)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Calendar
# ---------------------------------------------------------------------------

def _clean_hm(v: str) -> str:
    v = (v or "").strip()[:5]
    if not _HM.match(v):
        raise ValueError("שעה לא תקינה")
    return v


def _clean_title(v: str) -> str:
    v = (v or "").strip()
    if not v:
        raise ValueError("יש לכתוב כותרת")
    if len(v) > TITLE_MAX_CHARS:
        raise ValueError(f"כותרת יכולה להכיל עד {TITLE_MAX_CHARS} תווים")
    return v


class _Slot(BaseModel):
    event_date: str
    start_time: str
    end_time: str
    title: str

    @field_validator("event_date")
    @classmethod
    def _date(cls, v):
        return _check_date(v)

    @field_validator("start_time", "end_time")
    @classmethod
    def _hm(cls, v):
        return _clean_hm(v)

    @field_validator("title")
    @classmethod
    def _title(cls, v):
        return _clean_title(v)


class _SlotWithDetails(_Slot):
    details: str | None = None

    @field_validator("details")
    @classmethod
    def _details(cls, v):
        v = (v or "").strip()
        if len(v) > DETAILS_MAX_CHARS:
            raise ValueError(f"הפירוט יכול להכיל עד {DETAILS_MAX_CHARS} תווים")
        return v or None


class EventIn(_SlotWithDetails):
    kind: str

    @field_validator("kind")
    @classmethod
    def _kind(cls, v):
        if v not in ("general", "office_work"):
            raise ValueError("סוג לא תקין")
        return v


class EventPatch(_SlotWithDetails):
    pass


class OutlookEventPatch(_Slot):
    pass


def _check_times(start_time: str, end_time: str) -> None:
    if end_time <= start_time:
        raise HTTPException(status_code=400, detail="שעת הסיום חייבת להיות אחרי שעת ההתחלה")


def _check_office_details(details: str | None) -> None:
    if len(details or "") < DETAILS_MIN_CHARS:
        raise HTTPException(status_code=400, detail=f"יש לפרט את העבודה שבוצעה (לפחות {DETAILS_MIN_CHARS} תווים)")


_EVENT_COLUMNS = "id, kind, event_date, start_time, end_time, title, details, external_event_id, created_at, updated_at"


def _require_event(db, user: dict, event_id: str) -> dict:
    rows = (
        db.table("personal_calendar_events").select(_EVENT_COLUMNS)
        .eq("id", event_id).eq("user_id", user["id"]).eq("org_id", user["org_id"]).execute().data
    )
    if not rows:
        raise HTTPException(status_code=404, detail="הפריט לא נמצא")
    return rows[0]


def _outlook_failure(action: str) -> HTTPException:
    return HTTPException(status_code=502, detail=f"לא ניתן היה {action} ביומן Outlook כרגע — נסו שוב בעוד רגע")


def _split_by_day(ev: dict, date_from: str, date_to: str) -> list[dict]:
    """A Graph event as one block per day it touches inside the window (local times)."""
    try:
        start = datetime.fromisoformat(ev["start"][:19])
        end = datetime.fromisoformat(ev["end"][:19])
    except (KeyError, ValueError):
        return []
    out = []
    day = start.date()
    while day <= end.date():
        day_iso = day.isoformat()
        s = start if day == start.date() else datetime.combine(day, datetime.min.time())
        e = end if day == end.date() else datetime.combine(day, datetime.max.time())
        if date_from <= day_iso <= date_to and e > s:
            out.append({"date": day_iso, "start": s.strftime("%H:%M"),
                        "end": "23:59" if e.time() == datetime.max.time() else e.strftime("%H:%M")})
        day += timedelta(days=1)
    return out


def _readonly_reason(e: dict, spans_days: bool) -> str | None:
    """Why an Outlook event can't be edited from the app (None = it can). An all-day or multi-day
    event would be cut down to one day by a time-of-day edit, so it is changed only in Outlook."""
    if e["recurring"]:
        return "recurring"
    if e["attendees"] or not e["is_organizer"]:
        return "attendees"
    if e["all_day"] or spans_days:
        return "multi_day"
    return None


def _planned_from_outlook(db, user: dict, date_from: str, date_to: str) -> list[dict] | None:
    end_exclusive = (date.fromisoformat(date_to) + timedelta(days=1)).isoformat()
    events = graph_client.list_user_events(db, user["org_id"], user["id"], f"{date_from}T00:00:00", f"{end_exclusive}T00:00:00")
    if events is None:
        return None
    ids = [e["id"] for e in events if e.get("id")]
    meeting_of = planned_meetings.meetings_of_events(db, ids)
    known = meeting_of or {}
    local_of: dict = {}
    if ids:
        try:
            rows = (
                db.table("personal_calendar_events").select("id, external_event_id")
                .eq("user_id", user["id"]).eq("org_id", user["org_id"]).in_("external_event_id", ids).execute().data or []
            )
            local_of = {r["external_event_id"]: r["id"] for r in rows}
        except Exception as exc:
            logger.warning("personal calendar: local event lookup failed (non-fatal): %s", exc)
    items = []
    for e in events:
        meeting = known.get(e["id"]) or {}
        meeting_id = meeting.get("meeting_id")
        parts = _split_by_day(e, date_from, date_to)
        # A meeting's event opens through the meeting itself; the rest must be a plain one-day event.
        readonly = None if meeting_id else _readonly_reason(e, spans_days=len(_split_by_day(e, "0000-01-01", "9999-12-31")) > 1)
        for part in parts:
            items.append({
                **part,
                "id": f"outlook-{e['id']}-{part['date']}",
                "source": "outlook",
                "event_id": e["id"],
                "subject": e["subject"],
                "meeting_id": meeting_id,
                "meeting_status": meeting.get("status"),
                "local_id": local_of.get(e["id"]),
                "readonly": readonly,
                "all_day": e["all_day"],
            })
    # Meetings Outlook doesn't return: a cancelled one (its event is "free") or one whose sync failed.
    for m in planned_meetings.missing_meetings(db, user["org_id"], user["id"], date_from, date_to, meeting_of):
        items.append(_meeting_item(m))
    return items


def _meeting_item(m: dict) -> dict:
    return {
        "id": f"meeting-{m['id']}", "source": "meeting", "date": m["date"], "start": m["start"], "end": m["end"],
        "subject": planned_meetings.meeting_subject(m), "meeting_id": m["id"], "meeting_status": m["status"], "readonly": None,
    }


def _planned_from_app(db, user: dict, date_from: str, date_to: str) -> list[dict]:
    """Every status — the block's color shows it (a cancelled meeting in red)."""
    meetings = planned_meetings.advisor_meetings(db, user["org_id"], user["id"], date_from, date_to)
    if meetings is None:
        raise RuntimeError("advisor meetings lookup failed")
    return [_meeting_item(m) for m in meetings]


def _local_events(db, user: dict, date_from: str, date_to: str, kind: str, only_unlinked: bool = False) -> list[dict]:
    q = (
        db.table("personal_calendar_events").select(_EVENT_COLUMNS)
        .eq("user_id", user["id"]).eq("org_id", user["org_id"]).eq("kind", kind)
        .gte("event_date", date_from).lte("event_date", date_to)
    )
    if only_unlinked:
        q = q.is_("external_event_id", "null")
    return q.order("event_date").order("start_time").execute().data or []


def _local_item(row: dict) -> dict:
    return {
        "id": f"local-{row['id']}", "source": "local", "local_id": row["id"], "kind": row["kind"],
        "date": row["event_date"], "start": row["start_time"], "end": row["end_time"],
        "subject": row["title"], "details": row.get("details"), "readonly": None,
    }


def _check_range(date_from: str, date_to: str) -> tuple[str, str]:
    try:
        d_from, d_to = date.fromisoformat(date_from[:10]), date.fromisoformat(date_to[:10])
    except ValueError:
        raise HTTPException(status_code=400, detail="תאריך לא תקין")
    if d_to < d_from or (d_to - d_from).days > CALENDAR_MAX_SPAN_DAYS:
        raise HTTPException(status_code=400, detail="טווח תאריכים לא תקין")
    return d_from.isoformat(), d_to.isoformat()


@router.get("/calendar")
def get_calendar(date_from: str, date_to: str, user: Annotated[dict, Depends(get_current_user)]):
    """The caller's own calendar: planned (Outlook — or, without a connection, our meetings + local
    events) and actual (offline work on meetings + "עבודה כללית"). Calls come from /calls/my-calls."""
    date_from, date_to = _check_range(date_from, date_to)
    db = get_admin_client()
    connected = graph_client.calendar_connected(db, user["org_id"])

    planned = None
    if connected:
        planned = _planned_from_outlook(db, user, date_from, date_to)
        if planned is not None:
            # A general event whose Outlook write failed has no event id — still the user's plan.
            try:
                planned += [_local_item(r) for r in _local_events(db, user, date_from, date_to, "general", only_unlinked=True)]
            except Exception as exc:
                logger.warning("personal calendar: unlinked events failed (non-fatal): %s", exc)
    else:
        def run(db):
            return _planned_from_app(db, user, date_from, date_to) + [
                _local_item(r) for r in _local_events(db, user, date_from, date_to, "general")
            ]
        try:
            planned = _db_call("personal_calendar_planned", run)
        except HTTPException:
            planned = None

    offline, offline_ok = [], True
    try:
        res = get_admin_client().rpc("get_offline_work_for_advisor", {
            "p_org_id": user["org_id"], "p_advisor_id": user["id"], "p_date_from": date_from, "p_date_to": date_to,
        }).execute()
        offline = res.data or []
    except Exception as exc:
        logger.warning("personal calendar: offline work failed (non-fatal): %s", exc)
        offline_ok = False

    office, office_ok = [], True
    try:
        office = [_local_item(r) for r in _db_call(
            "personal_calendar_office", lambda db: _local_events(db, user, date_from, date_to, "office_work"))]
    except HTTPException:
        office_ok = False

    return {
        "connected": connected,
        "planned": planned or [],
        "planned_ok": planned is not None,
        "offline": offline, "offline_ok": offline_ok,
        "office": office, "office_ok": office_ok,
    }


@router.post("/events")
def create_event(body: EventIn, user: Annotated[dict, Depends(get_current_user)]):
    _check_times(body.start_time, body.end_time)
    if body.kind == "office_work":
        _check_office_details(body.details)
    row = {
        "org_id": user["org_id"], "user_id": user["id"], "kind": body.kind, "event_date": body.event_date,
        "start_time": body.start_time, "end_time": body.end_time, "title": body.title, "details": body.details,
    }
    db = get_admin_client()
    if body.kind == "general" and graph_client.calendar_connected(db, user["org_id"]):
        try:
            written = graph_client.create_user_event(db, user["org_id"], user["id"], body.event_date,
                                                     body.start_time, body.end_time, body.title, body.details)
        except Exception as exc:
            logger.warning("personal event: Outlook create failed for user %s: %s", user["id"], exc)
            raise _outlook_failure("להוסיף את המופע")
        row.update(written)
    saved = _db_call("create_personal_event", lambda db: db.table("personal_calendar_events").insert(row).execute().data[0])
    return {"event": _local_item(saved)}


@router.patch("/events/{event_id}")
def update_event(event_id: str, body: EventPatch, user: Annotated[dict, Depends(get_current_user)]):
    _check_times(body.start_time, body.end_time)
    current = _db_call("load_personal_event", lambda db: _require_event(db, user, event_id))
    if current["kind"] == "office_work":
        _check_office_details(body.details)
    if current.get("external_event_id"):
        try:
            graph_client.update_user_event(get_admin_client(), user["org_id"], user["id"], current["external_event_id"],
                                           body.event_date, body.start_time, body.end_time, body.title)
        except Exception as exc:
            logger.warning("personal event: Outlook update failed for user %s: %s", user["id"], exc)
            raise _outlook_failure("לעדכן את המופע")
    patch = {"event_date": body.event_date, "start_time": body.start_time, "end_time": body.end_time,
             "title": body.title, "details": body.details, "updated_at": _now_iso()}
    saved = _db_call("update_personal_event", lambda db: (
        db.table("personal_calendar_events").update(patch).eq("id", event_id).eq("user_id", user["id"]).execute().data or [{**current, **patch}]
    )[0])
    return {"event": _local_item(saved)}


@router.delete("/events/{event_id}")
def delete_event(event_id: str, user: Annotated[dict, Depends(get_current_user)]):
    current = _db_call("load_personal_event", lambda db: _require_event(db, user, event_id))
    if current.get("external_event_id"):
        try:
            graph_client.delete_user_event(get_admin_client(), user["org_id"], user["id"], current["external_event_id"])
        except Exception as exc:
            logger.warning("personal event: Outlook delete failed for user %s: %s", user["id"], exc)
            raise _outlook_failure("למחוק את המופע")
    _db_call("delete_personal_event", lambda db: db.table("personal_calendar_events").delete().eq("id", event_id).eq("user_id", user["id"]).execute())
    return {"ok": True}


def _editable_outlook_event(db, user: dict, event_id: str) -> dict:
    """The event must be in the caller's OWN mailbox (graph answers 404 otherwise), and be neither
    one of our meetings, recurring, nor an invitation with other people."""
    ev = graph_client.get_user_event(db, user["org_id"], user["id"], event_id)
    if ev == graph_client.EVENT_CHECK_SKIPPED:
        raise HTTPException(status_code=502, detail="לא ניתן היה לבדוק את האירוע ביומן Outlook כרגע — נסו שוב בעוד רגע")
    if not ev:
        raise HTTPException(status_code=404, detail="האירוע לא נמצא ביומן שלך")
    try:
        idx = db.table("calendar_event_index").select("meeting_id").eq("external_event_id", event_id).execute().data
    except Exception as exc:
        logger.warning("outlook event edit: index lookup failed: %s", exc)
        raise HTTPException(status_code=503, detail=_TEMP_ERROR)
    if idx:
        raise HTTPException(status_code=409, detail={"code": "meeting_event", "message": "זה אירוע של פגישה — יש לערוך אותו דרך הפגישה"})
    if ev["recurring"]:
        raise HTTPException(status_code=409, detail={"code": "recurring", "message": "אירוע חוזר — ניתן לערוך אותו רק ב-Outlook"})
    if ev["attendees"] or not ev["is_organizer"]:
        raise HTTPException(status_code=409, detail={"code": "attendees", "message": "אירוע עם משתתפים נוספים — ניתן לערוך אותו רק ב-Outlook"})
    if _readonly_reason(ev, spans_days=len(_split_by_day(ev, "0000-01-01", "9999-12-31")) > 1):
        raise HTTPException(status_code=409, detail={"code": "multi_day", "message": "אירוע של יום שלם או של כמה ימים — ניתן לערוך אותו רק ב-Outlook"})
    return ev


@router.patch("/outlook-events/{event_id:path}")
def update_outlook_event(event_id: str, body: OutlookEventPatch, user: Annotated[dict, Depends(get_current_user)]):
    _check_times(body.start_time, body.end_time)
    db = get_admin_client()
    _editable_outlook_event(db, user, event_id)
    try:
        graph_client.update_user_event(db, user["org_id"], user["id"], event_id, body.event_date, body.start_time, body.end_time, body.title)
    except Exception as exc:
        logger.warning("outlook event update failed for user %s: %s", user["id"], exc)
        raise _outlook_failure("לעדכן את האירוע")
    # A general event made here keeps its row in step (non-fatal: Outlook is what's shown).
    try:
        get_admin_client().table("personal_calendar_events").update({
            "event_date": body.event_date, "start_time": body.start_time, "end_time": body.end_time,
            "title": body.title, "updated_at": _now_iso(),
        }).eq("external_event_id", event_id).eq("user_id", user["id"]).execute()
    except Exception as exc:
        logger.warning("outlook event update: local row sync failed (non-fatal): %s", exc)
    return {"ok": True}


@router.delete("/outlook-events/{event_id:path}")
def delete_outlook_event(event_id: str, user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _editable_outlook_event(db, user, event_id)
    try:
        graph_client.delete_user_event(db, user["org_id"], user["id"], event_id)
    except Exception as exc:
        logger.warning("outlook event delete failed for user %s: %s", user["id"], exc)
        raise _outlook_failure("למחוק את האירוע")
    try:
        get_admin_client().table("personal_calendar_events").delete().eq("external_event_id", event_id).eq("user_id", user["id"]).execute()
    except Exception as exc:
        logger.warning("outlook event delete: local row cleanup failed (non-fatal): %s", exc)
    return {"ok": True}



# ---------------------------------------------------------------------------
# Email settings + text templates (the meeting-note / card email window)
# ---------------------------------------------------------------------------

EMAIL_TEMPLATES_LIMIT = 50
EMAIL_TEMPLATE_NAME_MAX = 80
_TEMPLATE_COLUMNS = "id, name, body_html, sort_order, updated_at"


def _email_settings_view(row: dict) -> dict:
    return {
        "subject_template": row.get("email_subject_template") or None,
        "default_subject_template": note_emails.DEFAULT_SUBJECT_TEMPLATE,
        "subject_tags": list(note_emails.SUBJECT_TAGS),
        "signature_html": row.get("email_signature_html") or None,
        "signature_auto": row.get("email_signature_auto") is not False,
    }


@router.get("/email-settings")
def get_email_settings(user: Annotated[dict, Depends(get_current_user)]):
    row = _db_call("get_email_settings", lambda db: (
        db.table("profiles").select("email_subject_template, email_signature_html, email_signature_auto")
        .eq("id", user["id"]).eq("org_id", user["org_id"]).execute().data or [{}])[0])
    return _email_settings_view(row)


class EmailSettingsIn(BaseModel):
    # Only the fields sent are changed (the window saves the subject alone, אזור אישי all three).
    subject_template: str | None = None
    signature_html: str | None = None
    signature_auto: bool | None = None


@router.put("/email-settings")
def update_email_settings(body: EmailSettingsIn, user: Annotated[dict, Depends(get_current_user)]):
    sent = body.model_fields_set
    patch = {}
    if "subject_template" in sent:
        try:
            patch["email_subject_template"] = note_emails.clean_subject_template(body.subject_template)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if "signature_html" in sent:
        patch["email_signature_html"] = sanitize_rich_html(body.signature_html, too_long_detail="החתימה ארוכה מדי")
    if "signature_auto" in sent and body.signature_auto is not None:
        patch["email_signature_auto"] = body.signature_auto
    if not patch:
        return get_email_settings(user)
    row = _db_call("update_email_settings", lambda db: (
        db.table("profiles").update(patch).eq("id", user["id"]).eq("org_id", user["org_id"]).execute().data or [{}])[0])
    return _email_settings_view(row)


class EmailTemplateIn(BaseModel):
    name: str
    body_html: str | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        v = re.sub(r"\s+", " ", v or "").strip()
        if not v:
            raise ValueError("יש לתת שם לתבנית")
        if len(v) > EMAIL_TEMPLATE_NAME_MAX:
            raise ValueError("שם התבנית ארוך מדי")
        return v


def _clean_template_body(html: str | None) -> str:
    body = sanitize_rich_html(html, too_long_detail="התבנית ארוכה מדי")
    if not body or not re.sub(r"<[^>]*>|&nbsp;|\s", "", body):
        raise HTTPException(status_code=400, detail="התבנית ריקה")
    return body


def _require_template(db, user: dict, template_id: str) -> dict:
    rows = (db.table("user_email_templates").select(_TEMPLATE_COLUMNS)
            .eq("id", template_id).eq("user_id", user["id"]).eq("org_id", user["org_id"]).execute().data)
    if not rows:
        raise HTTPException(status_code=404, detail="התבנית לא נמצאה")
    return rows[0]


@router.get("/email-templates")
def list_email_templates(user: Annotated[dict, Depends(get_current_user)]):
    rows = _db_call("list_email_templates", lambda db: (
        db.table("user_email_templates").select(_TEMPLATE_COLUMNS)
        .eq("user_id", user["id"]).eq("org_id", user["org_id"])
        .order("sort_order").order("created_at").execute().data or []))
    return {"templates": rows, "limit": EMAIL_TEMPLATES_LIMIT}


@router.post("/email-templates")
def create_email_template(body: EmailTemplateIn, user: Annotated[dict, Depends(get_current_user)]):
    html = _clean_template_body(body.body_html)
    with booking_locks([f"email_templates:{user['id']}"]):
        def run(db):
            rows = (db.table("user_email_templates").select("id, sort_order")
                    .eq("user_id", user["id"]).eq("org_id", user["org_id"]).execute().data or [])
            if len(rows) >= EMAIL_TEMPLATES_LIMIT:
                raise HTTPException(status_code=409, detail={
                    "code": "templates_limit",
                    "message": f"אפשר לשמור עד {EMAIL_TEMPLATES_LIMIT} תבניות. מחקו תבנית שאינה בשימוש כדי להוסיף חדשה.",
                })
            last = max((r.get("sort_order") or 0 for r in rows), default=0) + 1
            return db.table("user_email_templates").insert({
                "org_id": user["org_id"], "user_id": user["id"], "name": body.name, "body_html": html, "sort_order": last,
            }).execute().data[0]
        row = _db_call("create_email_template", run)
    return {"template": {k: row.get(k) for k in _TEMPLATE_COLUMNS.split(", ")}}


@router.put("/email-templates/{template_id}")
def update_email_template(template_id: str, body: EmailTemplateIn, user: Annotated[dict, Depends(get_current_user)]):
    html = _clean_template_body(body.body_html)

    def run(db):
        _require_template(db, user, template_id)
        return (db.table("user_email_templates").update({"name": body.name, "body_html": html, "updated_at": _now_iso()})
                .eq("id", template_id).eq("user_id", user["id"]).eq("org_id", user["org_id"]).execute().data or [{}])[0]
    row = _db_call("update_email_template", run)
    return {"template": {k: row.get(k) for k in _TEMPLATE_COLUMNS.split(", ")}}


@router.delete("/email-templates/{template_id}")
def delete_email_template(template_id: str, user: Annotated[dict, Depends(get_current_user)]):
    def run(db):
        _require_template(db, user, template_id)
        db.table("user_email_templates").delete().eq("id", template_id).eq("user_id", user["id"]).eq("org_id", user["org_id"]).execute()
        return True
    _db_call("delete_email_template", run)
    return {"ok": True}
