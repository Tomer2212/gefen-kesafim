import asyncio
import logging
import os
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
import error_reports
import round_membership
import school_activity
import support_mode
from auth import verify_support_request
from routers.advisor_finder_router import router as advisor_finder_router
from routers.agent_router import router as agent_router
from routers.analyze_router import router as analyze_router
from routers.attendance_router import router as attendance_router
from routers.calendar_router import router as calendar_router
from routers.chatbot_router import router as chatbot_router
from routers.clients_router import router as clients_router
from routers.contact_router import router as contact_router
from routers.directory_router import router as directory_router
from routers.note_emails_router import router as note_emails_router
from routers.meeting_booking_router import router as meeting_booking_router
from routers.meeting_summary_router import router as meeting_summary_router
from routers.meeting_upload_router import router as meeting_upload_router
from routers.check_file_requests_router import router as check_file_requests_router
from routers.org_settings_router import router as org_settings_router
from routers.performance_router import router as performance_router
from routers.person_tasks_router import router as person_tasks_router
from routers.personal_router import router as personal_router
from routers.round_setup_router import router as round_setup_router
from routers.rounds_router import router as rounds_router
from routers.schools_router import router as schools_router
from routers.sessions_router import router as sessions_router
from routers.signup_router import router as signup_router
from routers.support_errors_router import router as support_errors_router
from routers.platform_usage_router import router as platform_usage_router
from routers.tasks_router import router as tasks_router
from routers.calls_router import router as calls_router
from routers.training_videos_router import router as training_videos_router

_log_level = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, _log_level, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

_log = logging.getLogger(__name__)
app = FastAPI(title="Gefen Reconciliation API")
support_mode.install_outward_guards()


def _cleanup_old_storage_files() -> None:
    """Delete Supabase Storage files for check_logs older than 24 months."""
    try:
        from supabase_client import get_admin_client
        db = get_admin_client()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=730)).isoformat()
        old_logs = (
            db.table("check_logs")
            .select("id, summary")
            .lt("run_at", cutoff)
            .execute()
            .data or []
        )
        deleted_count = 0
        for log in old_logs:
            paths = (log.get("summary") or {}).get("stored_file_paths") or []
            if not paths:
                continue
            try:
                keys = [sp["path"] if isinstance(sp, dict) else sp for sp in paths]
                db.storage.from_("check-files").remove(keys)
                summary = dict(log.get("summary") or {})
                summary.pop("stored_file_paths", None)
                db.table("check_logs").update({"summary": summary}).eq("id", log["id"]).execute()
                deleted_count += 1
            except Exception:
                pass
        if deleted_count:
            _log.info("Storage cleanup: removed files for %d old check logs", deleted_count)
    except Exception as exc:
        _log.warning("Storage cleanup failed: %s", exc)


def _cleanup_old_run_states() -> None:
    """Delete run_states rows (and their Excel files in Storage) older than 24 months."""
    try:
        from supabase_client import get_admin_client
        db = get_admin_client()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=730)).isoformat()
        old_runs = (
            db.table("run_states")
            .select("id")
            .lt("created_at", cutoff)
            .execute()
            .data or []
        )
        if not old_runs:
            return
        excel_keys = [f"excel/{r['id']}/hashvaa-gefen-ksafim.xlsx" for r in old_runs]
        try:
            db.storage.from_("check-files").remove(excel_keys)
        except Exception:
            pass
        ids = [r["id"] for r in old_runs]
        for i in range(0, len(ids), 100):
            db.table("run_states").delete().in_("id", ids[i:i+100]).execute()
        _log.info("run_states cleanup: removed %d old entries", len(old_runs))
    except Exception as exc:
        _log.warning("run_states cleanup failed: %s", exc)


@app.on_event("startup")
def _warmup():
    """Pre-fetch JWKS key on startup so the first user request doesn't fail."""
    try:
        from auth import _get_public_key
        _get_public_key()
    except Exception as exc:
        _log.warning("JWKS warmup failed: %s — will retry on first request", exc)

@app.middleware("http")
async def _support_mode(request: Request, call_next):
    """Superadmin support mode (support_mode.py): a request with X-Support-Org runs as the owner
    of that org — only after the caller is verified as a superadmin from their token + DB profile.
    Registered before CORSMiddleware so CORS stays outside it (a refusal still carries CORS headers)."""
    org_id = request.headers.get(support_mode.HEADER)
    if not org_id or request.method == "OPTIONS":
        return await call_next(request)
    user_id = await run_in_threadpool(verify_support_request, request.headers.get("authorization"), org_id)
    if not user_id:
        return JSONResponse(status_code=403, content={"detail": "אין הרשאה"})
    confirmed = support_mode.parse_confirmed(request.headers.get(support_mode.CONFIRM_HEADER))
    missing = support_mode.route_categories(request.method, request.url.path) - confirmed
    if missing:
        # Asked BEFORE anything runs — the browser shows the question and re-sends with the answer.
        return JSONResponse(status_code=409, content={"detail": {
            "code": "support_confirm_send", "categories": sorted(missing),
            "message": "הפעולה הזו עשויה לשלוח משהו אמיתי מחוץ למערכת — נדרש אישור",
        }})
    visit_id = support_mode.valid_visit_id(request.headers.get(support_mode.VISIT_HEADER))
    token = support_mode.begin(user_id, org_id, view=request.method in ("GET", "HEAD"),
                               confirmed=confirmed, visit_id=visit_id)
    ctx = support_mode.current()
    try:
        response = await call_next(request)
    finally:
        support_mode.end(token)
    # Only a request that really changed the org's data is an "action" — not a device
    # registration, a preview or an export. Writes made later by its background work (a check
    # saved by _process) are added to the same row by note_write. The log never holds up the answer.
    if support_mode.finish_request(ctx, request.method, request.url.path, response.status_code):
        asyncio.get_running_loop().run_in_executor(None, support_mode.flush_action, ctx)
    return response


