"""Error reports ("תקלות") — see error_reports.py.

User side: the browser reports a failure it saw (POST /report, with an automatic screenshot) and
the user may then describe it (POST /{id}/note) — only for their own report.
Superadmin side: ניהול מערכת → "תקלות" lists the groups, shows each report in full (screenshot,
the user's files and the check's stored files through short-lived signed links) and sets a
group's status; marking it resolved tells the users who saw it."""
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel

import error_reports
import support_mode
from auth import get_current_user
from routers.signup_router import _require_superadmin
from supabase_client import get_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

FRONTEND_KINDS = {"http", "network", "timeout", "js", "crash", "check_failed", "check_interrupted"}
MAX_PAYLOAD_BYTES = 400_000
MAX_SCREENSHOT_BYTES = 3 * 1024 * 1024
MAX_NOTE_FILES = 5
MAX_NOTE_BYTES = 10 * 1024 * 1024
MAX_NOTE_TEXT = 20_000
REPORTS_PER_HOUR = 30
NOTE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".txt", ".csv", ".xlsx", ".xls", ".docx"}
_CORRELATION = re.compile(r"^(req:[A-Za-z0-9-]{8,64}|run:[0-9a-f-]{36})$")
SIGNED_URL_SECONDS = 600
STATUSES = ("new", "in_progress", "resolved")


def _uuid_or_none(value) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return None


def _first(rows) -> dict:
    return rows[0] if rows else {}


def _caller_org(user: dict) -> str | None:
    return user.get("org_id")


# ---------------------------------------------------------------------------
# User side
# ---------------------------------------------------------------------------

