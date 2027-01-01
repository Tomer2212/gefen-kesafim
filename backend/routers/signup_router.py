import hashlib
import hmac
import logging
import os
import re
import smtplib
import time
import urllib.parse
from datetime import datetime, timezone, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr

import invite_emails
import support_mode
from auth import get_current_user, support_org_name
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

GMAIL_USER = os.getenv("GMAIL_USER", "")
GMAIL_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "")
SUPPORT_EMAIL = os.getenv("SUPPORT_EMAIL", "")

# organizations.business_type: עוסק פטור / עוסק מורשה / חברה בע"מ
BUSINESS_TYPES = ("osek_patur", "osek_murshe", "company")
APP_URL = os.getenv("APP_URL", "http://localhost:5173")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require_superadmin(user: dict):
    if not user.get("is_superadmin"):
        raise HTTPException(status_code=403, detail="גישה מוגבלת לסופר-אדמין בלבד")


def _ilike_exact(value: str) -> str:
    """An ilike pattern that matches `value` exactly, case-insensitively (emails: _ and % are literal)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _strip_header_injection(value: str) -> str:
    """Defense in depth: strip CR/LF so a value can't be used to inject extra email headers."""
    return (value or "").replace("\r", "").replace("\n", "")


def _send_simple_email(to: str, subject: str, html: str, raise_errors: bool = False):
    """raise_errors: re-raise a send failure instead of only logging it (capacity alerts must know
    whether the email really went out, or they would be marked sent and never retried)."""
    try:
        msg = MIMEMultipart()
        msg["From"] = f"גפן AI <{GMAIL_USER}>"
        msg["To"] = _strip_header_injection(to)
        msg["Subject"] = _strip_header_injection(subject)
        msg.attach(MIMEText(html, "html", "utf-8"))
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.login(GMAIL_USER, GMAIL_PASSWORD)
            server.send_message(msg)
    except Exception as exc:
        logger.error("Failed to send email to %s: %s", to, exc)
        if raise_errors:
            raise


def _make_unsub_token(email: str) -> str:
    return hmac.new(SUPABASE_KEY.encode(), email.lower().encode(), hashlib.sha256).hexdigest()[:32]


def _email_footer_html(recipient_email: str) -> str:
    token = _make_unsub_token(recipient_email)
    encoded = urllib.parse.quote(recipient_email)
    unsub_url = f"{APP_URL}/unsubscribe?email={encoded}&token={token}"
    return f"""
    <div style="background: #f1f5f9; padding: 16px 24px; text-align: center; border-top: 1px solid #e2e8f0;">
      <p style="margin: 0 0 4px 0; font-size: 12px; color: #475569; font-weight: 700;">גפן AI</p>
      <p style="margin: 0 0 6px 0; font-size: 11px; color: #94a3b8;">כתובת: המלך ג&#39;ורג&#39; 33, תל אביב</p>
      <p style="margin: 0; font-size: 11px; color: #94a3b8;">
        <a href="{unsub_url}" style="color: #94a3b8; text-decoration: underline;">הסרה מרשימת תפוצה</a>
      </p>
    </div>"""


