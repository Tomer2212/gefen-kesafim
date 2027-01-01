"""Automatic error reports for support ("תקלות", 2026-12-31).

Every real failure a user hits — a server crash (main.global_exception_handler), a browser crash
or a request that failed for good (frontend lib/errorReporter.js → POST /support-errors/report),
a check that failed or was cut off (analyze_router) — becomes one `error_reports` row inside an
`error_groups` row ("the same error"). A business refusal (400/403/409 …) is never reported.

Email to SUPPORT_EMAIL (Gmail, like unknown_report_codes.py — never Resend):
  - the FIRST report of a group (or the first after the group was marked resolved) is emailed at
    once — after a short wait when the browser is expected to add its side (console, actions,
    screenshot) under the same correlation key (a request id / a run id);
  - repeats of a group go out as one hourly summary (`run_periodic`, from the 5-minute cron);
  - the user's own description (POST …/note) is a second email about the same report;
  - after DAILY_EMAIL_CAP emails a day only the hourly summaries go out — Gmail allows ~500 a
    day and the capacity alerts (platform_usage_router) must still get through.
Superadmins also get an `error_report` bell notification. Nothing here may raise into a caller:
every public function logs and swallows its own failure."""
import html
import json
import logging
import re
import smtplib
import threading
import time
from datetime import datetime, timedelta, timezone
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

from supabase_client import get_admin_client

logger = logging.getLogger(__name__)

SUPPORT_EMAIL = "support@gefenai.co.il"
IL_TZ = ZoneInfo("Asia/Jerusalem")
BUCKET = "check-files"
STORAGE_PREFIX = "error-reports"

BROWSER_WAIT_SECONDS = 40       # a server-side report waits this long for the browser's side
PENDING_RETRY_AFTER = 90        # the cron flushes a pending report older than this (worker died)
DIGEST_EVERY = timedelta(hours=1)
DAILY_EMAIL_CAP = 150
RETENTION_DAYS = 90
MERGE_WINDOW = timedelta(minutes=30)

NOTIFICATION_TYPE = "error_report"
RESOLVED_NOTIFICATION_TYPE = "error_resolved"
SOURCES = ("frontend", "server", "check")

ROLE_LABELS = {"owner": "בעלים", "manager": "מנהל/ת", "advisor": "יועץ/ת"}
KIND_LABELS = {
    "server_exception": "קריסת שרת",
    "http": "בקשה לשרת נכשלה",
    "network": "אין תשובה מהשרת",
    "timeout": "השרת לא ענה בזמן",
    "js": "שגיאת קוד בדפדפן",
    "crash": "קריסת מסך",
    "check_failed": "בדיקה נכשלה",
    "check_interrupted": "בדיקה נקטעה באמצע",
}

# ---------------------------------------------------------------------------
# Redaction + fingerprint (pure)
# ---------------------------------------------------------------------------

_SENSITIVE_KEY = re.compile(r"pass(word)?|secret|token|authorization|api[-_]?key|cookie|otp|captcha", re.I)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.I)
_KV_SECRET = re.compile(r"((?:password|token|secret|api[-_]?key)[\"']?\s*[:=]\s*[\"']?)[^\s\"'&,}]+", re.I)
HIDDEN = "[הוסתר]"
MAX_TEXT = 4000


def _redact_text(text: str) -> str:
    text = _BEARER.sub(lambda m: m.group(1) + HIDDEN, text)
    text = _JWT.sub(HIDDEN, text)
    return _KV_SECRET.sub(lambda m: m.group(1) + HIDDEN, text)


def redact(value, _depth: int = 0):
    """Hides secrets (tokens, passwords, keys) anywhere in a JSON-like value and cuts long text."""
    if _depth > 8:
        return None
    if isinstance(value, dict):
        return {k: (HIDDEN if _SENSITIVE_KEY.search(str(k)) else redact(v, _depth + 1)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, _depth + 1) for v in value[:300]]
    if isinstance(value, str):
        text = _redact_text(value)
        return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "…"
    return value


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_QUOTED = re.compile(r"(['\"]).*?\1")
_NUMBER = re.compile(r"\d+")


def normalize(text: str | None, limit: int = 160) -> str:
    """The same error with other ids / numbers / quoted values reads the same."""
    text = _UUID.sub("<id>", text or "")
    text = _QUOTED.sub("<s>", text)
    text = _NUMBER.sub("<n>", text)
    return re.sub(r"\s+", " ", text).strip()[:limit]


def normalize_path(path: str | None) -> str:
    path = (path or "").split("?")[0]
    return "/".join(":id" if (_UUID.fullmatch(p) or p.isdigit()) else p for p in path.split("/"))


_PY_FRAME = re.compile(r'File "([^"]+)", line \d+, in (\S+)')


