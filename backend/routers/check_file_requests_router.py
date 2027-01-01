"""בקשת קבצים לבדיקה — an advisor asks a school, by email, to upload the files for a check, with
no meeting involved (the "בדיקות" tab of the school card).

Works like the day-before meeting file request (meeting_upload_router): a per-recipient link to
the public upload page, the same file validation, the same "הרץ בדיקה" from the uploaded files.
What differs:
- the request is not tied to a meeting: its own tables, check_file_requests (one row per
  recipient sent — the activity log, the open tracking and the monthly limit all read it) and
  check_request_files (files uploaded through it, one pool per send = batch_id);
- each row keeps a snapshot of the files it asked for (requested_items), since the sender can
  drop items the checklist would otherwise ask for;
- only the sender is notified when files arrive;
- at most MONTHLY_LIMIT recipients per school per calendar month (Israel time), org-wide —
  counted per recipient, a request for the missing files included, a failed send not.
"""
import html
import logging
import os
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel

import school_directory
import task_logic
from academic_years import ACADEMIC_YEARS, DEFAULT_ACADEMIC_YEAR, resolve_inherited_year_admin
from auth import get_current_user
from booking_lock import booking_locks
from email_resend import send_resend_email
from email_tracking import add_open_pixel
from gefen_accounts import resolve_year_accounts
from meeting_upload_logic import (
    DIVISION_LABELS,
    HOW_TO_DOWNLOAD_NOTE,
    build_upload_checklist,
    compute_upload_comparison,
    email_lines,
    fetch_no_expenses,
    file_divisions,
    file_matches_scope,
    file_type_label,
    files_list_email_html,
    public_items,
)
from rich_html import sanitize_rich_html
from routers.analyze_router import _normalize_symbol
from routers.meeting_upload_router import (
    NoExpensesIn,
    _reclassify_gefen_budgets,
    _year_date_range_label,
    inspect_and_store_uploads,
    set_no_expenses,
)
from routers.schools_router import (
    _COORDINATOR_REF_FIELDS,
    _create_notifications,
    _gefen_files_slots_for_school,
    _require_school_access_for_meeting_activity,
    _resolve_coordinator_ref,
    _resolve_gefen_files_responsible_for_slot,
)
from routers.tasks_router import _RichEmailRewriter, _email_shell
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

MONTHLY_LIMIT = 5
LINK_DAYS = 7
ISRAEL_TZ = ZoneInfo("Asia/Jerusalem")
# A row stays "sending" only while its email is going out; one left behind by a killed worker
# must not hold a slot of the monthly limit forever.
SENDING_COUNTS_FOR = timedelta(minutes=10)

ALL_SCOPE = "all"
REQUIRED_TOKENS = ("upload_link", "files_list", "expires_date")
MESSAGE_TOKENS = REQUIRED_TOKENS + ("recipient_name", "school_name", "sender_name")
SUBJECT = 'בקשת קבצים לבדיקת תקציב הגפ"ן'
FOLLOWUP_SUBJECT = 'תזכורת: חסרים קבצים לבדיקת תקציב הגפ"ן'

DEFAULT_BODY = (
    "שלום {recipient_name},\n\n"
    'לצורך בדיקה של תקציב הגפ"ן של {school_name}, נשמח שתעלו את קבצי האקסל הבאים:\n\n'
    "{files_list}\n\n"
    "{upload_link}\n\n"
    f"{HOW_TO_DOWNLOAD_NOTE}\n"
    "הקישור פתוח להעלאת קבצים עד {expires_date}.\n\n"
    "תודה,\n{sender_name}"
)