def _superadmin_notification_html(org_name: str, owner_name: str, owner_email: str, owner_phone: str, business_number: str, applicant_ip: str = "", applicant_ua: str = "") -> str:
    footer = _email_footer_html(owner_email)
    ip_row = f'<tr><td style="padding: 8px 0; font-weight: 700; color: #475569; width: 130px;">כתובת IP</td><td style="padding: 8px 0; color: #0f172a; font-family: monospace; font-size: 13px;">{applicant_ip or "לא זמין"}</td></tr>' if applicant_ip else ""
    ua_row = f'<tr><td style="padding: 8px 0; font-weight: 700; color: #475569; vertical-align: top;">דפדפן/מכשיר</td><td style="padding: 8px 0; color: #64748b; font-size: 12px; word-break: break-all;">{applicant_ua or "לא זמין"}</td></tr>' if applicant_ua else ""
    return f"""
<html><body dir="rtl" style="font-family: Arial, sans-serif; font-size: 14px; color: #1e293b; background: #f8fafc; margin: 0; padding: 24px;">
  <div style="max-width: 560px; margin: 0 auto; background: white; border-radius: 12px; border: 1px solid #e2e8f0; overflow: hidden;">
    <div style="background: #0070F3; padding: 20px 24px;">
      <p style="margin: 0; color: white; font-size: 15px; font-weight: 700;">בקשת הרשמה חדשה</p>
      <p style="margin: 4px 0 0 0; color: rgba(255,255,255,0.8); font-size: 13px;">גפן AI</p>
    </div>
    <div style="padding: 24px;">
      <table style="border-collapse: collapse; width: 100%;">
        <tr><td style="padding: 8px 0; font-weight: 700; color: #475569; width: 130px;">שם ארגון</td><td style="padding: 8px 0; color: #0f172a;">{org_name}</td></tr>
        <tr><td style="padding: 8px 0; font-weight: 700; color: #475569;">שם בעלים</td><td style="padding: 8px 0; color: #0f172a;">{owner_name}</td></tr>
        <tr><td style="padding: 8px 0; font-weight: 700; color: #475569;">מייל</td><td style="padding: 8px 0; color: #0070F3;">{owner_email}</td></tr>
        <tr><td style="padding: 8px 0; font-weight: 700; color: #475569;">טלפון</td><td style="padding: 8px 0; color: #0f172a;">{owner_phone or "לא צוין"}</td></tr>
        <tr><td style="padding: 8px 0; font-weight: 700; color: #475569;">מספר עוסק</td><td style="padding: 8px 0; color: #0f172a;">{business_number}</td></tr>
        {ip_row}
        {ua_row}
      </table>
      <div style="margin-top: 24px;">
        <a href="{APP_URL}/super-admin" style="display: inline-block; background: #0070F3; color: white; font-size: 13px; font-weight: 700; padding: 10px 20px; border-radius: 8px; text-decoration: none;">לאישור / דחיית הבקשה</a>
      </div>
    </div>
    {footer}
  </div>
</body></html>"""


def _confirmation_email_html(owner_name: str, owner_email: str) -> str:
    footer = _email_footer_html(owner_email)
    return f"""
<html><body dir="rtl" style="font-family: Arial, sans-serif; font-size: 14px; color: #1e293b; background: #f8fafc; margin: 0; padding: 24px;">
  <div style="max-width: 560px; margin: 0 auto; background: white; border-radius: 12px; border: 1px solid #e2e8f0; overflow: hidden;">
    <div style="background: #0070F3; padding: 20px 24px;">
      <p style="margin: 0; color: white; font-size: 15px; font-weight: 700;">קיבלנו את בקשתך!</p>
    </div>
    <div style="padding: 24px;">
      <p style="margin: 0 0 16px 0; font-size: 15px;">שלום {owner_name},</p>
      <p style="margin: 0 0 16px 0;">קיבלנו את בקשת ההרשמה שלך למערכת גפן AI.</p>
      <p style="margin: 0 0 16px 0;">צוות גפן AI יבחן את הבקשה ויחזור אליך בהקדם עם עדכון.</p>
      <p style="margin: 0; color: #64748b; font-size: 13px;">אם יש לך שאלות, ניתן לפנות אלינו ב<a href="{APP_URL}/contact" style="color: #0070F3;">טופס יצירת קשר</a>.</p>
    </div>
    {footer}
  </div>
</body></html>"""