def server_frame(traceback_text: str | None) -> str:
    """The innermost frame of OUR code in a Python traceback ("schools_router.list_schools")."""
    frames = _PY_FRAME.findall(traceback_text or "")
    ours = [(f, fn) for f, fn in frames if "site-packages" not in f and "lib/python" not in f.replace("\\", "/").lower()]
    if not ours:
        ours = frames
    if not ours:
        return ""
    file, fn = ours[-1]
    module = re.split(r"[\\/]", file)[-1].removesuffix(".py")
    return f"{module}.{fn}"


_JS_FRAME = re.compile(r"at (?:(\S+) \()?(?:[^()\s]*/)?([^/()\s:]+?)(?:-[A-Za-z0-9_-]{6,})?\.(?:m?js|jsx|ts|tsx)")


def js_frame(stack: str | None) -> str:
    """First frame of a browser stack, without the build hash or line numbers."""
    m = _JS_FRAME.search(stack or "")
    if not m:
        return ""
    return f"{m.group(2)}:{m.group(1) or '?'}"


def _exception_name(report: dict) -> str:
    tb = report.get("server_traceback") or ""
    last = tb.strip().splitlines()[-1] if tb.strip() else ""
    name = last.split(":", 1)[0].strip() if ":" in last else last.strip()
    return name if re.fullmatch(r"[\w.]+", name or "") else ""


def fingerprint(report: dict) -> str:
    source, kind = report.get("source"), report.get("kind") or ""
    http = report.get("http") or {}
    if source in ("server", "check") and report.get("server_traceback"):
        return "|".join((source, kind, _exception_name(report), server_frame(report.get("server_traceback")),
                         normalize_path(http.get("path")) if source == "server" else ""))
    if kind in ("http", "network", "timeout"):
        return "|".join(("http", kind, (http.get("method") or "").upper(), normalize_path(http.get("path")),
                         str(http.get("status") or "")))
    if source == "check":
        return "|".join(("check", kind, normalize(report.get("message"), 80)))
    return "|".join((source or "", kind, normalize(report.get("message")), js_frame(report.get("stack"))))


def title_for(report: dict) -> str:
    kind = report.get("kind") or ""
    label = KIND_LABELS.get(kind, "תקלה")
    http = report.get("http") or {}
    if kind == "server_exception":
        detail = " ".join(x for x in (_exception_name(report), server_frame(report.get("server_traceback"))) if x)
        where = normalize_path(http.get("path"))
        return f"{label}: {detail or normalize(report.get('message'), 80)}" + (f" ({where})" if where else "")
    if kind in ("http", "network", "timeout"):
        status = f" ({http.get('status')})" if http.get("status") else ""
        return f"{label}: {(http.get('method') or '').upper()} {normalize_path(http.get('path'))}{status}"
    if kind == "check_failed" and report.get("server_traceback"):
        return f"{label}: {_exception_name(report)} · {server_frame(report.get('server_traceback'))}"
    return f"{label}: {normalize(report.get('message'), 120) or '—'}"


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------

_REPORT_FIELDS = ("user_id", "org_id", "source", "kind", "correlation_key", "user_visible", "url", "route_label",
                  "school_id", "message", "stack", "server_traceback", "http", "console", "breadcrumbs", "context")


def _clean(report: dict) -> dict:
    row = {k: report.get(k) for k in _REPORT_FIELDS if report.get(k) not in (None, "", [], {})}
    for k in ("http", "console", "breadcrumbs", "context"):
        if k in row:
            row[k] = redact(row[k])
    for k in ("message", "stack", "server_traceback", "url", "route_label"):
        if k in row:
            row[k] = _redact_text(str(row[k]))[: 20000 if k == "server_traceback" else MAX_TEXT]
    row["user_visible"] = bool(report.get("user_visible"))
    return row


def _merge(existing: dict, incoming: dict) -> dict:
    """What a second side (browser / server) adds to a report that already exists."""
    patch = {}
    for k, v in incoming.items():
        if k in ("source", "kind"):
            continue
        cur = existing.get(k)
        if k == "user_visible":
            if v and not cur:
                patch[k] = True
        elif k in ("http", "context") and isinstance(v, dict):
            merged = {**v, **(cur or {})} if k == "http" else {**(cur or {}), **v}
            if merged != cur:
                patch[k] = merged
        elif cur in (None, "", [], {}):
            patch[k] = v
    return patch


def _find_correlated(db, key: str) -> dict | None:
    since = (datetime.now(timezone.utc) - MERGE_WINDOW).isoformat()
    rows = (db.table("error_reports").select("*").eq("correlation_key", key).gte("created_at", since)
            .order("created_at").limit(1).execute().data or [])
    return rows[0] if rows else None


