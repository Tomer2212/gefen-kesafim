"""שליחת הערת פגישה במייל — the pieces of the meeting-note email that aren't endpoints
(routers/note_emails_router.py): recipient validation, the email body, the per-note summary the
notes window shows, the bounce check run by the 5-minute cron, and the daily draft cleanup.

A meeting-note email is sent ONLY from the author's own mailbox through the org's mail
integration (mail_providers.py — today Microsoft: graph_client.send_mail_as_advisor) — never
through Resend: the school must see it coming from the advisor, and it lands in their "Sent Items".

Rows live in meeting_note_emails (service_role only, deny-all RLS): one open `draft` per note +
author (partial unique index), any number of `sent` rows. Attachments are stored in the
check-files bucket under note-emails/{org}/{row id}/ when attached, so a draft keeps them.
"""
import logging
import re
from datetime import datetime, timedelta, timezone

import mail_providers

logger = logging.getLogger(__name__)

TABLE = "meeting_note_emails"
BUCKET = "check-files"
# The default provider's limits — the org's own come from mail_providers.limits(provider).
MAX_RECIPIENTS = mail_providers.DEFAULT.max_recipients
MAX_ATTACHMENTS_BYTES = mail_providers.DEFAULT.max_attachments_bytes
MAX_ATTACHMENTS = mail_providers.DEFAULT.max_attachments
ALLOWED_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".xlsm", ".ppt", ".pptx", ".csv", ".txt", ".rtf",
    ".odt", ".ods", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".zip",
}
SUBJECT_MAX = 250
DRAFT_MAX_AGE_DAYS = 30
BOUNCE_CHECK_AFTER = timedelta(minutes=10)
BOUNCE_CHECK_UNTIL = timedelta(minutes=60)
BOUNCE_BATCH = 30
NOTIFICATION_TYPE = "note_email_bounced"

_EMAIL_RE = re.compile(r"^[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[A-Za-z]{2,}$")


# "נושא המייל" of a meeting-note email: the user's own template (profiles.email_subject_template)
# or this default. Tags are {key}; the frontend mirror is constants/emailSubject.js — keep in sync.
DEFAULT_SUBJECT_TEMPLATE = "סיכום פגישת {meeting_type} {meeting_date} - {school_name} {school_symbol}"
SUBJECT_TAGS = ("meeting_type", "meeting_date", "school_name", "school_symbol", "city", "sender_name")
SUBJECT_TEMPLATE_MAX = 250
_SUBJECT_TAG_RE = re.compile(r"\{(" + "|".join(SUBJECT_TAGS) + r")\}")
_SEP = r"[-–—|,:]"


def render_subject(template: str | None, values: dict) -> str:
    """The template with its tags filled. A tag with no value (a meeting with no type, a
    district card with no symbol) disappears together with the separator / spaces it leaves
    behind; an unknown {tag} stays as typed."""
    out = _SUBJECT_TAG_RE.sub(lambda m: str(values.get(m.group(1)) or "").strip(),
                              (template or "").strip() or DEFAULT_SUBJECT_TEMPLATE)
    out = re.sub(r"\s+", " ", out)
    out = re.sub(rf"(?:\s*{_SEP}\s*){{2,}}", lambda m: " " + m.group(0).strip()[0] + " ", out)
    out = re.sub(rf"^\s*{_SEP}\s*|\s*{_SEP}\s*$", "", out).strip()
    return out[:SUBJECT_MAX]


def clean_subject_template(value: str | None) -> str | None:
    v = re.sub(r"\s+", " ", (value or "")).strip()
    if not v or v == DEFAULT_SUBJECT_TEMPLATE:
        return None
    if len(v) > SUBJECT_TEMPLATE_MAX:
        raise ValueError("נוסח הנושא ארוך מדי")
    return v


def valid_email(value: str | None) -> bool:
    return bool(value) and bool(_EMAIL_RE.match(value.strip()))


def clean_recipients(items: list[dict] | None) -> list[dict]:
    """[{email, name, label, kind}] — trimmed, deduped by email (case-insensitive). Raises
    ValueError with a Hebrew message on an invalid address."""
    out, seen = [], set()
    for r in items or []:
        email = (r.get("email") or "").strip()
        if not valid_email(email):
            raise ValueError(f"כתובת מייל לא תקינה: {email or '(ריקה)'}")
        key = email.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "email": email,
            "name": (r.get("name") or "").strip()[:120] or None,
            "label": (r.get("label") or "").strip()[:120] or None,
            "kind": r.get("kind") if r.get("kind") in ("contact", "user", "free") else "free",
        })
    return out