def _rejection_email_html(owner_name: str, note: str | None, owner_email: str) -> str:
    note_block = f'<p style="margin: 0 0 16px 0; color: #64748b; font-size: 13px;">הערה: {note}</p>' if note else ""
    footer = _email_footer_html(owner_email)
    return f"""
<html><body dir="rtl" style="font-family: Arial, sans-serif; font-size: 14px; color: #1e293b; background: #f8fafc; margin: 0; padding: 24px;">
  <div style="max-width: 560px; margin: 0 auto; background: white; border-radius: 12px; border: 1px solid #e2e8f0; overflow: hidden;">
    <div style="background: #64748b; padding: 20px 24px;">
      <p style="margin: 0; color: white; font-size: 15px; font-weight: 700;">עדכון על בקשת ההרשמה שלך</p>
    </div>
    <div style="padding: 24px;">
      <p style="margin: 0 0 16px 0;">שלום {owner_name},</p>
      <p style="margin: 0 0 16px 0;">לאחר בחינת הבקשה, לצערנו לא נוכל לאשר את ההצטרפות שלך בשלב זה.</p>
      {note_block}
      <p style="margin: 0 0 16px 0;">אם יש לך שאלות, ניתן לפנות אלינו ב<a href="{APP_URL}/contact" style="color: #0070F3;">טופס יצירת קשר</a>.</p>
    </div>
    {footer}
  </div>
</body></html>"""


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class SignupApplyIn(BaseModel):
    org_name: str
    business_number: str
    owner_name: str
    owner_email: EmailStr
    owner_phone: str
    # Optional: a signup tab opened before this field existed doesn't send it.
    business_type: str | None = None
    consent_contact: bool
    consent_contact_at: str
    consent_marketing: bool
    consent_marketing_at: str | None = None


class UnsubscribeIn(BaseModel):
    email: str
    token: str


class ApproveRequestIn(BaseModel):
    trial_days: int = 14


class RejectRequestIn(BaseModel):
    reviewer_note: str | None = None