def _pending_sibling(db, report: dict) -> dict | None:
    """The same error of the same user still waiting to be emailed (an earlier retry of it)."""
    since = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    q = (db.table("error_reports").select("*").eq("group_id", report["group_id"]).eq("email_state", "pending")
         .gte("created_at", since))
    q = q.eq("user_id", report["user_id"]) if report.get("user_id") else q.is_("user_id", "null")
    rows = q.order("created_at").limit(1).execute().data or []
    return rows[0] if rows else None


def record(report: dict, db=None) -> dict | None:
    """Stores a report (or merges it into the one of the same correlation key). Returns
    {"id", "group_id", "email": bool (this report must be emailed), "merged": bool} — or None
    when storing failed. Never sends anything itself (see flush_async)."""
    try:
        db = db or get_admin_client()
        row = _clean(report)
        key = row.get("correlation_key")
        if key:
            existing = _find_correlated(db, key)
            if existing and existing.get("email_state") != "pending":
                # A read that crashed is retried by the browser (main.jsx) under new request ids —
                # its key names the LAST attempt, while the email waits on the first one.
                existing = _pending_sibling(db, existing) or existing
            if existing:
                patch = _merge(existing, row)
                if patch:
                    db.table("error_reports").update(patch).eq("id", existing["id"]).execute()
                return {"id": existing["id"], "group_id": existing["group_id"],
                        "email": existing.get("email_state") == "pending", "merged": True}
        group = db.rpc("error_group_touch", {
            "p_fingerprint": fingerprint(row)[:500], "p_source": row.get("source") or "frontend",
            "p_title": title_for(row), "p_user": row.get("user_id"), "p_org": row.get("org_id"),
        }).execute().data or {}
        if isinstance(group, list):
            group = group[0] if group else {}
        reopened = group.get("status") == "resolved"
        if reopened:
            db.table("error_groups").update({"status": "new", "resolved_at": None, "resolved_by": None}) \
                .eq("id", group["id"]).execute()
        email = bool(group.get("is_new") or reopened)
        row.update({"group_id": group["id"], "email_state": "pending" if email else "grouped"})
        if reopened:
            row["context"] = {**(row.get("context") or {}), "reopened": True}
        inserted = db.table("error_reports").insert(row).execute().data or []
        return {"id": inserted[0]["id"], "group_id": group["id"], "email": email, "merged": False}
    except Exception as exc:
        logger.warning("error report could not be stored (non-fatal): %s", exc)
        return None


def record_and_schedule(report: dict, *, wait_for_browser: bool) -> str | None:
    """Server-side entry point (crash handler, checks): store, then email in the background —
    after BROWSER_WAIT_SECONDS when the browser is expected to add its side first."""
    res = record(report)
    if res is None:
        _emergency_email(report)
    elif res["email"] and not res["merged"]:
        flush_async(res["id"], delay=BROWSER_WAIT_SECONDS if wait_for_browser else 0)
    return res["id"] if res else None


# The database itself can be what's failing — then nothing can be stored, and that is the
# failure support most needs to hear about. Sent straight away, at most once per
# EMERGENCY_EVERY per worker (this throttle is only about email volume; no run state lives here).
EMERGENCY_EVERY = 30 * 60
_emergency_lock = threading.Lock()
_last_emergency = 0.0


def _emergency_email(report: dict) -> None:
    global _last_emergency
    with _emergency_lock:
        if time.monotonic() - _last_emergency < EMERGENCY_EVERY and _last_emergency:
            return
        _last_emergency = time.monotonic()

    def _run():
        try:
            row = _clean(report)
            http = row.get("http") or {}
            body = (
                "<div dir='rtl' style='font-family:Arial,sans-serif;font-size:14px;color:#1e293b'>"
                "<p><b>תקלה שלא ניתן היה לשמור — ייתכן שבסיס הנתונים (Supabase) לא זמין כרגע.</b></p>"
                + _table([("סוג", KIND_LABELS.get(row.get("kind"), row.get("kind"))), ("הודעה", row.get("message")),
                          ("בקשה", f"{http.get('method') or ''} {http.get('path') or ''}".strip() or None),
                          ("משתמש (מזהה)", row.get("user_id")), ("ארגון (מזהה)", row.get("org_id")),
                          ("זמן", _fmt_time(datetime.now(timezone.utc)))])
                + (_h("Traceback") + _pre(row["server_traceback"], 6000) if row.get("server_traceback") else "")
                + "<p style='color:#94a3b8;font-size:11px'>מייל חירום — לכל היותר אחד בחצי שעה מכל שרת. "
                  "תקלות נוספות בזמן הזה לא נשמרו.</p></div>")
            _send(f"גפן AI — תקלה דחופה: לא ניתן לשמור תקלות ({title_for(row)})", body)
        except Exception as exc:
            logger.error("emergency error email failed: %s", exc)
    threading.Thread(target=_run, daemon=True).start()