_allowed = os.getenv("ALLOWED_ORIGINS", "http://localhost:5173")
_origins = [o.strip() for o in _allowed.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-Id"],
)


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    """Passive defense-in-depth headers — none of these block/alter any response body,
    so they carry zero functional risk. CSP is intentionally NOT set here: this service
    is a JSON API, not an HTML-serving frontend, so CSP belongs on whatever actually
    serves the React app (see CLAUDE.md)."""
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return response


@app.middleware("http")
async def _request_id(request: Request, call_next):
    """Every request gets an id (X-Request-Id), so a crash recorded here and the browser's report
    of the same failure become one error report (error_reports.py)."""
    request_id = uuid.uuid4().hex[:16]
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-Id"] = request_id
    return response


def _record_server_crash(request: Request, exc: Exception) -> str | None:
    """Stores the crash for support (emailed after the browser had a chance to add its side)."""
    state = getattr(request, "state", None)
    caller = getattr(state, "error_user", None) or {}
    request_id = getattr(state, "request_id", None)
    return error_reports.record_and_schedule({
        "source": "server", "kind": "server_exception",
        "correlation_key": f"req:{request_id}" if request_id else None,
        "user_id": caller.get("id"), "org_id": caller.get("org_id"),
        "message": f"{type(exc).__name__}: {exc}",
        "server_traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
        "http": {"method": request.method, "path": request.url.path,
                 "query": str(request.url.query or "")[:500], "request_id": request_id},
        "context": {"surface": request.headers.get("x-client-surface")},
    }, wait_for_browser=bool(request.headers.get("origin")))


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    _log.error(
        "Unhandled exception on %s %s: %s",
        request.method, request.url.path, exc,
        exc_info=True,
    )
    try:
        await run_in_threadpool(_record_server_crash, request, exc)
    except Exception as rec_exc:
        _log.warning("error report for crash failed (non-fatal): %s", rec_exc)
    request_id = getattr(request.state, "request_id", None)
    # This handler runs in Starlette's ServerErrorMiddleware, which sits OUTSIDE
    # CORSMiddleware — so its response would otherwise carry no CORS headers and
    # the browser would surface it as a network error ("failed to fetch") rather
    # than a readable 503. Re-add the CORS headers here for allowed origins.
    origin = request.headers.get("origin")
    headers = {}
    if origin and origin in _origins:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
        headers["Vary"] = "Origin"
    # Same bypass as the CORS headers above — this handler sits outside the
    # @app.middleware("http") stack, so _security_headers never runs for it.
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "DENY"
    headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    if request_id:
        headers["X-Request-Id"] = request_id
        headers["Access-Control-Expose-Headers"] = "X-Request-Id"
    return JSONResponse(
        status_code=503,
        content={"detail": "שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות", "request_id": request_id},
        headers=headers,
    )


app.include_router(agent_router, prefix="/agent")
app.include_router(analyze_router, prefix="/analyze")
app.include_router(attendance_router, prefix="/attendance")
app.include_router(calendar_router, prefix="/calendar")
app.include_router(chatbot_router, prefix="/chatbot")
app.include_router(clients_router, prefix="/clients")
app.include_router(contact_router, prefix="/contact")
app.include_router(directory_router, prefix="/directory")
app.include_router(meeting_booking_router)
app.include_router(meeting_summary_router)
app.include_router(meeting_upload_router)
app.include_router(check_file_requests_router)
app.include_router(org_settings_router, prefix="/org-settings")
app.include_router(performance_router, prefix="/performance")
app.include_router(person_tasks_router, prefix="/person-tasks")
app.include_router(personal_router, prefix="/personal",  # the superadmin's own area — not inside another org
                   dependencies=[Depends(support_mode.refuse_in_support_mode)])
app.include_router(round_setup_router, prefix="/rounds")
app.include_router(rounds_router, prefix="/rounds")
# A school whose details no longer answer its round's filter leaves the round (round_membership.py).
school_activity.change_listeners.append(round_membership.on_school_changed)
app.include_router(note_emails_router, prefix="/schools",
                   dependencies=[Depends(support_mode.refuse_in_support_mode)])
app.include_router(schools_router, prefix="/schools")
app.include_router(advisor_finder_router, prefix="/schools")
app.include_router(sessions_router, prefix="/sessions")
app.include_router(signup_router, prefix="/signup")
app.include_router(support_errors_router, prefix="/support-errors")
app.include_router(platform_usage_router, prefix="/platform")
app.include_router(tasks_router, prefix="/tasks")
app.include_router(calls_router, prefix="/calls")
app.include_router(training_videos_router, prefix="/training-videos")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/maintenance/daily-cleanup")
def daily_cleanup(request: Request):
    """Cron (.github/workflows/daily-cleanup.yml). These used to run on startup — in all 8
    workers at once on every deploy, blocking each worker's event loop while live traffic was
    switching over to it. Nothing about them needs to happen at deploy time."""
    secret = os.getenv("CRON_SECRET", "")
    if not secret or request.headers.get("X-Cron-Secret") != secret:
        return JSONResponse(status_code=401, content={"detail": "unauthorized"})
    _cleanup_old_storage_files()
    _cleanup_old_run_states()
    try:
        import note_emails
        from supabase_client import get_admin_client
        note_emails.cleanup_stale_drafts(get_admin_client())
    except Exception as exc:
        _log.warning("daily cleanup: note email drafts failed (non-fatal): %s", exc)
    error_reports.cleanup_old()
    return {"status": "ok"}