class UpdateTrialIn(BaseModel):
    trial_days: int


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/apply")
def apply_signup(body: SignupApplyIn, request: Request):
    """Public endpoint — no auth required. Submits a new org signup request."""
    if not body.org_name.strip() or not body.owner_email.strip():
        raise HTTPException(status_code=400, detail="שם ארגון ומייל הם שדות חובה")
    if not body.consent_contact:
        raise HTTPException(status_code=400, detail="נדרש אישור לפנייה לצורך השלמת ההרשמה")

    email = body.owner_email.strip().lower()
    if body.business_type and body.business_type not in BUSINESS_TYPES:
        raise HTTPException(status_code=400, detail="סוג עוסק לא תקין")

    x_forwarded = request.headers.get("x-forwarded-for")
    applicant_ip = x_forwarded.split(",")[0].strip() if x_forwarded else (request.client.host if request.client else "unknown")
    applicant_ua = request.headers.get("user-agent", "")

    for attempt in range(2):
        try:
            db = get_admin_client()
            existing = db.table("org_signup_requests").select("id").eq("owner_email", email).eq("status", "pending").execute()
            if existing.data:
                raise HTTPException(status_code=409, detail="כבר קיימת בקשה פתוחה עם מייל זה")
            db.table("org_signup_requests").insert({
                "org_name": body.org_name.strip(),
                "business_number": body.business_number.strip(),
                "owner_name": body.owner_name.strip(),
                "owner_email": email,
                "owner_phone": body.owner_phone.strip(),
                "business_type": body.business_type or None,
                "status": "pending",
                "consent_contact": body.consent_contact,
                "consent_contact_at": body.consent_contact_at,
                "consent_marketing": body.consent_marketing,
                "consent_marketing_at": body.consent_marketing_at,
                "applicant_ip": applicant_ip,
                "applicant_user_agent": applicant_ua,
            }).execute()
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("apply_signup attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("apply_signup failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    try:
        _send_simple_email(
            SUPPORT_EMAIL,
            f"בקשת הרשמה חדשה — {body.org_name}",
            _superadmin_notification_html(
                body.org_name, body.owner_name, email, body.owner_phone, body.business_number,
                applicant_ip, applicant_ua,
            ),
            raise_errors=True,
        )
    except Exception as exc:
        # The request is saved, but nobody would hear about it — a support report (bell
        # notification to the superadmins + email) so a new customer is never left waiting.
        import error_reports
        error_reports.record_and_schedule({
            "source": "server", "kind": "server_exception",
            "message": f"בקשת הרשמה חדשה ({body.org_name}, {email}) — המייל לסופר-אדמין לא נשלח: {exc}",
            "http": {"method": "POST", "path": "/signup/apply"},
        }, wait_for_browser=False)
    _send_simple_email(
        email,
        "קיבלנו את בקשת ההרשמה שלך לגפן AI",
        _confirmation_email_html(body.owner_name.strip(), email),
    )
    return {"ok": True}


@router.get("/requests")
def list_requests(user: Annotated[dict, Depends(get_current_user)]):
    _require_superadmin(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = db.table("org_signup_requests").select("*").order("created_at", desc=True).execute()
            data = rows.data or []
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_requests attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("list_requests failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    try:
        org_ids = [r["org_id"] for r in data if r.get("org_id")]
        if org_ids:
            db = get_admin_client()
            orgs = db.table("organizations").select(
                "id, subscription_status, trial_ends_at, name, business_number, business_type, owner_name, owner_phone, org_email"
            ).in_("id", org_ids).execute()
            orgs_map = {o["id"]: o for o in (orgs.data or [])}
            for row in data:
                org = orgs_map.get(row.get("org_id"))
                if not org:
                    continue
                row["org_subscription_status"] = org.get("subscription_status")
                row["org_trial_ends_at"] = org.get("trial_ends_at")
                # The org may have updated its details (ניהול → הגדרות) — show the current ones.
                # owner_email stays the signup (login) email; org_email is the record-only one.
                row["org_name"] = org.get("name") or row.get("org_name")
                row["business_number"] = org.get("business_number") or row.get("business_number")
                row["business_type"] = org.get("business_type") or row.get("business_type")
                row["owner_name"] = org.get("owner_name") or row.get("owner_name")
                row["owner_phone"] = org.get("owner_phone") or row.get("owner_phone")
                row["org_email"] = org.get("org_email")
    except Exception as exc:
        logger.warning("list_requests org enrichment failed (non-fatal): %s", exc)

    # Whether the approved owner has chosen a password yet ("pending" = not yet) — the screen
    # offers "שלח שוב מייל ברכה" while not.
    try:
        org_ids = [r["org_id"] for r in data if r.get("org_id")]
        if org_ids:
            owners = get_admin_client().table("profiles").select("org_id, email, status") \
                .in_("org_id", org_ids).eq("role", "owner").execute().data or []
            for row in data:
                mine = [o for o in owners if o.get("org_id") == row.get("org_id")]
                match = next((o for o in mine if invite_emails.normalize_email(o.get("email"))
                              == invite_emails.normalize_email(row.get("owner_email"))), None)
                row["owner_status"] = (match or {}).get("status")
    except Exception as exc:
        logger.warning("list_requests owner status failed (non-fatal): %s", exc)

    return data


@router.get("/requests/{req_id}")
def get_request(req_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_superadmin(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            row = db.table("org_signup_requests").select("*").eq("id", req_id).execute()
            if not row.data:
                raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
            return row.data[0]
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_request attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_request failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.post("/requests/{req_id}/approve")
def approve_request(
    req_id: str,
    body: ApproveRequestIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    _require_superadmin(user)

    # Step 1: fetch the request — with retry to handle cold-start stale connections
    for attempt in range(2):
        try:
            db = get_admin_client()
            req_res = db.table("org_signup_requests").select("*").eq("id", req_id).execute()
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("approve_request fetch failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("approve_request failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    if not req_res.data:
        raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
    req = req_res.data[0]
    if req["status"] != "pending":
        raise HTTPException(status_code=409, detail="הבקשה כבר טופלה")

    # Step 2: write operations — use the same fresh db; no retry to prevent duplicate org creation
    try:
        trial_days = max(1, min(body.trial_days, 365))
        now_utc = datetime.now(timezone.utc)
        trial_ends = now_utc + timedelta(days=trial_days)
        owner_email = invite_emails.normalize_email(req["owner_email"])

        # Idempotency: reuse org if a previous partial attempt already created it
        existing_org = db.table("organizations").select("id").eq("owner_email", req["owner_email"]).execute()
        # An address already used by a user of ANOTHER org can't become this org's owner —
        # refused before anything is created.
        other = [p for p in (db.table("profiles").select("id, org_id")
                             .ilike("email", _ilike_exact(owner_email)).execute().data or [])
                 if p.get("org_id") and p["org_id"] != (existing_org.data[0]["id"] if existing_org.data else None)]
        if other:
            raise HTTPException(status_code=409, detail="כתובת המייל של הבעלים כבר רשומה במערכת כמשתמש בארגון אחר — "
                                                        "יש לבקש מהלקוח כתובת אחרת")
        if existing_org.data:
            org_id = existing_org.data[0]["id"]
        else:
            org_res = db.table("organizations").insert({
                "name": req["org_name"],
                "business_number": req["business_number"],
                "owner_name": req["owner_name"],
                "owner_email": req["owner_email"],
                "owner_phone": req["owner_phone"],
                "business_type": req.get("business_type"),
                "subscription_status": "trial",
                "trial_started_at": now_utc.isoformat(),
                "trial_ends_at": trial_ends.isoformat(),
            }).execute()
            org_id = org_res.data[0]["id"]

        link = invite_emails.create_link(db, owner_email, full_name=req["owner_name"], role="owner")
        invited_user_id = link["user_id"]

        # status "pending" = hasn't chosen a password yet. Without it the column's default
        # ('active') made /set-password send the new owner straight into the system with no
        # password (גפני שלו, 2026-08-05).
        db.table("profiles").upsert({
            "id": invited_user_id,
            "email": owner_email,
            "full_name": req["owner_name"],
            "role": "owner",
            "org_id": org_id,
            "status": "pending",
        }).execute()

        db.table("org_signup_requests").update({
            "status": "approved",
            "org_id": org_id,
            "reviewed_at": now_utc.isoformat(),
        }).eq("id", req_id).execute()

        email_sent = invite_emails.send(owner_email, req["owner_name"], "owner_welcome", link["url"])
        return {"ok": True, "org_id": org_id, "user_id": invited_user_id, "welcome_email_sent": email_sent}

    except HTTPException:
        raise
    except Exception as exc:
        logger.error("approve_request Step 2 failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"שגיאה פנימית: {str(exc)[:200]}")


@router.post("/requests/{req_id}/resend-welcome")
def resend_welcome(req_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """A new welcome email (new link) to the owner of an approved request who hasn't chosen a
    password yet. Tells whether the email went out."""
    _require_superadmin(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            req_res = db.table("org_signup_requests").select("owner_email, owner_name, status, org_id") \
                .eq("id", req_id).execute()
            owner = None
            if req_res.data and req_res.data[0].get("org_id"):
                owner = next((p for p in (db.table("profiles").select("id, email, status")
                                          .eq("org_id", req_res.data[0]["org_id"]).eq("role", "owner")
                                          .execute().data or [])
                              if invite_emails.normalize_email(p.get("email"))
                              == invite_emails.normalize_email(req_res.data[0]["owner_email"])), None)
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("resend_welcome attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("resend_welcome failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    if not req_res.data:
        raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
    req = req_res.data[0]
    if req["status"] != "approved" or not owner:
        raise HTTPException(status_code=409, detail="הבקשה לא אושרה, או שהבעלים לא נמצא בארגון")
    if owner.get("status") != "pending":
        raise HTTPException(status_code=409, detail="הבעלים כבר בחר סיסמה ונכנס למערכת — אין צורך במייל נוסף")
    try:
        link = invite_emails.create_link(get_admin_client(), owner["email"], full_name=req["owner_name"], role="owner")
    except Exception as exc:
        logger.error("resend_welcome link failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail="לא ניתן היה ליצור קישור חדש — נסה שוב בעוד מספר שניות")
    sent = invite_emails.send(owner["email"], req["owner_name"], "owner_welcome", link["url"])
    return {"ok": True, "welcome_email_sent": sent}


@router.post("/requests/{req_id}/reject")
def reject_request(
    req_id: str,
    body: RejectRequestIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    _require_superadmin(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            req_res = db.table("org_signup_requests").select("*").eq("id", req_id).execute()
            if not req_res.data:
                raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
            req = req_res.data[0]
            if req["status"] != "pending":
                raise HTTPException(status_code=409, detail="הבקשה כבר טופלה")
            db.table("org_signup_requests").update({
                "status": "rejected",
                "reviewer_note": body.reviewer_note,
                "reviewed_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", req_id).execute()
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("reject_request attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("reject_request failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    _send_simple_email(
        req["owner_email"],
        "עדכון על בקשת ההרשמה שלך לגפן AI",
        _rejection_email_html(req["owner_name"], body.reviewer_note, req["owner_email"]),
    )
    return {"ok": True}


@router.post("/orgs/{org_id}/activate")
def activate_org(org_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_superadmin(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            result = db.table("organizations").update({
                "subscription_status": "active",
                "trial_started_at": None,
                "trial_ends_at": None,
            }).eq("id", org_id).execute()
            if not result.data:
                raise HTTPException(status_code=404, detail="הארגון לא נמצא")
            return {"ok": True}
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("activate_org attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("activate_org failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.patch("/orgs/{org_id}/trial")
def update_trial(org_id: str, body: UpdateTrialIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_superadmin(user)
    trial_days = max(1, min(body.trial_days, 3650))
    trial_ends = datetime.now(timezone.utc) + timedelta(days=trial_days)
    for attempt in range(2):
        try:
            db = get_admin_client()
            result = db.table("organizations").update({
                "subscription_status": "trial",
                "trial_ends_at": trial_ends.isoformat(),
            }).eq("id", org_id).execute()
            if not result.data:
                raise HTTPException(status_code=404, detail="הארגון לא נמצא")
            return {"ok": True, "trial_ends_at": trial_ends.isoformat()}
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("update_trial attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("update_trial failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.delete("/requests/{req_id}")
def delete_org_request(req_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Superadmin only. Deletes a signup request; if it has an associated org
    (status=approved), performs a full hard-delete of the org and everything
    that belongs to it (schools, dependent rows, and every user's auth account)."""
    _require_superadmin(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            req = db.table("org_signup_requests").select("id, org_id").eq("id", req_id).execute()
            if not req.data:
                raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
            org_id = req.data[0].get("org_id")

            if not org_id:
                db.table("org_signup_requests").delete().eq("id", req_id).execute()
                return {"ok": True, "deleted_org": False}

            school_ids = [s["id"] for s in (db.table("schools").select("id").eq("org_id", org_id).execute().data or [])]
            profile_ids = [p["id"] for p in (db.table("profiles").select("id").eq("org_id", org_id).execute().data or [])]

            if school_ids:
                for table in ("gefen_accounts", "check_logs", "meetings", "school_update_requests", "partial_row_updates"):
                    db.table(table).delete().in_("school_id", school_ids).execute()
                db.table("advisor_schools").delete().in_("school_id", school_ids).execute()
            if profile_ids:
                db.table("advisor_schools").delete().in_("advisor_id", profile_ids).execute()

            db.table("schools").delete().eq("org_id", org_id).execute()

            failed_user_ids = []
            for pid in profile_ids:
                try:
                    db.auth.admin.delete_user(pid)
                except Exception as exc:
                    logger.warning("delete_org_request: failed deleting user %s: %s", pid, exc)
                    failed_user_ids.append(pid)

            db.table("org_signup_requests").delete().eq("org_id", org_id).execute()
            db.table("organizations").delete().eq("id", org_id).execute()

            return {
                "ok": True,
                "deleted_org": True,
                "org_id": org_id,
                "deleted_schools": len(school_ids),
                "deleted_users": len(profile_ids) - len(failed_user_ids),
                "failed_user_ids": failed_user_ids,
            }
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("delete_org_request attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("delete_org_request failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.patch("/unsubscribe")
def unsubscribe_marketing(body: UnsubscribeIn):
    """Public endpoint — verifies HMAC token and opts the email out of marketing."""
    email = body.email.lower()
    expected = _make_unsub_token(email)
    if not hmac.compare_digest(expected, body.token):
        raise HTTPException(status_code=400, detail="קישור לא תקין")
    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("org_signup_requests").update({
                "consent_marketing": False,
                "consent_marketing_at": datetime.now(timezone.utc).isoformat(),
            }).eq("owner_email", email).execute()
            return {"ok": True}
        except Exception as exc:
            if attempt == 0:
                logger.warning("unsubscribe attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("unsubscribe failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב")


# ---------------------------------------------------------------------------
# Superadmin support mode — entering an org as its owner, silently (support_mode.py)
# ---------------------------------------------------------------------------

class SupportOrgIn(BaseModel):
    org_id: str
    visit_id: str | None = None


@router.get("/support/orgs")
def support_orgs(user: Annotated[dict, Depends(get_current_user)]):
    """Every org, for the "ארגונים" tab of ניהול מערכת."""
    _require_superadmin(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            orgs = db.table("organizations").select(
                "id, name, owner_name, subscription_status, trial_ends_at, created_at"
            ).order("created_at", desc=True).execute().data or []
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("support_orgs attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("support_orgs failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    try:
        db = get_admin_client()
        counts: dict = {}
        for r in db.table("schools").select("org_id").eq("status", "active").execute().data or []:
            counts[r["org_id"]] = counts.get(r["org_id"], 0) + 1
        users: dict = {}
        for r in db.table("profiles").select("org_id").eq("status", "active").execute().data or []:
            users[r.get("org_id")] = users.get(r.get("org_id"), 0) + 1
        for o in orgs:
            o["school_count"] = counts.get(o["id"], 0)
            o["user_count"] = users.get(o["id"], 0)
    except Exception as exc:
        logger.warning("support_orgs counts failed (non-fatal): %s", exc)
    return orgs


@router.post("/support/enter")
def support_enter(body: SupportOrgIn, user: Annotated[dict, Depends(get_current_user)]):
    """Records the entry in the superadmin's private log and returns the org's name. The access
    itself is granted per request by the X-Support-Org header (main.py middleware)."""
    _require_superadmin(user)
    try:
        name = support_org_name(body.org_id)
    except Exception as exc:
        logger.error("support_enter org lookup failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    if name is None:
        raise HTTPException(status_code=404, detail="הארגון לא נמצא")
    visit_id = support_mode.record(user["id"], body.org_id, "enter")
    return {"org_id": body.org_id, "name": name, "visit_id": visit_id}


@router.post("/support/exit")
def support_exit(body: SupportOrgIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_superadmin(user)
    support_mode.record(user["id"], body.org_id, "exit", visit_id=support_mode.valid_visit_id(body.visit_id))
    return {"ok": True}


VISITS_PAGE = 50
VISIT_ACTIONS_CAP = 2000
_UUID_IN_SCHOOL_PATH = re.compile(r"^/(?:schools|clients)/([0-9a-fA-F-]{36})(?:/|$)")


@router.get("/support/visits")
def support_visits(user: Annotated[dict, Depends(get_current_user)], before: str | None = None):
    """The superadmin's private log, one row per visit (newest first, VISITS_PAGE at a time;
    `before` = the oldest entered_at already shown): when, which org, until when, how many
    actions changed the org's data, how many outward sends were blocked."""
    _require_superadmin(user)
    db = get_admin_client()
    q = (db.table("support_access_log").select("id, org_id, created_at")
         .eq("user_id", user["id"]).eq("kind", "enter"))
    if before:
        q = q.lt("created_at", before)
    for attempt in range(2):
        try:
            db = get_admin_client()
            enters = q.order("created_at", desc=True).limit(VISITS_PAGE + 1).execute().data or []
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("support_visits failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    has_more = len(enters) > VISITS_PAGE
    enters = enters[:VISITS_PAGE]
    visits = {e["id"]: {"visit_id": e["id"], "org_id": e["org_id"], "entered_at": e["created_at"],
                        "exited_at": None, "last_action_at": None, "action_count": 0, "blocked_count": 0}
              for e in enters}
    if visits:
        try:
            rows = (get_admin_client().table("support_access_log").select("visit_id, kind, created_at")
                    .eq("user_id", user["id"]).in_("visit_id", list(visits)).neq("kind", "enter")
                    .execute().data or [])
            for r in rows:
                v = visits.get(r["visit_id"])
                if not v:
                    continue
                if r["kind"] == "exit":
                    v["exited_at"] = max(v["exited_at"] or r["created_at"], r["created_at"])
                else:
                    v["action_count" if r["kind"] == "action" else "blocked_count"] += 1
                    v["last_action_at"] = max(v["last_action_at"] or r["created_at"], r["created_at"])
        except Exception as exc:
            logger.warning("support_visits counts failed (non-fatal): %s", exc)
        try:
            org_ids = list({v["org_id"] for v in visits.values()})
            names = {o["id"]: o.get("name") for o in
                     get_admin_client().table("organizations").select("id, name").in_("id", org_ids).execute().data or []}
            for v in visits.values():
                v["org_name"] = names.get(v["org_id"])
        except Exception as exc:
            logger.warning("support_visits org names failed (non-fatal): %s", exc)
    return {"visits": [visits[e["id"]] for e in enters], "has_more": has_more}


@router.get("/support/visits/{visit_id}/actions")
def support_visit_actions(visit_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Everything recorded in one visit (actions + blocked sends), oldest first, with the name of
    the school a path points at."""
    _require_superadmin(user)
    if not support_mode.valid_visit_id(visit_id):
        raise HTTPException(status_code=404, detail="הביקור לא נמצא")
    for attempt in range(2):
        try:
            db = get_admin_client()
            enter = (db.table("support_access_log").select("id, org_id").eq("id", visit_id)
                     .eq("user_id", user["id"]).eq("kind", "enter").execute().data or [])
            if not enter:
                raise HTTPException(status_code=404, detail="הביקור לא נמצא")
            rows = (db.table("support_access_log")
                    .select("id, kind, method, path, status_code, tables, created_at")
                    .eq("visit_id", visit_id).eq("user_id", user["id"]).in_("kind", ["action", "blocked_send"])
                    .order("created_at").limit(VISIT_ACTIONS_CAP + 1).execute().data or [])
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("support_visit_actions failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    truncated = len(rows) > VISIT_ACTIONS_CAP
    rows = rows[:VISIT_ACTIONS_CAP]
    school_ids = {m.group(1) for r in rows if r.get("path") and (m := _UUID_IN_SCHOOL_PATH.match(r["path"]))}
    names = {}
    if school_ids:
        try:
            names = {x["id"]: x.get("name") for x in
                     get_admin_client().table("schools").select("id, name").in_("id", list(school_ids))
                     .eq("org_id", enter[0]["org_id"]).execute().data or []}
        except Exception as exc:
            logger.warning("support_visit_actions school names failed (non-fatal): %s", exc)
    for r in rows:
        m = _UUID_IN_SCHOOL_PATH.match(r.get("path") or "")
        r["school_name"] = names.get(m.group(1)) if m else None
    return {"actions": rows, "truncated": truncated}