def flush_async(report_id: str, delay: float = 0) -> None:
    def _run():
        if delay:
            time.sleep(delay)
        flush(report_id)
    threading.Thread(target=_run, daemon=True, name=f"error-report-{report_id[:8]}").start()


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------

def _israel_day_start_utc() -> str:
    now = datetime.now(IL_TZ)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()


def emails_sent_today(db) -> int:
    since = _israel_day_start_utc()
    a = db.table("error_reports").select("id", count="exact").gte("emailed_at", since).limit(1).execute()
    b = db.table("error_reports").select("id", count="exact").gte("note_emailed_at", since).limit(1).execute()
    return (a.count or 0) + (b.count or 0)


def _send(subject: str, body_html: str, attachments: list[tuple[str, bytes, str]] | None = None) -> None:
    from routers.signup_router import GMAIL_PASSWORD, GMAIL_USER, _strip_header_injection

    msg = MIMEMultipart()
    msg["From"] = f"גפן AI <{GMAIL_USER}>"
    msg["To"] = SUPPORT_EMAIL
    msg["Subject"] = _strip_header_injection(subject)[:240]
    msg.attach(MIMEText(body_html, "html", "utf-8"))
    for name, data, mime in attachments or []:
        part = MIMEApplication(data, _subtype=(mime.split("/", 1)[1] if "/" in mime else "octet-stream"))
        part.add_header("Content-Disposition", "attachment", filename=("utf-8", "", name))
        msg.attach(part)
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:
        server.ehlo()
        server.starttls()
        server.login(GMAIL_USER, GMAIL_PASSWORD)
        server.send_message(msg)


def _first(rows) -> dict:
    return rows[0] if rows else {}


def _people(db, report: dict) -> dict:
    """Names behind the ids of a report — each lookup on its own, a failure leaves "—"."""
    out = {"user": {}, "org": {}, "school": {}}
    try:
        if report.get("user_id"):
            out["user"] = _first(db.table("profiles").select("full_name, email, role, work_phone, org_id, is_superadmin")
                                 .eq("id", report["user_id"]).execute().data)
    except Exception as exc:
        logger.warning("error report: user lookup failed: %s", exc)
    try:
        org_id = report.get("org_id") or out["user"].get("org_id")
        if org_id:
            out["org"] = _first(db.table("organizations").select("id, name").eq("id", org_id).execute().data)
    except Exception as exc:
        logger.warning("error report: org lookup failed: %s", exc)
    try:
        if report.get("school_id"):
            out["school"] = _first(db.table("schools").select("id, name, symbol").eq("id", report["school_id"]).execute().data)
    except Exception as exc:
        logger.warning("error report: school lookup failed: %s", exc)
    return out


def _fmt_time(value) -> str:
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.astimezone(IL_TZ).strftime("%d/%m/%y %H:%M:%S")
    except Exception:
        return str(value or "—")


def _esc(v) -> str:
    return html.escape(str(v if v not in (None, "") else "—"))


def _table(rows: list[tuple[str, object]]) -> str:
    body = "".join(
        f"<tr><td style='padding:3px 10px;color:#64748b;white-space:nowrap;vertical-align:top'>{_esc(k)}</td>"
        f"<td style='padding:3px 10px'>{_esc(v)}</td></tr>" for k, v in rows if v not in (None, "", [], {}))
    return f"<table style='border-collapse:collapse;font-size:13px'>{body}</table>"


def _pre(text: str, limit: int = 8000) -> str:
    text = text or ""
    if len(text) > limit:
        text = "…" + text[-limit:]
    return ("<pre dir='ltr' style='background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:8px;"
            f"font-size:11px;white-space:pre-wrap;text-align:left'>{html.escape(text)}</pre>")


def _h(title: str) -> str:
    return f"<h3 style='margin:18px 0 6px;font-size:14px;color:#0f172a'>{html.escape(title)}</h3>"


def _ms_epoch(value) -> float | None:
    try:
        return float(value) / 1000.0
    except (TypeError, ValueError):
        return None


def _timeline(report: dict) -> str:
    crumbs = report.get("breadcrumbs") or []
    if not crumbs:
        return ""
    end = _ms_epoch((crumbs[-1] or {}).get("t")) or 0
    items = []
    for c in crumbs[-30:]:
        t = _ms_epoch((c or {}).get("t"))
        ago = f"-{max(0, round(end - t))} שנ'" if t and end else ""
        icon = {"click": "🖱", "nav": "➡", "req": "⇄", "input": "⌨", "error": "⛔"}.get(c.get("type"), "•")
        items.append(f"<li style='margin:2px 0'><span style='color:#94a3b8'>{_esc(ago)}</span> {icon} {_esc(c.get('text'))}</li>")
    return _h("מה המשתמש עשה ממש לפני (מהישן לחדש)") + f"<ol style='font-size:12px;padding-right:18px'>{''.join(items)}</ol>"


