"""A school card whose "סמל מוסד" isn't in the national directory → one email to support with what
the org entered, so the owner downloads the Ministry's full institutions report (infocenter) and
updates the directory with Claude.

Decided 2027-01-01: replaces the automatic Claude research built on 2026-12-31 — the report itself
lists what the school file misses (היל"ה, פנימיות, מרכזי העשרה), so the owner updates the directory
from it instead of researching each symbol.

One row per symbol (`directory_missing_alerts`, service_role only, deny-all RLS): a second org that
adds the same symbol is appended to `requested_by` and gets no second email. Sent on a background
thread at once; `POST /directory/missing/process` (pg_cron `directory-missing-process`) retries what a
dead worker or a failed send left. Never raises into a school save."""
import contextvars
import html
import logging
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import school_directory
from supabase_client import get_admin_client

logger = logging.getLogger(__name__)

TABLE = "directory_missing_alerts"
SUPPORT_EMAIL = "support@gefenai.co.il"
MAX_ATTEMPTS = 3
LEASE_MINUTES = 10
INFOCENTER_URL = "https://infocenter.education.gov.il/all/extensions/Odot_M/Odot_M.html#odot"
# The owner's own org — its cards are test cards (123456, 111111…).
SKIP_ORG_IDS = {
    s.strip() for s in os.getenv("DIRECTORY_MISSING_SKIP_ORG_IDS", "b716cf8c-7b35-44f8-98ff-e0a1cc584d72").split(",") if s.strip()
}
ENTERED_FIELDS = {
    "name": "שם בכרטיס", "city": "יישוב", "address": "כתובת", "ministry_stage": "שלב מוסד",
    "principal_name": "מנהל/ת", "school_phone": "טלפון", "district": "מחוז",
}
DOWNLOAD_STEPS = [
    f"להיכנס ל<a href='{INFOCENTER_URL}'>מאגר מוסדות החינוך של משרד החינוך</a>, לגלול עד הסוף למטה ולהמתין כמה דקות "
    "עד שהמשבצות הגדולות נטענות (העמודות 'סוג מסגרת', 'מגזר' וכו'). לא נטען אחרי כמה דקות — לרענן ולחזור על התהליך.",
    "בעמודה הימנית 'סוג מסגרת' לבחור את כל סוגי המוסדות חוץ מ'מעון' ו'גן ילדים' — לאט: לחיצה אחת, "
    "להמתין כמה שניות, ורק אז הלחיצה הבאה (לפעמים נלחצת אפשרות אחרת).",
    "לעבור ללשונית 'דו\"ח נתוני מוסדות בשנה נוכחית'. לא ללחוץ על 'איתור' — זה תוקע הכול וחסרים שם פרטים.",
    "מצד שמאל ללחוץ על 'אקסל' להורדה.",
    "להעתיק את הקובץ לתיקייה 'מאגר בתי ספר' בתיקיית הפרויקט.",
    "לכתוב ל-Claude שרוצים לעדכן את מאגר בתי הספר, עם שם הקובץ. Claude יציג מה חדש ומה השתנה, ויעדכן רק אחרי אישור.",
]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def symbol_ok(symbol) -> bool:
    return bool(re.fullmatch(r"\d{5,6}", (symbol or "").strip()))


def _entered(school: dict) -> dict:
    return {k: school.get(k) for k in ENTERED_FIELDS if school.get(k)}


def record(db, *, org_id: str, school: dict, actor_id: str | None, surface: str | None) -> str | None:
    """Records that this org's card has a symbol the directory doesn't know. Returns the new alert's
    id when an email should go out now; None when the symbol is known, or was already reported."""
    symbol = (school.get("symbol") or "").strip()
    if not symbol_ok(symbol) or school_directory.entries_by_symbol(db, [symbol]):
        return None
    requester = {"org_id": org_id, "school_id": school.get("id"), "actor_id": actor_id, "surface": surface,
                 "at": _now().isoformat(), "entered": _entered(school)}
    rows = db.table(TABLE).select("id, requested_by").eq("symbol", symbol).execute().data or []
    if rows:
        others = [r for r in (rows[0].get("requested_by") or []) if r.get("school_id") != school.get("id")]
        db.table(TABLE).update({"requested_by": others + [requester], "updated_at": _now().isoformat()}).eq("id", rows[0]["id"]).execute()
        return None
    try:
        created = db.table(TABLE).insert({"symbol": symbol, "status": "pending", "attempts": 0,
                                          "requested_by": [requester]}).execute().data or []
    except Exception:
        return None  # the same symbol saved twice at once — the other save reported it
    return created[0]["id"] if created else None


def after_school_saved(db, user: dict, school: dict, surface: str | None) -> None:
    """Called after a card is created or its symbol changes. Never raises."""
    try:
        if not school or school.get("status") != "active" or (school.get("client_type") or "school") != "school":
            return
        if user.get("org_id") in SKIP_ORG_IDS:
            return
        alert_id = record(db, org_id=user["org_id"], school=school, actor_id=user.get("id"), surface=surface)
        if alert_id:
            send_in_background(alert_id)
    except Exception as exc:
        logger.warning("directory missing alert failed (non-fatal): %s", exc)


def send_in_background(alert_id: str) -> None:
    ctx = contextvars.copy_context()
    threading.Thread(target=ctx.run, args=(_safe_send, alert_id), daemon=True).start()


