"""Invitation emails to new users — ONE path for every kind (decided 2027-01-01, after the
גפני שלו onboarding: the approved owner was let in without ever choosing a password, and an Excel
import of users stopped after 2 because Supabase's own mailer is rate-limited).

- The link is made by Supabase `generate_link` (which sends nothing, so it never counts toward
  Supabase's email rate limit) and points at OUR page: /set-password?token_hash=…&type=…. The page
  spends the one-time token only when the person presses "אישור" — an email scanner that "opens"
  the link (Outlook Safe Links and the like) can no longer burn it.
- The email goes out from support@gefenai.co.il through Gmail SMTP (signup_router._send_simple_email),
  and the caller is TOLD whether it went out — never swallowed.
- Never call `auth.admin.invite_user_by_email` (Supabase's mailer) for a new user again.
"""
import html
import logging
import os

logger = logging.getLogger(__name__)

KINDS = ("owner_welcome", "user_invite", "reinvite")


class EmailAlreadyRegistered(Exception):
    """generate_link(invite) refused: an auth user with this email already exists."""


def app_url() -> str:
    return (os.getenv("APP_URL") or "https://gefenai.co.il").strip().rstrip("/")


def normalize_email(email: str | None) -> str:
    return (email or "").strip().lower()


def _already_registered(exc: Exception) -> bool:
    text = str(exc).lower()
    return "already" in text and ("registered" in text or "exists" in text)


def _link_from(res) -> tuple[str, str, str]:
    props = res.properties
    link_type = getattr(props, "verification_type", None) or "invite"
    url = f"{app_url()}/set-password?token_hash={props.hashed_token}&type={link_type}"
    return str(res.user.id), url, link_type


def create_link(db, email: str, *, full_name: str = "", role: str = "advisor",
                existing_ok: bool = True) -> dict:
    """A set-password link for `email`. A new address → an invite (creates the auth user);
    an address that already has an auth user → a recovery link for that same user (only when
    `existing_ok`, else EmailAlreadyRegistered). Returns {user_id, url, type, existed}."""
    email = normalize_email(email)
    try:
        res = db.auth.admin.generate_link({
            "type": "invite",
            "email": email,
            "options": {"data": {"full_name": full_name or "", "role": role},
                        "redirect_to": f"{app_url()}/set-password"},
        })
        user_id, url, link_type = _link_from(res)
        return {"user_id": user_id, "url": url, "type": link_type, "existed": False}
    except Exception as exc:
        if not _already_registered(exc):
            raise
        if not existing_ok:
            raise EmailAlreadyRegistered(email) from exc
    res = db.auth.admin.generate_link({
        "type": "recovery",
        "email": email,
        "options": {"redirect_to": f"{app_url()}/set-password"},
    })
    user_id, url, link_type = _link_from(res)
    return {"user_id": user_id, "url": url, "type": link_type, "existed": True}


_SUBJECTS = {
    "owner_welcome": "ברוכים הבאים לגפן AI — החשבון שלכם אושר!",
    "user_invite": "הזמנה למערכת גפן AI",
    "reinvite": "הזמנה למערכת גפן AI — קישור חדש",
}


def email_html(kind: str, full_name: str, link: str, org_name: str | None = None) -> str:
    name = html.escape((full_name or "").strip())
    greeting = f"שלום {name}," if name else "שלום,"
    org = html.escape((org_name or "").strip())
    if kind == "owner_welcome":
        title = "ברוכים הבאים לגפן AI!"
        body = ("שמחים לבשר לך שבקשת ההרשמה שלך <strong>אושרה</strong>.<br>"
                "לחץ על הכפתור למטה כדי לבחור סיסמה ולהיכנס למערכת.")
    elif kind == "reinvite":
        title = "קישור חדש להצטרפות"
        body = ("נשלח אליך קישור חדש להצטרפות למערכת גפן AI"
                + (f" בארגון <strong>{org}</strong>" if org else "")
                + ".<br>לחץ על הכפתור למטה כדי לבחור סיסמה ולהשלים את ההרשמה.")
    else:
        title = "הזמנה למערכת גפן AI"
        body = ("קיבלת הזמנה להצטרף למערכת גפן AI"
                + (f" בארגון <strong>{org}</strong>" if org else "")
                + ".<br>לחץ על הכפתור למטה כדי לבחור סיסמה ולהשלים את ההרשמה.")
    safe_link = html.escape(link, quote=True)
    return f"""
<html><body dir="rtl" style="font-family: Arial, sans-serif; font-size: 14px; color: #1e293b; background: #f8fafc; margin: 0; padding: 24px;">
  <div style="max-width: 560px; margin: 0 auto; background: white; border-radius: 12px; border: 1px solid #e2e8f0; overflow: hidden;">
    <div style="background: #0070F3; padding: 20px 24px;">
      <p style="margin: 0; color: white; font-size: 15px; font-weight: 700;">{title}</p>
    </div>
    <div style="padding: 24px;">
      <p style="margin: 0 0 16px 0; font-size: 15px;">{greeting}</p>
      <p style="margin: 0 0 24px 0; line-height: 1.6;">{body}</p>
      <div style="text-align: center; margin-bottom: 24px;">
        <a href="{safe_link}" style="display: inline-block; background: #0070F3; color: white; font-size: 14px; font-weight: 700; padding: 12px 28px; border-radius: 8px; text-decoration: none;">בחירת סיסמה וכניסה למערכת</a>
      </div>
      <p style="margin: 0 0 6px 0; font-size: 12px; color: #64748b; text-align: center;">הקישור בתוקף ל-24 שעות. אם פג תוקפו — בדף שייפתח אפשר לבקש קישור חדש.</p>
      <p style="margin: 0; font-size: 12px; color: #94a3b8; text-align: center;">אם לא ציפית למייל הזה, אפשר להתעלם ממנו.</p>
    </div>
    <div style="background: #f1f5f9; padding: 12px 24px; text-align: center;">
      <p style="margin: 0; font-size: 11px; color: #94a3b8;">נשלח מגפן AI · לשאלות: support@gefenai.co.il</p>
    </div>
  </div>
</body></html>"""


def send(email: str, full_name: str, kind: str, link: str, org_name: str | None = None) -> bool:
    """Send the invitation. True = handed to Gmail; False = not sent (logged). A support-mode
    block (support_mode.SupportSendBlocked) is re-raised, never turned into False."""
    import support_mode
    from routers.signup_router import GMAIL_PASSWORD, GMAIL_USER, _send_simple_email
    if kind not in KINDS:
        raise ValueError(kind)
    if not GMAIL_USER or not GMAIL_PASSWORD:
        logger.error("invite email to %s not sent: Gmail is not configured", email)
        return False
    try:
        _send_simple_email(normalize_email(email), _SUBJECTS[kind],
                           email_html(kind, full_name, link, org_name), raise_errors=True)
        return True
    except support_mode.SupportSendBlocked:
        raise
    except Exception as exc:
        logger.error("invite email (%s) to %s failed: %s", kind, email, exc)
        return False