def _console(report: dict, limit: int = 40) -> str:
    lines = report.get("console") or []
    if not lines:
        return ""
    text = "\n".join(f"[{(l or {}).get('level', 'log')}] {(l or {}).get('text', '')}" for l in lines[-limit:])
    more = f" (ה-{limit} האחרונות מתוך {len(lines)}; הכל במסך התקלות)" if len(lines) > limit else ""
    return _h("קונסול" + more) + _pre(text)


def report_link(report_id: str) -> str:
    from routers.signup_router import APP_URL
    return f"{APP_URL}/super-admin?tab=errors&report={report_id}"


def build_email(report: dict, group: dict, people: dict, *, note: bool = False) -> tuple[str, str]:
    user, org, school = people["user"], people["org"], people["school"]
    ctx = report.get("context") or {}
    http = report.get("http") or {}
    who = user.get("full_name") or user.get("email") or "משתמש לא מזוהה"
    org_name = org.get("name") or "—"
    when = _fmt_time(report.get("created_at"))
    title = group.get("title") or title_for(report)
    if note:
        subject = f"גפן AI — {who} הוסיף/ה פרטים לתקלה: {title}"
        head = f"{who} מארגון {org_name} כתב/ה מה קרה בתקלה מ-{when}."
    else:
        again = " (חזרה אחרי שסומנה כטופלה)" if ctx.get("reopened") else ""
        subject = f"גפן AI — תקלה{again}: {title} · {who} ({org_name})"
        head = f"{who} מארגון {org_name} נתקל/ה בתקלה{again} ב{report.get('route_label') or 'מערכת'} ב-{when}."
    parts = [f"<div dir='rtl' style='font-family:Arial,sans-serif;font-size:14px;color:#1e293b'>",
             f"<p style='font-size:15px'><b>{html.escape(head)}</b></p>",
             f"<p><a href='{html.escape(report_link(report['id']))}' style='background:#2563eb;color:#fff;padding:6px 14px;"
             "border-radius:6px;text-decoration:none'>פתח את התקלה במסך התקלות</a>"
             "<span style='color:#64748b;font-size:12px'> — שם גם כניסה במצב תמיכה לארגון, צילום המסך, הקבצים והקונסול המלא</span></p>"]
    if note:
        parts += [_h("מה המשתמש כתב"),
                  f"<div style='white-space:pre-wrap;background:#fefce8;border:1px solid #fde68a;border-radius:6px;padding:10px'>"
                  f"{html.escape(report.get('user_note') or '')}</div>"]
        files = report.get("user_files") or []
        if files:
            parts.append(f"<p style='font-size:12px;color:#64748b'>צורפו {len(files)} קבצים (מצורפים למייל).</p>")
    parts += [_h("מי"), _table([
        ("שם", who), ("מייל", user.get("email")), ("טלפון", user.get("work_phone")),
        ("תפקיד", ROLE_LABELS.get(user.get("role"), user.get("role"))), ("ארגון", org_name),
        ("מצב תמיכה", f"מנהל מערכת בתוך הארגון {ctx.get('support_org')}" if ctx.get("support_org") else None),
    ])]
    parts += [_h("איפה ומה"), _table([
        ("סוג", KIND_LABELS.get(report.get("kind"), report.get("kind"))),
        ("מסך", report.get("route_label")), ("כתובת", report.get("url")),
        ("חלונות פתוחים", " · ".join(ctx.get("open_dialogs") or []) or None),
        ("בית ספר", " ".join(x for x in (school.get("name"), school.get("symbol")) if x) or None),
        ("הודעה שהוצגה למשתמש", ctx.get("shown_message")),
        ("הודעת השגיאה", report.get("message")),
        ("בקשה", f"{(http.get('method') or '').upper()} {http.get('path') or ''}".strip() or None),
        ("סטטוס", http.get("status")), ("משך", f"{http.get('duration_ms')} ms" if http.get("duration_ms") else None),
        ("תשובת השרת", http.get("detail")), ("נשלח לשרת", http.get("request_body")),
        ("מזהה בקשה", http.get("request_id")),
        ("ראה/תה את התקלה", "כן" if report.get("user_visible") else "לא (קרתה ברקע)"),
    ])]
    run = ctx.get("check") or {}
    if run:
        parts += [_h("הבדיקה"), _table([
            ("מזהה ריצה", run.get("run_id")), ("שנה", run.get("academic_year")), ("חשבון גפן", run.get("account")),
            ("קבצים", ", ".join(run.get("files") or []) or None), ("שגיאה", run.get("error")),
            ("קוד שגיאה", run.get("error_code")),
            ("הרצה חוזרת", "הקבצים שמורים — אפשר להוריד אותם ממסך התקלות ולהריץ שוב" if run.get("files") else None),
        ])]
    if not note:
        parts.append(_timeline(report))
        if report.get("server_traceback"):
            parts += [_h("Traceback מהשרת"), _pre(report["server_traceback"], 6000)]
        if report.get("stack"):
            parts += [_h("Stack מהדפדפן"), _pre(report["stack"], 3000)]
        parts.append(_console(report))
    parts += [_h("סביבה"), _table([
        ("דפדפן", ctx.get("browser")), ("מערכת הפעלה", ctx.get("os")), ("מסך / חלון", ctx.get("screen")),
        ("גרסת האתר בלשונית", ctx.get("app_version")),
        ("לשונית ישנה", "כן — נפתחה לפני העלאת גרסה חדשה" if ctx.get("stale_version") else None),
        ("מחובר לאינטרנט", {True: "כן", False: "לא"}.get(ctx.get("online"))),
    ])]
    parts += [_h("כמה פעמים זה קרה"), _table([
        ("סה\"כ מופעים", group.get("count")), ("משתמשים", len(group.get("user_ids") or [])),
        ("ארגונים", len(group.get("org_ids") or [])), ("לראשונה", _fmt_time(group.get("first_seen"))),
    ])]
    parts.append("<p style='color:#94a3b8;font-size:11px'>מופעים נוספים של אותה תקלה יישלחו כסיכום פעם בשעה.</p></div>")
    return subject, "".join(p for p in parts if p)