def _safe_send(alert_id: str) -> None:
    try:
        send(get_admin_client(), alert_id)
    except Exception as exc:
        logger.warning("directory missing alert %s failed (non-fatal): %s", alert_id, exc)


def _claim(db, alert_id: str) -> dict | None:
    now = _now()
    values = {"status": "sending", "lease_until": (now + timedelta(minutes=LEASE_MINUTES)).isoformat(),
              "updated_at": now.isoformat()}
    rows = db.table(TABLE).update(values).eq("id", alert_id).eq("status", "pending").execute().data
    if not rows:
        rows = (db.table(TABLE).update(values).eq("id", alert_id).eq("status", "sending")
                .lt("lease_until", now.isoformat()).execute().data)
    return rows[0] if rows else None


def send(db, alert_id: str) -> str:
    from routers.signup_router import _send_simple_email

    alert = _claim(db, alert_id)
    if not alert:
        return "not_claimed"
    attempts = (alert.get("attempts") or 0) + 1
    try:
        if school_directory.entries_by_symbol(db, [alert["symbol"]]):
            status = "sent"  # added to the directory meanwhile — nothing to report
        else:
            subject, body = build_email(db, alert)
            _send_simple_email(SUPPORT_EMAIL, subject, body, raise_errors=True)
            status = "sent"
    except Exception as exc:
        status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
        db.table(TABLE).update({"status": status, "attempts": attempts, "error": str(exc)[:500],
                                "lease_until": None, "updated_at": _now().isoformat()}).eq("id", alert_id).execute()
        return status
    db.table(TABLE).update({"status": status, "attempts": attempts, "error": None, "lease_until": None,
                            "emailed_at": _now().isoformat(), "updated_at": _now().isoformat()}).eq("id", alert_id).execute()
    return status


def process_due(db, limit: int = 5) -> dict:
    """The cron backstop: pending alerts and ones whose worker died mid-send."""
    due = db.table(TABLE).select("id").eq("status", "pending").order("created_at").limit(limit).execute().data or []
    stale = (db.table(TABLE).select("id").eq("status", "sending").lt("lease_until", _now().isoformat())
             .limit(limit).execute().data or [])
    return {row["id"]: send(db, row["id"]) for row in (due + stale)[:limit]}


def _names(db, table: str, ids: list[str], label) -> dict:
    ids = sorted({i for i in ids if i})
    if not ids:
        return {}
    cols = "id, name" if table == "organizations" else "id, full_name, email"
    return {r["id"]: label(r) for r in db.table(table).select(cols).in_("id", ids).execute().data or []}


def _esc(v) -> str:
    return html.escape(str(v if v is not None else ""))


def build_email(db, alert: dict) -> tuple[str, str]:
    requesters = alert.get("requested_by") or []
    first = requesters[0] if requesters else {}
    orgs = _names(db, "organizations", [r.get("org_id") for r in requesters], lambda r: r["name"])
    actors = _names(db, "profiles", [r.get("actor_id") for r in requesters], lambda r: r.get("full_name") or r.get("email"))
    org_name = orgs.get(first.get("org_id")) or "—"
    entered = first.get("entered") or {}
    symbol = alert["symbol"]
    subject = f"גפן AI — הארגון {org_name} הוסיף בית ספר שאינו קיים במאגר: {entered.get('name') or symbol} ({symbol})"

    cell = "padding:3px 10px"
    rows = f"<tr><td style='{cell};color:#64748b'>סמל מוסד</td><td style='{cell}'><b>{_esc(symbol)}</b></td></tr>"
    rows += "".join(f"<tr><td style='{cell};color:#64748b'>{_esc(label)}</td><td style='{cell}'>{_esc(entered[k])}</td></tr>"
                    for k, label in ENTERED_FIELDS.items() if entered.get(k))
    for r in requesters:
        when = datetime.fromisoformat(r["at"]).astimezone(ZoneInfo("Asia/Jerusalem")) if r.get("at") else None
        rows += (f"<tr><td style='{cell};color:#64748b'>מי הוסיף</td><td style='{cell}'>"
                 f"{_esc(actors.get(r.get('actor_id')) or '—')} ({_esc(orgs.get(r.get('org_id')) or '—')})"
                 f"{' · ' + when.strftime('%d/%m/%y %H:%M') if when else ''}</td></tr>")
    steps = "".join(f"<li style='margin-bottom:6px'>{s}</li>" for s in DOWNLOAD_STEPS)
    body = (f"<div dir='rtl' style='font-family:Arial,sans-serif;font-size:14px;color:#1e293b;max-width:760px'>"
            f"<p><b>הארגון {_esc(org_name)} הוסיף כרטיס עם סמל מוסד {_esc(symbol)}, שאינו קיים במאגר בתי הספר.</b></p>"
            f"<p style='margin:14px 0 4px;font-weight:bold'>מה הארגון הזין</p><table style='border-collapse:collapse'>{rows}</table>"
            "<p style='margin:18px 0 4px;font-weight:bold'>איך משלימים את המאגר</p>"
            f"<ol style='padding-right:20px;margin:0'>{steps}</ol>"
            "<p style='color:#64748b;font-size:12px;margin-top:14px'>על ארגון נוסף שיוסיף את אותו סמל לא יישלח מייל נוסף.</p>"
            "</div>")
    return subject, body
