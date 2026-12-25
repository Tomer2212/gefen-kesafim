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

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel

import mail_providers
import meeting_activity
import note_emails
import school_activity
import school_directory
from auth import get_current_user
from meeting_labels import MEETING_SERVICE_TYPE_LABELS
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
    meeting = (db.table("meetings").select("id, school_id, meeting_date, participants, meeting_service_type")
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


def _require_mailbox(org_id: str):
    """The org's mail provider (mail_providers) — 409 when it has none we can send through."""
    provider = mail_providers.for_org(org_id)
    if provider is None:
        raise HTTPException(status_code=409, detail={"code": "no_mailbox", "message": mail_providers.NOT_CONNECTED_MESSAGE})
    return provider


def _email_settings(db, user_id: str) -> dict:
    """The caller's subject template + signature (profiles). Non-fatal: defaults on failure."""
    try:
        return (db.table("profiles").select("email_subject_template, email_signature_html, email_signature_auto")
                .eq("id", user_id).execute().data or [{}])[0]
    except Exception as exc:
        logger.warning("email settings read failed (non-fatal): %s", exc)
        return {}


def _signature_view(provider, settings: dict) -> dict:
    """Where the email's signature comes from. Microsoft has no API for Outlook signatures, so
    its users keep one here (source "app"); a provider that can read its own (Gmail) will return
    it from the provider instead."""
    p = provider or mail_providers.DEFAULT
    return {
        "source": p.signature_source,
        "html": settings.get("email_signature_html") or None,
        "auto": settings.get("email_signature_auto") is not False,
    }


def _limits_view(provider) -> dict:
    return {**mail_providers.limits(provider), "extensions": sorted(note_emails.ALLOWED_EXTENSIONS)}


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
            provider = mail_providers.for_org(user["org_id"])
            sender_email = (provider or mail_providers.DEFAULT).sender_email(db, user["org_id"], user["id"])
            contacts = _school_contacts(school, meeting)
            users = _org_users(db, user["org_id"])
            draft = _draft_of(db, note_id, user["id"])
            settings = _email_settings(db, user["id"])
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
    subject_values = {
        "meeting_type": MEETING_SERVICE_TYPE_LABELS.get(meeting.get("meeting_service_type") or "", ""),
        "meeting_date": _date_label(meeting.get("meeting_date")),
        "school_name": school_directory.official_name(db, user["org_id"], school),
        "school_symbol": school.get("symbol") or "",
        "city": school.get("city") or "",
        "sender_name": user.get("full_name") or "",
    }
    subject_template = settings.get("email_subject_template") or None
    return {
        "available": provider is not None,
        "provider": provider.key if provider else None,
        "sender": {"name": user.get("full_name") or "", "email": sender_email},
        "contacts": contacts,
        "users": users,
        "default_subject": note_emails.render_subject(subject_template, subject_values),
        "subject_template": subject_template,
        "default_subject_template": note_emails.DEFAULT_SUBJECT_TEMPLATE,
        "subject_values": subject_values,
        "signature": _signature_view(provider, settings),
        "note_html": note.get("content_html"),
        "note_text": note.get("content"),
        "draft": _public_draft(draft),
        "limits": _limits_view(provider),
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


def _clean_payload(body: NoteEmailIn, *, for_send: bool, provider=None) -> dict:
    max_recipients = (provider or mail_providers.DEFAULT).max_recipients
    try:
        to = note_emails.clean_recipients([r.model_dump() for r in body.to])
        cc = note_emails.drop_cc_duplicates(to, note_emails.clean_recipients([r.model_dump() for r in body.cc]))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if len(to) + len(cc) > max_recipients:
        raise HTTPException(status_code=400, detail=f"ניתן לשלוח לעד {max_recipients} נמענים")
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


# ---------------------------------------------------------------------------
# Shared by both contexts (a meeting note / the school card's contacts)
# ---------------------------------------------------------------------------

def _attach(db, user: dict, draft: dict, filename: str, content: bytes, content_type: str | None) -> dict:
    lim = mail_providers.limits(mail_providers.for_org(user["org_id"]))
    attachments = list(draft.get("attachments") or [])
    if len(attachments) >= lim["max_attachments"]:
        raise HTTPException(status_code=400, detail=f"ניתן לצרף עד {lim['max_attachments']} קבצים")
    total = sum(int(a.get("size") or 0) for a in attachments) + len(content)
    if total > lim["max_attachments_bytes"]:
        mb = f"{lim['max_attachments_bytes'] / 1_000_000:.1f}".rstrip("0").rstrip(".")
        raise HTTPException(status_code=400, detail=f"הקבצים גדולים מדי לשליחה במייל (עד {mb}MB בסך הכול)")
    ext = note_emails.extension_of(filename)
    key = f"note-emails/{user['org_id']}/{draft['id']}/{uuid.uuid4().hex}{ext}"
    db.storage.from_(note_emails.BUCKET).upload(key, content, {"content-type": content_type or "application/octet-stream"})
    item = {"key": key, "filename": filename[:200], "size": len(content), "content_type": content_type}
    row = (db.table(TABLE).update({"attachments": attachments + [item], "updated_at": _now_iso()})
           .eq("id", draft["id"]).eq("status", "draft").execute().data or [])
    if not row:
        note_emails.remove_attachment_files(db, [item])
        raise HTTPException(status_code=409, detail="המייל כבר נשלח")
    return {"attachment": {k: item[k] for k in ("key", "filename", "size")}, "draft_id": draft["id"]}


async def _read_upload(file: UploadFile) -> tuple[str, bytes]:
    filename = (file.filename or "").strip() or "file"
    if note_emails.extension_of(filename) not in note_emails.ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="סוג קובץ זה אינו מותר לצירוף")
    content = await file.read(note_emails.MAX_ATTACHMENTS_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="הקובץ ריק")
    return filename, content


def _detach(db, draft: dict | None, key: str) -> None:
    if not draft:
        return
    attachments = draft.get("attachments") or []
    removed = [a for a in attachments if a.get("key") == key]
    if removed:
        db.table(TABLE).update({"attachments": [a for a in attachments if a.get("key") != key], "updated_at": _now_iso()}) \
            .eq("id", draft["id"]).eq("status", "draft").execute()
        note_emails.remove_attachment_files(db, removed)


def _claim_and_send(db, user: dict, draft: dict, fields: dict, *, school_id: str, origin: str,
                    meeting_id: str | None, surface: str | None, provider) -> dict:
    """Sends from the caller's own mailbox through the org's mail provider — never Resend. Always through the one draft
    row, claimed draft→sending, so two sends at the same instant can't both go out; a failed
    send goes back to being that draft, with the reason, so nothing typed is lost. A sent email
    is logged in the card's "תיעוד פעולות" (school_activity `email_sent`) whatever its origin."""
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
        raise HTTPException(status_code=422, detail={"code": code, "message": message, "draft_id": row["id"]})

    sender_email = provider.sender_email(db, user["org_id"], user["id"])
    try:
        attachments = []
        for a in row.get("attachments") or []:
            content = db.storage.from_(note_emails.BUCKET).download(a["key"])
            attachments.append({"filename": a.get("filename") or "file", "content_b64": base64.b64encode(content).decode("ascii")})
    except Exception as exc:
        logger.warning("note email %s: attachment read failed: %s", row["id"], exc)
        back_to_draft("attachment_missing", "לא ניתן היה לקרוא את אחד הקבצים המצורפים — יש להסיר ולצרף אותו מחדש.")

    if not provider.daily_quota_ok(user["org_id"]):
        back_to_draft("daily_limit", "הגעתם למגבלת השליחה היומית של הארגון. המייל נשמר כטיוטה — ניתן לשלוח מחר.")

    try:
        provider.send(
            db, user["org_id"], user["id"], subject=fields["subject"],
            html=note_emails.email_body_html(fields["body_html"] or ""),
            to=[r["email"] for r in fields["to_recipients"]], cc=[r["email"] for r in fields["cc_recipients"]],
            attachments=attachments,
        )
    except Exception as exc:
        logger.warning("note email %s send failed: %s", row["id"], exc)
        code, message = provider.error_message(exc, sender_email)
        back_to_draft(code, message)

    sent_at = _now_iso()
    try:
        db.table(TABLE).update({
            "status": "sent", "sent_at": sent_at, "sender_email": sender_email, "error": None, "provider": provider.key,
            "bounce_check_status": "pending", "updated_at": sent_at,
        }).eq("id", row["id"]).execute()
    except Exception as exc:
        # Sent already — never report a failure (a retry would email the school twice).
        logger.error("note email %s sent but its row update failed: %s", row["id"], exc)
    attachment_names = [a.get("filename") for a in (row.get("attachments") or [])]
    school_activity.log_school_activity(
        db, school_id=school_id, org_id=user["org_id"], actor_id=user["id"], source=surface,
        action="email_sent", changes={"email": {"from": None, "to": {
            "email_id": row["id"], "subject": fields["subject"], "sender_email": sender_email,
            "to": fields["to_recipients"], "cc": fields["cc_recipients"], "attachments": attachment_names,
            "origin": origin, "meeting_id": meeting_id,
        }}},
    )
    return {"ok": True, "id": row["id"], "sent_at": sent_at, "sender_email": sender_email,
            "attachments": attachment_names, "fields": fields}


def _sent_view(db, r: dict) -> dict:
    author = (db.table("profiles").select("full_name").eq("id", r["author_id"]).execute().data or [{}])[0]
    return {
        "id": r["id"], "subject": r.get("subject"), "body_html": r.get("body_html"), "sent_at": r.get("sent_at"),
        "sender_email": r.get("sender_email"), "sender_name": author.get("full_name"),
        "to": r.get("to_recipients") or [], "cc": r.get("cc_recipients") or [],
        "attachments": [a.get("filename") for a in (r.get("attachments") or [])],
        "bounced": r.get("bounce_check_status") == "bounced",
        "context": r.get("context"), "meeting_id": r.get("meeting_id"),
    }


# ---------------------------------------------------------------------------
# Meeting-note emails
# ---------------------------------------------------------------------------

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
    filename, content = await _read_upload(file)
    db = get_admin_client()
    _load_context(db, user, school_id, meeting_id)
    _load_own_note(db, user, school_id, meeting_id, note_id)
    draft = _get_or_create_draft(db, user, school_id, meeting_id, note_id)
    return _attach(db, user, draft, filename, content, file.content_type)


@router.delete("/{school_id}/meetings/{meeting_id}/note-email/attachments")
def remove_note_email_attachment(school_id: str, meeting_id: str, note_id: str, key: str, user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _load_context(db, user, school_id, meeting_id)
    _load_own_note(db, user, school_id, meeting_id, note_id)
    _detach(db, _draft_of(db, note_id, user["id"]), key)
    return {"ok": True}


@router.post("/{school_id}/meetings/{meeting_id}/note-email/send")
def send_note_email(school_id: str, meeting_id: str, body: NoteEmailIn, user: Annotated[dict, Depends(get_current_user)],
                    x_client_surface: Annotated[str | None, Header()] = None):
    db = get_admin_client()
    _load_context(db, user, school_id, meeting_id)
    _load_own_note(db, user, school_id, meeting_id, body.note_id)
    provider = _require_mailbox(user["org_id"])
    fields = _clean_payload(body, for_send=True, provider=provider)
    draft = _get_or_create_draft(db, user, school_id, meeting_id, body.note_id)
    result = _claim_and_send(db, user, draft, fields, school_id=school_id, origin="note", meeting_id=meeting_id,
                             surface=school_activity.client_surface(x_client_surface), provider=provider)
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=None, action="note_emailed",
        meta={
            "note_id": body.note_id, "subject": fields["subject"], "sender_email": result["sender_email"],
            "to": fields["to_recipients"], "cc": fields["cc_recipients"], "attachments": result["attachments"],
        },
    )
    return {k: result[k] for k in ("ok", "id", "sent_at", "sender_email")}


@router.get("/{school_id}/meetings/{meeting_id}/note-emails/{email_id}")
def get_sent_note_email(school_id: str, meeting_id: str, email_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """What was actually sent (the "נשלח ל…" line) — anyone with access to the meeting's notes."""
    db = get_admin_client()
    _load_context(db, user, school_id, meeting_id)
    rows = (db.table(TABLE).select("*").eq("id", email_id).eq("meeting_id", meeting_id)
            .eq("school_id", school_id).eq("status", "sent").execute().data or [])
    if not rows:
        raise HTTPException(status_code=404, detail="המייל לא נמצא")
    return _sent_view(db, rows[0])


# ---------------------------------------------------------------------------
# The school card's "אנשי קשר" (school / district / ownership): an empty email, several drafts
# per user + card (context 'school'; meeting_id / note_id NULL).
# ---------------------------------------------------------------------------

def _load_card(db, user: dict, school_id: str) -> dict:
    _require_school_access_for_meeting_activity(db, user, school_id)
    school = (db.table("schools").select("*").eq("id", school_id).eq("org_id", user["org_id"]).execute().data or [None])[0]
    if not school:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
    return school


def _school_draft(db, user: dict, school_id: str, draft_id: str) -> dict:
    """The caller's own card draft (404 for anyone else's, or one already sent)."""
    rows = (db.table(TABLE).select("*").eq("id", draft_id).eq("school_id", school_id).eq("context", "school")
            .eq("author_id", user["id"]).eq("status", "draft").execute().data or [])
    if not rows:
        raise HTTPException(status_code=404, detail="הטיוטה לא נמצאה — ייתכן שכבר נשלחה או נמחקה")
    return rows[0]


def _new_school_draft(db, user: dict, school_id: str, fields: dict | None = None) -> dict:
    return db.table(TABLE).insert({
        **(fields or {}), "org_id": user["org_id"], "school_id": school_id, "context": "school",
        "author_id": user["id"], "status": "draft",
    }).execute().data[0]


def _draft_summary(row: dict) -> dict:
    return {
        "id": row["id"], "subject": row.get("subject"), "to": row.get("to_recipients") or [],
        "updated_at": row.get("updated_at"), "attachments_count": len(row.get("attachments") or []),
    }


class SchoolEmailIn(BaseModel):
    to: list[RecipientIn] = []
    cc: list[RecipientIn] = []
    subject: str | None = None
    body_html: str | None = None
    draft_id: str | None = None


def _clean_school_payload(body: SchoolEmailIn, *, for_send: bool, provider=None) -> dict:
    return _clean_payload(NoteEmailIn(note_id="", to=body.to, cc=body.cc, subject=body.subject, body_html=body.body_html),
                          for_send=for_send, provider=provider)


@router.get("/{school_id}/school-email/options")
def get_school_email_options(school_id: str, user: Annotated[dict, Depends(get_current_user)]):
    for attempt in range(2):
        try:
            db = get_admin_client()
            school = _load_card(db, user, school_id)
            provider = mail_providers.for_org(user["org_id"])
            sender_email = (provider or mail_providers.DEFAULT).sender_email(db, user["org_id"], user["id"])
            settings = _email_settings(db, user["id"])
            contacts = _school_contacts(school, {})
            users = _org_users(db, user["org_id"])
            drafts = (db.table(TABLE).select("id, subject, to_recipients, updated_at, attachments")
                      .eq("school_id", school_id).eq("context", "school").eq("author_id", user["id"])
                      .eq("status", "draft").order("updated_at", desc=True).execute().data or [])
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_school_email_options attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_school_email_options failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    return {
        "available": provider is not None,
        "provider": provider.key if provider else None,
        "sender": {"name": user.get("full_name") or "", "email": sender_email},
        "contacts": contacts,
        "users": users,
        "official_name": school_directory.official_name(db, user["org_id"], school),
        "drafts": [_draft_summary(d) for d in drafts],
        "signature": _signature_view(provider, settings),
        "limits": _limits_view(provider),
    }


@router.get("/{school_id}/school-email/drafts/{draft_id}")
def get_school_email_draft(school_id: str, draft_id: str, user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _load_card(db, user, school_id)
    return {"draft": _public_draft(_school_draft(db, user, school_id, draft_id))}


@router.post("/{school_id}/school-email/drafts")
def create_school_email_draft(school_id: str, body: SchoolEmailIn, user: Annotated[dict, Depends(get_current_user)]):
    fields = _clean_school_payload(body, for_send=False)
    db = get_admin_client()
    _load_card(db, user, school_id)
    return {"draft": _public_draft(_new_school_draft(db, user, school_id, fields))}


@router.put("/{school_id}/school-email/drafts/{draft_id}")
def update_school_email_draft(school_id: str, draft_id: str, body: SchoolEmailIn, user: Annotated[dict, Depends(get_current_user)]):
    fields = _clean_school_payload(body, for_send=False)
    db = get_admin_client()
    _load_card(db, user, school_id)
    draft = _school_draft(db, user, school_id, draft_id)
    row = (db.table(TABLE).update({**fields, "error": None, "updated_at": _now_iso()})
           .eq("id", draft["id"]).eq("status", "draft").execute().data or [])
    if not row:
        raise HTTPException(status_code=409, detail="המייל כבר נשלח")
    return {"draft": _public_draft(row[0])}


@router.delete("/{school_id}/school-email/drafts/{draft_id}")
def delete_school_email_draft(school_id: str, draft_id: str, user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _load_card(db, user, school_id)
    draft = _school_draft(db, user, school_id, draft_id)
    db.table(TABLE).delete().eq("id", draft["id"]).eq("status", "draft").execute()
    note_emails.remove_attachment_files(db, draft.get("attachments"))
    return {"ok": True}


@router.post("/{school_id}/school-email/attachments")
async def add_school_email_attachment(
    school_id: str, user: Annotated[dict, Depends(get_current_user)],
    draft_id: str | None = Form(None), file: UploadFile = File(...),
):
    """With no draft yet (a file attached before anything was saved) a draft is created."""
    filename, content = await _read_upload(file)
    db = get_admin_client()
    _load_card(db, user, school_id)
    draft = _school_draft(db, user, school_id, draft_id) if draft_id else _new_school_draft(db, user, school_id)
    return _attach(db, user, draft, filename, content, file.content_type)


@router.delete("/{school_id}/school-email/attachments")
def remove_school_email_attachment(school_id: str, draft_id: str, key: str, user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _load_card(db, user, school_id)
    _detach(db, _school_draft(db, user, school_id, draft_id), key)
    return {"ok": True}


@router.post("/{school_id}/school-email/send")
def send_school_email(school_id: str, body: SchoolEmailIn, user: Annotated[dict, Depends(get_current_user)],
                      x_client_surface: Annotated[str | None, Header()] = None):
    db = get_admin_client()
    _load_card(db, user, school_id)
    provider = _require_mailbox(user["org_id"])
    fields = _clean_school_payload(body, for_send=True, provider=provider)
    draft = _school_draft(db, user, school_id, body.draft_id) if body.draft_id else _new_school_draft(db, user, school_id)
    result = _claim_and_send(db, user, draft, fields, school_id=school_id, origin="card", meeting_id=None,
                             surface=school_activity.client_surface(x_client_surface), provider=provider)
    return {k: result[k] for k in ("ok", "id", "sent_at", "sender_email")}


@router.get("/{school_id}/emails/{email_id}")
def get_sent_school_email(school_id: str, email_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Any sent email of the card (from its contacts or a meeting note) — "הצג את המייל" in תיעוד פעולות."""
    db = get_admin_client()
    _load_card(db, user, school_id)
    rows = (db.table(TABLE).select("*").eq("id", email_id).eq("school_id", school_id)
            .eq("org_id", user["org_id"]).eq("status", "sent").execute().data or [])
    if not rows:
        raise HTTPException(status_code=404, detail="המייל לא נמצא")
    return _sent_view(db, rows[0])