def _download(db, key: str) -> bytes | None:
    try:
        return db.storage.from_(BUCKET).download(key)
    except Exception as exc:
        logger.warning("error report: storage download failed for %s: %s", key, exc)
        return None


def _notify_superadmins(db, report: dict, group: dict, people: dict, *, note: bool) -> None:
    try:
        admins = db.table("profiles").select("id").eq("is_superadmin", True).execute().data or []
        if not admins:
            return
        who = people["user"].get("full_name") or "משתמש"
        org = people["org"].get("name") or ""
        title = (f"{who} ({org}) הוסיף/ה פרטים לתקלה: " if note else f"תקלה אצל {who} ({org}): ") + (group.get("title") or "")
        db.table("notifications").insert([{
            "recipient_id": a["id"], "type": NOTIFICATION_TYPE,
            "data": {"title": title[:300], "deeplink": f"/super-admin?tab=errors&report={report['id']}"},
        } for a in admins]).execute()
    except Exception as exc:
        logger.warning("error report: superadmin notification failed (non-fatal): %s", exc)


def flush(report_id: str) -> bool:
    """Emails a pending report once (claimed pending → sent). Over the daily cap it becomes part
    of the hourly summary instead. A failed send puts it back to pending for the cron."""
    try:
        db = get_admin_client()
        if emails_sent_today(db) >= DAILY_EMAIL_CAP:
            db.table("error_reports").update({"email_state": "grouped"}).eq("id", report_id) \
                .eq("email_state", "pending").execute()
            return False
        claimed = (db.table("error_reports").update({"email_state": "sent", "emailed_at": datetime.now(timezone.utc).isoformat()})
                   .eq("id", report_id).eq("email_state", "pending").execute().data or [])
        if not claimed:
            return False
        report = claimed[0]
        group = _first(db.table("error_groups").select("*").eq("id", report["group_id"]).execute().data)
        people = _people(db, report)
        subject, body = build_email(report, group, people)
        attachments = []
        if report.get("screenshot_key"):
            data = _download(db, report["screenshot_key"])
            if data:
                attachments.append(("צילום-מסך.jpg", data, "image/jpeg"))
        try:
            _send(subject, body, attachments)
        except Exception as exc:
            logger.error("error report email failed for %s: %s", report_id, exc)
            db.table("error_reports").update({"email_state": "pending", "emailed_at": None}).eq("id", report_id).execute()
            return False
        db.table("error_groups").update({"last_emailed_at": datetime.now(timezone.utc).isoformat(),
                                         "count_at_last_email": group.get("count") or 0}).eq("id", report["group_id"]).execute()
        _notify_superadmins(db, report, group, people, note=False)
        return True
    except Exception as exc:
        logger.warning("error report flush failed for %s (non-fatal): %s", report_id, exc)
        return False