def drop_cc_duplicates(to: list[dict], cc: list[dict]) -> list[dict]:
    """A CC address that is also in "אל" is sent once (as a "To")."""
    to_keys = {r["email"].lower() for r in to}
    return [r for r in cc if r["email"].lower() not in to_keys]


def extension_of(filename: str) -> str:
    name = (filename or "").lower().strip()
    return name[name.rfind("."):] if "." in name else ""


def email_body_html(body_html: str) -> str:
    """The sent email: the (sanitized) note body re-emitted with inline styles — the same
    rewriter task messages and file requests use, so formatting survives email clients — in the
    plain, unbranded shell: it is the advisor's own email, not a system message."""
    from routers.tasks_router import _RichEmailRewriter, _email_shell
    rewriter = _RichEmailRewriter()
    rewriter.feed(body_html or "")
    rewriter.close()
    out = "".join(rewriter.out)
    # An empty paragraph is a blank line in the editor; email clients collapse it.
    out = re.sub(r"(<p\b[^>]*>)\s*</p>", r"\1<br /></p>", out)
    return _email_shell(out, branded=False)


def send_error_message(exc: Exception, mailbox: str | None, provider_key: str | None = None) -> tuple[str, str]:
    """(code, Hebrew message) for a failed send — worded by the provider that sent it."""
    return mail_providers.for_key(provider_key).error_message(exc, mailbox)


def recipients_label(row: dict) -> str:
    parts = []
    for r in (row.get("to_recipients") or []) + (row.get("cc_recipients") or []):
        name = r.get("name") or r.get("email")
        parts.append(f"{name} ({r['label']})" if r.get("label") and r.get("name") else name)
    return ", ".join(parts)


def summary_for_meeting(db, org_id: str, meeting_id: str, school_id: str, user_id: str) -> dict:
    """What the notes window needs: whether email is available (an org Microsoft connection),
    and per note its sent emails (anyone sees them) and whether the caller has a draft.
    Never raises — a failure only hides the email lines."""
    out = {"available": False, "by_note": {}}
    try:
        out["available"] = mail_providers.for_org(org_id) is not None
        rows = (
            db.table(TABLE)
            .select("id, note_id, author_id, status, to_recipients, cc_recipients, subject, attachments, "
                    "sent_at, sender_email, bounce_check_status, updated_at")
            .eq("meeting_id", meeting_id).eq("school_id", school_id).eq("org_id", org_id)
            .in_("status", ["draft", "sent"]).order("created_at").execute().data or []
        )
        for r in rows:
            if not r.get("note_id"):
                continue
            entry = out["by_note"].setdefault(r["note_id"], {"sent": [], "draft": None})
            if r["status"] == "draft":
                if r["author_id"] == user_id:
                    entry["draft"] = {"id": r["id"], "updated_at": r["updated_at"]}
                continue
            entry["sent"].append({
                "id": r["id"], "sent_at": r["sent_at"], "subject": r["subject"],
                "sender_email": r.get("sender_email"),
                "to": r.get("to_recipients") or [], "cc": r.get("cc_recipients") or [],
                "attachments": [a.get("filename") for a in (r.get("attachments") or [])],
                "bounced": r.get("bounce_check_status") == "bounced",
            })
    except Exception as exc:
        logger.warning("note email summary failed (non-fatal): %s", exc)
    return out


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def run_bounce_checks(db, now: datetime | None = None) -> dict:
    """Inside the 5-minute tasks-recompute-progress cron: for each sent email 10–60 minutes old,
    looks in the sender's inbox for an "Undeliverable: <subject>" report
    (the provider's find_bounce — Microsoft: graph_client.find_bounce_for_subject). Found → bounced + a bell notification to the author;
    none by 60 minutes → ok; the check itself failing until then → unknown (nothing shown).
    Microsoft names the subject, not the address — so when the same mailbox sent another email
    with the same subject within the hour, a bounce can't be told apart: unknown."""
    now = now or datetime.now(timezone.utc)
    counts = {"checked": 0, "bounced": 0, "ok": 0, "unknown": 0}
    due = (
        db.table(TABLE)
        .select("id, org_id, school_id, meeting_id, note_id, author_id, subject, sent_at, sender_email, provider")
        .eq("status", "sent").eq("bounce_check_status", "pending")
        .lte("sent_at", (now - BOUNCE_CHECK_AFTER).isoformat())
        .order("sent_at").limit(BOUNCE_BATCH).execute().data or []
    )
    for row in due:
        sent_at = _parse(row["sent_at"])
        final = now - sent_at >= BOUNCE_CHECK_UNTIL
        result = None
        try:
            twins = (
                db.table(TABLE).select("id")
                .eq("author_id", row["author_id"]).eq("status", "sent").eq("subject", row["subject"])
                .neq("id", row["id"])
                .gte("sent_at", (sent_at - BOUNCE_CHECK_UNTIL).isoformat())
                .lte("sent_at", (sent_at + BOUNCE_CHECK_UNTIL).isoformat())
                .execute().data or []
            )
            if twins:
                _set_bounce(db, row["id"], "unknown", now)
                counts["unknown"] += 1
                continue
            result = mail_providers.for_key(row.get("provider")).find_bounce(
                db, row["org_id"], row["author_id"], row["subject"] or "", sent_at.isoformat().replace("+00:00", "Z"))
        except Exception as exc:
            logger.warning("note email bounce check %s failed (non-fatal): %s", row["id"], exc)
        counts["checked"] += 1
        if result is True:
            if _set_bounce(db, row["id"], "bounced", now):
                counts["bounced"] += 1
                _notify_bounce(db, row)
        elif final:
            status = "ok" if result is False else "unknown"
            _set_bounce(db, row["id"], status, now)
            counts[status] += 1
    return counts