@router.post("/report")
async def report_error(
    user: Annotated[dict, Depends(get_current_user)],
    payload: str = Form(...),
    screenshot: UploadFile | None = File(None),
):
    """Never fails the page: anything wrong answers {report_id: null}."""
    empty = {"report_id": None, "show_popup": False}
    if len(payload.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        return empty
    try:
        data = json.loads(payload)
    except ValueError:
        return empty
    if not isinstance(data, dict) or data.get("kind") not in FRONTEND_KINDS:
        return empty
    db = get_admin_client()
    try:
        since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        recent = (db.table("error_reports").select("id", count="exact").eq("user_id", user["id"])
                  .eq("source", "frontend").gte("created_at", since).limit(1).execute())
        if (recent.count or 0) >= REPORTS_PER_HOUR:
            return empty
    except Exception as exc:
        logger.warning("error report rate check failed (non-fatal): %s", exc)

    org_id = _caller_org(user)
    school_id = _uuid_or_none(data.get("school_id"))
    if school_id:
        try:
            if _first(db.table("schools").select("org_id").eq("id", school_id).execute().data).get("org_id") != org_id:
                school_id = None
        except Exception:
            school_id = None
    key = data.get("correlation_key") if _CORRELATION.match(str(data.get("correlation_key") or "")) else None
    if key:
        # A report of another org/user under this key is never merged into.
        try:
            other = error_reports._find_correlated(db, key)
            if other and ((other.get("org_id") and other["org_id"] != org_id)
                          or (other.get("user_id") and other["user_id"] != user["id"])):
                key = None
        except Exception:
            key = None
    context = data.get("context") if isinstance(data.get("context"), dict) else {}
    support = support_mode.current()
    if support:
        context["support_org"] = support.get("org_id")
    report = {
        "source": "frontend", "kind": data["kind"], "correlation_key": key,
        "user_id": user["id"], "org_id": org_id, "school_id": school_id,
        "user_visible": bool(data.get("user_visible")),
        "url": data.get("url"), "route_label": data.get("route_label"),
        "message": data.get("message"), "stack": data.get("stack"),
        "http": data.get("http") if isinstance(data.get("http"), dict) else None,
        "console": data.get("console") if isinstance(data.get("console"), list) else None,
        "breadcrumbs": data.get("breadcrumbs") if isinstance(data.get("breadcrumbs"), list) else None,
        "context": context,
    }
    res = error_reports.record(report, db)
    if not res:
        return empty

    if screenshot is not None:
        try:
            content = await screenshot.read(MAX_SCREENSHOT_BYTES + 1)
            if content and len(content) <= MAX_SCREENSHOT_BYTES and (screenshot.content_type or "").startswith("image/"):
                existing = _first(db.table("error_reports").select("screenshot_key").eq("id", res["id"]).execute().data)
                if not existing.get("screenshot_key"):
                    key_path = f"{error_reports.STORAGE_PREFIX}/{res['id']}/screenshot.jpg"
                    db.storage.from_(error_reports.BUCKET).upload(
                        key_path, content, {"content-type": screenshot.content_type, "upsert": "true"})
                    db.table("error_reports").update({"screenshot_key": key_path}).eq("id", res["id"]).execute()
        except Exception as exc:
            logger.warning("error report screenshot upload failed (non-fatal): %s", exc)

    if res["email"]:
        error_reports.flush_async(res["id"])
    prefs = user.get("notification_preferences") or {}
    return {"report_id": res["id"],
            "show_popup": bool(report["user_visible"]) and prefs.get("show_error_popup") is not False}


@router.post("/{report_id}/note")
async def add_note(
    report_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    text: str = Form(""),
    files: list[UploadFile] = File(default=[]),
):
    rid = _uuid_or_none(report_id)
    if not rid:
        raise HTTPException(status_code=404, detail="הדיווח לא נמצא")
    db = get_admin_client()
    report = _first(db.table("error_reports").select("id, user_id, user_note, user_files").eq("id", rid).execute().data)
    if not report or report.get("user_id") != user["id"]:
        raise HTTPException(status_code=404, detail="הדיווח לא נמצא")
    text = (text or "").strip()[:MAX_NOTE_TEXT]
    files = [f for f in files or [] if f and f.filename]
    if not text and not files:
        raise HTTPException(status_code=400, detail="כתבו מה קרה או צרפו קובץ")
    if len(files) > MAX_NOTE_FILES:
        raise HTTPException(status_code=400, detail=f"אפשר לצרף עד {MAX_NOTE_FILES} קבצים")
    contents, total = [], 0
    for f in files:
        name = (f.filename or "file").replace("/", "_").replace("\\", "_")[-120:]
        ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
        if ext not in NOTE_EXTENSIONS:
            raise HTTPException(status_code=400, detail=f"סוג הקובץ {name} לא נתמך (תמונות, PDF, Excel, Word או טקסט)")
        data = await f.read(MAX_NOTE_BYTES + 1)
        total += len(data)
        if total > MAX_NOTE_BYTES:
            raise HTTPException(status_code=400, detail="הקבצים גדולים מדי (עד 10MB ביחד)")
        contents.append((name, data, f.content_type or "application/octet-stream"))
    stored = list(report.get("user_files") or [])
    for name, data, mime in contents:
        key = f"{error_reports.STORAGE_PREFIX}/{rid}/files/{uuid.uuid4().hex[:8]}{('.' + name.rsplit('.', 1)[-1].lower()) if '.' in name else ''}"
        try:
            db.storage.from_(error_reports.BUCKET).upload(key, data, {"content-type": mime, "upsert": "true"})
        except Exception as exc:
            logger.warning("error report note file upload failed: %s", exc)
            raise HTTPException(status_code=503, detail="שמירת הקבצים נכשלה — נסו שוב")
        stored.append({"key": key, "name": name, "mime": mime, "size": len(data)})
    note = text
    if report.get("user_note") and text:
        note = f"{report['user_note']}\n\n— נוסף ב-{datetime.now(error_reports.IL_TZ):%d/%m %H:%M} —\n{text}"
    elif report.get("user_note"):
        note = report["user_note"]
    db.table("error_reports").update({
        "user_note": note or None, "user_files": stored or None,
        "user_note_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", rid).execute()
    error_reports.send_note_email_async(rid)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Superadmin: ניהול מערכת → "תקלות"
# ---------------------------------------------------------------------------

def _names(db, user_ids: set, org_ids: set) -> tuple[dict, dict]:
    users, orgs = {}, {}
    try:
        if user_ids:
            users = {p["id"]: p for p in db.table("profiles").select("id, full_name, email, role, work_phone")
                     .in_("id", list(user_ids)).execute().data or []}
        if org_ids:
            orgs = {o["id"]: o.get("name") for o in db.table("organizations").select("id, name")
                    .in_("id", list(org_ids)).execute().data or []}
    except Exception as exc:
        logger.warning("support errors: name lookup failed (non-fatal): %s", exc)
    return users, orgs


@router.get("/groups")
def list_groups(
    user: Annotated[dict, Depends(get_current_user)],
    status: str | None = Query(None),
    days: int = Query(30, ge=1, le=90),
):
    _require_superadmin(user)
    db = get_admin_client()
    q = db.table("error_groups").select("*").gte("last_seen", (datetime.now(timezone.utc) - timedelta(days=days)).isoformat())
    if status in STATUSES:
        q = q.eq("status", status)
    groups = q.order("last_seen", desc=True).limit(300).execute().data or []
    org_ids = {o for g in groups for o in (g.get("org_ids") or [])}
    _, orgs = _names(db, set(), org_ids)
    for g in groups:
        g["org_names"] = [orgs.get(o) or "—" for o in (g.get("org_ids") or [])][:10]
        g["users_count"] = len(g.get("user_ids") or [])
        g.pop("user_ids", None)
    return {"groups": groups}


@router.get("/groups/{group_id}")
def get_group(group_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_superadmin(user)
    gid = _uuid_or_none(group_id)
    db = get_admin_client()
    group = _first(db.table("error_groups").select("*").eq("id", gid).execute().data) if gid else {}
    if not group:
        raise HTTPException(status_code=404, detail="התקלה לא נמצאה")
    reports = (db.table("error_reports")
               .select("id, created_at, user_id, org_id, source, kind, route_label, user_visible, user_note, screenshot_key, email_state")
               .eq("group_id", gid).order("created_at", desc=True).limit(200).execute().data or [])
    users, orgs = _names(db, {r["user_id"] for r in reports if r.get("user_id")}, {r["org_id"] for r in reports if r.get("org_id")})
    for r in reports:
        r["user_name"] = (users.get(r.get("user_id")) or {}).get("full_name")
        r["org_name"] = orgs.get(r.get("org_id"))
        r["has_screenshot"] = bool(r.pop("screenshot_key", None))
        r["has_note"] = bool(r.pop("user_note", None))
    group["users_count"] = len(group.get("user_ids") or [])
    group.pop("user_ids", None)
    return {"group": group, "reports": reports}


def _signed(db, key: str | None) -> str | None:
    if not key:
        return None
    try:
        signed = db.storage.from_(error_reports.BUCKET).create_signed_url(key, SIGNED_URL_SECONDS)
        return signed.get("signedURL") or signed.get("signed_url") or signed.get("signedUrl")
    except Exception as exc:
        logger.warning("support errors: signing %s failed: %s", key, exc)
        return None


@router.get("/reports/{report_id}")
def get_report(report_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_superadmin(user)
    rid = _uuid_or_none(report_id)
    db = get_admin_client()
    report = _first(db.table("error_reports").select("*").eq("id", rid).execute().data) if rid else {}
    if not report:
        raise HTTPException(status_code=404, detail="הדיווח לא נמצא")
    group = _first(db.table("error_groups").select("id, title, status, count, first_seen, last_seen, support_note")
                   .eq("id", report["group_id"]).execute().data)
    users, orgs = _names(db, {report["user_id"]} if report.get("user_id") else set(),
                         {report["org_id"]} if report.get("org_id") else set())
    school = {}
    try:
        if report.get("school_id"):
            school = _first(db.table("schools").select("id, name, symbol").eq("id", report["school_id"]).execute().data)
    except Exception:
        pass
    check = (report.get("context") or {}).get("check") or {}
    check_files = [{"name": n, "url": _signed(db, k)} for n, k in zip(check.get("files") or [], check.get("stored_keys") or [])]
    files = [{"name": f.get("name"), "size": f.get("size"), "mime": f.get("mime"), "url": _signed(db, f.get("key"))}
             for f in report.get("user_files") or []]
    return {
        "report": {**report, "screenshot_url": _signed(db, report.get("screenshot_key")), "user_files": files,
                   "check_files": check_files},
        "group": group,
        "user": users.get(report.get("user_id")) or {},
        "org": {"id": report.get("org_id"), "name": orgs.get(report.get("org_id"))},
        "school": school,
    }


class GroupPatchIn(BaseModel):
    status: str | None = None
    support_note: str | None = None


@router.patch("/groups/{group_id}")
def patch_group(group_id: str, body: GroupPatchIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_superadmin(user)
    gid = _uuid_or_none(group_id)
    db = get_admin_client()
    group = _first(db.table("error_groups").select("id, status, title").eq("id", gid).execute().data) if gid else {}
    if not group:
        raise HTTPException(status_code=404, detail="התקלה לא נמצאה")
    patch = {}
    if body.support_note is not None:
        patch["support_note"] = body.support_note.strip()[:5000] or None
    if body.status is not None:
        if body.status not in STATUSES:
            raise HTTPException(status_code=400, detail="סטטוס לא תקין")
        patch["status"] = body.status
        if body.status == "resolved":
            patch.update({"resolved_at": datetime.now(timezone.utc).isoformat(), "resolved_by": user["id"]})
        else:
            patch.update({"resolved_at": None, "resolved_by": None})
    if patch:
        db.table("error_groups").update(patch).eq("id", gid).execute()
    notified = 0
    if body.status == "resolved" and group.get("status") != "resolved":
        notified = _notify_resolved(db, gid)
    return {"ok": True, "notified": notified}


def _notify_resolved(db, group_id: str) -> int:
    """Tells every user who SAW this error in the last 14 days that it was handled."""
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
        rows = (db.table("error_reports").select("user_id, created_at").eq("group_id", group_id)
                .eq("user_visible", True).gte("created_at", since).order("created_at").execute().data or [])
        first_seen = {}
        for r in rows:
            if r.get("user_id"):
                first_seen.setdefault(r["user_id"], r["created_at"])
        if not first_seen:
            return 0
        db.table("notifications").insert([{
            "recipient_id": uid, "type": "error_resolved",
            "data": {"title": f"התקלה שנתקלת בה ב-{error_reports._fmt_time(at)[:5]} טופלה — תודה על הסבלנות"},
        } for uid, at in first_seen.items()]).execute()
        return len(first_seen)
    except Exception as exc:
        logger.warning("support errors: resolved notifications failed (non-fatal): %s", exc)
        return 0