def send_note_email(report_id: str) -> bool:
    """The second email: what the user wrote about the error (+ their files and the screenshot)."""
    try:
        db = get_admin_client()
        report = _first(db.table("error_reports").select("*").eq("id", report_id).execute().data)
        if not report:
            return False
        group = _first(db.table("error_groups").select("*").eq("id", report["group_id"]).execute().data)
        people = _people(db, report)
        if emails_sent_today(db) < DAILY_EMAIL_CAP:
            subject, body = build_email(report, group, people, note=True)
            attachments = []
            for f in report.get("user_files") or []:
                data = _download(db, f.get("key") or "")
                if data:
                    attachments.append((f.get("name") or "file", data, f.get("mime") or "application/octet-stream"))
            if report.get("screenshot_key"):
                data = _download(db, report["screenshot_key"])
                if data:
                    attachments.append(("צילום-מסך-אוטומטי.jpg", data, "image/jpeg"))
            _send(subject, body, attachments)
            db.table("error_reports").update({"note_emailed_at": datetime.now(timezone.utc).isoformat()}) \
                .eq("id", report_id).execute()
        _notify_superadmins(db, report, group, people, note=True)
        return True
    except Exception as exc:
        logger.warning("error report note email failed for %s (non-fatal): %s", report_id, exc)
        return False


def send_note_email_async(report_id: str) -> None:
    threading.Thread(target=send_note_email, args=(report_id,), daemon=True).start()


# ---------------------------------------------------------------------------
# Cron (5-minute tasks-recompute-progress) + daily cleanup
# ---------------------------------------------------------------------------

def _digest(db, now: datetime) -> int:
    since = (now - timedelta(days=2)).isoformat()
    groups = db.table("error_groups").select("*").gte("last_seen", since).execute().data or []
    # A group whose first email is still waiting (for the browser's side) gets that email, not a summary.
    waiting = {r["group_id"] for r in db.table("error_reports").select("group_id").eq("email_state", "pending")
               .execute().data or []}
    due = []
    for g in groups:
        if g["id"] in waiting or (g.get("count") or 0) <= (g.get("count_at_last_email") or 0):
            continue
        last = g.get("last_emailed_at")
        if last and datetime.fromisoformat(last.replace("Z", "+00:00")) > now - DIGEST_EVERY:
            continue
        due.append(g)
    if not due:
        return 0
    sections = []
    for g in due:
        q = db.table("error_reports").select("id, created_at, user_id, org_id, route_label, user_visible, user_note") \
            .eq("group_id", g["id"]).neq("email_state", "sent")
        if g.get("last_emailed_at"):
            q = q.gt("created_at", g["last_emailed_at"])
        reports = q.order("created_at", desc=True).limit(8).execute().data or []
        names = {}
        try:
            uids = list({r["user_id"] for r in reports if r.get("user_id")})
            oids = list({r["org_id"] for r in reports if r.get("org_id")})
            if uids:
                names.update({p["id"]: p.get("full_name") or p.get("email") for p in
                              db.table("profiles").select("id, full_name, email").in_("id", uids).execute().data or []})
            if oids:
                names.update({o["id"]: o.get("name") for o in
                              db.table("organizations").select("id, name").in_("id", oids).execute().data or []})
        except Exception as exc:
            logger.warning("error digest: name lookup failed: %s", exc)
        new_count = (g.get("count") or 0) - (g.get("count_at_last_email") or 0)
        rows = "".join(
            f"<li><a href='{html.escape(report_link(r['id']))}'>{_esc(_fmt_time(r['created_at']))}</a> · "
            f"{_esc(names.get(r.get('user_id'), '—'))} ({_esc(names.get(r.get('org_id'), '—'))}) · {_esc(r.get('route_label'))}"
            f"{' · ✍ כתב/ה פרטים' if r.get('user_note') else ''}</li>" for r in reports)
        sections.append(f"<h3 style='font-size:14px;margin:16px 0 4px'>{_esc(g.get('title'))}</h3>"
                        f"<p style='margin:0;color:#475569;font-size:13px'>עוד {new_count} מופעים · סה\"כ {g.get('count')} אצל "
                        f"{len(g.get('user_ids') or [])} משתמשים · סטטוס: {_esc({'new': 'חדשה', 'in_progress': 'בטיפול', 'resolved': 'טופלה'}.get(g.get('status')))}</p>"
                        f"<ul style='font-size:12px'>{rows}</ul>")
    total = sum((g.get("count") or 0) - (g.get("count_at_last_email") or 0) for g in due)
    body = (f"<div dir='rtl' style='font-family:Arial,sans-serif;font-size:14px;color:#1e293b'>"
            f"<p><b>סיכום תקלות שחזרו בשעה האחרונה — {total} מופעים ב-{len(due)} תקלות.</b></p>{''.join(sections)}</div>")
    _send(f"גפן AI — סיכום תקלות חוזרות ({total})", body)
    stamp = now.isoformat()
    for g in due:
        db.table("error_groups").update({"last_emailed_at": stamp, "count_at_last_email": g.get("count") or 0}) \
            .eq("id", g["id"]).execute()
    return len(due)


