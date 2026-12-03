"""Support alert for a check that met a report code the system doesn't know.

reconcile() leaves such rows out of the Gefen–finance comparison on both sides (an unknown
code used to be dropped from the finance side only, which invented gaps — code 170,
3.12.26), and the user is told so in the check. Support must learn about the code to add it
to the division lists (logic/reconciler.py + zihuy_core.py): every superadmin gets a bell
notification and support@gefenai.co.il gets an email with the same wording, plus what tells
which division the code belongs to (the school's stage, its Gefen accounts, the division the
other codes of the files point to). Called by analyze_router once per finished check; any
failure is the caller's to log — the check itself is never affected."""
import html
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import gefen_accounts
from supabase_client import get_admin_client

logger = logging.getLogger(__name__)

SUPPORT_EMAIL = "support@gefenai.co.il"
NOTIFICATION_TYPE = "unknown_report_code"

_SCHOOL_STAGE_LABELS = {
    "yesodi": "יסודי", "beinayim": "חטיבת ביניים", "tikkon": "חטיבה עליונה",
    "sheshshnati": "שש-שנתי", "other": "אחר",
}
_DIVISION_LABELS = {"tikkon": "חטיבה עליונה (תיכון)", "beinayim": "יסודי / חטיבת ביניים"}


def _codes_text(codes: list) -> str:
    return ", ".join(str(c["code"]) for c in codes)


def _first(rows: list) -> dict:
    return rows[0] if rows else {}


def build_message(*, codes: list, user_name: str, org_name: str, school_name: str, checked_at: datetime) -> str:
    when = checked_at.astimezone(ZoneInfo("Asia/Jerusalem"))
    word = "קוד דיווח לא מוכר" if len(codes) == 1 else "קודי דיווח לא מוכרים"
    return (f"זוהה {word} {_codes_text(codes)} בבדיקה שערך המשתמש {user_name} מארגון {org_name} "
            f"על בית הספר {school_name} ב-{when:%d/%m/%y} בשעה {when:%H:%M}")


def alert(*, run_id: str, codes: list, user_id: str, school_id: str | None, gefen_account_id: str | None,
          academic_year: str | None, summary: dict, checked_at: datetime | None = None) -> None:
    from routers.signup_router import _send_simple_email

    checked_at = checked_at or datetime.now(ZoneInfo("Asia/Jerusalem"))
    db = get_admin_client()
    school = _first(db.table("schools").select("name, symbol, stage, ministry_stage, ministry_stage_other_text, org_id")
                    .eq("id", school_id).execute().data) if school_id else {}
    user = _first(db.table("profiles").select("full_name, email").eq("id", user_id).execute().data) if user_id else {}
    org = _first(db.table("organizations").select("name").eq("id", school.get("org_id")).execute().data) if school.get("org_id") else {}

    accounts_text = ""
    checked_account = ""
    if school_id and academic_year:
        try:
            year_accounts = gefen_accounts.resolve_year_accounts(db, school_id, academic_year, school.get("stage"))
            accounts_text = ", ".join(gefen_accounts.account_label(a) for a in year_accounts if gefen_accounts.account_label(a))
            checked = next((a for a in year_accounts if a.get("id") == gefen_account_id), None)
            checked_account = gefen_accounts.account_label(checked) if checked else ""
        except Exception as exc:
            logger.warning("unknown report code alert: accounts lookup failed (non-fatal): %s", exc)

    school_name = school.get("name") or "—"
    message = build_message(
        codes=codes, user_name=user.get("full_name") or user.get("email") or "—",
        org_name=org.get("name") or "—", school_name=school_name, checked_at=checked_at,
    )
    ministry_stage = school.get("ministry_stage") or ""
    if ministry_stage == "אחר" and school.get("ministry_stage_other_text"):
        ministry_stage = f"{ministry_stage} ({school['ministry_stage_other_text']})"
    stage_text = _SCHOOL_STAGE_LABELS.get(school.get("stage") or "", school.get("stage") or "—")
    if ministry_stage:
        stage_text += f" (שלב מוסד לפי משרד החינוך: {ministry_stage})"
    division = _DIVISION_LABELS.get((summary or {}).get("division") or "")
    details = [
        ("שלב המוסד", stage_text),
        ("חשבונות במערכת גפן" + (f" ({academic_year})" if academic_year else ""), accounts_text or "—"),
    ]
    if checked_account:
        details.append(("החשבון שנבדק", checked_account))
    if division:
        details.append(("שאר קודי הדיווח בקבצים", f"שייכים כולם ל{division} — ככל הנראה גם הקוד החדש"))
    for c in codes:
        sides = ", ".join(x for x in (
            f"{c.get('gefen_rows')} שורות בקובץ הגפן" if c.get("gefen_rows") else "",
            f"{c.get('finance_rows')} שורות בקובץ הכספים" if c.get("finance_rows") else "",
        ) if x)
        details.append((f"קוד {c['code']}", " — ".join(x for x in (c.get("description") or "", sides) if x) or "—"))
    gefen_files = [f.get("filename") for f in (summary or {}).get("gefen_files") or [] if f.get("filename")]
    finance_file = ((summary or {}).get("finance_file") or {}).get("filename")
    if gefen_files:
        details.append(("קבצי גפן", ", ".join(gefen_files)))
    if finance_file:
        details.append(("קובץ כספים", finance_file))
    details.append(("מזהה ריצה", run_id))

    try:
        admins = db.table("profiles").select("id").eq("is_superadmin", True).execute().data or []
        if admins:
            title = message + f" · שלב המוסד: {stage_text} · חשבונות במערכת גפן: {accounts_text or '—'}"
            db.table("notifications").insert([{
                "recipient_id": a["id"], "type": NOTIFICATION_TYPE, "data": {"title": title},
            } for a in admins]).execute()
    except Exception as exc:
        logger.warning("unknown report code alert: notification insert failed (non-fatal): %s", exc)

    rows = "".join(
        f"<tr><td style='padding:4px 10px;color:#64748b;white-space:nowrap'>{html.escape(k)}</td>"
        f"<td style='padding:4px 10px'>{html.escape(str(v))}</td></tr>" for k, v in details)
    body = (f"<div dir='rtl' style='font-family:Arial,sans-serif;font-size:14px;color:#1e293b'>"
            f"<p><b>{html.escape(message)}</b></p><table style='border-collapse:collapse'>{rows}</table>"
            f"<p style='color:#64748b;font-size:12px'>אסמכתאות עם הקוד לא נכללו בהשוואת גפן–כספים של הבדיקה. "
            f"להוספת הקוד: backend/logic/reconciler.py + backend/zihuy_core.py (רשימות השנה).</p></div>")
    _send_simple_email(SUPPORT_EMAIL, f"גפן AI — {message}", body)
