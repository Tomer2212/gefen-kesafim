"""שליחת הערת פגישה במייל — the "✉ שלח מייל" of a meeting note (MeetingNotesWindow →
NoteEmailComposer). Logic and the cron/cleanup parts: note_emails.py.

Every endpoint checks the school is in the caller's org (and an advisor's access to it), the
meeting belongs to that school, and the note to that meeting; only the note's author may draft,
attach or send. Registered before schools_router (same /schools prefix).
"""
import base64
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

import graph_client
import meeting_activity
import note_emails
import school_directory
from auth import get_current_user
from booking_logic import get_org_mailbox_capability
from rich_html import sanitize_rich_html
from routers.schools_router import _require_school_access_for_meeting_activity
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

TABLE = note_emails.TABLE


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_context(db, user: dict, school_id: str, meeting_id: str) -> tuple[dict, dict]:
    """(school row, meeting row) once the org, the advisor's access and the meeting's school are checked."""
    _require_school_access_for_meeting_activity(db, user, school_id)
    school = (db.table("schools").select("*").eq("id", school_id).eq("org_id", user["org_id"]).execute().data or [None])[0]
    if not school:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
    meeting = (db.table("meetings").select("id, school_id, meeting_date, participants")
               .eq("id", meeting_id).eq("school_id", school_id).execute().data or [None])[0]
    if not meeting:
        raise HTTPException(status_code=404, detail="הפגישה לא נמצאה")
    return school, meeting


def _load_own_note(db, user: dict, school_id: str, meeting_id: str, note_id: str) -> dict:
    note = (db.table("meeting_notes").select("id, author_id, content, content_html")
            .eq("id", note_id).eq("meeting_id", meeting_id).eq("school_id", school_id).execute().data or [None])[0]
    if not note:
        raise HTTPException(status_code=404, detail="ההערה לא נמצאה")
    if note.get("author_id") != user["id"]:
        raise HTTPException(status_code=403, detail="רק כותב/ת ההערה יכול/ה לשלוח אותה במייל")
    return note


def _require_mailbox(org_id: str) -> None:
    if not get_org_mailbox_capability(org_id).get("connected"):
        raise HTTPException(status_code=409, detail={
            "code": "no_mailbox",
            "message": "הארגון אינו מחובר ל-Microsoft, ולכן לא ניתן לשלוח מייל מהמערכת.",
        })


def _draft_of(db, note_id: str, user_id: str) -> dict | None:
    rows = (db.table(TABLE).select("*").eq("note_id", note_id).eq("author_id", user_id)
            .eq("status", "draft").execute().data or [])
    return rows[0] if rows else None


def _get_or_create_draft(db, user: dict, school_id: str, meeting_id: str, note_id: str) -> dict:
    draft = _draft_of(db, note_id, user["id"])
    if draft:
        return draft
    try:
        return db.table(TABLE).insert({
            "org_id": user["org_id"], "school_id": school_id, "meeting_id": meeting_id,
            "note_id": note_id, "author_id": user["id"], "status": "draft",
        }).execute().data[0]
    except Exception:
        # Another tab created it at the same moment (one draft per note + author).
        draft = _draft_of(db, note_id, user["id"])
        if draft:
            return draft
        raise


def _public_draft(row: dict | None) -> dict | None:
    if not row:
        return None
    return {
        "id": row["id"], "to": row.get("to_recipients") or [], "cc": row.get("cc_recipients") or [],
        "subject": row.get("subject"), "body_html": row.get("body_html"),
        "attachments": [{k: a.get(k) for k in ("key", "filename", "size")} for a in (row.get("attachments") or [])],
        "error": row.get("error"), "updated_at": row.get("updated_at"),
    }


def _school_contacts(school: dict, meeting: dict) -> list[dict]:
    """Every contact the card shows — with no email too (`email: None`, shown but not pickable).
    The fixed rows follow calls_router._visible_contact_rows (a חט"ב row only where the card shows
    it); a district/ownership card has only its extra contacts. One person with one email in two
    roles is listed once with both roles."""
    from routers.calls_router import _visible_contact_rows
    participant_emails = {(p.get("email") or "").strip().lower() for p in (meeting.get("participants") or []) if p.get("email")}
    participant_names = {(p.get("name") or "").strip() for p in (meeting.get("participants") or []) if p.get("name")}
    raw = []
    if (school.get("client_type") or "school") == "school":
        for name_f, _phone_f, role in _visible_contact_rows(school):
            name = (school.get(name_f) or "").strip()
            if name:
                raw.append((name, role, (school.get(name_f.replace("_name", "_email")) or "").strip()))
    for ec in school.get("extra_contacts") or []:
        name = (ec.get("name") or "").strip()
        if name:
            raw.append((name, (ec.get("role") or "").strip() or "איש קשר נוסף", (ec.get("email") or "").strip()))
    by_email: dict[str, dict] = {}
    out = []
    for name, role, email in raw:
        if email and note_emails.valid_email(email):
            key = email.lower()
            if key in by_email:
                if role not in by_email[key]["label"]:
                    by_email[key]["label"] += f", {role}"
                continue
            item = {"name": name, "label": role, "email": email}
            by_email[key] = item
        else:
            item = {"name": name, "label": role, "email": None}
        item["participant"] = bool((email and email.lower() in participant_emails) or name in participant_names)
        out.append(item)
    out.sort(key=lambda c: not c["participant"])
    return out