def run_periodic(db=None) -> dict:
    """Retries pending reports a dead worker never emailed, then sends the hourly summaries."""
    out = {"flushed": 0, "digest_groups": 0}
    try:
        db = db or get_admin_client()
        now = datetime.now(timezone.utc)
        stale = (db.table("error_reports").select("id, created_at").eq("email_state", "pending")
                 .lt("created_at", (now - timedelta(seconds=PENDING_RETRY_AFTER)).isoformat())
                 .order("created_at").limit(20).execute().data or [])
        for r in stale:
            if datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) < now - timedelta(days=1):
                db.table("error_reports").update({"email_state": "grouped"}).eq("id", r["id"]).execute()
            elif flush(r["id"]):
                out["flushed"] += 1
        out["digest_groups"] = _digest(db, now)
    except Exception as exc:
        logger.warning("error reports periodic run failed (non-fatal): %s", exc)
    return out


def cleanup_old(db=None) -> int:
    """Daily: reports (and their files) older than RETENTION_DAYS, then groups left empty."""
    try:
        db = db or get_admin_client()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)).isoformat()
        old = db.table("error_reports").select("id, screenshot_key, user_files").lt("created_at", cutoff).execute().data or []
        keys = []
        for r in old:
            if r.get("screenshot_key"):
                keys.append(r["screenshot_key"])
            keys += [f["key"] for f in r.get("user_files") or [] if f.get("key")]
        for i in range(0, len(keys), 100):
            try:
                db.storage.from_(BUCKET).remove(keys[i:i + 100])
            except Exception as exc:
                logger.warning("error reports cleanup: storage remove failed: %s", exc)
        ids = [r["id"] for r in old]
        for i in range(0, len(ids), 100):
            db.table("error_reports").delete().in_("id", ids[i:i + 100]).execute()
        db.table("error_groups").delete().lt("last_seen", cutoff).execute()
        return len(ids)
    except Exception as exc:
        logger.warning("error reports cleanup failed (non-fatal): %s", exc)
        return 0


# ---------------------------------------------------------------------------
# Check failures (analyze_router)
# ---------------------------------------------------------------------------

def check_context(run_id: str, run: dict, *, academic_year=None, gefen_account_id=None, error=None, error_code=None) -> dict:
    stored = run.get("stored_file_paths") or []
    rerun = run.get("_rerun") or {}
    return {k: v for k, v in {
        "run_id": run_id,
        "academic_year": academic_year or rerun.get("academic_year"),
        "gefen_account_id": gefen_account_id or rerun.get("gefen_account_id") or (run.get("_school_ctx") or {}).get("gefen_account_id"),
        "files": [f.get("name") for f in stored if isinstance(f, dict) and f.get("name")],
        "stored_keys": [f.get("path") for f in stored if isinstance(f, dict) and f.get("path")],
        "error": error, "error_code": error_code,
    }.items() if v not in (None, "", [])}


def report_check_failure(run_id: str, run: dict, *, kind: str, user_id: str | None = None, school_id: str | None = None,
                         academic_year=None, gefen_account_id=None, error=None, traceback_text=None) -> str | None:
    """A check that failed (kind check_failed) or was cut off (check_interrupted). The browser
    that polls the run adds its side under the same correlation key ("run:<id>")."""
    try:
        ctx_school = run.get("_school_ctx") or {}
        school_id = school_id or ctx_school.get("school_id")
        user_id = user_id or ctx_school.get("user_id")
        org_id = None
        db = get_admin_client()
        if school_id:
            org_id = _first(db.table("schools").select("org_id").eq("id", school_id).execute().data).get("org_id")
        return record_and_schedule({
            "source": "check", "kind": kind, "correlation_key": f"run:{run_id}",
            "user_id": user_id, "org_id": org_id, "school_id": school_id,
            "route_label": "כרטיס בית ספר → בדיקות",
            "message": error or ("הבדיקה נקטעה באמצע (השרת הופעל מחדש)" if kind == "check_interrupted" else "הבדיקה נכשלה"),
            "server_traceback": traceback_text,
            "context": {"check": check_context(run_id, run, academic_year=academic_year,
                                               gefen_account_id=gefen_account_id, error=error)},
        }, wait_for_browser=True)
    except Exception as exc:
        logger.warning("check failure report failed for run %s (non-fatal): %s", run_id, exc)
        return None


def json_size(value) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False))
    except Exception:
        return 0