def _set_bounce(db, row_id: str, status: str, now: datetime) -> bool:
    """Claimed on bounce_check_status still 'pending', so two overlapping runs never notify twice."""
    rows = (
        db.table(TABLE).update({"bounce_check_status": status, "bounce_checked_at": now.isoformat()})
        .eq("id", row_id).eq("bounce_check_status", "pending").execute().data or []
    )
    return bool(rows)


def _notify_bounce(db, row: dict) -> None:
    try:
        school = (db.table("schools").select("name, authority, symbol").eq("id", row["school_id"]).execute().data or [{}])[0]
        note_q = f"&note={row['note_id']}" if row.get("note_id") else ""
        # An email from the card's contacts has no meeting: the link opens the card.
        deeplink = (f"/school/{row['school_id']}?tab=meetings&meeting={row['meeting_id']}{note_q}"
                    if row.get("meeting_id") else f"/school/{row['school_id']}?tab=info")
        db.table("notifications").insert({
            "recipient_id": row["author_id"],
            "type": NOTIFICATION_TYPE,
            "ref_id": row.get("meeting_id") or row["school_id"],
            "school_id": row["school_id"],
            "data": {
                "title": f'המייל "{row.get("subject") or ""}" לא נמסר לאחד הנמענים או יותר',
                "school_name": school.get("name"),
                "school_authority": school.get("authority"),
                "school_symbol": school.get("symbol"),
                "meeting_id": row["meeting_id"],
                "note_id": row.get("note_id"),
                "deeplink": deeplink,
            },
        }).execute()
    except Exception as exc:
        logger.warning("note email bounce notification failed (non-fatal): %s", exc)


def remove_attachment_files(db, attachments: list[dict] | None) -> None:
    keys = [a["key"] for a in (attachments or []) if a.get("key")]
    if not keys:
        return
    try:
        db.storage.from_(BUCKET).remove(keys)
    except Exception as exc:
        logger.warning("note email attachment cleanup failed (non-fatal): %s", exc)


def cleanup_stale_drafts(db, now: datetime | None = None) -> int:
    """Daily (/maintenance/daily-cleanup): drafts untouched for DRAFT_MAX_AGE_DAYS that have nothing
    written in them (no recipient, subject or text — e.g. left behind by a file attached and then
    thrown away) go, with their files. A draft someone actually wrote is never removed by itself:
    a card may keep several, and they stay in "טיוטות שמורות" until sent or deleted."""
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=DRAFT_MAX_AGE_DAYS)).isoformat()
    rows = (
        db.table(TABLE).select("id, attachments, to_recipients, cc_recipients, subject, body_html")
        .eq("status", "draft").lt("updated_at", cutoff).limit(500).execute().data or []
    )
    empty = [r for r in rows if not r.get("to_recipients") and not r.get("cc_recipients")
             and not (r.get("subject") or "").strip() and not re.sub(r"<[^>]*>|&nbsp;|\s", "", r.get("body_html") or "")]
    for r in empty:
        remove_attachment_files(db, r.get("attachments"))
    if empty:
        db.table(TABLE).delete().in_("id", [r["id"] for r in empty]).eq("status", "draft").execute()
    return len(empty)