def _org_users(db, org_id: str) -> list[dict]:
    rows = (db.table("profiles").select("id, full_name, email, calendar_sync_email, role")
            .eq("org_id", org_id).order("full_name").execute().data or [])
    return [
        {"id": r["id"], "name": r.get("full_name") or "", "email": (r.get("calendar_sync_email") or r.get("email") or "").strip() or None}
        for r in rows if r.get("full_name")
    ]


def _date_label(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return iso


@router.get("/{school_id}/meetings/{meeting_id}/note-email/options")
def get_note_email_options(school_id: str, meeting_id: str, note_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """What the "מייל חדש" window shows: sender, the school's contacts, the org's users, the
    default subject (the school's OFFICIAL name — school-facing text) and the open draft."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            school, meeting = _load_context(db, user, school_id, meeting_id)
            note = _load_own_note(db, user, school_id, meeting_id, note_id)
            available = bool(get_org_mailbox_capability(user["org_id"]).get("connected"))
            sender_email = graph_client._resolve_advisor_email(db, user["org_id"], user["id"])
            contacts = _school_contacts(school, meeting)
            users = _org_users(db, user["org_id"])
            draft = _draft_of(db, note_id, user["id"])
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_note_email_options attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_note_email_options failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    official = school_directory.official_name(db, user["org_id"], school)
    date_label = _date_label(meeting.get("meeting_date"))
    subject = f"סיכום פגישה – {official}" + (f" – {date_label}" if date_label else "")
    return {
        "available": available,
        "sender": {"name": user.get("full_name") or "", "email": sender_email},
        "contacts": contacts,
        "users": users,
        "default_subject": subject,
        "note_html": note.get("content_html"),
        "note_text": note.get("content"),
        "draft": _public_draft(draft),
        "limits": {
            "max_recipients": note_emails.MAX_RECIPIENTS,
            "max_attachments_bytes": note_emails.MAX_ATTACHMENTS_BYTES,
            "max_attachments": note_emails.MAX_ATTACHMENTS,
            "extensions": sorted(note_emails.ALLOWED_EXTENSIONS),
        },
    }


class RecipientIn(BaseModel):
    email: str
    name: str | None = None
    label: str | None = None
    kind: str | None = None


class NoteEmailIn(BaseModel):
    note_id: str
    to: list[RecipientIn] = []
    cc: list[RecipientIn] = []
    subject: str | None = None
    body_html: str | None = None


def _clean_payload(body: NoteEmailIn, *, for_send: bool) -> dict:
    try:
        to = note_emails.clean_recipients([r.model_dump() for r in body.to])
        cc = note_emails.drop_cc_duplicates(to, note_emails.clean_recipients([r.model_dump() for r in body.cc]))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if len(to) + len(cc) > note_emails.MAX_RECIPIENTS:
        raise HTTPException(status_code=400, detail=f"ניתן לשלוח לעד {note_emails.MAX_RECIPIENTS} נמענים")
    subject = (body.subject or "").strip()
    if len(subject) > note_emails.SUBJECT_MAX:
        raise HTTPException(status_code=400, detail="הנושא ארוך מדי")
    body_html = sanitize_rich_html(body.body_html, too_long_detail="תוכן המייל ארוך מדי")
    if for_send:
        if not to:
            raise HTTPException(status_code=400, detail="יש לבחור לפחות נמען אחד בשדה \"אל\"")
        if not subject:
            raise HTTPException(status_code=400, detail="יש למלא נושא")
    return {"to_recipients": to, "cc_recipients": cc, "subject": subject or None, "body_html": body_html}


@router.put("/{school_id}/meetings/{meeting_id}/note-email/draft")
def save_note_email_draft(school_id: str, meeting_id: str, body: NoteEmailIn, user: Annotated[dict, Depends(get_current_user)]):
    fields = _clean_payload(body, for_send=False)
    db = get_admin_client()
    _load_context(db, user, school_id, meeting_id)
    _load_own_note(db, user, school_id, meeting_id, body.note_id)
    draft = _get_or_create_draft(db, user, school_id, meeting_id, body.note_id)
    row = (db.table(TABLE).update({**fields, "error": None, "updated_at": _now_iso()})
           .eq("id", draft["id"]).eq("status", "draft").execute().data or [])
    if not row:
        raise HTTPException(status_code=409, detail="המייל כבר נשלח")
    return {"draft": _public_draft(row[0])}


@router.delete("/{school_id}/meetings/{meeting_id}/note-email/draft")
def delete_note_email_draft(school_id: str, meeting_id: str, note_id: str, user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _load_context(db, user, school_id, meeting_id)
    _load_own_note(db, user, school_id, meeting_id, note_id)
    draft = _draft_of(db, note_id, user["id"])
    if draft:
        db.table(TABLE).delete().eq("id", draft["id"]).eq("status", "draft").execute()
        note_emails.remove_attachment_files(db, draft.get("attachments"))
    return {"ok": True}


@router.post("/{school_id}/meetings/{meeting_id}/note-email/attachments")
async def add_note_email_attachment(
    school_id: str, meeting_id: str, user: Annotated[dict, Depends(get_current_user)],
    note_id: str = Form(...), file: UploadFile = File(...),
):
    filename = (file.filename or "").strip() or "file"
    ext = note_emails.extension_of(filename)
    if ext not in note_emails.ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="סוג קובץ זה אינו מותר לצירוף")
    content = await file.read(note_emails.MAX_ATTACHMENTS_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="הקובץ ריק")
    db = get_admin_client()
    _load_context(db, user, school_id, meeting_id)
    _load_own_note(db, user, school_id, meeting_id, note_id)
    draft = _get_or_create_draft(db, user, school_id, meeting_id, note_id)
    attachments = list(draft.get("attachments") or [])
    if len(attachments) >= note_emails.MAX_ATTACHMENTS:
        raise HTTPException(status_code=400, detail=f"ניתן לצרף עד {note_emails.MAX_ATTACHMENTS} קבצים")
    total = sum(int(a.get("size") or 0) for a in attachments) + len(content)
    if total > note_emails.MAX_ATTACHMENTS_BYTES:
        raise HTTPException(status_code=400, detail="הקבצים גדולים מדי לשליחה במייל (עד 2.8MB בסך הכול)")
    key = f"note-emails/{user['org_id']}/{draft['id']}/{uuid.uuid4().hex}{ext}"
    db.storage.from_(note_emails.BUCKET).upload(key, content, {"content-type": file.content_type or "application/octet-stream"})
    item = {"key": key, "filename": filename[:200], "size": len(content), "content_type": file.content_type}
    row = (db.table(TABLE).update({"attachments": attachments + [item], "updated_at": _now_iso()})
           .eq("id", draft["id"]).eq("status", "draft").execute().data or [])
    if not row:
        note_emails.remove_attachment_files(db, [item])
        raise HTTPException(status_code=409, detail="המייל כבר נשלח")
    return {"attachment": {k: item[k] for k in ("key", "filename", "size")}, "draft_id": draft["id"]}


@router.delete("/{school_id}/meetings/{meeting_id}/note-email/attachments")
def remove_note_email_attachment(school_id: str, meeting_id: str, note_id: str, key: str, user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _load_context(db, user, school_id, meeting_id)
    _load_own_note(db, user, school_id, meeting_id, note_id)
    draft = _draft_of(db, note_id, user["id"])
    if not draft:
        return {"ok": True}
    attachments = draft.get("attachments") or []
    removed = [a for a in attachments if a.get("key") == key]
    if removed:
        db.table(TABLE).update({"attachments": [a for a in attachments if a.get("key") != key], "updated_at": _now_iso()}) \
            .eq("id", draft["id"]).eq("status", "draft").execute()
        note_emails.remove_attachment_files(db, removed)
    return {"ok": True}


@router.post("/{school_id}/meetings/{meeting_id}/note-email/send")
def send_note_email(school_id: str, meeting_id: str, body: NoteEmailIn, user: Annotated[dict, Depends(get_current_user)]):
    """Sends from the author's own mailbox (Graph) — never Resend. The open draft (with its
    attachments) is claimed draft→sending so a double click never sends twice; a failed send
    goes back to being the draft, with the reason, so nothing typed is lost."""
    from routers.tasks_router import _outlook_daily_count_ok_and_increment
    fields = _clean_payload(body, for_send=True)
    db = get_admin_client()
    _load_context(db, user, school_id, meeting_id)
    _load_own_note(db, user, school_id, meeting_id, body.note_id)
    _require_mailbox(user["org_id"])

    # Always through the one draft row (unique per note + author), so two sends at the same
    # instant can't both go out: only one of them claims it.
    draft = _get_or_create_draft(db, user, school_id, meeting_id, body.note_id)
    claimed = (db.table(TABLE).update({**fields, "status": "sending", "error": None, "updated_at": _now_iso()})
               .eq("id", draft["id"]).eq("status", "draft").execute().data or [])
    if not claimed:
        raise HTTPException(status_code=409, detail="המייל כבר בשליחה או נשלח")
    row = claimed[0]

    def back_to_draft(code: str, message: str):
        try:
            db.table(TABLE).update({"status": "draft", "error": message, "updated_at": _now_iso()}) \
                .eq("id", row["id"]).eq("status", "sending").execute()
        except Exception as exc:
            logger.warning("note email %s: back to draft failed: %s", row["id"], exc)
        raise HTTPException(status_code=422, detail={"code": code, "message": message})

    sender_email = graph_client._resolve_advisor_email(db, user["org_id"], user["id"])
    try:
        attachments = []
        for a in row.get("attachments") or []:
            content = db.storage.from_(note_emails.BUCKET).download(a["key"])
            attachments.append({"filename": a.get("filename") or "file", "content_b64": base64.b64encode(content).decode("ascii")})
    except Exception as exc:
        logger.warning("note email %s: attachment read failed: %s", row["id"], exc)
        back_to_draft("attachment_missing", "לא ניתן היה לקרוא את אחד הקבצים המצורפים — יש להסיר ולצרף אותו מחדש.")

    if not _outlook_daily_count_ok_and_increment(user["org_id"]):
        back_to_draft("daily_limit", "הגעתם למגבלת השליחה היומית של הארגון. המייל נשמר כטיוטה — ניתן לשלוח מחר.")

    try:
        graph_client.send_mail_as_advisor(
            db, user["org_id"], user["id"], fields["subject"], note_emails.email_body_html(fields["body_html"] or ""),
            [r["email"] for r in fields["to_recipients"]], attachments=attachments or None,
            cc_emails=[r["email"] for r in fields["cc_recipients"]] or None,
        )
    except Exception as exc:
        logger.warning("note email %s send failed: %s", row["id"], exc)
        code, message = note_emails.send_error_message(exc, sender_email)
        back_to_draft(code, message)

    sent_at = _now_iso()
    try:
        db.table(TABLE).update({
            "status": "sent", "sent_at": sent_at, "sender_email": sender_email, "error": None,
            "bounce_check_status": "pending", "updated_at": sent_at,
        }).eq("id", row["id"]).execute()
    except Exception as exc:
        # Sent already — never report a failure (a retry would email the school twice).
        logger.error("note email %s sent but its row update failed: %s", row["id"], exc)
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=None, action="note_emailed",
        meta={
            "note_id": body.note_id, "subject": fields["subject"], "sender_email": sender_email,
            "to": fields["to_recipients"], "cc": fields["cc_recipients"],
            "attachments": [a.get("filename") for a in (row.get("attachments") or [])],
        },
    )
    return {"ok": True, "id": row["id"], "sent_at": sent_at, "sender_email": sender_email}


@router.get("/{school_id}/meetings/{meeting_id}/note-emails/{email_id}")
def get_sent_note_email(school_id: str, meeting_id: str, email_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """What was actually sent (the "נשלח ל…" line) — anyone with access to the meeting's notes."""
    db = get_admin_client()
    _load_context(db, user, school_id, meeting_id)
    rows = (db.table(TABLE).select("*").eq("id", email_id).eq("meeting_id", meeting_id)
            .eq("school_id", school_id).eq("status", "sent").execute().data or [])
    if not rows:
        raise HTTPException(status_code=404, detail="המייל לא נמצא")
    r = rows[0]
    author = (db.table("profiles").select("full_name").eq("id", r["author_id"]).execute().data or [{}])[0]
    return {
        "id": r["id"], "subject": r.get("subject"), "body_html": r.get("body_html"), "sent_at": r.get("sent_at"),
        "sender_email": r.get("sender_email"), "sender_name": author.get("full_name"),
        "to": r.get("to_recipients") or [], "cc": r.get("cc_recipients") or [],
        "attachments": [a.get("filename") for a in (r.get("attachments") or [])],
        "bounced": r.get("bounce_check_status") == "bounced",
    }
