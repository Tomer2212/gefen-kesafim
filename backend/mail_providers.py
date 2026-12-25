"""Mail providers — everything about an email sent FROM A USER'S OWN MAILBOX that depends on the
org's mail integration (today Microsoft only; Gmail etc. later). The meeting-note / card email
(note_emails.py, routers/note_emails_router.py) never calls graph_client directly: it asks
`for_org(org_id)` for the org's provider and goes through it — sending, the body the provider
needs, its limits, its bounce check, its error wording and where a signature comes from.

Adding a provider = a class with the same attributes/methods + an entry in PROVIDERS + its branch
in booking_logic.get_org_mailbox_capability. The window and the endpoints need no change.

What is the SAME for every provider stays shared: the body's inline styles (tasks_router.
_RichEmailRewriter — e.g. a highlight goes out as a <span>, since the RECIPIENT's client, whatever
sent it, may not show <mark>) is applied by note_emails.email_body_html before `prepare_body`.
"""
import logging

import booking_logic
import graph_client

logger = logging.getLogger(__name__)


class MicrosoftProvider:
    key = "microsoft"
    label = "Microsoft"
    # Microsoft Graph has no API for Outlook signatures, so the user keeps one in the app.
    signature_source = "app"
    max_recipients = 30
    # sendMail takes the whole message (attachments base64-encoded, +33%) in one request of at
    # most 4MB, so the files together may be at most ~2.8MB.
    max_attachments_bytes = 2_800_000
    max_attachments = 10

    def sender_email(self, db, org_id: str, user_id: str) -> str | None:
        return graph_client._resolve_advisor_email(db, org_id, user_id)

    def prepare_body(self, html: str) -> str:
        return html

    def daily_quota_ok(self, org_id: str) -> bool:
        from routers.tasks_router import _outlook_daily_count_ok_and_increment
        return _outlook_daily_count_ok_and_increment(org_id)

    def send(self, db, org_id: str, user_id: str, *, subject: str, html: str, to: list[str],
             cc: list[str] | None, attachments: list[dict] | None) -> None:
        graph_client.send_mail_as_advisor(db, org_id, user_id, subject, self.prepare_body(html), to,
                                          attachments=attachments or None, cc_emails=cc or None)

    def find_bounce(self, db, org_id: str, user_id: str, subject: str, since_iso: str) -> bool | None:
        return graph_client.find_bounce_for_subject(db, org_id, user_id, subject, since_iso)

    def error_message(self, exc: Exception, mailbox: str | None) -> tuple[str, str]:
        """(code, Hebrew message) for a failed Graph send — what the user should do about it."""
        text = str(exc)
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None)
        try:
            text += " " + (resp.text if resp is not None else "")
        except Exception:
            pass
        low = text.lower()
        if "no active org-level microsoft" in low:
            return "no_mailbox", NOT_CONNECTED_MESSAGE
        if "could not resolve mailbox" in low:
            return "no_mailbox", "לא נמצאה כתובת מייל למשתמש שלך — יש לעדכן אותה בפרופיל."
        if any(m in low for m in ("5.7.705", "5.7.708", "exceeded threshold", "sending ban", "senddenied")):
            return "tenant_blocked", "Microsoft חוסמת כרגע שליחת מיילים מחשבון הארגון. המייל נשמר כטיוטה — יש לפנות למנהל המערכת."
        if any(m in low for m in ("errorinvaliduser", "mailboxnotenabledforrestapi", "resourcenotfound", "mailboxnotfound")) or status == 404:
            return "mailbox_not_found", f"תיבת הדואר {mailbox or ''} לא נמצאה בחשבון ה-Microsoft של הארגון. המייל נשמר כטיוטה."
        if any(m in low for m in ("errormessagesizeexceeded", "requestbodytoolarge", "toolarge")) or status == 413:
            return "too_large", "המייל גדול מדי לשליחה — יש להסיר קבצים מצורפים. המייל נשמר כטיוטה."
        if any(m in low for m in ("accessdenied", "authorization_requestdenied", "erroraccessdenied")) or status == 403:
            return "no_permission", "לחיבור ה-Microsoft של הארגון אין הרשאה לשלוח מייל מהתיבה שלך — יש לפנות למנהל הארגון. המייל נשמר כטיוטה."
        return "send_failed", "שליחת המייל נכשלה. המייל נשמר כטיוטה — נסו שוב בעוד כמה דקות."


PROVIDERS = {"microsoft": MicrosoftProvider()}
# Limits / wording used before a provider is known (e.g. an org with no connection yet).
DEFAULT = PROVIDERS["microsoft"]
NOT_CONNECTED_MESSAGE = "הארגון אינו מחובר ל-Microsoft, ולכן לא ניתן לשלוח מייל מהמערכת."


def for_key(key: str | None):
    return PROVIDERS.get(key or "") or DEFAULT


def for_org(org_id: str):
    """The org's connected provider, or None (no connection / one we can't send through yet)."""
    cap = booking_logic.get_org_mailbox_capability(org_id)
    if not cap.get("connected"):
        return None
    return PROVIDERS.get(cap.get("provider") or "")


def limits(provider) -> dict:
    p = provider or DEFAULT
    return {"max_recipients": p.max_recipients, "max_attachments_bytes": p.max_attachments_bytes,
            "max_attachments": p.max_attachments}