LIMIT_DETAIL = (
    "ניתן לשלוח לבית ספר זה עד {limit} בקשות קבצים בחודש (כל נמען נספר כבקשה). "
    "נותרו החודש {remaining}."
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _month_start_utc(now: datetime | None = None) -> datetime:
    local = (now or _now()).astimezone(ISRAEL_TZ)
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def _link_expiry(now: datetime | None = None) -> datetime:
    """The end of the LINK_DAYS-th day from today, Israel time — the date the recipient is told."""
    local = (now or _now()).astimezone(ISRAEL_TZ) + timedelta(days=LINK_DAYS)
    return local.replace(hour=23, minute=59, second=59, microsecond=0).astimezone(timezone.utc)


def _date_label(value: datetime | str) -> str:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    return dt.astimezone(ISRAEL_TZ).strftime("%d/%m/%Y")


def _used_this_month(db, school_id: str, now: datetime | None = None) -> int:
    now = now or _now()
    rows = (
        db.table("check_file_requests").select("status, sent_at")
        .eq("school_id", school_id).in_("status", ["sent", "sending"])
        .gte("sent_at", _month_start_utc(now).isoformat()).execute().data or []
    )
    stale_before = now - SENDING_COUNTS_FOR
    return sum(
        1 for r in rows
        if r["status"] == "sent" or datetime.fromisoformat(r["sent_at"].replace("Z", "+00:00")) > stale_before
    )


def _load_school(db, user: dict, school_id: str) -> dict:
    """The school, once the caller's org and advisor access are checked (404 for another org)."""
    _require_school_access_for_meeting_activity(db, user, school_id)
    rows = db.table("schools").select("*").eq("id", school_id).execute().data
    if not rows:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
    return rows[0]


def _school_contacts(school: dict) -> list[dict]:
    """Every contact of the school card with an email, once per email (a person filling two
    roles is listed with both)."""
    refs = list(_COORDINATOR_REF_FIELDS) + [f"extra:{i}" for i in range(len(school.get("extra_contacts") or []))]
    by_email: dict[str, dict] = {}
    for ref in refs:
        contact = _resolve_coordinator_ref(school, ref)
        email = ((contact or {}).get("email") or "").strip()
        if not email:
            continue
        key = email.lower()
        if key in by_email:
            by_email[key]["role_label"] += f", {contact['role_label']}"
            continue
        by_email[key] = {"ref": ref, "email": email, "name": contact.get("name"), "role_label": contact["role_label"]}
    return list(by_email.values())


def _division_options(db, school: dict, academic_year: str) -> list[dict]:
    """The divisions of the year's accounts, when there are 2+ (otherwise nothing to choose)."""
    accounts = resolve_year_accounts(db, school["id"], academic_year, school.get("stage"))
    types = [a["division_type"] for a in accounts if a.get("division_type")]
    if len(types) < 2:
        return []
    return [{"key": dt, "label": DIVISION_LABELS.get(dt, dt)} for dt in types]


def _scope_list(scope_key: str) -> list[str] | None:
    return None if scope_key == ALL_SCOPE else [scope_key]


def _default_recipients(school: dict, division_keys: list[str]) -> list[dict]:
    """The school's "אחראי/ת קבצי גפן" — each with the division of their slot."""
    slot_division = {"tichon": ["tikkon"], "beinayim": ["beinayim", "yesodi"]}
    out: dict[str, dict] = {}
    for slot in _gefen_files_slots_for_school(school):
        contact = _resolve_gefen_files_responsible_for_slot(school, slot)
        if not contact:
            continue
        key = contact["email"].strip().lower()
        division = next((d for d in slot_division.get(slot, []) if d in division_keys), None)
        if key in out:
            out[key]["scope_key"] = ALL_SCOPE  # one person responsible for both divisions
            continue
        out[key] = {"email": contact["email"].strip(), "scope_key": division or ALL_SCOPE}
    return list(out.values())


def _opted_out(db, school_id: str, emails: list[str]) -> tuple[set[str], bool]:
    """(opted-out emails, is an active client) — the same rule as the meeting file request: an
    active client's contacts are emailed anyway, and only a non-client's email offers opt-out.
    A failed lookup counts as no one opted out (as in request_missing_files), with the opt-out
    line still in the email."""
    try:
        return _opted_out_lookup(db, school_id, emails)
    except Exception as exc:
        logger.warning("check-file-request: opt-out lookup failed (non-fatal): %s", exc)
        return set(), False


def _opted_out_lookup(db, school_id: str, emails: list[str]) -> tuple[set[str], bool]:
    client_status = resolve_inherited_year_admin(db, [school_id], DEFAULT_ACADEMIC_YEAR).get(school_id, {}).get("client_status")
    if client_status == "active":
        return set(), True
    return task_logic.fetch_opted_out_emails(db, [e.strip().lower() for e in emails]), False


def _opt_out_link(email: str) -> str:
    email_lower = email.strip().lower()
    return f"{os.getenv('APP_URL', '')}/tasks/opt-out?email={email_lower}&token={task_logic.make_optout_token(email_lower)}"


def _sender_name(db, user: dict) -> str:
    try:
        rows = db.table("profiles").select("full_name").eq("id", user["id"]).execute().data or []
        return (rows[0].get("full_name") if rows else None) or user.get("full_name") or ""
    except Exception as exc:
        logger.warning("check-file-request: sender name lookup failed (non-fatal): %s", exc)
        return user.get("full_name") or ""


# ---------------------------------------------------------------------------
# The email
# ---------------------------------------------------------------------------

_BLOCK_TOKEN_RE = re.compile(r"<p\b[^>]*>\s*(\{files_list\}|\{upload_link\})\s*</p>")


def _files_list_html(lines: list[tuple[str, str | None]]) -> str:
    return files_list_email_html(lines)


def _upload_button_html(url: str) -> str:
    return (
        '<div style="text-align: center; margin: 8px 0 16px 0;">'
        f'<a href="{html.escape(url, quote=True)}" style="display: inline-block; background: #0070F3; color: white; '
        'font-size: 14px; font-weight: 700; padding: 12px 28px; border-radius: 8px; '
        'text-decoration: none;">העלאת קבצים</a></div>'
    )


def _missing_tokens(body_html: str) -> list[str]:
    return [t for t in REQUIRED_TOKENS if "{" + t + "}" not in body_html]


def render_email(body_html: str, *, recipient_name: str | None, school_name: str, sender_name: str,
                 expires_date: str, files: list[tuple[str, str | None]], upload_url: str, opt_out_link: str | None) -> str:
    """The email for one recipient: the (sanitized) TipTap body with its placeholders filled in,
    inline-styled like a task message, in the same branded card."""
    def esc(v):
        return html.escape(v or "", quote=False)
    first_name = (recipient_name or "").strip().split(" ")[0] if recipient_name else ""
    body = (body_html.replace("{recipient_name}", esc(first_name))
            .replace("{school_name}", esc(school_name))
            .replace("{sender_name}", esc(sender_name))
            .replace("{expires_date}", esc(expires_date)))
    rewriter = _RichEmailRewriter()
    rewriter.feed(body)
    rewriter.close()
    out = "".join(rewriter.out)
    out = re.sub(r"(<p\b[^>]*>)\s*</p>", r"\1<br /></p>", out)
    blocks = {"{files_list}": _files_list_html(files), "{upload_link}": _upload_button_html(upload_url)}
    out = _BLOCK_TOKEN_RE.sub(lambda m: blocks[m.group(1)], out)
    for token, block in blocks.items():
        out = out.replace(token, block)
    if opt_out_link:
        safe = html.escape(opt_out_link, quote=True)
        out += (f'<p style="margin: 16px 0 0 0; font-size: 12px; color: #64748b;">להסרה מרשימת התפוצה: '
                f'<a href="{safe}" style="color: #64748b;">{safe}</a></p>')
    return _email_shell(out, branded=True)


def _followup_body_html() -> str:
    return (
        "<p>שלום {recipient_name},</p>"
        '<p>תודה על הקבצים שהועלו לבדיקת תקציב הגפ"ן של {school_name}. עדיין חסרים קבצי האקסל הבאים:</p>'
        "<p>{files_list}</p><p>{upload_link}</p>"
        f"<p>{HOW_TO_DOWNLOAD_NOTE}</p>"
        "<p>הקישור פתוח להעלאת קבצים עד {expires_date}.</p>"
        "<p>תודה,<br>{sender_name}</p>"
    )


# ---------------------------------------------------------------------------
# Sending (shared by a new request and a request for the missing files)
# ---------------------------------------------------------------------------

def _send_rows(db, school: dict, user: dict, rows: list[dict], reply_to: str | None) -> dict:
    """Reserves the monthly slots and inserts the rows ("sending") under a per-school lock, so
    two clicks at once can't pass the limit together; then sends each email outside the lock and
    records how it went. A failed send frees its slot."""
    with booking_locks([f"filereq:{school['id']}"]):
        used = _used_this_month(db, school["id"])
        remaining = max(0, MONTHLY_LIMIT - used)
        if len(rows) > remaining:
            raise HTTPException(status_code=429, detail={
                "code": "monthly_limit",
                "message": LIMIT_DETAIL.format(limit=MONTHLY_LIMIT, remaining=remaining),
                "remaining": remaining,
            })
        db.table("check_file_requests").insert([
            {k: v for k, v in r.items() if not k.startswith("_")} for r in rows
        ]).execute()

    sent = failed = 0
    for r in rows:
        status, error = "sent", None
        try:
            send_resend_email(r["recipient_email"], r["subject"], r["_tracked_html"], reply_to=reply_to,
                              org_id=school.get("org_id"), kind="check_file_request")
            sent += 1
        except Exception as exc:
            status, error = "failed", str(exc)
            failed += 1
            logger.warning("check-file-request: failed to email %s: %s", r["recipient_email"], exc)
        try:
            db.table("check_file_requests").update({"status": status, "error_message": error}).eq("id", r["id"]).execute()
        except Exception as exc:
            logger.error("check-file-request: failed to record the send to %s: %s", r["recipient_email"], exc)
    return {"sent": sent, "failed": failed, "remaining": max(0, MONTHLY_LIMIT - _used_this_month(db, school["id"]))}


def _build_row(*, school: dict, user: dict, academic_year: str, batch_id: str, recipient: dict, scope: list[str] | None,
               snapshot: dict, body_html: str, subject: str, sender_name: str, opt_out: bool,
               message_type: str = "request", parent_request_id: str | None = None) -> dict:
    token = secrets.token_urlsafe(32)
    expires_at = _link_expiry()
    upload_url = f"{os.getenv('APP_URL', '')}/check-upload/{token}"
    email_html = render_email(
        # {school_name} = the official directory name (set by the caller), never the org's nickname.
        body_html, recipient_name=recipient.get("name"), school_name=school.get("official_name") or school.get("name") or "",
        sender_name=sender_name, expires_date=_date_label(expires_at),
        files=email_lines(snapshot["items"], snapshot.get("multi_division", False)), upload_url=upload_url,
        opt_out_link=_opt_out_link(recipient["email"]) if opt_out else None,
    )
    tracked_html, open_token = add_open_pixel(email_html)
    return {
        "id": str(uuid.uuid4()),
        "org_id": school["org_id"],
        "school_id": school["id"],
        "academic_year": academic_year,
        "batch_id": batch_id,
        "parent_request_id": parent_request_id,
        "message_type": message_type,
        "token": token,
        "expires_at": expires_at.isoformat(),
        "recipient_email": recipient["email"],
        "recipient_name": recipient.get("name"),
        "recipient_role": recipient.get("role_label"),
        "division_scope": scope,
        "requested_items": snapshot,
        "subject": subject,
        # The original html (no pixel): previewing the stored copy must never count as an open.
        "body_html": email_html,
        "open_token": open_token,
        "status": "sending",
        "sent_by": user["id"],
        "sent_at": _now().isoformat(),
        "_tracked_html": tracked_html,
    }


def _reply_to(db, user: dict) -> str | None:
    email = (user.get("email") or "").strip()
    if email:
        return email
    if user.get("support_mode"):
        return None  # the superadmin's own address must never reach the school (support_mode.py)
    try:
        rows = db.table("profiles").select("email").eq("id", user["id"]).execute().data or []
        return ((rows[0].get("email") if rows else None) or "").strip() or None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Authenticated endpoints
# ---------------------------------------------------------------------------

def _valid_year(academic_year: str | None) -> str:
    year = academic_year or DEFAULT_ACADEMIC_YEAR
    if year not in ACADEMIC_YEARS:
        raise HTTPException(status_code=400, detail="שנת לימודים לא תקינה")
    return year


@router.get("/schools/{school_id}/check-file-requests/options")
def get_request_options(school_id: str, user: Annotated[dict, Depends(get_current_user)], academic_year: str | None = None):
    """What the "בקשת קבצים לבדיקה" window shows: contacts, divisions, each division's file list,
    the default message, the link's end date and how many requests are left this month."""
    year = _valid_year(academic_year)
    for attempt in range(2):
        try:
            db = get_admin_client()
            school = _load_school(db, user, school_id)
            divisions = _division_options(db, school, year)
            scope_keys = [ALL_SCOPE] + [d["key"] for d in divisions]
            checklists = {}
            for key in scope_keys:
                cl = build_upload_checklist(db, school, year, _scope_list(key))
                checklists[key] = {"items": [i["label"] for i in cl["items"]], "no_baseline_this_year": cl["no_baseline_this_year"]}
            contacts = _school_contacts(school)
            used = _used_this_month(db, school_id)
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_request_options attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_request_options failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    opted_out, _active = _opted_out(db, school_id, [c["email"] for c in contacts])
    for c in contacts:
        c["opted_out"] = c["email"].lower() in opted_out
    defaults = [d for d in _default_recipients(school, [d["key"] for d in divisions]) if d["email"].lower() not in opted_out]
    return {
        "academic_year": year,
        "contacts": contacts,
        "default_recipients": defaults,
        "divisions": divisions,
        "checklists": checklists,
        "default_body": DEFAULT_BODY,
        "expires_date": _date_label(_link_expiry()),
        "link_days": LINK_DAYS,
        "monthly_limit": MONTHLY_LIMIT,
        "remaining": max(0, MONTHLY_LIMIT - used),
    }


class RecipientIn(BaseModel):
    email: str
    scope_key: str = ALL_SCOPE


class SendRequestIn(BaseModel):
    academic_year: str
    recipients: list[RecipientIn]
    # {scope_key: [item labels]} — files of that scope's list the sender chose not to ask for.
    excluded_items: dict[str, list[str]] = {}
    body_html: str


@router.post("/schools/{school_id}/check-file-requests")
def send_check_file_request(school_id: str, body: SendRequestIn, user: Annotated[dict, Depends(get_current_user)]):
    year = _valid_year(body.academic_year)
    db = get_admin_client()
    school = _load_school(db, user, school_id)
    school_directory.with_official_names(db, school["org_id"], [school])

    body_html = sanitize_rich_html(body.body_html, "נוסח ההודעה ארוך מדי") or ""
    missing = _missing_tokens(body_html)
    if missing:
        raise HTTPException(status_code=400, detail="בנוסח ההודעה חסרים פרטים חובה (קישור ההעלאה, רשימת הקבצים ותאריך התפוגה)")

    if not body.recipients:
        raise HTTPException(status_code=400, detail="יש לבחור לפחות נמען אחד")
    contacts = {c["email"].lower(): c for c in _school_contacts(school)}
    division_keys = {d["key"] for d in _division_options(db, school, year)}
    chosen: dict[str, tuple[dict, str]] = {}
    for r in body.recipients:
        # Only ever a contact of this school — never a client-supplied address.
        contact = contacts.get(r.email.strip().lower())
        if not contact:
            raise HTTPException(status_code=400, detail="הנמען אינו איש קשר של בית הספר")
        if r.scope_key != ALL_SCOPE and r.scope_key not in division_keys:
            raise HTTPException(status_code=400, detail="חטיבה לא תקינה")
        chosen[contact["email"].lower()] = (contact, r.scope_key)

    opted_out, active_client = _opted_out(db, school_id, list(chosen))
    blocked = [c["email"] for c, _s in chosen.values() if c["email"].lower() in opted_out]
    if blocked:
        raise HTTPException(status_code=400, detail=f"הנמען ביקש הסרה מרשימת התפוצה: {', '.join(blocked)}")

    snapshots: dict[str, dict] = {}
    for _contact, scope_key in chosen.values():
        if scope_key in snapshots:
            continue
        cl = build_upload_checklist(db, school, year, _scope_list(scope_key))
        excluded = set(body.excluded_items.get(scope_key) or [])
        items = [i for i in cl["items"] if i["label"] not in excluded]
        if not items:
            raise HTTPException(status_code=400, detail="יש לבחור לפחות קובץ אחד לבקשה")
        snapshots[scope_key] = {**cl, "items": items}

    sender_name = _sender_name(db, user)
    batch_id = str(uuid.uuid4())
    rows = [
        _build_row(school=school, user=user, academic_year=year, batch_id=batch_id, recipient=contact,
                   scope=_scope_list(scope_key), snapshot=snapshots[scope_key], body_html=body_html,
                   subject=SUBJECT, sender_name=sender_name, opt_out=not active_client)
        for contact, scope_key in chosen.values()
    ]
    result = _send_rows(db, school, user, rows, _reply_to(db, user))
    return {"ok": True, "batch_id": batch_id, **result}


def _batch_summaries(db, school: dict, rows: list[dict]) -> list[dict]:
    """The activity log: one entry per send (batch), newest first — who sent, to whom, what was
    asked, what was opened, what arrived and what is still missing."""
    batch_ids = list({r["batch_id"] for r in rows})
    files = (
        db.table("check_request_files")
        .select("id, request_id, batch_id, original_filename, identified_type, division_type, covers_divisions, budgets, academic_year, uploaded_at")
        .in_("batch_id", batch_ids).order("uploaded_at").execute().data or []
    ) if batch_ids else []
    names: dict[str, str] = {}
    sender_ids = list({r["sent_by"] for r in rows if r.get("sent_by")})
    if sender_ids:
        try:
            names = {p["id"]: p.get("full_name") or "" for p in db.table("profiles").select("id, full_name").in_("id", sender_ids).execute().data or []}
        except Exception as exc:
            logger.warning("check-file-requests: sender names lookup failed (non-fatal): %s", exc)
    recipient_names = {r["id"]: r.get("recipient_name") for r in rows}
    multi_division = school.get("stage") == "sheshshnati"
    no_expenses = {b: fetch_no_expenses(db, "check", b) for b in batch_ids}

    batches = []
    for batch_id in batch_ids:
        batch_rows = sorted((r for r in rows if r["batch_id"] == batch_id), key=lambda r: r.get("sent_at") or "")
        first = batch_rows[0]
        year = first["academic_year"]
        batch_files = [f for f in files if f["batch_id"] == batch_id and f.get("academic_year") == year]
        # The latest row per recipient says what is still asked of them. A failed send reached no
        # one, so it neither replaces the request before it nor stops asking again.
        latest = {r["recipient_email"].lower(): r for r in batch_rows if r["status"] != "failed"}
        missing: list[str] = []
        marked: list[str] = []
        all_received = True
        messages = []
        for r in batch_rows:
            snapshot = r.get("requested_items") or {"items": []}
            comparison = compute_upload_comparison(snapshot, batch_files, no_expenses[batch_id].get(year))
            marked += [i["label"] for i in comparison["items"] if i.get("no_expenses") and i["label"] not in marked]
            is_latest = (latest.get(r["recipient_email"].lower()) or {}).get("id") == r["id"]
            row_missing = [i["label"] for i in comparison["items"] if not i["received"]]
            if is_latest and r["status"] == "sent":
                missing += [m for m in row_missing if m not in missing]
                all_received = all_received and not row_missing
            messages.append({
                "id": r["id"],
                "message_type": r["message_type"],
                "recipient_email": r["recipient_email"],
                "recipient_name": r.get("recipient_name"),
                "recipient_role": r.get("recipient_role"),
                "division_label": (
                    "כל החטיבות" if not r.get("division_scope")
                    else ", ".join(DIVISION_LABELS.get(d, d) for d in r["division_scope"])
                ),
                "requested_items": [i["label"] for i in snapshot.get("items") or []],
                "missing_items": row_missing,
                "status": r["status"],
                "error_message": r.get("error_message"),
                "sent_at": r.get("sent_at"),
                "opened_at": r.get("opened_at"),
                "expires_at": r.get("expires_at"),
                "sent_by_name": names.get(r.get("sent_by")) or "",
                "body_html": r.get("body_html"),
                "subject": r.get("subject"),
                "can_request_again": is_latest and r["status"] == "sent" and bool(row_missing),
            })
        batches.append({
            "batch_id": batch_id,
            "academic_year": year,
            "sent_at": first.get("sent_at"),
            "sent_by": first.get("sent_by"),
            "sent_by_name": names.get(first.get("sent_by")) or "",
            "messages": messages,
            "files": [{
                "id": f["id"],
                "filename": f["original_filename"],
                "type_label": file_type_label(
                    f.get("identified_type"),
                    "both" if len(file_divisions(f) or ()) > 1 else f.get("division_type"),
                    f.get("budgets"), multi_division,
                ),
                "uploaded_by": recipient_names.get(f.get("request_id")),
                "uploaded_at": f.get("uploaded_at"),
            } for f in batch_files],
            "missing_items": missing,
            # Files the school said it has no expenses for — shown, never asked again.
            "no_expenses_items": marked,
            "all_received": all_received and any(m["status"] == "sent" for m in messages),
            "can_run_check": bool(batch_files),
        })
    batches.sort(key=lambda b: b.get("sent_at") or "", reverse=True)
    return batches


@router.get("/schools/{school_id}/check-file-requests")
def list_check_file_requests(school_id: str, user: Annotated[dict, Depends(get_current_user)], academic_year: str | None = None,
                             batch_id: str | None = None):
    for attempt in range(2):
        try:
            db = get_admin_client()
            school = _load_school(db, user, school_id)
            query = db.table("check_file_requests").select(
                "id, batch_id, academic_year, message_type, recipient_email, recipient_name, recipient_role, division_scope, "
                "requested_items, subject, body_html, status, error_message, sent_by, sent_at, opened_at, expires_at"
            ).eq("school_id", school_id)
            if academic_year:
                query = query.eq("academic_year", academic_year)
            if batch_id:
                query = query.eq("batch_id", batch_id)
            rows = query.order("sent_at").execute().data or []
            used = _used_this_month(db, school_id)
            return {
                "batches": _batch_summaries(db, school, rows),
                "monthly_limit": MONTHLY_LIMIT,
                "remaining": max(0, MONTHLY_LIMIT - used),
            }
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_check_file_requests attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("list_check_file_requests failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.post("/schools/{school_id}/check-file-requests/{request_id}/request-missing")
def request_missing_check_files(school_id: str, request_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Asks one recipient again for what is still missing — a new link (LINK_DAYS days), counted
    in the monthly limit like any request."""
    db = get_admin_client()
    school = _load_school(db, user, school_id)
    school_directory.with_official_names(db, school["org_id"], [school])
    rows = db.table("check_file_requests").select("*").eq("id", request_id).eq("school_id", school_id).execute().data
    if not rows:
        raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
    original = rows[0]
    if original["status"] != "sent":
        raise HTTPException(status_code=400, detail="הבקשה הזו לא נשלחה — יש לשלוח בקשה חדשה")
    newer = (
        db.table("check_file_requests").select("id, sent_at").eq("batch_id", original["batch_id"])
        .eq("recipient_email", original["recipient_email"]).in_("status", ["sent", "sending"])
        .gt("sent_at", original["sent_at"]).execute().data or []
    )
    if newer:
        raise HTTPException(status_code=409, detail="כבר נשלחה בקשה חדשה יותר לנמען זה — רעננו את הרשימה")

    files = (
        db.table("check_request_files").select("identified_type, division_type, covers_divisions, budgets")
        .eq("batch_id", original["batch_id"]).eq("academic_year", original["academic_year"]).execute().data or []
    )
    snapshot = original.get("requested_items") or {"items": []}
    year = original["academic_year"]
    comparison = compute_upload_comparison(snapshot, files, fetch_no_expenses(db, "check", original["batch_id"], year).get(year))
    missing = [{k: v for k, v in i.items() if k != "received"} for i in comparison["items"] if not i["received"]]
    if not missing:
        raise HTTPException(status_code=400, detail="כל הקבצים שהתבקשו כבר התקבלו")

    opted_out, active_client = _opted_out(db, school_id, [original["recipient_email"]])
    if original["recipient_email"].lower() in opted_out:
        raise HTTPException(status_code=400, detail="הנמען ביקש הסרה מרשימת התפוצה")

    recipient = {"email": original["recipient_email"], "name": original.get("recipient_name"), "role_label": original.get("recipient_role")}
    row = _build_row(
        school=school, user=user, academic_year=original["academic_year"], batch_id=original["batch_id"],
        recipient=recipient, scope=original.get("division_scope"), snapshot={**snapshot, "items": missing},
        body_html=_followup_body_html(), subject=FOLLOWUP_SUBJECT, sender_name=_sender_name(db, user),
        opt_out=not active_client, message_type="followup", parent_request_id=original["id"],
    )
    result = _send_rows(db, school, user, [row], _reply_to(db, user))
    return {"ok": True, **result}


@router.get("/schools/{school_id}/check-file-requests/files/{file_id}/download")
def download_check_request_file(school_id: str, file_id: str, user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _load_school(db, user, school_id)
    rows = db.table("check_request_files").select("storage_key, original_filename").eq("id", file_id).eq("school_id", school_id).execute().data
    if not rows:
        raise HTTPException(status_code=404, detail="הקובץ לא נמצא")
    row = rows[0]
    try:
        content = db.storage.from_("check-files").download(row["storage_key"])
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"שגיאה בהורדת הקובץ: {exc}")
    import urllib.parse
    ext = Path(row["original_filename"] or "").suffix or ".xlsx"
    encoded_name = urllib.parse.quote(row["original_filename"] or f"file{ext}")
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename=\"file{ext}\"; filename*=UTF-8''{encoded_name}"},
    )


# ---------------------------------------------------------------------------
# Public (unauthenticated) endpoints — the link in the email
# ---------------------------------------------------------------------------

def _load_public_context(token: str) -> tuple[dict, dict]:
    """(request row, school) for a valid link — 404 unknown, 410 expired."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = db.table("check_file_requests").select("*").eq("token", token).execute().data
            if not rows or rows[0].get("status") not in ("sent", "sending"):
                raise HTTPException(status_code=404, detail="קישור לא נמצא")
            row = rows[0]
            if _now() > datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00")):
                raise HTTPException(status_code=410, detail="פג תוקפו של קישור זה")
            schools = db.table("schools").select("id, org_id, name, stage, finance_software, symbol").eq("id", row["school_id"]).execute().data
            if not schools:
                raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
            return row, schools[0]
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("check-upload: context load attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("check-upload: context load failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסו שוב בעוד מספר שניות")


def _batch_files(db, row: dict) -> list[dict]:
    return (
        db.table("check_request_files")
        .select("original_filename, identified_type, division_type, covers_divisions, budgets, academic_year, uploaded_at")
        .eq("batch_id", row["batch_id"]).eq("academic_year", row["academic_year"]).order("uploaded_at").execute().data or []
    )


@router.get("/public/check-upload/{token}")
def get_check_upload_checklist(token: str):
    row, school = _load_public_context(token)
    db = get_admin_client()
    uploaded = _batch_files(db, row)
    snapshot = row.get("requested_items") or {"items": [], "no_baseline_this_year": False}
    year = row["academic_year"]
    comparison = compute_upload_comparison(snapshot, uploaded, fetch_no_expenses(db, "check", row["batch_id"], year).get(year))
    has_plan_file = any(f.get("identified_type") == "tikhnun" for f in uploaded)
    return {
        # Shown to the school: its official directory name, never the org's internal nickname.
        "school_name": school_directory.official_name(db, school.get("org_id"), school),
        "expires_at": row["expires_at"],
        "expires_date": _date_label(row["expires_at"]),
        "years": [{
            "academic_year": year,
            "date_range_label": _year_date_range_label(year),
            "items": public_items(comparison, snapshot.get("multi_division", False)),
            "all_received": comparison["all_received"],
            "already_uploaded": [{"original_filename": f["original_filename"]} for f in uploaded if file_matches_scope(f, row.get("division_scope"))],
            "gefen_budgets_pending": has_plan_file and any(
                f.get("identified_type") == "gefen" and f.get("budgets") is None for f in uploaded
            ),
        }],
    }


@router.post("/public/check-upload/{token}/files")
async def upload_check_files(
    token: str,
    background_tasks: BackgroundTasks,
    academic_year: str = Form(...),
    commit: bool = Form(False),
    files: list[UploadFile] = File(...),
):
    """Same two steps as the meeting link: commit=False only checks the files, commit=True saves
    the ones that pass."""
    row, school = _load_public_context(token)
    if academic_year != row["academic_year"]:
        raise HTTPException(status_code=400, detail="שנת לימודים לא תקינה עבור בקשה זו")
    db = get_admin_client()

    def store(dest: Path, filename: str, classification: dict) -> dict:
        storage_key = f"check-requests/{row['batch_id']}/{secrets.token_hex(8)}{dest.suffix}"
        db.storage.from_("check-files").upload(storage_key, dest.read_bytes())
        saved = {
            "request_id": row["id"],
            "batch_id": row["batch_id"],
            "school_id": row["school_id"],
            "storage_key": storage_key,
            "original_filename": filename,
            "academic_year": academic_year,
            **classification,
        }
        db.table("check_request_files").insert(saved).execute()
        return saved

    saved_rows, rejected, file_results = await inspect_and_store_uploads(
        files, academic_year, _normalize_symbol(school.get("symbol")), commit, store, f"checkupload_{row['batch_id']}_",
    )

    comparison = {"items": [], "all_received": False}
    try:
        comparison = compute_upload_comparison(
            row.get("requested_items") or {"items": []}, _batch_files(db, row),
            fetch_no_expenses(db, "check", row["batch_id"], academic_year).get(academic_year),
        )
    except Exception as exc:
        logger.warning("check-upload: checklist comparison failed (non-fatal): %s", exc)

    if saved_rows:
        try:
            _notify_sender_files_arrived(db, row, school, comparison.get("all_received", False))
        except Exception as exc:
            logger.warning("check-upload: sender notification failed (non-fatal): %s", exc)
        if any(r["identified_type"] in ("tikhnun", "gefen") for r in saved_rows):
            background_tasks.add_task(_reclassify_gefen_budgets, row["batch_id"], academic_year, "check_request_files", "batch_id")

    return {
        "ok": True,
        "committed": commit,
        "received": len(saved_rows),
        "rejected": rejected,
        "files": file_results,
        "items": [{"label": i["label"], "received": i["received"]} for i in comparison["items"]],
        "all_received": comparison["all_received"],
        "gefen_division_unclear": comparison.get("gefen_division_unclear", False),
    }


@router.post("/public/check-upload/{token}/no-expenses")
def mark_check_no_expenses(token: str, body: NoExpensesIn):
    row, _school = _load_public_context(token)
    if body.academic_year != row["academic_year"]:
        raise HTTPException(status_code=400, detail="שנת לימודים לא תקינה עבור בקשה זו")
    snapshot = row.get("requested_items") or {"items": []}
    set_no_expenses(get_admin_client(), "check", row["batch_id"], body.academic_year, snapshot["items"], body, None)
    return {"ok": True}


def _notify_sender_files_arrived(db, row: dict, school: dict, all_received: bool) -> None:
    """Only the user who sent this request is told — not every advisor of the school."""
    if not row.get("sent_by"):
        return
    who = row.get("recipient_name") or row.get("recipient_email")
    status = "כל הקבצים התקבלו" if all_received else "חלק מהקבצים התקבלו"
    title = f"התקבלו קבצים מ{who} לבקשת הקבצים לבדיקה של {school.get('name', '')} — שנת לימודים {row['academic_year']} ({status})"
    _create_notifications(db, [{
        "recipient_id": row["sent_by"],
        "type": "check_files_arrived",
        "school_id": row["school_id"],
        "ref_id": row["batch_id"],
        "data": {"title": title, "academic_year": row["academic_year"], "batch_id": row["batch_id"]},
    }], pref_key="notify_meeting_files_arrived")
