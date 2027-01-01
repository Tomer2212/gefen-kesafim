import hashlib
import logging
import os
import re
import shutil
import tempfile
import time
import traceback
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from pydantic import BaseModel

logger = logging.getLogger(__name__)

import openpyxl
import pandas as pd
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from starlette.concurrency import run_in_threadpool
from fastapi.responses import Response

from academic_years import (
    DEFAULT_ACADEMIC_YEAR,
    get_academic_year_for_calendar_year,
    get_academic_year_for_date,
    get_academic_year_date_range,
    resolve_requested_upload_years,
)
from auth import get_current_user
from supabase_client import get_admin_client, reset_admin_client
from logic.excel_exporter import export
from logic.pdf_exporter import export_pdf
from logic.file_identifier import identify_file
from plan_roster import extract_plan_roster
import admin_access
import gefen_accounts
from logic.gefen_processor import _extract_supplier_number, load_gefen, normalize_amount
from logic.kesafim_processor import load_kesafim, _read_rows as _read_kesafim_rows
from logic.payscool_processor import canonical_payscool_invoice, load_payscool
from logic.schoolcash_processor import load_schoolcash
from logic.reconciler import BEINAYIM_ONLY, TIKKON_ONLY, reconcile, _lists_for_year
from logic.tikhnun_processor import load_tikhnun, cross_reference_doch, build_tikhnun_result
from logic.tikhnun_exporter import export_tikhnun_excel, export_tikhnun_pdf
from kvua_plans import attach_kvua_plans

router = APIRouter()

_INTERNAL_KEYS = {"_school_ctx", "_rerun", "_updated_at"}

# Shared cap for every uploaded-file read site in this router (initial /upload,
# /add-file/{log_id}, /detect-file-year). 50MB is well above any legitimate
# Gefen/finance/tikhnun workbook.
MAX_UPLOAD_SIZE_BYTES = 50 * 1024 * 1024

CRON_SECRET = os.getenv("CRON_SECRET", "")


_PRESERVED_RUN_KEYS = ("_school_ctx", "_rerun")


def _update_run(run_id: str, run_data: dict) -> None:
    """Upsert run state to Supabase run_states. Non-fatal on failure.

    REPLACES the entire `result` column with `run_data` — it does not merge. `_process()`
    calls this ~15 times across its success/error/exception branches (status updates,
    error_code branches, the catch-all exception handler at the bottom), and only a few
    of those calls explicitly include `_school_ctx`. Since _require_run_access reads
    school_id from `_school_ctx` to run its org-ownership check, any call site that
    "forgets" to include it — e.g. the generic `except Exception` handler, which fires on
    ANY processing failure unrelated to this at all — silently wipes it, and the very next
    poll to /analyze/result 404s with a misleading "Run not found" instead of surfacing
    the real (possibly error-status, still legitimately owned) result. Preserving the
    existing `_school_ctx` by default here — unless a call explicitly passes its own —
    fixes every call site at once instead of requiring each of the ~15 to remember it.
    `_rerun` (what POST /rerun needs to start the run again) is preserved the same way.

    Every write stamps `updated_at`, which is how a run killed mid-work (a deploy restarting
    the worker) is told apart from one still running — see _interrupt_if_stale."""
    try:
        db = get_admin_client()
        run_data = {k: v for k, v in run_data.items() if k != "_updated_at"}
        missing = [k for k in _PRESERVED_RUN_KEYS if k not in run_data]
        if missing:
            prior = _get_run(run_id) or {}
            run_data = {**run_data, **{k: prior[k] for k in missing if prior.get(k)}}
        db.table("run_states").upsert(
            {"id": run_id, "status": run_data.get("status", "processing"), "result": run_data,
             "updated_at": datetime.now(timezone.utc).isoformat()},
            on_conflict="id",
        ).execute()
    except Exception as exc:
        logger.warning("run_states upsert failed for %s: %s", run_id, exc)


def _get_run(run_id: str) -> dict | None:
    """Fetch fresh run state from Supabase run_states. Returns None if genuinely not found.

    Follows this project's standard 2-attempt retry pattern (get_admin_client() fetched
    fresh inside the try, reset+retry once on failure) — unlike the rest of this file's
    endpoints, this used to be a single bare try/except that silently swallowed ANY
    exception (a transient Supabase/httpx hiccup, same class of issue documented
    elsewhere in this codebase under load) and returned None either way, which a caller
    can't distinguish from "run genuinely doesn't exist" — surfacing as a misleading,
    non-retryable 404 "Run not found" to the frontend mid-poll instead of a transient
    503 the UI could sensibly retry. Also avoids .single() (raises on 0 rows instead of
    returning cleanly), for the same reason fixed elsewhere in this audit."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = db.table("run_states").select("result, status, updated_at").eq("id", run_id).execute().data
            if not rows:
                return None
            result = rows[0].get("result") or {}
            result["status"] = rows[0]["status"]
            result["_updated_at"] = rows[0].get("updated_at")
            return result
        except Exception as exc:
            if attempt == 0:
                logger.warning("_get_run attempt 1 failed for run %s, retrying: %s", run_id, exc)
                reset_admin_client()
                time.sleep(0.2)
            else:
                logger.error("_get_run failed after 2 attempts for run %s: %s", run_id, exc, exc_info=True)
    return None


def _check_school_access(db, user: dict, school_id: str | None) -> None:
    """Ownership gate for every tenant-scoped resource in this router (run_id,
    log_id, meeting_id — all of which ultimately belong to a school). The
    backend talks to Supabase with the service_role key, which bypasses RLS
    entirely, so this check is the ONLY thing standing between an authenticated
    user and another org's data. Mirrors the org + advisor-restriction check in
    schools_router.get_school. Does no caching / in-memory state — every call
    re-reads Supabase, consistent with this file's "No In-Memory Run State" rule.
    Raises 404 (not 403) on an org mismatch so a caller can't distinguish
    "doesn't exist" from "exists in another org" by guessing UUIDs."""
    if not school_id:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
    school_res = (
        db.table("schools")
        .select("id, org_id, restrict_access_to")
        .eq("id", school_id)
        .execute()
    )
    if not school_res.data:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
    school = school_res.data[0]
    if school.get("org_id") != user.get("org_id"):
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")

    if user.get("role") not in ("owner", "manager"):
        restrict = school.get("restrict_access_to")
        # "הרשאות ניהול" → פגישות / משימות open every school's card, checks tab included.
        if restrict is not None and user.get("id") not in (restrict or []) and not admin_access.opens_every_school_card(db, user):
            assigned = (
                db.table("advisor_schools")
                .select("school_id")
                .eq("advisor_id", user["id"])
                .eq("school_id", school_id)
                .execute()
            )
            if not assigned.data:
                raise HTTPException(status_code=403, detail="אין הרשאה לגשת למשאב זה")


def _require_run_access(run_id: str, user: dict) -> dict:
    """Fetch a run and verify the caller's org (+ advisor restriction) may access
    it, via the school_id stashed in run["_school_ctx"] by _process(). Raises
    404 if the run doesn't exist or the caller has no access to its school."""
    run = _get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    school_id = (run.get("_school_ctx") or {}).get("school_id")
    _check_school_access(get_admin_client(), user, school_id)
    return run


def _strip_for_response(run: dict) -> dict:
    """Remove internal keys before sending to frontend."""
    result = {k: v for k, v in run.items() if k not in _INTERNAL_KEYS}
    for key in ("tikhnun", "tikhnun_tikkon", "tikhnun_beinayim"):
        if result.get(key) and isinstance(result[key], dict) and "_zihuy_ctx" in result[key]:
            result[key] = {k: v for k, v in result[key].items() if k != "_zihuy_ctx"}
    return result

# A run whose state hasn't been written for this long is not running any more: _process()
# takes seconds to a few tens of seconds, so this only happens when the worker running it was
# killed (a deploy restarting the backend) and left the row at "processing"/"saving" for good.
RUN_STALE_AFTER_SECONDS = 10 * 60
_RUNNING_STATUSES = ("processing", "saving")


def _run_is_stale(run: dict) -> bool:
    if run.get("status") not in _RUNNING_STATUSES:
        return False
    raw = run.get("_updated_at")
    if not raw:
        return False
    try:
        updated = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return False
    return (datetime.now(timezone.utc) - updated).total_seconds() > RUN_STALE_AFTER_SECONDS


def _interrupt_if_stale(run_id: str, run: dict) -> tuple[dict, bool]:
    """Settles a run left "processing"/"saving" by a killed worker. One that already saved its
    check (saved_log_id) is just marked "done"; otherwise it becomes "interrupted", which the UI
    offers to re-run (POST /rerun). The status flip is conditional on the row still being in a
    running status, so of two concurrent callers (a poll and the sweep) only one wins — the
    returned bool says whether this call did."""
    if not _run_is_stale(run):
        return run, False
    new_status = "done" if run.get("saved_log_id") else "interrupted"
    try:
        db = get_admin_client()
        claimed = (
            db.table("run_states")
            .update({"status": new_status, "updated_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", run_id)
            .in_("status", list(_RUNNING_STATUSES))
            .execute()
            .data
        )
    except Exception as exc:
        logger.warning("could not settle stale run %s (non-fatal): %s", run_id, exc)
        return run, False
    if claimed:
        logger.warning("run %s stalled at %s since %s — marked %s", run_id, run.get("status"), run.get("_updated_at"), new_status)
        if new_status == "interrupted":
            try:
                import error_reports
                error_reports.report_check_failure(run_id, run, kind="check_interrupted")
            except Exception as exc:
                logger.warning("interrupted run report failed for %s (non-fatal): %s", run_id, exc)
    return {**run, "status": new_status}, bool(claimed)


# Unified JSON column names — same for both finance types and gefen side
_DISPLAY_COLS = ["קוד דיווח", "שם ספק", "מספר אסמכתה", "תאריך", "סכום", "תיאור"]

# Column maps: list of (source_col, display_col, transform_fn | None)
_PAYSCOOL_COL_MAP = [
    ("קוד דיווח",      "קוד דיווח",   None),
    ("שם ספק",         "שם ספק",       None),
    ("מספר חשבונית",   "מספר אסמכתה", normalize_amount),
    ("תאריך חשבונית",  "תאריך",        _norm_date := None),  # assigned below
    ('סה"כ לסעיף',     "סכום",         None),
    ("תיאור",           "תיאור",        None),
]

_SCHOOLCASH_COL_MAP = [
    ("קוד דיווח",              "קוד דיווח",   None),
    ("שם ספק",                 "שם ספק",       None),
    ("מספר חשבונית",           "מספר אסמכתה", normalize_amount),
    ("תאריך חשבונית",          "תאריך",        None),  # patched below
    ("סכום",                   "סכום",         None),  # patched below
    ("תאור שורה בחשבונית",    "תיאור",        None),
]

_KESAFIM_COL_MAP = [
    ("קוד דיווח",      "קוד דיווח",   None),
    ("שם ספק",         "שם ספק",       None),
    ("מספר חשבונית",   "מספר אסמכתה", None),
    ("תאריך חשבונית",  "תאריך",        None),  # patched below
    ("סכום",            "סכום",         None),
    ("תיאור",           "תיאור",        None),
]

_GEFEN_COL_MAP = [
    ("report_code",    "קוד דיווח",   None),
    ("קוד ושם ספק",    "שם ספק",       None),
    ("מספר חשבונית",   "מספר אסמכתה", normalize_amount),
    ("תאריך חשבונית",  "תאריך",        None),  # patched below
    ("סכום פריט",      "סכום",         normalize_amount),
    ("מהות ההוצאה",    "תיאור",        None),
]

# Same as _GEFEN_COL_MAP but last column is "סיבת הדחייה" (extracted from col M)
_GEFEN_REJECTED_COL_MAP = [
    ("report_code",    "קוד דיווח",     None),
    ("קוד ושם ספק",    "שם ספק",         None),
    ("מספר חשבונית",   "מספר אסמכתה",  normalize_amount),
    ("תאריך חשבונית",  "תאריך",          None),  # patched below
    ("סכום פריט",      "סכום",           None),   # patched below
    ("סיבת הדחייה",   "סיבת הדחייה",   None),
]

# Columns to strip before writing Excel (internal/computed)
_STRIP_COLS = {"ichud", "supplier_number", "amount", "report_code"}

# Known data columns in a "דיווח ביצוע" sheet (used for no-PDF completeness check)
_GEFEN_DATA_COLS = [
    "מספר חשבונית", "תאריך חשבונית", "קוד ושם ספק",
    "מהות ההוצאה", "מספר פריט בחשבונית", "כמות",
    "תיאור פריט", "סכום פריט",
]
# Status/PDF column names as they appear in the gefen sheet
_GEFEN_STATUS_COL = "סטטוס חשבונית"
_GEFEN_PDF_COL    = "האם קיים קובץ"

# Hebrew display names for kesafim2000 English column names
_KESAFIM_RENAME = {
    "report_code":    "קוד דיווח",
    "supplier":       "ספק",
    "supplier_name":  "שם ספק",
    "invoice_date":   "תאריך חשבונית",
    "invoice_number": "מספר חשבונית",
    "voucher":        "שובר",
    "item_number":    "מספר פריט",
    "item_name":      "שם פריט",
    "description":    "תיאור",
    "amount_raw":     "סכום",
    "total":          'סה"כ',
    "status":         "סטטוס",
}


# ---------------------------------------------------------------------------
# Value normalizers
# ---------------------------------------------------------------------------

def _normalize_date(val: str) -> str:
    """Normalize any date format to DD/MM/YYYY."""
    s = str(val).strip()
    if not s or s == "nan":
        return ""
    # DD/MM/YYYY — already correct
    if re.match(r"^\d{1,2}/\d{1,2}/\d{4}$", s):
        d, m, y = s.split("/")
        return f"{int(d):02d}/{int(m):02d}/{y}"
    # DD-MM-YYYY
    if re.match(r"^\d{1,2}-\d{1,2}-\d{4}$", s):
        d, m, y = s.split("-")
        return f"{int(d):02d}/{int(m):02d}/{y}"
    # DD.MM.YY or DD.MM.YYYY
    if re.match(r"^\d{1,2}\.\d{1,2}\.\d{2,4}$", s):
        parts = s.split(".")
        d, m, y = parts[0], parts[1], parts[2]
        if len(y) == 2:
            y = "20" + y
        return f"{int(d):02d}/{int(m):02d}/{y}"
    # YYYY-MM-DD ... (ISO or pandas Timestamp with time component)
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        y, m, d = s[:10].split("-")
        return f"{int(d):02d}/{int(m):02d}/{y}"
    return s


def _format_display_amount(val: str) -> str:
    """Format a numeric string with thousands comma separator for display (e.g. 2500 → 2,500)."""
    s = str(val).strip().replace(",", "")
    if not s or s == "nan":
        return ""
    try:
        f = float(s)
        if f == int(f):
            return f"{int(f):,}"
        return f"{f:,.2f}".rstrip("0").rstrip(".")
    except ValueError:
        return val


# Patch date normalizer and amount formatter into all maps
_PAYSCOOL_COL_MAP[3]    = ("תאריך חשבונית", "תאריך", _normalize_date)
_PAYSCOOL_COL_MAP[4]    = ('סה"כ לסעיף',    "סכום",   _format_display_amount)
_SCHOOLCASH_COL_MAP[3]  = ("תאריך חשבונית", "תאריך", _normalize_date)
_SCHOOLCASH_COL_MAP[4]  = ("סכום",          "סכום",   _format_display_amount)
_KESAFIM_COL_MAP[3]     = ("תאריך חשבונית", "תאריך", _normalize_date)
_GEFEN_COL_MAP[3]       = ("תאריך חשבונית", "תאריך", _normalize_date)
_GEFEN_COL_MAP[4]       = ("סכום פריט",     "סכום",   _format_display_amount)
_GEFEN_REJECTED_COL_MAP[3] = ("תאריך חשבונית", "תאריך", _normalize_date)
_GEFEN_REJECTED_COL_MAP[4] = ("סכום פריט",     "סכום",   _format_display_amount)


def _sum_display_amounts(rows: list) -> float:
    """Sum the 'סכום' field from a list of display-record dicts."""
    total = 0.0
    for row in (rows or []):
        try:
            total += float(str(row.get("סכום", "0")).replace(",", "").strip() or 0)
        except (ValueError, TypeError):
            pass
    return total


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/upload")
async def upload(
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    # Required — every legitimate caller (SchoolPage.jsx's startCheck/startUpdateCheck) is
    # always school-scoped. check_logs.school_id is NOT NULL in the DB, so an anonymous
    # upload could never be saved anyway; it used to fail silently deep inside
    # _save_check_log instead of being rejected up front here.
    school_id: str = Form(...),
    gefen_account_id: str | None = Form(None),
    update_log_id: str | None = Form(None),
    academic_year: str | None = Form(None),
    # Comma-separated file_role values the user explicitly confirmed in the
    # file-issues modal (e.g. "gefen,kesafim2000") — lets a "warn"-severity entry
    # (see _entry_severity) be re-submitted with its ORIGINAL file and actually run,
    # instead of re-triggering the identical classification and looping forever.
    acknowledged_file_roles: str | None = Form(None),
    user: dict = Depends(get_current_user),
):
    run_id = str(uuid.uuid4())
    run_dir = Path(tempfile.mkdtemp(prefix=f"gefen_{run_id}_"))

    saved: list[Path] = []
    for i, uf in enumerate(files):
        # Each file gets its own numbered subdirectory (not a flat run_dir) so that two
        # uploaded files sharing an identical original filename never silently overwrite
        # one another on disk — Path.name still returns the original filename downstream.
        # .name strips any directory components from the client-supplied filename so a
        # crafted "../../etc" style name can't escape run_dir.
        safe_name = Path(uf.filename or "upload").name
        dest = run_dir / str(i) / safe_name
        dest.parent.mkdir(parents=True, exist_ok=True)
        content = await uf.read()
        if len(content) > MAX_UPLOAD_SIZE_BYTES:
            shutil.rmtree(run_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail="הקובץ חדש מהמותר (מקסימום 50MB)")
        dest.write_bytes(content)
        saved.append(dest)

    acknowledged_roles = {r.strip() for r in (acknowledged_file_roles or "").split(",") if r.strip()}
    # Stored before the background task starts (not inside it), so a run killed mid-work by a
    # deploy still has its files and can be re-run — see POST /rerun.
    stored = await run_in_threadpool(_upload_files_to_storage, saved, run_id)
    # Write school_id into _school_ctx immediately (not just once _process() gets to it
    # in the background task) so a poll to /analyze/result (or any other run_id-scoped
    # endpoint) that lands before _process's first update can't 404 out of its own
    # ownership check — see _require_run_access.
    _update_run(run_id, {
        "status": "processing",
        "_school_ctx": {"school_id": school_id, "user_id": user["id"]},
        "stored_file_paths": stored or None,
        "_rerun": _upload_rerun_args(len(saved), gefen_account_id, update_log_id, academic_year, acknowledged_roles),
    })
    background_tasks.add_task(_process, run_id, saved, run_dir, user["id"], school_id, gefen_account_id, update_log_id, academic_year, acknowledged_roles, stored_file_paths=stored)
    return {"run_id": run_id}


@router.post("/detect-file-year")
async def detect_file_year(
    file: UploadFile = File(...),
    file_role: str = Form(...),
    expected_year: str | None = Form(None),
    _user: dict = Depends(get_current_user),
):
    """Lightweight, single-file academic-year (and, for gefen/tikhnun, division)
    detection — no check is run and nothing is saved. Used by the unified file-issues
    modal's "החלף קובץ" action to preview a replacement file's detected year/division
    before the user commits to re-running the check."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="gefen_detect_"))
    eff_year = expected_year or DEFAULT_ACADEMIC_YEAR
    try:
        dest = tmp_dir / Path(file.filename or "upload").name
        content = await file.read()
        if len(content) > MAX_UPLOAD_SIZE_BYTES:
            raise HTTPException(status_code=400, detail="הקובץ חדש מהמותר (מקסימום 50MB)")
        dest.write_bytes(content)
        if file_role == "tikhnun":
            found_years = _read_tikhnun_school_years(dest)
            mapped_years = {get_academic_year_for_calendar_year(y) for y in found_years}
            mapped_years.discard(None)
            detected_division = _detect_tikhnun_division(dest, eff_year)
            if not mapped_years:
                entry = {"status": "unrecognized", "detected_academic_year": None}
                return {**entry, "detected_division": detected_division, "severity": _entry_severity(entry, eff_year)}
            entry = {"status": "recognized", "detected_academic_year": sorted(mapped_years)[0]}
            return {**entry, "detected_division": detected_division, "severity": _entry_severity(entry, eff_year)}
        if file_role == "gefen":
            dates = _read_gefen_invoice_dates([dest])
            result = _classify_file_year(dates)
            try:
                detected_division = _detect_gefen_division(load_gefen(str(dest))[0], eff_year)
            except Exception as exc:
                logger.warning("detect_file_year: gefen division detection failed for %s: %s", dest, exc)
                detected_division = None
            severity = _entry_severity(result, eff_year)
            if result["status"] == "recognized":
                return {"status": "recognized", "detected_academic_year": result["academic_year"], "detected_division": detected_division, "severity": severity}
            return {"status": result["status"], "detected_academic_year": None, "detected_division": detected_division, "severity": severity}
        if file_role in ("kesafim2000", "payscool", "schoolcash"):
            if file_role == "kesafim2000" and _kesafim_is_unreadable_binary(dest):
                return {"status": "unreadable_raw_file", "detected_academic_year": None, "severity": "block"}
            if not _finance_budget_scoped([dest], file_role):
                return {"status": "unscoped_budget", "detected_academic_year": None, "severity": "block"}
            dates = _read_finance_invoice_dates([dest], file_role)
            result = _classify_file_year(dates)
            severity = _entry_severity(result, eff_year)
            if result["status"] == "recognized":
                return {"status": "recognized", "detected_academic_year": result["academic_year"], "severity": severity}
            return {"status": result["status"], "detected_academic_year": None, "severity": severity}
        raise HTTPException(status_code=400, detail="file_role לא מוכר")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@router.post("/add-file/{log_id}")
async def add_file_to_check(
    log_id: str,
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    acknowledged_file_roles: str | None = Form(None),
    user: dict = Depends(get_current_user),
):
    """Re-run a check with original stored files + new uploaded file(s)."""
    db = get_admin_client()
    # NOT .single() — that raises PGRST116 on zero matches (e.g. a nonexistent log_id,
    # which is the normal/expected case here, not an error), which would be misreported
    # as a 503 instead of the intended 404.
    log_rows = db.table("check_logs").select("*").eq("id", log_id).execute().data
    log = log_rows[0] if log_rows else None
    if not log:
        raise HTTPException(status_code=404, detail="הבדיקה לא נמצאה")
    _check_school_access(db, user, log.get("school_id"))

    stored_paths = (log.get("summary") or {}).get("stored_file_paths") or []
    if not stored_paths:
        raise HTTPException(status_code=400, detail="אין קבצים מקוריים שמורים לבדיקה זו")

    run_id = str(uuid.uuid4())
    run_dir = Path(tempfile.mkdtemp(prefix=f"gefen_{run_id}_"))
    all_paths: list[Path] = []

    # Shared counter across both loops below (restored originals + newly uploaded) — each
    # file gets its own numbered subdirectory so identical original filenames never
    # silently overwrite one another on disk. Path.name still returns the original name.
    file_idx = 0
    for sp in stored_paths:
        # New format: {"path": "run_id/file_00.xlsx", "name": "original_name.xlsx"}
        # Legacy format: plain string path (ASCII filenames only from before the dict format)
        if isinstance(sp, dict):
            storage_key = sp["path"]
            fname = Path(sp["name"]).name
        else:
            storage_key = sp
            fname = Path(sp).name
        dest = run_dir / str(file_idx) / fname
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            dest.write_bytes(db.storage.from_("check-files").download(storage_key))
            all_paths.append(dest)
        except Exception as exc:
            logger.error("add_file_to_check: failed to download original file %s (storage_key=%s): %s", fname, storage_key, exc, exc_info=True)
            raise HTTPException(status_code=500, detail=f"שגיאה בהורדת הקובץ המקורי: {fname}")
        file_idx += 1

    for uf in files:
        safe_name = Path(uf.filename or "upload").name
        dest = run_dir / str(file_idx) / safe_name
        dest.parent.mkdir(parents=True, exist_ok=True)
        content = await uf.read()
        if len(content) > MAX_UPLOAD_SIZE_BYTES:
            shutil.rmtree(run_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail="הקובץ חדש מהמותר (מקסימום 50MB)")
        dest.write_bytes(content)
        all_paths.append(dest)
        file_idx += 1

    acknowledged_roles = {r.strip() for r in (acknowledged_file_roles or "").split(",") if r.strip()}
    stored = await run_in_threadpool(_upload_files_to_storage, all_paths, run_id)
    _update_run(run_id, {
        "status": "processing",
        "_school_ctx": {"school_id": log["school_id"], "user_id": user["id"]},
        "stored_file_paths": stored or None,
        "_rerun": _upload_rerun_args(len(all_paths), log.get("gefen_account_id"), log_id, log.get("academic_year"), acknowledged_roles),
    })
    background_tasks.add_task(
        _process, run_id, all_paths, run_dir,
        user["id"], log["school_id"], log.get("gefen_account_id"), log_id, log.get("academic_year"),
        acknowledged_roles, stored_file_paths=stored,
    )
    return {"run_id": run_id}


@router.post("/meetings/{meeting_id}/run-check-from-uploads")
async def run_check_from_uploads(
    meeting_id: str,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
    academic_year: str | None = None,
):
    """Run the real reconciliation using files already uploaded via the
    meeting-upload portal (Phase 2) — no re-upload needed. Mirrors
    add_file_to_check's storage-download pattern exactly. A meeting can now request
    files for more than one academic year (requested_upload_years) — each year's files
    are a fully separate check, so `academic_year` picks which one to run (falls back to
    the meeting's own academic_year for pre-existing single-year meetings/callers)."""
    db = get_admin_client()
    meeting_res = db.table("meetings").select("id, school_id, meeting_date, academic_year, requested_upload_years").eq("id", meeting_id).execute()
    if not meeting_res.data:
        raise HTTPException(status_code=404, detail="הפגישה לא נמצאה")
    meeting = meeting_res.data[0]
    _check_school_access(db, user, meeting.get("school_id"))
    academic_year = academic_year or resolve_requested_upload_years(meeting)[0]
    return {"run_id": _start_meeting_check(db, meeting, academic_year, user["id"], background_tasks)}


def _start_meeting_check(db, meeting: dict, academic_year: str, user_id: str, background_tasks: BackgroundTasks, auto_retried: bool = False) -> str:
    """Starts a background check from a meeting's uploaded files and returns its run_id. The
    files live permanently in meeting_upload_files, so an interrupted run is simply started
    again from here (POST /rerun, or the sweep's one automatic retry — `auto_retried`)."""
    meeting_id = meeting["id"]
    files_res = db.table("meeting_upload_files").select("storage_key, original_filename, identified_type").eq("meeting_id", meeting_id).eq("academic_year", academic_year).execute()
    uploaded_files = files_res.data or []
    if not uploaded_files:
        raise HTTPException(status_code=400, detail="לא נמצאו קבצים שהועלו עבור פגישה זו ועבור שנת הלימודים המבוקשת")
    rerun = {"kind": "meeting", "meeting_id": meeting_id, "academic_year": academic_year,
             "user_id": user_id, "auto_retried": auto_retried}
    return _start_uploaded_files_check(db, meeting["school_id"], uploaded_files, academic_year, user_id, background_tasks, rerun)


@router.post("/check-file-requests/{batch_id}/run-check")
def run_check_from_file_request(batch_id: str, background_tasks: BackgroundTasks, user: dict = Depends(get_current_user)):
    """"הרץ בדיקה" for files a school uploaded through a check file request ("בקשת קבצים לבדיקה")."""
    db = get_admin_client()
    return {"run_id": _start_file_request_check(db, batch_id, user, background_tasks)}


def _start_file_request_check(db, batch_id: str, user: dict, background_tasks: BackgroundTasks, auto_retried: bool = False) -> str:
    batch = db.table("check_file_requests").select("school_id, academic_year").eq("batch_id", batch_id).limit(1).execute().data
    if not batch:
        raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
    _check_school_access(db, user, batch[0]["school_id"])
    academic_year = batch[0]["academic_year"]
    uploaded_files = (
        db.table("check_request_files").select("storage_key, original_filename, identified_type")
        .eq("batch_id", batch_id).eq("academic_year", academic_year).execute().data or []
    )
    if not uploaded_files:
        raise HTTPException(status_code=400, detail="עדיין לא הועלו קבצים בבקשה זו")
    rerun = {"kind": "file_request", "batch_id": batch_id, "academic_year": academic_year,
             "user_id": user["id"], "auto_retried": auto_retried}
    return _start_uploaded_files_check(db, batch[0]["school_id"], uploaded_files, academic_year, user["id"], background_tasks, rerun)


def _start_uploaded_files_check(db, school_id: str, uploaded_files: list[dict], academic_year: str, user_id: str,
                                background_tasks: BackgroundTasks, rerun: dict) -> str:
    """Starts a background check from files a school uploaded through a public link (a meeting's,
    or a check file request's) and returns its run_id."""
    # The portal used to accept unidentified files, and _classify_files() fails the whole run
    # on any such file — so one stray PDF would make the check impossible to ever run. They're
    # left out here and named in the completion popup.
    stored_files = [f for f in uploaded_files if f.get("identified_type") != "unknown"]
    skipped_files = [f.get("original_filename") for f in uploaded_files if f.get("identified_type") == "unknown"]
    if not stored_files:
        raise HTTPException(status_code=400, detail="לא נמצאו קבצים מזוהים מבין הקבצים שהועלו — יש לבקש מבית הספר את הקבצים המקוריים")

    run_id = str(uuid.uuid4())
    run_dir = Path(tempfile.mkdtemp(prefix=f"gefen_{run_id}_"))
    all_paths: list[Path] = []
    seen_contents: set[str] = set()
    for i, f in enumerate(stored_files):
        fname = Path(f.get("original_filename") or Path(f["storage_key"]).name).name
        # Numbered subdirectory, same reason as /upload: several reports are commonly named
        # the same (doch.xlsx), and a flat directory would silently keep only the last one.
        dest = run_dir / str(i) / fname
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            content = db.storage.from_("check-files").download(f["storage_key"])
            # Each recipient uploads through their own link, so two of them may send the very
            # same file; counted twice, two identical planning files can't pair into divisions.
            digest = hashlib.sha256(content).hexdigest()
            if digest in seen_contents:
                continue
            seen_contents.add(digest)
            dest.write_bytes(content)
            all_paths.append(dest)
        except Exception as exc:
            logger.error("run_check_from_uploads: failed to download %s (storage_key=%s): %s", fname, f["storage_key"], exc, exc_info=True)
            shutil.rmtree(run_dir, ignore_errors=True)
            raise HTTPException(status_code=500, detail="שגיאה בהורדת הקובץ")

    _update_run(run_id, {
        "status": "processing",
        "_school_ctx": {"school_id": school_id, "user_id": user_id},
        "_rerun": rerun,
    })
    background_tasks.add_task(
        _run_meeting_check_and_notify, run_id, all_paths, run_dir,
        user_id, school_id, academic_year, skipped_files,
    )
    return run_id


# The background meeting-upload check has no acknowledgment UI, and the portal already accepted
# these files knowingly (see meeting_upload_router._validate_uploaded_file) — a "warn" entry must
# not become a dead end here. "block" entries are unaffected by acknowledgment.
_MEETING_CHECK_ACKNOWLEDGED_ROLES = {"tikhnun", "gefen", "kesafim2000", "payscool", "schoolcash"}

_FILE_ISSUE_ROLE_LABELS = {
    "tikhnun": "קובץ התכנון",
    "gefen": "קובץ דיווח הביצוע",
    "kesafim2000": "קובץ כספים2000",
    "payscool": "קובץ פייסקול",
    "schoolcash": "קובץ סקולקאש",
}


def _file_issues_reason(run: dict) -> str:
    """Spells out a file_issues error for a surface with no file-issues modal to show it in."""
    expected = run.get("expected_academic_year")
    lines = []
    for entry in run.get("file_issues") or []:
        if entry.get("severity") != "block":
            continue
        status = entry.get("status")
        names = ", ".join(entry.get("filenames") or [])
        subject = _FILE_ISSUE_ROLE_LABELS.get(entry.get("file_role"), "הקובץ") + (f" ({names})" if names else "")
        if status == "missing":
            lines.append("לא התקבל קובץ תכנון, והוא נדרש לביצוע הבדיקה.")
        elif status == "recognized":
            lines.append(f"{subject} שייך לשנת הלימודים {entry.get('detected_academic_year')} ולא ל-{expected}.")
        elif status == "unscoped_budget":
            lines.append(f"{subject} כללי ואינו ממוקד לפי תקציב.")
        elif status == "unreadable_raw_file":
            lines.append(f"{subject} אינו קריא.")
        else:
            lines.append(f"לא ניתן לזהות לאיזו שנת לימודים {subject} שייך.")
    return "\n".join(lines) or run.get("error") or "יש בעיה באחד או יותר מהקבצים."


def _pending_row_count(run: dict) -> int:
    # tikhnun is usually the same result as tikhnun_tikkon/tikhnun_beinayim, so rows are
    # counted by key rather than summed.
    keys = set()
    for k in ("tikhnun", "tikhnun_tikkon", "tikhnun_beinayim"):
        result = run.get(k) or {}
        if result.get("pending_identification"):
            keys.update(r.get("union_key") for r in result.get("unidentified_rows") or [])
    return len(keys)


def _summarize_meeting_check(run: dict, sub_runs: list[dict]) -> dict:
    """What the advisor should be told about a finished background check. status="done" alone
    doesn't mean the check was saved: _process() deliberately holds the save back while rows
    await manual classification, and _save_check_log() swallows its own failures. sub_runs are
    the per-division runs of a six-year split (the parent run holds no results of its own)."""
    if run.get("status") != "done":
        if run.get("error_code") == "file_issues":
            return {"outcome": "failure", "reason": _file_issues_reason(run)}
        return {"outcome": "failure", "reason": run.get("user_message") or run.get("error") or "שגיאה לא ידועה"}
    results = sub_runs if run.get("split_divisions") else [run]
    # The advisor of a background check never sees the "unknown report code" popup — the
    # notification itself has to say it.
    unknown = _merge_unknown_codes([(r.get("summary") or {}).get("unknown_report_codes") for r in results])
    extra = {"unknown_report_codes": unknown} if unknown else {}
    pending_rows = sum(_pending_row_count(r) for r in results if _any_tikhnun_pending(r))
    if any(_any_tikhnun_pending(r) for r in results):
        return {"outcome": "needs_classification", "pending_rows": pending_rows, **extra}
    if results and all(r.get("saved_log_id") for r in results):
        return {"outcome": "success", **extra}
    return {"outcome": "failure", "reason": "הבדיקה הסתיימה אך לא נשמרה עקב תקלה זמנית. יש להפעיל אותה שוב."}


def _run_meeting_check_and_notify(run_id: str, paths: list[Path], run_dir: Path, user_id: str, school_id: str, academic_year: str | None, skipped_files: list[str] | None = None) -> None:
    """Wraps _process() for the "click and continue" meeting-upload check flow: the advisor
    who triggered it never polls /analyze/result themselves (unlike SchoolPage.jsx's own
    upload flow), so this reads the final run_states row back after _process() returns and
    fires a durable notification either way — reusing the same bottom-left-popup mechanism
    as goal_auto_updated (see _maybe_auto_update_goals) instead of leaving the advisor with
    no signal at all when a background run fails. A run awaiting classification gets a
    deeplink (resume_run) that opens ClassifyModal, since nothing else would ever save it."""
    _process(run_id, paths, run_dir, user_id, school_id, None, None, academic_year, _MEETING_CHECK_ACKNOWLEDGED_ROLES)
    _notify_meeting_check(run_id, user_id, school_id, academic_year, skipped_files)


def _notify_meeting_check(run_id: str, user_id: str, school_id: str, academic_year: str | None, skipped_files: list[str] | None = None, summary: dict | None = None) -> None:
    """The advisor's only signal about a background meeting check (they never poll it). `summary`
    is read from the finished run unless given (e.g. by the sweep, for a run that was killed)."""
    try:
        db = get_admin_client()
        if summary is None:
            run = _get_run(run_id) or {}
            sub_runs = [_get_run(sub_id) or {} for sub_id in (run.get("division_run_ids") or {}).values()]
            summary = _summarize_meeting_check(run, sub_runs)
        school = db.table("schools").select("name, authority, symbol").eq("id", school_id).single().execute().data or {}
        school_label = " ".join(filter(None, [school.get("name"), school.get("authority"), school.get("symbol") and f"(סמל {school['symbol']})"]))
        year_param = f"&year={quote(academic_year)}" if academic_year else ""
        deeplink = f"/school/{school_id}?tab=checks{year_param}"
        if summary["outcome"] == "success":
            title = f"הבדיקה עבור {school_label} הועלתה בהצלחה"
        elif summary["outcome"] == "needs_classification":
            title = f"הבדיקה עבור {school_label} ממתינה לסיווג"
            deeplink += f"&resume_run={run_id}"
        else:
            title = f"הבדיקה עבור {school_label} נכשלה"
        unknown = summary.get("unknown_report_codes") or []
        if unknown:
            codes = ", ".join(str(c.get("code")) for c in unknown)
            title += (f" — שים לב: נמצא קוד דיווח לא מוכר ({codes}); אסמכתאות עם קוד זה לא נכללו בהשוואה"
                      if len(unknown) == 1 else
                      f" — שים לב: נמצאו קודי דיווח לא מוכרים ({codes}); אסמכתאות עם קודים אלה לא נכללו בהשוואה")
        data = {"title": title, "deeplink": deeplink, "school_name": school.get("name"), **summary}
        if skipped_files:
            data["skipped_files"] = skipped_files
        db.table("notifications").insert({
            "recipient_id": user_id,
            "type": "reconciliation_check_completed",
            "school_id": school_id,
            "data": data,
        }).execute()
    except Exception as exc:
        logger.warning("meeting-upload check completion notification failed (non-fatal): %s", exc)


# ---------------------------------------------------------------------------
# Interrupted runs — a deploy restarts the backend and kills whatever _process() was running.
# ---------------------------------------------------------------------------

_INTERRUPTED_REASON = "הבדיקה נקטעה בגלל עדכון מערכת. יש להפעיל אותה שוב."


def _upload_rerun_args(file_count: int, gefen_account_id: str | None, update_log_id: str | None, academic_year: str | None, acknowledged_roles: set[str]) -> dict:
    """What POST /rerun needs to start an uploaded-files run again from its stored files.
    `file_count` lets it refuse a run whose files were only partly stored."""
    return {
        "kind": "upload",
        "file_count": file_count,
        "gefen_account_id": gefen_account_id,
        "update_log_id": update_log_id,
        "academic_year": academic_year,
        "acknowledged_roles": sorted(acknowledged_roles or []),
    }


def _download_stored_files(db, stored: list, run_dir: Path) -> list[Path]:
    """Downloads a run's stored files back to disk, each in its own numbered subdirectory (same
    reason as /upload: identical original filenames must not overwrite one another)."""
    paths: list[Path] = []
    for i, sp in enumerate(stored):
        dest = run_dir / str(i) / Path(sp["name"]).name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(db.storage.from_("check-files").download(sp["path"]))
        paths.append(dest)
    return paths


def _restart_run(run: dict, user_id: str, background_tasks: BackgroundTasks, auto_retried: bool = False) -> str:
    """Starts an interrupted run again with the same files and parameters; returns the new run_id.
    An update run (update_log_id) updates the same check, so re-running never duplicates it."""
    args = run.get("_rerun") or {}
    school_id = (run.get("_school_ctx") or {}).get("school_id")
    db = get_admin_client()
    if args.get("kind") == "meeting":
        rows = db.table("meetings").select("id, school_id").eq("id", args.get("meeting_id")).execute().data
        if not rows:
            raise HTTPException(status_code=404, detail="הפגישה לא נמצאה")
        return _start_meeting_check(db, rows[0], args.get("academic_year"), user_id, background_tasks, auto_retried=auto_retried)
    if args.get("kind") == "file_request":
        users = db.table("profiles").select("id, org_id, role").eq("id", user_id).execute().data
        if not users:
            raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
        return _start_file_request_check(db, args.get("batch_id"), users[0], background_tasks, auto_retried=auto_retried)

    stored = [sp for sp in (run.get("stored_file_paths") or []) if isinstance(sp, dict)]
    if args.get("kind") != "upload" or not stored or len(stored) != args.get("file_count"):
        raise HTTPException(status_code=400, detail="לא ניתן להריץ את הבדיקה שוב — יש להעלות את הקבצים מחדש")

    new_run_id = str(uuid.uuid4())
    run_dir = Path(tempfile.mkdtemp(prefix=f"gefen_{new_run_id}_"))
    try:
        paths = _download_stored_files(db, stored, run_dir)
    except Exception as exc:
        shutil.rmtree(run_dir, ignore_errors=True)
        logger.error("rerun: failed to download stored files of an interrupted run: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="שגיאה בהורדת הקבצים המקוריים")
    _update_run(new_run_id, {
        "status": "processing",
        "_school_ctx": {"school_id": school_id, "user_id": user_id},
        "stored_file_paths": stored,
        "_rerun": args,
    })
    background_tasks.add_task(
        _process, new_run_id, paths, run_dir, user_id, school_id,
        args.get("gefen_account_id"), args.get("update_log_id"), args.get("academic_year"),
        set(args.get("acknowledged_roles") or []), stored_file_paths=stored,
    )
    return new_run_id


@router.post("/rerun/{run_id}")
def rerun_interrupted(run_id: str, background_tasks: BackgroundTasks, user: dict = Depends(get_current_user)):
    """"הרץ שוב" for a run that was killed mid-work (status "interrupted")."""
    run = _require_run_access(run_id, user)
    run, _ = _interrupt_if_stale(run_id, run)
    if run.get("status") != "interrupted":
        raise HTTPException(status_code=409, detail="הבדיקה לא נקטעה — אין צורך להריץ אותה שוב")
    return {"run_id": _restart_run(run, user["id"], background_tasks)}


@router.post("/sweep-interrupted-runs")
def sweep_interrupted_runs(request: Request, background_tasks: BackgroundTasks):
    """Cron (pg_cron, every 10 minutes). Settles runs a killed worker left "processing" — the
    upload flow notices on its own next poll, but a background meeting check is polled by no one,
    so without this it would never finish and never notify. Such a check is retried once (its
    files are kept permanently); if that one is interrupted too, the advisor is told."""
    if not CRON_SECRET or request.headers.get("X-Cron-Secret") != CRON_SECRET:
        raise HTTPException(status_code=401, detail="unauthorized")
    now = datetime.now(timezone.utc)
    stale_before = datetime.fromtimestamp(now.timestamp() - RUN_STALE_AFTER_SECONDS, timezone.utc).isoformat()
    # Older rows were settled by earlier sweeps (or predate them); no need to rescan forever.
    oldest = datetime.fromtimestamp(now.timestamp() - 2 * 24 * 3600, timezone.utc).isoformat()
    db = get_admin_client()
    rows = (
        db.table("run_states").select("id")
        .in_("status", list(_RUNNING_STATUSES))
        .lt("updated_at", stale_before)
        .gte("updated_at", oldest)
        .execute()
        .data
    ) or []
    settled = retried = notified = 0
    for row in rows:
        run = _get_run(row["id"])
        if not run:
            continue
        run, claimed = _interrupt_if_stale(row["id"], run)
        if not claimed:
            continue
        settled += 1
        args = run.get("_rerun") or {}
        if run.get("status") != "interrupted" or args.get("kind") not in ("meeting", "file_request"):
            continue
        school_id = (run.get("_school_ctx") or {}).get("school_id")
        if not args.get("auto_retried"):
            try:
                _restart_run(run, args.get("user_id"), background_tasks, auto_retried=True)
                retried += 1
                continue
            except Exception as exc:
                logger.warning("sweep: retrying interrupted meeting check %s failed: %s", row["id"], exc)
        _notify_meeting_check(row["id"], args.get("user_id"), school_id, args.get("academic_year"),
                              summary={"outcome": "failure", "reason": _INTERRUPTED_REASON})
        notified += 1
    return {"settled": settled, "retried": retried, "notified": notified}


class ComparePlansRequest(BaseModel):
    newer_log_id: str
    older_log_id: str


def _download_plan_rosters(db, log: dict) -> dict | None:
    """Download this check's stored files, identify + parse any planning
    file(s) among them, and return a merged {budget_norm: [plans]} roster.
    Returns None if no stored files / no tikhnun file could be found.
    Isolated from the /add-file + _process pipeline — read-only, no reconciliation.
    """
    stored_paths = (log.get("summary") or {}).get("stored_file_paths") or []
    if not stored_paths:
        return None

    run_dir = Path(tempfile.mkdtemp(prefix=f"compareplans_{log['id']}_"))
    try:
        roster: dict = {}
        found_tikhnun = False
        for sp in stored_paths:
            if isinstance(sp, dict):
                storage_key = sp["path"]
                fname = sp["name"]
            else:
                storage_key = sp
                fname = Path(sp).name
            dest = run_dir / fname
            try:
                dest.write_bytes(db.storage.from_("check-files").download(storage_key))
            except Exception as exc:
                logger.warning("compare-plans: failed to download %s: %s", fname, exc)
                continue
            if identify_file(str(dest)) != "tikhnun":
                continue
            found_tikhnun = True
            try:
                file_roster = extract_plan_roster(str(dest))
            except Exception as exc:
                logger.warning("compare-plans: failed to parse %s: %s", fname, exc)
                continue
            for budget_norm, plans in file_roster.items():
                roster.setdefault(budget_norm, []).extend(plans)

        return roster if found_tikhnun else None
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


@router.post("/compare-plans")
def compare_plans(body: ComparePlansRequest, user: dict = Depends(get_current_user)):
    """Compare the full plan roster (מענים) of two checks' planning files.
    Independent from "דיווח חסר" — includes fully-reported plans too."""
    db = get_admin_client()

    # NOT .single() — that raises PGRST116 on zero matches (e.g. a nonexistent log id,
    # which is the normal/expected case here, not an error), which would be misreported
    # as a 503 instead of the intended 404.
    newer_log_rows = db.table("check_logs").select("*").eq("id", body.newer_log_id).execute().data
    older_log_rows = db.table("check_logs").select("*").eq("id", body.older_log_id).execute().data
    newer_log = newer_log_rows[0] if newer_log_rows else None
    older_log = older_log_rows[0] if older_log_rows else None
    if not newer_log or not older_log:
        raise HTTPException(status_code=404, detail="אחת הבדיקות לא נמצאה")
    _check_school_access(db, user, newer_log.get("school_id"))
    _check_school_access(db, user, older_log.get("school_id"))

    newer_roster = _download_plan_rosters(db, newer_log)
    older_roster = _download_plan_rosters(db, older_log)

    missing = {"newer": newer_roster is None, "older": older_roster is None}
    newer_roster = newer_roster or {}
    older_roster = older_roster or {}

    budget_names = sorted(set(newer_roster) | set(older_roster))
    budgets = []
    for name in budget_names:
        newer_plans = {p["key"]: p for p in newer_roster.get(name, [])}
        older_plans = {p["key"]: p for p in older_roster.get(name, [])}

        added = [p for k, p in newer_plans.items() if k not in older_plans]
        removed = [p for k, p in older_plans.items() if k not in newer_plans]
        updated = []
        for k, new_p in newer_plans.items():
            old_p = older_plans.get(k)
            if old_p is None:
                continue
            if round(new_p["tikhnun"], 2) != round(old_p["tikhnun"], 2):
                updated.append({
                    "key": k, "mispnum": new_p["mispnum"], "rcode": new_p["rcode"], "name": new_p["name"],
                    "oldAmount": old_p["tikhnun"], "newAmount": new_p["tikhnun"],
                    "diff": new_p["tikhnun"] - old_p["tikhnun"],
                })

        budgets.append({"name": name, "added": added, "removed": removed, "updated": updated})

    return {"missing": missing, "budgets": budgets}


@router.get("/result/{run_id}")
def get_result(run_id: str, user: dict = Depends(get_current_user)):
    run = _require_run_access(run_id, user)
    run, _ = _interrupt_if_stale(run_id, run)
    return _strip_for_response(run)


@router.get("/logs/{log_id}/source-file")
def download_log_source_file(log_id: str, name: str, user: dict = Depends(get_current_user)):
    """Download one of the original files uploaded for a saved check — used by
    the filename links in the "קבצים שזוהו" tooltip in SchoolPage.jsx."""
    db = get_admin_client()
    # NOT .single() — that raises PGRST116 on zero matches (e.g. a nonexistent log_id,
    # which is the normal/expected case here, not an error), which would be misreported
    # as a 503 instead of the intended 404.
    log_rows = db.table("check_logs").select("summary, school_id").eq("id", log_id).execute().data
    log = log_rows[0] if log_rows else None
    if not log:
        raise HTTPException(status_code=404, detail="הבדיקה לא נמצאה")
    _check_school_access(db, user, log.get("school_id"))

    stored_paths = (log.get("summary") or {}).get("stored_file_paths") or []
    match = None
    for sp in stored_paths:
        sp_name = sp.get("name") if isinstance(sp, dict) else Path(sp).name
        if sp_name == name:
            match = sp.get("path") if isinstance(sp, dict) else sp
            break
    if not match:
        raise HTTPException(status_code=404, detail="הקובץ לא נמצא")

    try:
        content = db.storage.from_("check-files").download(match)
    except Exception as exc:
        logger.error("download_log_source_file: failed to download %s (log_id=%s): %s", name, log_id, exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה בהורדת הקובץ")

    # HTTP headers must be ASCII — a raw Hebrew filename in Content-Disposition
    # breaks the response entirely. RFC 5987's filename* handles non-ASCII names
    # correctly (with an ASCII fallback for older clients).
    import urllib.parse
    ext = Path(name).suffix or ".xlsx"
    ascii_fallback = f"file{ext}"
    encoded_name = urllib.parse.quote(name)
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_name}"},
    )


def _unknown_code_description(row) -> str:
    for col in ("סוג מענה", "מהות ההוצאה", "סעיף", "תיאור", "תאור שורה בחשבונית", "description"):
        value = row.get(col)
        text = str(value).strip() if value is not None else ""
        if text and text.lower() != "nan":
            # "170 - ניהול ותפעול" / "(170)הו ניהול ותפעול" → "ניהול ותפעול"
            return re.sub(r"^\s*\(?\d+\)?\s*(הו)?\s*-?\s*", "", text).strip()[:120]
    return ""


def _unknown_report_codes_info(df_gefen, df_finance_raw, academic_year: str | None) -> tuple[list, int]:
    """Report codes no division list of the check's year knows — reconcile() leaves their
    rows out of the comparison on both sides. Returns ([{code, description, gefen_rows,
    finance_rows}], finance rows left out)."""
    from logic.reconciler import _code_number, unknown_code_mask

    found: dict = {}

    def scan(df, side: str) -> int:
        if df is None or df.empty or "report_code" not in df.columns:
            return 0
        mask = unknown_code_mask(df, academic_year)
        for _, row in df[mask].iterrows():
            code = _code_number(row.get("report_code"))
            entry = found.setdefault(code, {"code": code, "description": "", "gefen_rows": 0, "finance_rows": 0})
            entry[side] += 1
            if not entry["description"]:
                entry["description"] = _unknown_code_description(row)
        return int(mask.sum())

    scan(df_gefen, "gefen_rows")
    finance_rows = scan(df_finance_raw, "finance_rows")
    return sorted(found.values(), key=lambda e: e["code"]), finance_rows


def _unknown_codes_fields(unknown_codes: list, finance_rows_unknown: int) -> dict:
    """Summary fields for a check with unknown codes — none at all otherwise, so every other
    check's summary stays exactly as it was."""
    if not unknown_codes:
        return {}
    return {"unknown_report_codes": unknown_codes, "finance_rows_unknown_code": finance_rows_unknown}


def _merge_unknown_codes(code_lists: list[list]) -> list:
    merged: dict = {}
    for codes in code_lists:
        for c in codes or []:
            entry = merged.setdefault(c["code"], {**c, "gefen_rows": 0, "finance_rows": 0})
            entry["gefen_rows"] += c.get("gefen_rows", 0)
            entry["finance_rows"] += c.get("finance_rows", 0)
            entry["description"] = entry.get("description") or c.get("description", "")
    return sorted(merged.values(), key=lambda e: e["code"])


_HEBREW = re.compile(r"[֐-׿]")


def _report_check_failure(run_id: str, user_id: str, school_id: str | None, gefen_account_id: str | None,
                          academic_year: str | None, stored_file_paths: list[dict] | None, error: str, tb: str) -> None:
    """Tells support about a check that failed (error_reports.py). Never fails anything."""
    try:
        import error_reports
        error_reports.report_check_failure(
            run_id, {"stored_file_paths": stored_file_paths or [], "_school_ctx": {"school_id": school_id}},
            kind="check_failed", user_id=user_id, school_id=school_id, academic_year=academic_year,
            gefen_account_id=gefen_account_id, error=error, traceback_text=tb,
        )
    except Exception as exc:
        logger.warning("check failure report failed for run %s (non-fatal): %s", run_id, exc)


def _alert_unknown_codes_safely(run_id: str, codes: list, user_id: str, school_id: str | None,
                                gefen_account_id: str | None, academic_year: str | None, summary: dict) -> None:
    """Tells support about a check with unknown report codes. Never fails the check."""
    if not codes:
        return
    try:
        import unknown_report_codes
        unknown_report_codes.alert(
            run_id=run_id, codes=codes, user_id=user_id, school_id=school_id,
            gefen_account_id=gefen_account_id, academic_year=academic_year, summary=summary,
        )
    except Exception as exc:
        logger.warning("unknown report code alert failed for run %s (non-fatal): %s", run_id, exc)


def _default_hashva_budget(run: dict) -> str | None:
    """The budget the השוואה tab shows when none was picked — HashvaTab's own default
    (ResultsView.jsx `pillBudgets`): the planning file's budgets (the first of tikhnun /
    tikhnun_tikkon / tikhnun_beinayim that has a budgets list), else the per-budget results'
    budgets; the first one. A download without a budget uses it, so the file never shows
    other rows than the screen (a download used to fall back to the whole-file comparison)."""
    for key in ("tikhnun", "tikhnun_tikkon", "tikhnun_beinayim"):
        budgets = (run.get(key) or {}).get("budgets")
        if budgets is not None:
            if budgets:
                return budgets[0].get("name")
            break
    for combo in (run.get("per_combo_results") or {}).values():
        return combo.get("budget")
    return None


def _not_checked_text(budget_label: str) -> str:
    return f"לא ניתן היה לבצע השוואה עבור תקציב {budget_label} — לא נמצאו נתוני כספים תואמים"


def _scope_run_to_budget_combo(run: dict, budget_name: str | None, division_type: str | None = None) -> dict:
    """Narrows the hashva comparison data (rows_finance_not_gefen/rows_gefen_not_finance,
    the ROOT-level fields covering ALL budgets combined) down to what the השוואה tab shows for
    one budget. No-op (returns run unchanged) when budget_name is falsy or there's no
    per_combo_results at all.

    Without a division (every single-division download) it takes every combo of the budget,
    like HashvaTab — one per stage when one account was checked in two stages. A combo that
    could not be checked (no finance data for the budget) or a budget with no combo at all
    yields no rows and `hashva_not_checked` = {"texts": [...], "all": bool}, which the
    exporters print instead of "✓ אין פערים". With a division (a six-year school's per-division
    download) the combo is picked by _find_combo_for_budget, as before."""
    per_combo_results = run.get("per_combo_results")
    if not budget_name or not per_combo_results:
        return run
    if division_type is None:
        combos = [c for c in per_combo_results.values() if c.get("budget") == budget_name]
    else:
        combo = _find_combo_for_budget(per_combo_results, budget_name, division_type)
        if combo is None:
            return run
        combos = [combo]

    multi_stage = len(combos) > 1
    checked = [c for c in combos if not c.get("not_checked")]
    scoped = dict(run)
    scoped["rows_finance_not_gefen"] = [r for c in checked for r in c.get("in_finance_not_gefen", [])]
    scoped["rows_gefen_not_finance"] = [r for c in checked for r in c.get("in_gefen_not_finance", [])]
    scoped["selected_budget_name"] = budget_name
    if combos:
        texts = [
            c.get("not_checked_text") or _not_checked_text(
                f"{budget_name} ({c['stage']})" if multi_stage and c.get("stage") else budget_name)
            for c in combos if c.get("not_checked")
        ]
    else:
        texts = [_not_checked_text(budget_name)]
    if texts:
        scoped["hashva_not_checked"] = {"texts": texts, "all": not checked}
    return scoped


def _build_hashva_combo_excel(scoped_run: dict) -> bytes:
    """Builds a small 2-sheet workbook for a single budget combo's hashva rows, for the
    budget-scoped /download path. Reuses excel_exporter's existing private sheet-writing
    helpers as-is (imported, not modified) so the sheet styling matches the regular
    export exactly."""
    from io import BytesIO
    from openpyxl import Workbook
    from logic.combined_exporter import add_hashva_result_sheets

    finance_sw = (scoped_run.get("summary") or {}).get("finance_file", {}).get("software") or "כספים"
    budget_name = scoped_run.get("selected_budget_name", "")

    wb = Workbook()
    wb.remove(wb.active)
    # Sheet titles are truncated to Excel's 31-char cap inside the helper.
    add_hashva_result_sheets(wb, scoped_run, finance_sw, f"-{budget_name}")
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


@router.get("/download/{run_id}")
def download(run_id: str, budget: str | None = None, division: str | None = None, user: dict = Depends(get_current_user)):
    run = _require_run_access(run_id, user)
    if run.get("status") != "done":
        raise HTTPException(status_code=400, detail="File not ready")

    budget = budget or _default_hashva_budget(run)
    if budget and run.get("per_combo_results"):
        scoped = _scope_run_to_budget_combo(run, budget, division)
        if scoped is not run:
            excel_bytes = _build_hashva_combo_excel(scoped)
            return Response(
                content=excel_bytes,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": 'attachment; filename="hashvaa-gefen-ksafim.xlsx"'},
            )

    excel_key = run.get("excel_storage_key")
    if not excel_key:
        raise HTTPException(status_code=503, detail="הקובץ אינו זמין")
    try:
        excel_bytes = get_admin_client().storage.from_("check-files").download(excel_key)
    except Exception as exc:
        logger.error("download: failed to download excel for run %s: %s", run_id, exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה בהורדת הקובץ")
    return Response(
        content=excel_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="hashvaa-gefen-ksafim.xlsx"'},
    )


@router.get("/pdf/{run_id}")
def download_pdf(run_id: str, section: str = "hashva", budget: str | None = None, division: str | None = None, user: dict = Depends(get_current_user)):
    run = _require_run_access(run_id, user)
    if run.get("status") != "done":
        raise HTTPException(status_code=400, detail="Run not complete")
    run = _scope_run_to_budget_combo(run, budget or _default_hashva_budget(run), division)
    pdf_bytes = export_pdf(run, section=section)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="hashvaa-gefen-kesafim.pdf"'},
    )


def _scope_tikhnun_to_budget(tikhnun: dict, budget_name: str | None) -> dict:
    """Narrows a multi-budget tikhnun dict down to a single budget's view, for a
    budget-specific download. No-op (returns tikhnun unchanged) when budget_name is
    falsy, when there are fewer than 2 budgets, or when the name isn't found — so
    every single-budget school's download is byte-for-byte identical to before this
    existed, and a stale/bad budget param never breaks a download.

    tikhnun["budgets"][i] already holds a fully-computed per-budget overview/
    yozma_03/yozma_04/nihul_summary (see _compute_per_budget_yozma/
    _compute_per_budget_nihul_summary) — this just promotes the selected entry's
    data to the root keys the exporters read, and sets budgets=[entry] so
    tikhnun_exporter._get_breakdown (and _get_supplier_breakdown/_get_nihul_breakdown,
    which already pick "the first budget that has the breakdown") naturally resolve
    to the selected budget without needing any change there."""
    budgets = tikhnun.get("budgets") or []
    if not budget_name or len(budgets) < 2:
        return tikhnun
    entry = next((b for b in budgets if b.get("name") == budget_name), None)
    if entry is None:
        return tikhnun

    scoped = dict(tikhnun)
    scoped["overview"] = entry.get("overview", tikhnun.get("overview"))
    scoped["yozma_03"] = entry.get("yozma_03") or tikhnun.get("yozma_03")
    scoped["yozma_04"] = entry.get("yozma_04") or tikhnun.get("yozma_04")
    scoped["nihul_summary"] = entry.get("nihul_summary")
    scoped["budgets"] = [entry]
    scoped["has_multiple_budget_types"] = False
    scoped["kvua_rows"] = [
        r for r in (tikhnun.get("kvua_rows") or [])
        if r.get("budget_norm") == budget_name
    ]
    # partial_rows (used by the "דיווח חסר" section) each carry their own "budget" key
    # the same way kvua_rows carry "budget_norm" (see _extra_metrics's identical filter
    # a few hundred lines up, used for the live per-budget check-metrics) — without this,
    # the export would show ALL budgets' missing-report rows regardless of selection.
    scoped_partial = [
        r for r in (tikhnun.get("partial_rows") or [])
        if r.get("budget") == budget_name
    ]
    scoped["partial_rows"] = scoped_partial
    scoped["sum_hefresh_partial"] = sum(r.get("hefresh", 0) for r in scoped_partial)
    scoped["partial_has_issues"] = bool(scoped_partial)
    scoped["selected_budget_name"] = entry.get("name")
    return scoped


def _with_unknown_codes(tikhnun: dict | None, run: dict) -> dict | None:
    """The סקירה section of a download repeats the check's note about unknown report codes."""
    codes = (run.get("summary") or {}).get("unknown_report_codes")
    return {**tikhnun, "unknown_report_codes": codes} if codes and tikhnun else tikhnun


def _tikhnun_for_division(run: dict, division: str | None) -> dict | None:
    """Picks the right tikhnun dict for a download request. division is None for every
    existing (single-division) caller — unchanged: returns run["tikhnun"] exactly as
    before. "tikkon"/"beinayim" (six-year schools only) instead reads
    run["tikhnun_tikkon"]/run["tikhnun_beinayim"] directly, since run["tikhnun"] for a
    six-year school is only ever an ALIAS to one of the two (whichever exists, tikkon
    preferred) — never a merge of both — so it can't serve a specific-division request."""
    if division == "tikkon":
        return run.get("tikhnun_tikkon")
    if division == "beinayim":
        return run.get("tikhnun_beinayim")
    return run.get("tikhnun")


@router.get("/download-tikhnun/{run_id}")
def download_tikhnun_excel(
    run_id: str,
    section: str = "sikar",
    multiplier: str = "03",
    budget: str | None = None,
    division: str | None = None,
    user: dict = Depends(get_current_user),
):
    run = _require_run_access(run_id, user)
    if run.get("status") != "done":
        raise HTTPException(status_code=400, detail="Run not complete")
    tikhnun = _tikhnun_for_division(run, division)
    if not tikhnun:
        raise HTTPException(status_code=400, detail="No tikhnun data for this run")
    tikhnun = _with_unknown_codes(_scope_tikhnun_to_budget(tikhnun, budget), run)
    # stage_override only disambiguates a single-division school's "חטיבת ביניים"/"יסודי"
    # ambiguity. A six-year division's own school_stage ("תיכון"/"חטיבת ביניים") is
    # already unambiguous — but _resolve_stage_label still treats a raw "חטיבת ביניים"
    # value as ambiguous whenever stage_override is falsy (it has no way to tell a
    # genuinely-ambiguous single-division value apart from an already-correct dual-
    # division one by the string alone), so pass the division's own label back in as
    # the "override" to make it a no-op instead of downgrading it to the ambiguous
    # "יסודי/חטיבת ביניים" placeholder.
    stage_override = run.get("stage_override") if division is None else tikhnun.get("school_stage")
    xlsx_bytes = export_tikhnun_excel(tikhnun, section, multiplier, stage_override)
    filename = f"tikhnun-{section}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/pdf-tikhnun/{run_id}")
def download_tikhnun_pdf(
    run_id: str,
    section: str = "sikar",
    multiplier: str = "03",
    budget: str | None = None,
    division: str | None = None,
    user: dict = Depends(get_current_user),
):
    run = _require_run_access(run_id, user)
    if run.get("status") != "done":
        raise HTTPException(status_code=400, detail="Run not complete")
    tikhnun = _tikhnun_for_division(run, division)
    if not tikhnun:
        raise HTTPException(status_code=400, detail="No tikhnun data for this run")
    tikhnun = _with_unknown_codes(_scope_tikhnun_to_budget(tikhnun, budget), run)
    # See the matching comment in download_tikhnun_excel above.
    stage_override = run.get("stage_override") if division is None else tikhnun.get("school_stage")
    pdf_bytes = export_tikhnun_pdf(tikhnun, section, multiplier, stage_override)
    filename = f"tikhnun-{section}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/pdf-combined/{run_id}")
def download_combined_pdf(
    run_id: str,
    sections: str = "hashva",
    multiplier: str = "03",
    budget: str | None = None,
    division: str | None = None,
    user: dict = Depends(get_current_user),
):
    from logic.combined_exporter import export_combined_pdf
    run = _require_run_access(run_id, user)
    if run.get("status") != "done":
        raise HTTPException(status_code=400, detail="Run not complete")
    section_list = [s.strip() for s in sections.split(",") if s.strip()]
    if division is not None:
        run = dict(run)
        division_tikhnun = _tikhnun_for_division(run, division)
        run["tikhnun"] = division_tikhnun
        # See the comment in download_tikhnun_excel: a six-year division's own
        # school_stage is already unambiguous, so pass it back in as the "override"
        # to make _resolve_stage_label a no-op instead of downgrading it to the
        # ambiguous "יסודי/חטיבת ביניים" placeholder.
        run["stage_override"] = (division_tikhnun or {}).get("school_stage")
    if "hashva" in section_list:
        run = _scope_run_to_budget_combo(run, budget or _default_hashva_budget(run), division)
    if budget and run.get("tikhnun"):
        run = dict(run)
        run["tikhnun"] = _scope_tikhnun_to_budget(run["tikhnun"], budget)
    run = {**run, "tikhnun": _with_unknown_codes(run.get("tikhnun"), run)}
    pdf_bytes = export_combined_pdf(run, section_list, multiplier)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="gefen-combined.pdf"'},
    )


@router.get("/excel-combined/{run_id}")
def download_combined_excel(
    run_id: str,
    sections: str = "hashva",
    multiplier: str = "03",
    budget: str | None = None,
    division: str | None = None,
    user: dict = Depends(get_current_user),
):
    from logic.combined_exporter import export_combined_excel
    run = _require_run_access(run_id, user)
    if run.get("status") != "done":
        raise HTTPException(status_code=400, detail="Run not complete")
    section_list = [s.strip() for s in sections.split(",") if s.strip()]
    if division is not None:
        run = dict(run)
        division_tikhnun = _tikhnun_for_division(run, division)
        run["tikhnun"] = division_tikhnun
        # See the comment in download_combined_pdf above.
        run["stage_override"] = (division_tikhnun or {}).get("school_stage")
    if "hashva" in section_list:
        run = _scope_run_to_budget_combo(run, budget or _default_hashva_budget(run), division)
    if budget and run.get("tikhnun"):
        run = dict(run)
        run["tikhnun"] = _scope_tikhnun_to_budget(run["tikhnun"], budget)
    run = {**run, "tikhnun": _with_unknown_codes(run.get("tikhnun"), run)}
    xlsx_bytes = export_combined_excel(run, section_list, multiplier)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="gefen-combined.xlsx"'},
    )


class ClassifyRequest(BaseModel):
    classifications: list[dict]  # [{"union_key": str, "budget": str, "stage": str}]
    skipped: list[str]           # union_keys to skip
    division: str = "main"       # "main" | "tikkon" | "beinayim"


def _restore_zihuy_paths(run: dict, gefen_paths: list[Path], finance_paths: list[Path], restore_dir: Path) -> tuple[list[Path], list[Path]]:
    """_zihuy_ctx keeps the paths the run was processed from, but _process() deletes that temp
    directory as soon as it finishes — always before the user gets to classify, and on another
    worker's disk anyway. Re-downloads each missing file from the run's stored_file_paths into
    restore_dir (owned and cleaned up by the caller). A file that can't be restored keeps its
    original path, so the caller's own non-fatal handling of a failed load still applies."""
    remaining = [
        sp for sp in (run.get("stored_file_paths") or []) + (run.get("split_gefen_files") or [])
        if isinstance(sp, dict)
    ]
    counter = 0

    def restore(path: Path) -> Path:
        nonlocal counter
        if path.exists():
            return path
        match = next((sp for sp in remaining if sp.get("name") == path.name), None)
        if not match:
            return path
        remaining.remove(match)
        counter += 1
        dest = restore_dir / str(counter) / path.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            dest.write_bytes(get_admin_client().storage.from_("check-files").download(match["path"]))
        except Exception as exc:
            logger.warning("could not restore %s from storage: %s", path.name, exc)
            return path
        return dest

    return [restore(p) for p in gefen_paths], [restore(p) for p in finance_paths]


@router.post("/classify/{run_id}")
async def classify_rows(
    run_id: str,
    req: ClassifyRequest,
    user: dict = Depends(get_current_user),
):
    """Apply manual budget/stage classifications to pending rows, then finalize tikhnun metrics."""
    run = _require_run_access(run_id, user)

    if req.division == "tikkon":
        tikhnun_key = "tikhnun_tikkon"
    elif req.division == "beinayim":
        tikhnun_key = "tikhnun_beinayim"
    else:
        tikhnun_key = "tikhnun"

    tikhnun = run.get(tikhnun_key)
    if not tikhnun or not tikhnun.get("pending_identification"):
        raise HTTPException(status_code=400, detail="אין שורות הממתינות לסיווג")

    ctx = tikhnun.get("_zihuy_ctx")
    if not ctx:
        raise HTTPException(status_code=400, detail="חסר הקשר זיהוי")

    results_clean = ctx["results_clean"]
    budgets_raw   = ctx["budgets_raw"]
    perut_rows    = ctx["perut_rows"]

    classify_map = {c["union_key"]: c for c in req.classifications}
    skip_set     = set(req.skipped)

    for r in results_clean:
        key = r.get("union_key", "")
        if key in skip_set:
            r["_skip"] = True
        elif key in classify_map:
            r["budget"] = classify_map[key].get("budget", "")
            r["stage"]  = classify_map[key].get("stage", "")

    results_clean = [r for r in results_clean if not r.get("_skip")]

    _finalize_tikhnun_metrics(tikhnun, results_clean, budgets_raw, perut_rows)
    if tikhnun.get("budgets"):
        try:
            _compute_per_budget_yozma(tikhnun["budgets"], perut_rows, results_clean)
        except Exception as _ye:
            logger.warning("per-budget yozma (classify) failed: %s", _ye)
        try:
            _compute_per_budget_nihul_summary(tikhnun["budgets"], perut_rows, results_clean)
        except Exception as _ns:
            logger.warning("per-budget nihul summary (classify) failed: %s", _ns)
        try:
            _propagate_meshuyakh_to_root(tikhnun)
        except Exception as _pe:
            logger.warning("meshuyakh propagation (classify) failed: %s", _pe)
        try:
            _build_and_attach_yozma_breakdown(tikhnun["budgets"], perut_rows, results_clean)
        except Exception as _ybe:
            logger.warning("per-budget yozma breakdown (classify) failed: %s", _ybe)
        try:
            _build_and_attach_nihul_breakdown(tikhnun["budgets"], results_clean)
        except Exception as _nhe:
            logger.warning("per-budget nihul breakdown (classify) failed: %s", _nhe)
    try:
        # Always attach, even when empty ({} means "checked, zero found" — a
        # falsy-dict skip here would make that indistinguishable from "never
        # computed" on the frontend, which needs to tell the two apart).
        tikhnun["per_budget_rejected"] = _build_rejected_from_results_clean(results_clean)
    except Exception as rej_exc:
        logger.warning("per_budget_rejected build failed (classify): %s", rej_exc)
    try:
        tikhnun["per_budget_no_pdf"] = _build_no_pdf_from_results_clean(results_clean)
    except Exception as nopdf_exc:
        logger.warning("per_budget_no_pdf build failed (classify): %s", nopdf_exc)

    gefen_paths_cl   = [Path(p) for p in ctx.get("gefen_paths", [])]
    finance_paths_cl = [Path(p) for p in ctx.get("finance_paths", [])]
    finance_type_cl  = ctx.get("finance_type") or run.get("finance_type")
    if gefen_paths_cl and finance_paths_cl and finance_type_cl:
        restore_dir = Path(tempfile.mkdtemp(prefix=f"gefen_classify_{run_id}_"))
        try:
            gefen_paths_cl, finance_paths_cl = _restore_zihuy_paths(run, gefen_paths_cl, finance_paths_cl, restore_dir)
            _cl_stage = _get_school_stage(run.get("_school_ctx", {}).get("gefen_account_id"))
            df_gefen_cl, _, _ = _load_gefen_files(gefen_paths_cl, run.get("_school_ctx", {}).get("academic_year"))
            per_combo = _run_per_combo_reconciliation(
                df_gefen_cl, finance_paths_cl, finance_type_cl,
                results_clean, _get_finance_col_map(finance_type_cl),
                school_stage=_cl_stage,
                academic_year=run.get("_school_ctx", {}).get("academic_year"),
            )
            if per_combo:
                # Merged: with two plan files each division is classified on its own, and
                # the later one must not wipe the earlier one's results.
                run["per_combo_results"] = {**(run.get("per_combo_results") or {}), **per_combo}
        except Exception as exc:
            logger.warning("per_combo_results in classify_rows failed: %s", exc)
        finally:
            shutil.rmtree(restore_dir, ignore_errors=True)

    for k in ("pending_identification", "unidentified_rows", "available_budgets", "_zihuy_ctx",
              "needs_finance_upload", "missing_budgets", "covered_budgets", "finance_invalid_reason"):
        tikhnun.pop(k, None)

    run[tikhnun_key] = tikhnun
    if tikhnun_key != "tikhnun":
        run["tikhnun"] = run.get("tikhnun_tikkon") or run.get("tikhnun_beinayim")

    school_ctx = run.get("_school_ctx", {})
    if school_ctx.get("school_id"):
        saved_log_id = run.get("saved_log_id")
        _save_check_log(
            run_id,
            school_ctx.get("user_id", ""),
            school_ctx["school_id"],
            school_ctx.get("gefen_account_id"),
            saved_log_id or school_ctx.get("update_log_id"),
            run_data=run,
            academic_year=school_ctx.get("academic_year"),
        )

    _update_run(run_id, run)
    return {"ok": True, "tikhnun": tikhnun, "per_combo_results": run.get("per_combo_results")}


@router.post("/retry-finance/{run_id}")
async def retry_finance(
    run_id: str,
    division: str = Form("main"),
    files: list[UploadFile] = File(...),
    user: dict = Depends(get_current_user),
):
    run = _require_run_access(run_id, user)

    tikhnun_key = {"main": "tikhnun", "tikkon": "tikhnun_tikkon", "beinayim": "tikhnun_beinayim"}.get(division, "tikhnun")
    tikhnun = run.get(tikhnun_key)
    if not tikhnun or not tikhnun.get("pending_identification"):
        raise HTTPException(status_code=400, detail="אין שורות הממתינות לסיווג עבור חלוקה זו")

    ctx = tikhnun.get("_zihuy_ctx")
    if not ctx:
        raise HTTPException(status_code=400, detail="חסר הקשר זיהוי")

    import tempfile, shutil as _shutil
    tmp_paths: list[Path] = []
    finance_type: str | None = None
    for upload in files:
        suffix = Path(upload.filename).suffix if upload.filename else ".xlsx"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = Path(tmp.name)
            _shutil.copyfileobj(upload.file, tmp)
        tmp_paths.append(tmp_path)
        if finance_type is None:
            finance_type = identify_file(str(tmp_path))

    try:
        if finance_type not in ("kesafim2000", "payscool", "schoolcash"):
            raise HTTPException(status_code=400, detail="הקובץ שהועלה אינו מזוהה כקובץ תוכנת כספים. ודא שהקובץ תקין.")

        budgets_raw: list = ctx.get("budgets_raw", [])
        plan_budget_norms = [b["norm_name"] for b in budgets_raw]

        ichud_map, _fin_warnings, new_covered, invalid_reason = _build_finance_ichud_budget_map(
            tmp_paths, finance_type, plan_budget_norms
        )

        results_clean: list = ctx.get("results_clean", [])
        if ichud_map:
            for r in results_clean:
                if not r.get("budget"):
                    mapped = ichud_map.get(r.get("union_key", ""))
                    if mapped:
                        r["budget"] = mapped
                        try:
                            rc = int(str(r["orig"][1]).strip())
                        except Exception:
                            rc = 0
                        _tk_only, _bn_only, _ = _lists_for_year(run.get("_school_ctx", {}).get("academic_year"))
                        if rc in _tk_only:
                            r["stage"] = "תיכון"
                        elif rc in _bn_only:
                            r["stage"] = "חטיבת ביניים"
                        else:
                            r["stage"] = ""

        existing_covered: list = tikhnun.get("covered_budgets", [])
        merged_covered = list(set(existing_covered) | set(new_covered))
        tikhnun["covered_budgets"] = merged_covered

        unidentified = [r for r in results_clean if not r.get("budget")]
        if not unidentified:
            perut_rows = ctx.get("perut_rows", [])
            _finalize_tikhnun_metrics(tikhnun, results_clean, budgets_raw, perut_rows)
            if tikhnun.get("budgets"):
                try:
                    _compute_per_budget_yozma(tikhnun["budgets"], perut_rows, results_clean)
                except Exception as _ye:
                    logger.warning("per-budget yozma (classify2) failed: %s", _ye)
                try:
                    _compute_per_budget_nihul_summary(tikhnun["budgets"], perut_rows, results_clean)
                except Exception as _ns:
                    logger.warning("per-budget nihul summary (classify2) failed: %s", _ns)
                try:
                    _propagate_meshuyakh_to_root(tikhnun)
                except Exception as _pe:
                    logger.warning("meshuyakh propagation (classify2) failed: %s", _pe)
                try:
                    _build_and_attach_yozma_breakdown(tikhnun["budgets"], perut_rows, results_clean)
                except Exception as _ybe:
                    logger.warning("per-budget yozma breakdown (classify2) failed: %s", _ybe)
                try:
                    _build_and_attach_nihul_breakdown(tikhnun["budgets"], results_clean)
                except Exception as _nhe:
                    logger.warning("per-budget nihul breakdown (classify2) failed: %s", _nhe)
            try:
                # Always attach, even when empty — see comment in the "classify" branch above.
                tikhnun["per_budget_rejected"] = _build_rejected_from_results_clean(results_clean)
            except Exception as rej_exc:
                logger.warning("per_budget_rejected build failed (classify2): %s", rej_exc)
            try:
                tikhnun["per_budget_no_pdf"] = _build_no_pdf_from_results_clean(results_clean)
            except Exception as nopdf_exc:
                logger.warning("per_budget_no_pdf build failed (classify2): %s", nopdf_exc)
            gefen_paths_rc   = [Path(p) for p in ctx.get("gefen_paths", [])]
            finance_paths_rc = [Path(p) for p in ctx.get("finance_paths", [])]
            finance_type_rc  = ctx.get("finance_type") or run.get("finance_type")
            # The file just uploaded here counts too: it usually covers a budget the original
            # finance file didn't, and leaving it out would report that budget's reports as
            # missing from finance. A file of a different software can't be merged, so that
            # case gets no per-budget results rather than wrong ones.
            if gefen_paths_rc and finance_paths_rc and finance_type_rc == finance_type:
                restore_dir = Path(tempfile.mkdtemp(prefix=f"gefen_retry_{run_id}_"))
                try:
                    gefen_paths_rc, finance_paths_rc = _restore_zihuy_paths(run, gefen_paths_rc, finance_paths_rc, restore_dir)
                    _rc_stage = _get_school_stage(run.get("_school_ctx", {}).get("gefen_account_id"))
                    df_gefen_rc, _, _ = _load_gefen_files(gefen_paths_rc, run.get("_school_ctx", {}).get("academic_year"))
                    per_combo = _run_per_combo_reconciliation(
                        df_gefen_rc, finance_paths_rc + tmp_paths, finance_type_rc,
                        results_clean, _get_finance_col_map(finance_type_rc),
                        school_stage=_rc_stage,
                        academic_year=run.get("_school_ctx", {}).get("academic_year"),
                    )
                    if per_combo:
                        # Merged for the same reason as in classify_rows.
                        run["per_combo_results"] = {**(run.get("per_combo_results") or {}), **per_combo}
                except Exception as exc:
                    logger.warning("per_combo_results in retry_finance failed: %s", exc)
                finally:
                    _shutil.rmtree(restore_dir, ignore_errors=True)

            for k in ("pending_identification", "unidentified_rows", "available_budgets", "_zihuy_ctx",
                      "needs_finance_upload", "missing_budgets", "covered_budgets", "finance_invalid_reason"):
                tikhnun.pop(k, None)
            run[tikhnun_key] = tikhnun
            if tikhnun_key != "tikhnun":
                run["tikhnun"] = run.get("tikhnun_tikkon") or run.get("tikhnun_beinayim")
            school_ctx = run.get("_school_ctx", {})
            if school_ctx.get("school_id"):
                _save_check_log(
                    run_id,
                    school_ctx.get("user_id", ""),
                    school_ctx["school_id"],
                    school_ctx.get("gefen_account_id"),
                    run.get("saved_log_id") or school_ctx.get("update_log_id"),
                    run_data=run,
                    academic_year=school_ctx.get("academic_year"),
                )
            _update_run(run_id, run)
            return {"pending": False, "tikhnun": tikhnun, "per_combo_results": run.get("per_combo_results")}

        covered_set = set(merged_covered)
        missing_budgets = [b for b in plan_budget_norms if b not in covered_set]
        needs_upload = bool(missing_budgets) or bool(invalid_reason)
        tikhnun["needs_finance_upload"] = needs_upload
        tikhnun["missing_budgets"] = missing_budgets
        tikhnun["finance_invalid_reason"] = invalid_reason
        tikhnun["unidentified_rows"] = [
            {
                "union_key":   r.get("union_key", ""),
                "invoice":     str(r["orig"][4]).strip()  if r.get("orig") and r["orig"][4]  is not None else "",
                "date":        str(r["orig"][5]).strip()  if r.get("orig") and r["orig"][5]  is not None else "",
                "supplier":    str(r["orig"][6]).strip()  if r.get("orig") and r["orig"][6]  is not None else "",
                "amount":      str(r["orig"][11]).strip() if r.get("orig") and r["orig"][11] is not None else "",
                "report_code": str(r["orig"][1]).strip()  if r.get("orig") and r["orig"][1]  is not None else "",
            }
            for r in unidentified
        ]
        ctx["results_clean"] = results_clean
        tikhnun["_zihuy_ctx"] = ctx
        run[tikhnun_key] = tikhnun
        _update_run(run_id, run)
        return {"pending": True, "tikhnun": tikhnun}

    finally:
        for p in tmp_paths:
            try:
                p.unlink()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Background processing pipeline
# ---------------------------------------------------------------------------

def _record_check_activity(db, log_id: str, run_id: str, user_id: str, kind: str, at: str | None, files: dict) -> None:
    """Appends (or replaces, keyed by run_id) one event in check_logs.activity — the
    per-check "who did what, when" trail shown in the history table's "מבצע הבדיקה"
    column. Keyed by run_id because _save_check_log runs more than once for the same
    run (process, then classify/retry-finance), which must not look like extra updates.
    Callers wrap this in a non-fatal try: it must never affect saving the check itself."""
    cur = db.table("check_logs").select("activity").eq("id", log_id).execute()
    existing = (cur.data or [{}])[0].get("activity") or []
    # A repeat save for the same run (e.g. classify after a new check's first save, which
    # callers pass as update_log_id) keeps the run's original kind and timestamp.
    prev = next((e for e in existing if e.get("run_id") == run_id), None)
    events = [e for e in existing if e.get("run_id") != run_id]
    events.append({
        "run_id": run_id,
        "user_id": (prev or {}).get("user_id") or user_id or None,
        "at": (prev or {}).get("at") or at or datetime.now(timezone.utc).isoformat(),
        "kind": (prev or {}).get("kind") or kind,
        "files": files,
    })
    events.sort(key=lambda e: e.get("at") or "")
    db.table("check_logs").update({"activity": events}).eq("id", log_id).execute()


def _save_check_log(run_id: str, user_id: str, school_id: str, gefen_account_id: str | None, update_log_id: str | None = None, run_data: dict | None = None, academic_year: str | None = None) -> None:
    run = run_data if run_data is not None else (_get_run(run_id) or {})
    if run.get("status") not in ("done", "saving"):
        return
    summary = run.get("summary", {})
    try:
        gefen_file_names = [f.get("filename") for f in summary.get("gefen_files", []) if f.get("filename")]
        finance_file_name = summary.get("finance_file", {}).get("filename") if not run.get("gefen_only") else None

        summary_to_save = {**summary}
        summary_to_save["gefen_only"] = run.get("gefen_only", False)
        summary_to_save["tikhnun_only"] = run.get("tikhnun_only", False)
        summary_to_save["finance_type"] = run.get("finance_type")
        summary_to_save["run_id"] = run_id
        summary_to_save["stored_file_paths"] = run.get("stored_file_paths")
        summary_to_save["stage_override"] = run.get("stage_override")
        summary_to_save["per_combo_results"] = run.get("per_combo_results")

        tikhnun = run.get("tikhnun")
        if tikhnun and isinstance(tikhnun, dict):
            tikhnun_clean = {k: v for k, v in tikhnun.items() if k != "_zihuy_ctx"}
            if "overview" in tikhnun_clean:
                summary_to_save["tikhnun_overview"] = tikhnun_clean["overview"]
            summary_to_save["tikhnun_result"] = tikhnun_clean
        summary_to_save["has_tikhnun"] = bool(tikhnun and isinstance(tikhnun, dict) and not tikhnun.get("error"))

        tikhnun_tikkon = run.get("tikhnun_tikkon")
        if tikhnun_tikkon:
            summary_to_save["tikhnun_tikkon_result"] = {k: v for k, v in tikhnun_tikkon.items() if k != "_zihuy_ctx"}

        tikhnun_beinayim = run.get("tikhnun_beinayim")
        if tikhnun_beinayim:
            summary_to_save["tikhnun_beinayim_result"] = {k: v for k, v in tikhnun_beinayim.items() if k != "_zihuy_ctx"}

        tikhnun_filenames = run.get("tikhnun_filenames", [])
        if tikhnun_filenames:
            summary_to_save["tikhnun_filenames"] = tikhnun_filenames

        rows_rejected = run.get("rows_gefen_rejected")
        if rows_rejected is not None:
            summary_to_save["rows_gefen_rejected"] = rows_rejected

        rows_no_pdf = run.get("rows_gefen_no_pdf")
        if rows_no_pdf is not None:
            summary_to_save["rows_gefen_no_pdf"] = rows_no_pdf

        db = get_admin_client()
        rows_fn = run.get("rows_finance_not_gefen")
        rows_gn = run.get("rows_gefen_not_finance")
        log_fields = {
            "finance_file_name": finance_file_name,
            "gefen_file_names": gefen_file_names,
            "in_finance_not_gefen_count": summary.get("in_finance_not_gefen", 0),
            "in_gefen_not_finance_count": summary.get("in_gefen_not_finance", 0),
            "in_finance_not_gefen_sum": _sum_display_amounts(rows_fn),
            "in_gefen_not_finance_sum": _sum_display_amounts(rows_gn),
            "summary": summary_to_save,
            "rows_finance_not_gefen": rows_fn,
            "rows_gefen_not_finance": rows_gn,
        }

        if update_log_id:
            # Safety: if this update is gefen-only (no finance file), preserve any existing
            # finance data from the original log so a partial re-upload can't wipe kasafim data.
            if run.get("gefen_only"):
                try:
                    orig = db.table("check_logs").select(
                        "finance_file_name, in_finance_not_gefen_count, in_finance_not_gefen_sum, rows_finance_not_gefen"
                    ).eq("id", update_log_id).single().execute()
                    if orig.data and orig.data.get("finance_file_name"):
                        log_fields["finance_file_name"] = orig.data["finance_file_name"]
                        log_fields["in_finance_not_gefen_count"] = orig.data.get("in_finance_not_gefen_count") or 0
                        log_fields["in_finance_not_gefen_sum"] = orig.data.get("in_finance_not_gefen_sum") or 0.0
                        log_fields["rows_finance_not_gefen"] = orig.data.get("rows_finance_not_gefen")
                except Exception as merge_exc:
                    logger.warning("Could not merge original finance data for %s: %s", update_log_id, merge_exc)
            db.table("check_logs").update(log_fields).eq("id", update_log_id).execute()
            saved_run_at = None
            try:
                r = db.table("check_logs").select("run_at").eq("id", update_log_id).single().execute()
                saved_run_at = (r.data or {}).get("run_at")
            except Exception:
                pass
        else:
            result = db.table("check_logs").insert({
                "school_id": school_id,
                "gefen_account_id": gefen_account_id,
                "run_by": user_id,
                "academic_year": academic_year or DEFAULT_ACADEMIC_YEAR,
                **log_fields,
            }).execute()
            saved_run_at = None
            if result.data:
                run["saved_log_id"] = result.data[0]["id"]
                saved_run_at = result.data[0].get("run_at")
                _update_run(run_id, run)

        try:
            activity_log_id = update_log_id or run.get("saved_log_id")
            if activity_log_id:
                _record_check_activity(
                    db, activity_log_id, run_id, user_id,
                    "updated" if update_log_id else "created",
                    None if update_log_id else saved_run_at,
                    {
                        "tikhnun": run.get("tikhnun_filenames") or [],
                        "gefen": gefen_file_names,
                        "finance": finance_file_name,
                    },
                )
        except Exception as act_exc:
            logger.warning("check activity record failed for log %s (non-fatal): %s", update_log_id or run.get("saved_log_id"), act_exc)

        year_final = academic_year or DEFAULT_ACADEMIC_YEAR
        _save_check_metrics(db, school_id, gefen_account_id, year_final, run)
        _maybe_auto_update_goals(db, school_id, gefen_account_id, year_final, run, user_id, saved_run_at)
    except Exception as exc:
        logger.error("Failed to save check_log for run %s: %s", run_id, exc)


_STAGE_TO_DIVISION_TYPE = {"תיכון": "tikkon", "חטיבת ביניים": "beinayim", "יסודי": "yesodi"}


def _parse_amount_str(s) -> float:
    """Mirrors the frontend's sumRowsAmount() (ResultsView.jsx) — parses a Hebrew-formatted
    'סכום' display string (e.g. '1,234.56') into a float, defaulting to 0 on any failure."""
    try:
        return float(str(s or "0").replace(",", "")) or 0.0
    except (TypeError, ValueError):
        return 0.0


def _find_combo_for_budget(per_combo_results: dict, budget_name: str, division_type: str) -> dict | None:
    """Finds the reconciliation combo matching (budget_name, division_type). Combos are keyed
    by normalized budget + Hebrew stage label, not by division_type directly, so we map stage
    to division_type first; if that's ambiguous, fall back to the sole budget-name match."""
    if not per_combo_results:
        return None
    candidates = [c for c in per_combo_results.values() if c.get("budget") == budget_name]
    if not candidates:
        return None
    if division_type == "combined" and len(candidates) > 1:
        # One account spanning both divisions — its gaps are every stage's gaps of the budget.
        return {
            "in_finance_not_gefen": [r for c in candidates for r in c.get("in_finance_not_gefen", [])],
            "in_gefen_not_finance": [r for c in candidates for r in c.get("in_gefen_not_finance", [])],
        }
    for c in candidates:
        if _STAGE_TO_DIVISION_TYPE.get(c.get("stage")) == division_type:
            return c
    return candidates[0] if len(candidates) == 1 else None


def _compute_check_metrics_rows(school_id: str, gefen_account_id: str | None, academic_year: str, run: dict, db=None) -> list[dict]:
    """Pure computation of check_metrics rows (one per division+budget) from a run/summary-like
    dict — shared by the live save path (_save_check_metrics) and the one-time backfill script,
    so both stay perfectly consistent. `db` is only needed to resolve a single-division school's
    division_type from gefen_accounts (or, failing that, run["summary"]["division"] / school.stage)
    when not already known via tikhnun_tikkon/tikhnun_beinayim."""
    division_results = []
    tikkon = run.get("tikhnun_tikkon")
    beinayim = run.get("tikhnun_beinayim")
    if tikkon or beinayim:
        if tikkon:
            division_results.append(("tikkon", tikkon))
        if beinayim:
            division_results.append(("beinayim", beinayim))
        # A single-division result (a split sub-run) is saved under its own account's
        # division_type — e.g. the non-elyona file of a יסודי + עליונה school is "yesodi".
        if len(division_results) == 1 and db is not None and gefen_account_id:
            acc = db.table("gefen_accounts").select("division_type").eq("id", gefen_account_id).execute().data or []
            account_division = (acc[0] if acc else {}).get("division_type")
            if account_division and account_division != division_results[0][0]:
                division_results = [(account_division, division_results[0][1])]
    else:
        tikhnun = run.get("tikhnun")
        if tikhnun and isinstance(tikhnun, dict) and not tikhnun.get("error"):
            division_type = run.get("division_type")
            if not division_type and db is not None and gefen_account_id:
                acc = db.table("gefen_accounts").select("division_type").eq("id", gefen_account_id).single().execute()
                division_type = (acc.data or {}).get("division_type")

            school_stage = None
            if not division_type and db is not None and school_id:
                sch = db.table("schools").select("stage").eq("id", school_id).single().execute()
                school_stage = (sch.data or {}).get("stage")

            # Some checks (saved before a school had a gefen_accounts row, or run through the
            # older single-division-at-a-time flow) carry no gefen_account_id at all — but the
            # gefen file's own division was still detected and stored in summary.division
            # ("tikkon"/"beinayim"). That detector has no concept of "יסודי" at all (יסודי
            # schools reuse ביניים's report codes and get bucketed there by convention), so for
            # a school whose stage is genuinely yesodi this signal would be actively wrong —
            # only trust it when the school isn't declared single-division-יסודי.
            if not division_type and school_stage != "yesodi":
                run_division = (run.get("summary") or {}).get("division")
                if run_division in ("tikkon", "beinayim"):
                    # With Gefen accounts the detected file division names the account it fits
                    # (e.g. the non-elyona file of a יסודי + עליונה school is "yesodi"); when
                    # two accounts fit it equally, the check can't be attributed — skip it.
                    school_accs = (
                        gefen_accounts.year_view(db, school_id, academic_year)["active"]
                        if (db is not None and school_id) else []
                    )
                    if school_accs:
                        fit = gefen_accounts.resolve_bucket_account(school_accs, run_division, None)
                        division_type = fit["division_type"] if fit else None
                    else:
                        division_type = run_division

            # Last resort: only safe when the school has at most one real gefen_account — with
            # 2+ accounts we can't tell which division an orphaned check belongs to, so we skip
            # it rather than misattribute it to an arbitrary one (school.stage isn't even a valid
            # single division for "sheshshnati" schools).
            if not division_type and db is not None and school_id:
                accs = db.table("gefen_accounts").select("division_type").eq("school_id", school_id).execute()
                acc_rows = accs.data or []
                if len(acc_rows) == 1:
                    division_type = acc_rows[0].get("division_type")
                elif len(acc_rows) == 0 and school_stage in ("tikkon", "beinayim", "yesodi", "other"):
                    division_type = school_stage

            if division_type:
                division_results.append((division_type, tikhnun))

    per_combo_results = run.get("per_combo_results") or {}

    rows_to_save = []
    for division_type, tikhnun_result in division_results:
        if not isinstance(tikhnun_result, dict) or tikhnun_result.get("error"):
            continue
        budgets = tikhnun_result.get("budgets")
        overview = tikhnun_result.get("overview") or {}
        per_budget_rejected = tikhnun_result.get("per_budget_rejected") or {}
        per_budget_no_pdf = tikhnun_result.get("per_budget_no_pdf") or {}
        partial_rows = tikhnun_result.get("partial_rows") or []

        def _extra_metrics(budget_name: str) -> dict:
            rejected = per_budget_rejected.get(budget_name, [])
            no_pdf = per_budget_no_pdf.get(budget_name, [])
            partial = [r for r in partial_rows if r.get("budget") == budget_name]
            combo = _find_combo_for_budget(per_combo_results, budget_name, division_type)
            fin_not_gefen = combo.get("in_finance_not_gefen", []) if combo else []
            gefen_not_fin = combo.get("in_gefen_not_finance", []) if combo else []
            return {
                "rejected_count": len(rejected),
                "rejected_sum": sum(_parse_amount_str(r.get("סכום")) for r in rejected),
                "no_pdf_count": len(no_pdf),
                "no_pdf_sum": sum(_parse_amount_str(r.get("סכום")) for r in no_pdf),
                "partial_count": len(partial),
                "partial_sum": sum(r.get("hefresh") or 0 for r in partial),
                "finance_not_gefen_count": len(fin_not_gefen),
                "finance_not_gefen_sum": sum(_parse_amount_str(r.get("סכום")) for r in fin_not_gefen),
                "gefen_not_finance_count": len(gefen_not_fin),
                "gefen_not_finance_sum": sum(_parse_amount_str(r.get("סכום")) for r in gefen_not_fin),
            }

        if budgets:
            for bud in budgets:
                bud_overview = bud.get("overview") or {}
                budget_name = bud.get("name") or "כללי"
                row = {
                    "school_id": school_id,
                    "gefen_account_id": gefen_account_id,
                    "division_type": division_type,
                    "budget_name": budget_name,
                    "academic_year": academic_year,
                    # Plan-file-derived — safe to always update, regardless of whether this
                    # run's doch/finance files happened to cover this specific budget.
                    "pct_plan": bud_overview.get("pct_plan"),
                    "pct_divuach": bud_overview.get("pct_divuach"),
                    "budget_amount": bud_overview.get("budget"),
                    "planned_amount": bud_overview.get("planned"),
                    "fixed_gap_abs": bud_overview.get("fixed_gap_abs"),
                    "flexible_remaining": bud_overview.get("flexible_remaining"),
                    "sum_chayav": bud_overview.get("sum_chayav"),
                    "sum_divuach": bud_overview.get("sum_divuach"),
                }
                # Doch/finance-run-scoped fields — only include (and thus only overwrite in
                # the upsert) when THIS run actually analyzed this budget; otherwise omit them
                # entirely so the previous good values already in check_metrics are preserved
                # instead of being silently zeroed out.
                if bud_overview.get("doch_analyzed", True):
                    row["pct_tanuz"] = bud_overview.get("pct_tanuz")
                    row.update(_extra_metrics(budget_name))
                rows_to_save.append(row)
        elif overview:
            budget_amt = overview.get("budget") or 0
            planned_amt = overview.get("planned") or 0
            budget_name = "כללי"
            row = {
                "school_id": school_id,
                "gefen_account_id": gefen_account_id,
                "division_type": division_type,
                "budget_name": budget_name,
                "academic_year": academic_year,
                "pct_plan": (planned_amt / budget_amt) if budget_amt else None,
                "pct_divuach": overview.get("pct_divuach"),
                "budget_amount": overview.get("budget"),
                "planned_amount": overview.get("planned"),
                "fixed_gap_abs": overview.get("fixed_gap_abs"),
                "flexible_remaining": overview.get("flexible_remaining"),
                "sum_chayav": overview.get("sum_chayav"),
                "sum_divuach": overview.get("sum_divuach"),
            }
            if overview.get("doch_analyzed", True):
                row["pct_tanuz"] = overview.get("pct_tanuz")
                row.update(_extra_metrics(budget_name))
            rows_to_save.append(row)

    return rows_to_save


def _save_check_metrics(db, school_id: str, gefen_account_id: str | None, academic_year: str, run: dict) -> None:
    """Upsert flattened planning/reporting/reconciliation metrics into check_metrics, one row
    per division+budget, so the dashboard can query them directly instead of parsing
    check_logs.summary JSON. Non-fatal: must never break check_log saving."""
    try:
        rows_to_save = _compute_check_metrics_rows(school_id, gefen_account_id, academic_year, run, db=db)
        for row in rows_to_save:
            db.table("check_metrics").upsert(
                row, on_conflict="school_id,division_type,budget_name,academic_year"
            ).execute()
    except Exception as exc:
        logger.warning("check_metrics enrichment failed (non-fatal) for school %s: %s", school_id, exc)


def _maybe_auto_update_goals(db, school_id: str, gefen_account_id: str | None, academic_year: str,
                             run: dict, user_id: str | None, check_run_at: str | None) -> None:
    """After a check is saved, auto-update the school_goals 'עמידה ביעד' toggles from its
    findings — gated by organizations.goal_auto_update_enabled. Fires one summary popup
    (bottom-left, ephemeral — see GoalUpdatePopup / get_notifications) to the user who ran
    the check when at least one goal meaningfully changed. Non-fatal."""
    try:
        from goals_logic import apply_goal_automation, fmt_check_dt, normalize_metric_rows

        org_id = None
        school_name = ""
        try:
            sch = db.table("schools").select("org_id, name").eq("id", school_id).single().execute()
            org_id = (sch.data or {}).get("org_id")
            school_name = (sch.data or {}).get("name") or ""
        except Exception:
            pass
        org_flag_on = True
        if org_id:
            try:
                org = db.table("organizations").select("goal_auto_update_enabled").eq("id", org_id).single().execute()
                org_flag_on = (org.data or {}).get("goal_auto_update_enabled", True)
            except Exception:
                org_flag_on = True
        if not org_flag_on:
            return
        # No accounts: the division would be a guess (יסודי vs חט"ב share report codes) and
        # the יעדים tab can't show it. Goals are filled once accounts are set
        # (schools_router._rebuild_goals_after_accounts_defined).
        if gefen_accounts.has_no_accounts(db, school_id):
            return

        metric_rows = normalize_metric_rows(_compute_check_metrics_rows(school_id, gefen_account_id, academic_year, run, db=db))
        changes = apply_goal_automation(
            db, school_id=school_id, metric_rows=metric_rows, check_run_at=check_run_at,
            academic_year=academic_year, org_flag_on=org_flag_on,
        )
        if changes and user_id:
            n = len(changes)
            head = "יעד אחד עודכן" if n == 1 else f"{n} יעדים עודכנו"
            try:
                db.table("notifications").insert({
                    "recipient_id": user_id,
                    "type": "goal_auto_updated",
                    "school_id": school_id,
                    "data": {
                        "title": f"{head} אוטומטית לפי הבדיקה מיום {fmt_check_dt(check_run_at)}",
                        "deeplink": f"/school/{school_id}?tab=goals&year={academic_year}",
                        "count": n,
                        "school_name": school_name,
                        "check_dt": fmt_check_dt(check_run_at),
                        "goals": [
                            {
                                "label": c["label"],
                                "division_type": c["division_type"],
                                "budget_name": c["budget_name"],
                                "met": c["met"],
                            }
                            for c in changes
                        ],
                    },
                }).execute()
            except Exception as exc:
                logger.warning("goal_auto_updated notification failed (non-fatal): %s", exc)
    except Exception as exc:
        logger.warning("auto goal update failed (non-fatal) for school %s: %s", school_id, exc)


def _without_placeholder_doch_rows(results_clean: list) -> list:
    """Drops doch rows that list a planned response with nothing reported against it: no report
    code, invoice, supplier or amount. They can't be identified, and the classification screen
    would show them as all-dashes rows blocking the check from being saved, though no answer
    there changes any number. Identified rows are never touched, and this runs after identify()
    so its sequence rules still see the file as it is."""
    def is_placeholder(r: dict) -> bool:
        orig = r.get("orig") or ()
        if r.get("budget") or len(orig) <= 11:
            return False
        return all(orig[i] is None or not str(orig[i]).strip() for i in (1, 4, 6, 11))

    return [r for r in results_clean if not is_placeholder(r)]


def _any_tikhnun_pending(run_dict: dict) -> bool:
    return any(
        (run_dict.get(k) or {}).get("pending_identification")
        for k in ("tikhnun", "tikhnun_tikkon", "tikhnun_beinayim")
    )


def _kesafim_declared_budget_raw(rows: list) -> str | None:
    """Returns the raw (un-normalized) "סוג תקציב" value declared for a Kesafim2000
    export, regardless of layout:
    - block layout: declared once, on the first "קוד גפן" block header row, at index 4.
    - flat layout (see kesafim_processor._is_flat_layout): declared per data row, in
      the column whose header is "סוג תקציב" — every row carries the same value for
      a given export, same as the block layout's single declaration.
    Returns "" (not None) when the declaration mechanism exists but is empty — a
    block header with a blank budget cell, or a flat export whose "סוג תקציב" column
    has no value in any data row (i.e. a "general" export not filtered by budget).
    This must match between layouts: _kesafim_budget_scoped treats "" as "unscoped"
    (blocking) but None as "couldn't determine" (fail-open), so a flat export with no
    budget declared anywhere has to come back as "" too, or that export silently
    skips the unscoped-budget block.
    Returns None only when there's no way to tell at all — the block marker/flat
    budget column isn't present, or there are no data rows to read (caller decides
    how to fall back in that case). Shared by every kesafim2000 budget-detection call
    site (_kesafim_budget_scoped, _build_finance_ichud_budget_map,
    _split_finance_kesafim) so a layout only needs to be taught here once."""
    from logic.kesafim_processor import _is_flat_layout, _FLAT_HEADER_TO_FIELD, _csv_unquote

    if not rows:
        return None

    if _is_flat_layout(rows):
        header = [_csv_unquote(c) for c in rows[0]]
        budget_idx = None
        for i, cell in enumerate(header):
            if _FLAT_HEADER_TO_FIELD.get(cell.strip()) == "budget_type":
                budget_idx = i
                break
        if budget_idx is None:
            return None
        found_data_row = False
        for parts in rows[1:]:
            if not parts or not parts[0].strip():
                continue
            found_data_row = True
            raw = _csv_unquote(parts[budget_idx]) if budget_idx < len(parts) else ""
            if raw:
                return raw
        return "" if found_data_row else None

    for parts in rows:
        if parts[0] == "קוד גפן":
            return parts[4].strip() if len(parts) > 4 else ""
    return None


def _build_finance_ichud_budget_map(
    finance_paths: list[Path], finance_type: str | None, plan_budgets: list[str]
) -> tuple[dict[str, str], list[str], list[str], str | None]:
    """Build a mapping from ichud key → normalized budget name using finance file(s).
    Returns (ichud_to_budget, warnings, covered_budgets, invalid_reason).
    covered_budgets: budget names (normalized) that the uploaded file(s) cover.
    invalid_reason: human-readable reason why the file cannot be used for cross-ref (else None).
    """
    from zihuy_core import normalize_budget_name as _norm_bname

    ichud_to_budget: dict[str, str] = {}
    warnings: list[str] = []
    covered_set: set[str] = set()
    invalid_reason: str | None = None

    if not finance_paths or not finance_type:
        return ichud_to_budget, warnings, [], None

    def _norm_key_amount(val) -> str:
        if not val:
            return ""
        s = str(val).replace(",", "").strip()
        try:
            f = float(s)
            return str(int(f)) if f == int(f) else f"{f:.2f}".rstrip("0").rstrip(".")
        except Exception:
            return s

    if finance_type == "kesafim2000":
        for fpath in finance_paths:
            try:
                # Supports both the classic .xls (TSV/iso-8859-8) export and a
                # genuine .xlsx re-save of it — see _read_kesafim_rows.
                rows = _read_kesafim_rows(str(fpath))
                if not rows:
                    continue
                e1_val = _kesafim_declared_budget_raw(rows)
                budget_norm = _norm_bname(e1_val) if e1_val else None

                if not budget_norm:
                    if len(plan_budgets) == 1:
                        budget_norm = plan_budgets[0]
                    else:
                        missing = ", ".join(plan_budgets)
                        warnings.append(
                            f"קובץ כספים2000 שהועלה אינו מסונן לפי תקציב. "
                            f"לזיהוי ודאי נדרשים קבצים נפרדים עבור: {missing}"
                        )
                        if not invalid_reason:
                            invalid_reason = "קובץ כספים2000 אינו מסונן לפי תקציב — יש להעלות קובץ נפרד לכל תקציב."
                        continue

                covered_set.add(budget_norm)

                # Kesafim2000's classic export is organized in blocks, each preceded
                # by its own "קוד גפן X ..." header line and its own column-header
                # row (report_code lives in that block header, not in a per-row
                # column) — a newer flat-table export layout is also supported (see
                # kesafim_processor._parse_flat), with report_code as a per-row
                # column instead. Reading raw rows at fixed indices here (as this
                # code used to) silently reads the wrong fields for the block layout
                # (e.g. row[1] is the supplier NAME, not the report code) and
                # produces ichud keys that can never match a doch row's union_key.
                # load_kesafim() already
                # parses the block structure correctly and builds the exact same
                # "supplier-invoice-report_code-amount" ichud key doch rows use —
                # reuse it instead of re-deriving it from raw rows (same pattern as
                # _split_finance_kesafim below, which already does this correctly).
                df = load_kesafim(str(fpath))
                for _, drow in df.iterrows():
                    supplier    = str(drow.get("supplier") or "").strip()
                    report_code = str(drow.get("report_code") or "").strip()
                    invoice     = str(drow.get("invoice_number") or "").strip()
                    amount      = drow.get("amount") or ""
                    if supplier and report_code and invoice and amount:
                        ichud_to_budget[drow["ichud"]] = budget_norm
            except Exception as exc:
                logger.error("Failed to build ichud map from kesafim2000 %s: %s", fpath, exc)

    elif finance_type == "payscool":
        from openpyxl import load_workbook as _lw

        for fpath in finance_paths:
            try:
                wb = _lw(str(fpath), read_only=True)
                for sheet_name in wb.sheetnames:
                    budget_norm = _payscool_sheet_budget(wb[sheet_name], sheet_name)
                    if not budget_norm or budget_norm not in _KNOWN_BUDGET_NAMES:
                        continue

                    covered_set.add(budget_norm)
                    ws = wb[sheet_name]
                    rows = list(ws.iter_rows(values_only=True))
                    if not rows:
                        continue

                    header_idx = None
                    for i, row in enumerate(rows[:6]):
                        if row and any(str(c).strip() == "סעיף" for c in row if c is not None):
                            header_idx = i
                            break
                    if header_idx is None:
                        continue

                    hdr = [str(c).strip() if c is not None else "" for c in rows[header_idx]]
                    try:
                        sif_col = hdr.index("סעיף")
                        hp_col  = hdr.index("ח.פ")
                        inv_col = hdr.index("מספר חשבונית")
                        amt_col = next(
                            i for i, h in enumerate(hdr) if 'סה"כ' in h and 'לסעיף' in h
                        )
                    except (ValueError, StopIteration):
                        continue

                    stat_col = hdr.index("סטטוס חשבונית") if "סטטוס חשבונית" in hdr else None

                    for row in rows[header_idx + 1:]:
                        if not row or all(c is None for c in row):
                            continue
                        if stat_col is not None and row[stat_col] == "מבוטלת":
                            continue
                        sif = str(row[sif_col]).strip() if row[sif_col] is not None else ""
                        m   = re.search(r'\((\d+)\)', sif)
                        if not m:
                            continue
                        report_code = m.group(1)
                        supplier    = str(row[hp_col]).strip()  if row[hp_col]  is not None else ""
                        invoice     = canonical_payscool_invoice(row[inv_col])
                        amount      = _norm_key_amount(row[amt_col])
                        if supplier and invoice and report_code and amount:
                            key = f"{supplier}-{invoice}-{report_code}-{amount}"
                            ichud_to_budget[key] = budget_norm
                wb.close()
            except Exception as exc:
                logger.error("Failed to build ichud map from payscool %s: %s", fpath, exc)

    elif finance_type == "schoolcash":
        from openpyxl import load_workbook as _lw

        for fpath in finance_paths:
            try:
                wb = _lw(str(fpath), read_only=True)
                ws = wb.active
                rows_list = list(ws.iter_rows(values_only=True))
                if not rows_list:
                    wb.close()
                    continue

                hdr = [str(c).strip() if c is not None else "" for c in rows_list[0]]
                supplier_col = inv_col = sif_col = amt_col = None
                budget_col   = 8  # column I (0-indexed)

                for i, h in enumerate(hdr):
                    if h == "עוסק מורשה":    supplier_col = i
                    elif h == "מספר חשבונית": inv_col = i
                    elif "סעיף" in h and "גפ" in h and "תיאור" not in h: sif_col = i
                    elif h == "סכום":        amt_col = i

                if any(c is None for c in [supplier_col, inv_col, sif_col, amt_col]):
                    wb.close()
                    continue

                budgets_seen: set[str] = set()
                for row in rows_list[1:]:
                    if not row or all(c is None for c in row):
                        continue
                    budget_raw  = str(row[budget_col]).strip() if len(row) > budget_col and row[budget_col] is not None else ""
                    budget_norm = _norm_bname(budget_raw) if budget_raw else None
                    if budget_norm:
                        budgets_seen.add(budget_norm)
                    supplier    = str(row[supplier_col]).strip() if row[supplier_col] is not None else ""
                    invoice     = str(row[inv_col]).strip()      if row[inv_col]       is not None else ""
                    report_code = str(row[sif_col]).strip()      if row[sif_col]       is not None else ""
                    amount      = _norm_key_amount(row[amt_col])
                    if supplier and invoice and report_code and amount and budget_norm:
                        key = f"{supplier}-{invoice}-{report_code}-{amount}"
                        ichud_to_budget[key] = budget_norm

                covered_set.update(budgets_seen)
                missing = [b for b in plan_budgets if b not in budgets_seen]
                if missing and budgets_seen:
                    warnings.append(
                        f"קובץ סקולקאש מכיל תקציב/ים: {', '.join(budgets_seen)}. "
                        f"לזיהוי ודאי ייתכן שנדרש קובץ גם עבור: {', '.join(missing)}"
                    )
                wb.close()
            except Exception as exc:
                logger.error("Failed to build ichud map from schoolcash %s: %s", fpath, exc)

    return ichud_to_budget, warnings, list(covered_set), invalid_reason


# ₪ per budget — rounding differences in these sums are agorot or single shekels.
_BALANCE_TOLERANCE = 10.0


def _partial_integrity_warnings(
    budgets_raw: list,
    doch_budget_norms: set,
    exec_sums: dict,
    credited: dict,
    school_code=None,
) -> dict:
    """Integrity checks behind "דיווח חסר", per budget → {kind: ₪}.

    - double_credit: more was credited to plans than the doch holds for the budget
      (one report counted for two plans — hides a gap).
    - unmatched: reports of the budget that no plan was credited with (a plan may be
      shown as missing although it was reported).
    - misattributed: the doch's total differs from the plan file's "סכום שדווח" in
      two or more budgets and the differences cancel out — reports were assigned to
      the wrong budget.
    - files_out_of_sync: the doch's total differs from "סכום שדווח" without such an
      offset — usually a doch and a plan file downloaded at different times.
    """
    warnings: dict[str, dict] = {}
    gaps: dict[str, float] = {}
    for bud in budgets_raw:
        norm = bud["norm_name"]
        if norm not in doch_budget_norms:
            continue
        reported = sum(exec_sums.get(norm, {}).values())
        cred = credited.get(norm, 0.0)
        gaps[norm] = reported - bud["S"]
        if cred - reported > 1:
            warnings.setdefault(norm, {})["double_credit"] = round(cred - reported, 2)
        if reported - cred > _BALANCE_TOLERANCE:
            warnings.setdefault(norm, {})["unmatched"] = round(reported - cred, 2)

    off = {n: g for n, g in gaps.items() if abs(g) > _BALANCE_TOLERANCE}
    kind = "misattributed" if len(off) >= 2 and abs(sum(gaps.values())) <= _BALANCE_TOLERANCE else "files_out_of_sync"
    for n, g in off.items():
        warnings.setdefault(n, {})[kind] = round(g, 2)

    for n, w in warnings.items():
        logger.warning("partial-report integrity: school=%s budget=%s %s", school_code, n, w)
    return warnings


def _finalize_tikhnun_metrics(
    tikhnun_result: dict,
    results_clean: list,
    budgets_raw: list,
    perut_rows: list,
) -> None:
    """Compute per-budget nikuy, pct_tanuz, partial_rows, and budgets list.
    Modifies tikhnun_result in-place.
    """
    from zihuy_core import normalize_budget_name as _norm_bname

    def _to_f(v):
        if v is None:
            return 0.0
        try:
            return float(str(v).replace(",", "").strip())
        except Exception:
            return 0.0

    doch_budget_norms = {
        _norm_bname(r["budget"]) for r in results_clean if r.get("budget")
    }

    # Per-budget nikuy (only when doch results are available)
    if results_clean:
        for bud in budgets_raw:
            norm = bud["norm_name"]
            nadche = lelo_k = overlap = 0.0
            for r in results_clean:
                rb = _norm_bname(r["budget"]) if r.get("budget") else None
                if rb != norm:
                    continue
                orig = r["orig"]
                try:
                    l_val = float(str(orig[11]).replace(",", "").strip()) if orig[11] else 0.0
                except Exception:
                    l_val = 0.0
                if not orig[11] or l_val == 0:
                    continue
                stat   = str(orig[12]).strip() if orig[12] else ""
                fexist = str(orig[13]).strip() if orig[13] else ""
                is_n = stat.startswith("נדחה:")
                is_l = fexist == "לא"
                if is_n: nadche  += l_val
                if is_l: lelo_k  += l_val
                if is_n and is_l: overlap += l_val
            nikuy = nadche + lelo_k - overlap
            sc = bud["sum_chayav"]
            bud["nikuy"]     = nikuy
            bud["pct_tanuz"] = (bud["S"] - nikuy) / sc if sc > 0 else None
            # Explicit marker for callers (e.g. check_metrics) that need to know whether
            # THIS run actually analyzed this budget's doch/finance files — pct_tanuz alone
            # isn't a reliable signal, since it computes a real (non-null) ratio here even
            # for budgets with zero matching rows this run.
            bud["doch_analyzed"] = norm in doch_budget_norms

    # Update overview for doch-relevant budgets
    if doch_budget_norms and "overview" in tikhnun_result:
        relevant = [b for b in budgets_raw if b["norm_name"] in doch_budget_norms]
        if relevant:
            total_sc    = sum(b["sum_chayav"] for b in relevant)
            total_nikuy = sum(b.get("nikuy") or 0.0 for b in relevant)
            total_s     = sum(b["S"] for b in relevant)
            tikhnun_result["overview"]["sum_chayav"] = total_sc
            tikhnun_result["overview"]["pct_tanuz"]  = (
                (total_s - total_nikuy) / total_sc if total_sc > 0 else None
            )
    if "overview" in tikhnun_result:
        tikhnun_result["overview"]["doch_analyzed"] = bool(doch_budget_norms)

    # Rebuild partial_rows
    _balance_warnings: dict[str, dict] = {}
    # {(budget_norm, plan_key, report_code): reported} of every plan (not only the
    # partial ones) — the "תקציב קבוע" drill-down reads it. None = no doch.
    _plan_divuach: dict | None = None
    if doch_budget_norms and results_clean and "partial_rows" in tikhnun_result:
        _plan_divuach = {}
        from collections import defaultdict as _defdict

        def _pk_perut(r):
            j = str(r[9]).strip() if len(r) > 9 and r[9] else ""
            if j and j != " ":
                return j
            rcode = str(r[17]).strip() if len(r) > 17 and r[17] else ""
            iname = str(r[8]).strip()  if len(r) > 8  and r[8]  else ""
            return f"{rcode}-{iname}"

        # NARROW ADDITIVE FALLBACK: when col J (מספר מענה) is blank, the plan-side
        # key falls back to the full report-code+name text above, which fails to
        # match the doch-side key whenever the doch description carries the
        # program number as a leading prefix instead (e.g. plan "... - 53448" vs
        # doch "53448-..."). Only ever consulted when the primary lookup below is 0.
        def _extract_trailing_plan_num(name: str) -> str | None:
            m = re.search(r"-\s*(\d{3,7})\s*$", name or "")
            return m.group(1) if m else None

        # Per-budget exec sums: {budget_norm: {plan_key: amount}}
        # Must be per-budget to avoid cross-budget contamination when two budgets
        # share the same plan key (same report code + no plan number).
        exec_sums: dict[str, dict[str, float]] = {}
        # Same sums split by report code: a plan planned under several codes must
        # compare each code with what was reported under that code only — the
        # plan-level total credited every code with all the others' reports too,
        # hiding a shortfall in one code behind another code's reports.
        exec_sums_by_code: dict[str, dict[tuple, float]] = {}
        for _zr in results_clean:
            _orig     = _zr["orig"]
            _a        = str(_orig[0]).strip() if _orig[0] else ""
            if "מענה משרדי" in _a:
                continue
            _bud_norm = _norm_bname(_zr.get("budget") or "") if _zr.get("budget") else ""
            if not _bud_norm:
                continue
            _d    = str(_orig[3]).strip() if _orig[3] else ""
            _b    = str(_orig[1]).strip() if _orig[1] else ""
            _left = _d.split("-")[0].strip()
            _pk   = _left if _left.isdigit() else f"{_b}-{_d}"
            _amt  = _to_f(_orig[11]) if _orig[11] is not None else 0.0
            bud_sums = exec_sums.setdefault(_bud_norm, {})
            bud_sums[_pk] = bud_sums.get(_pk, 0.0) + _amt
            _ck = (_pk, _b)
            bud_code_sums = exec_sums_by_code.setdefault(_bud_norm, {})
            bud_code_sums[_ck] = bud_code_sums.get(_ck, 0.0) + _amt

        _fdedup = _ComponentDedup()
        _filtered_plans = []
        for row in perut_rows[1:]:
            raw_bname = str(row[0]).strip() if row[0] else ""
            if _norm_bname(raw_bname) not in doch_budget_norms:
                continue
            col_r = row[17] if len(row) > 17 else None
            if not col_r or not str(col_r).strip():
                continue
            if not _fdedup.counts(row, str(row[17] or "").strip()):
                continue
            _filtered_plans.append(row)

        # Group rows by (A,B,C,D,E,G,H,I,J,O,R) — skipping only col F (funding basket)
        # and col P (partial amount). Same plan split across two baskets will have
        # identical O (total cost) but different F and P values.
        _plan_groups: dict = {}
        for r in _filtered_plans:
            gk = tuple(
                str(r[i]).strip() if (len(r) > i and r[i] is not None) else ""
                for i in [0, 1, 2, 3, 4, 6, 7, 8, 9, 14, 17]
            )
            if gk not in _plan_groups:
                budget_norm = _norm_bname(str(r[0]).strip() if r[0] else "")
                pkey        = _pk_perut(r)
                rcode       = str(r[17]).strip() if r[17] else ""
                name        = str(r[8]).strip()  if r[8]  else ""
                j_val       = str(r[9]).strip()  if len(r) > 9 and r[9] else ""
                mispnum     = j_val if (j_val and j_val != " ") else "אין"
                _plan_groups[gk] = {
                    "tikhnun": 0.0, "rcode": rcode, "name": name,
                    "mispnum": mispnum, "budget_norm": budget_norm, "pkey": pkey,
                }
            _plan_groups[gk]["tikhnun"] += (_to_f(r[13]) if (len(r) > 13 and r[13] is not None) else _to_f(r[15])) if len(r) > 13 else (_to_f(r[15]) if len(r) > 15 else 0.0)

        # Plan rows that are matched against the same reports are compared once,
        # as one row: same budget + plan key + report code. Comparing each row on
        # its own credited every one of them with all the reports (a plan without a
        # number planned in two rows, e.g. 2,280 + 5,250, saw 7,530 reported twice).
        _match_groups: dict = {}
        for g in _plan_groups.values():
            mk = (g["budget_norm"], g["pkey"], g["rcode"])
            if mk not in _match_groups:
                _match_groups[mk] = dict(g)
            else:
                _match_groups[mk]["tikhnun"] += g["tikhnun"]

        # Report codes planned per (budget, plan key). A plan with a single code keeps
        # the plan-level match (a report filed under another code still counts for
        # it, as before); only multi-code plans are matched code by code.
        _codes_per_plan: dict = {}
        for g in _match_groups.values():
            _codes_per_plan.setdefault((g["budget_norm"], g["pkey"]), set()).add(g["rcode"])

        # A multi-code plan's reports filed under a code it wasn't planned with still
        # count for the plan (as they do for a single-code plan): they fill the
        # shortfall of its planned codes, in plan order.
        _plan_leftover: dict = {}
        for (bn, pk), codes in _codes_per_plan.items():
            if len(codes) > 1:
                by_code = exec_sums_by_code.get(bn, {})
                _plan_leftover[(bn, pk)] = exec_sums.get(bn, {}).get(pk, 0.0) - sum(
                    by_code.get((pk, c), 0.0) for c in codes)

        _new_partial = []
        # Per budget: reported amount credited to plans, for the integrity checks below.
        _credited: dict[str, float] = {}
        for g in _match_groups.values():
            tikhnun_v   = g["tikhnun"]
            budget_norm = g["budget_norm"]
            pkey        = g["pkey"]
            if len(_codes_per_plan.get((budget_norm, pkey), ())) > 1:
                divuach = exec_sums_by_code.get(budget_norm, {}).get((pkey, g["rcode"]), 0.0)
                _left = _plan_leftover.get((budget_norm, pkey), 0.0)
                if _left > 0 and divuach < tikhnun_v:
                    _take = min(_left, tikhnun_v - divuach)
                    divuach += _take
                    _plan_leftover[(budget_norm, pkey)] = _left - _take
            else:
                divuach = exec_sums.get(budget_norm, {}).get(pkey, 0.0)
            if divuach == 0.0 and g["mispnum"] == "אין":
                _trail = _extract_trailing_plan_num(g["name"])
                if _trail:
                    divuach = exec_sums.get(budget_norm, {}).get(_trail, divuach)
            _credited[budget_norm] = _credited.get(budget_norm, 0.0) + divuach
            _plan_divuach[(budget_norm, pkey, g["rcode"])] = divuach
            hefresh     = tikhnun_v - divuach
            if hefresh < 1:
                continue
            pct = divuach / tikhnun_v if tikhnun_v > 0 else 0.0
            _new_partial.append({
                "key": pkey, "rcode": g["rcode"], "name": g["name"], "mispnum": g["mispnum"],
                "tikhnun": tikhnun_v, "divuach": divuach, "hefresh": hefresh,
                "pct": pct, "budget": budget_norm,
            })

        # What's left once every planned code is full is over-reporting of the plan,
        # still credited to it — not reports that no plan was matched with.
        for (bn, _pk), _left in _plan_leftover.items():
            if _left > 0:
                _credited[bn] = _credited.get(bn, 0.0) + _left

        _new_partial.sort(key=lambda x: (round(x["pct"], 4), -x["tikhnun"]))
        tikhnun_result["partial_rows"]        = _new_partial
        tikhnun_result["sum_hefresh_partial"] = sum(pr["hefresh"] for pr in _new_partial)
        tikhnun_result["partial_has_issues"]  = bool(_new_partial)

        _balance_warnings.update(_partial_integrity_warnings(
            budgets_raw, doch_budget_norms, exec_sums, _credited, tikhnun_result.get("school_code"),
        ))

    # Build budgets list
    budgets_list = []
    for bud in budgets_raw:
        pct_plan = bud["L"] / bud["H"] if bud["H"] > 0 else 0.0
        budgets_list.append({
            "name":     bud["norm_name"],
            "raw_name": bud["raw_name"],
            "overview": {
                "budget":             bud["H"],
                "planned":            bud["L"],
                "pct_plan":           pct_plan,
                "sum_divuach":        bud["S"],
                "pct_divuach":        bud["T"],
                "sum_chayav":         bud["sum_chayav"],
                "pct_tanuz":          bud.get("pct_tanuz"),
                # Approximate: H - L (kvua correction per-budget is computed separately when available)
                "flexible_remaining": max(bud["H"] - bud["L"], 0.0),
                "doch_analyzed":      bud.get("doch_analyzed", False),
                "machozi_i":          bud.get("machozi_i", 0.0),
                "balance_warning":    _balance_warnings.get(bud["norm_name"]),
            },
        })

    tikhnun_result["budgets"] = budgets_list

    # Compute per-budget fixed_gap_abs and correct flexible_remaining using kvua_rows
    kvua_rows = tikhnun_result.get("kvua_rows") or []
    if kvua_rows and budgets_list:
        from zihuy_core import normalize_budget_name as _nb_kvua
        kvua_by_budget: dict = {}
        for kr in kvua_rows:
            bt = str(kr.get("budget_type") or "").strip()
            nb = _nb_kvua(bt)
            kr["budget_norm"] = nb
            kvua_by_budget[nb] = kvua_by_budget.get(nb, 0.0) + float(kr.get("hefresh") or 0)
        for bdict in budgets_list:
            nb = bdict["name"]
            fixed_gap = abs(kvua_by_budget.get(nb, 0.0))
            ov = bdict.get("overview", {})
            H_i = float(ov.get("budget") or 0)
            L_i = float(ov.get("planned") or 0)
            ov["fixed_gap_abs"]      = fixed_gap
            ov["flexible_remaining"] = H_i - L_i - fixed_gap

    try:
        attach_kvua_plans(tikhnun_result, perut_rows, _plan_divuach, doch_budget_norms)
    except Exception as exc:
        logger.warning("kvua plans drill-down failed (non-fatal): %s", exc)


# ---------------------------------------------------------------------------
# Per-combo (budget × stage) reconciliation helpers
# ---------------------------------------------------------------------------

def _build_gefen_combo_map(results_clean: list) -> dict:
    """Returns {ichud_key: (budget_norm, stage)} for every identified doch row.
    Rows with empty stage (SHARED report codes 157/159/163) fall back to the
    budget's dominant stage so they land in a concrete combo bucket.
    """
    from zihuy_core import normalize_budget_name as _nb
    from logic.gefen_processor import normalize_amount as _na

    # First pass: collect definite stage per budget_norm
    budget_stage_fallback: dict = {}
    for r in results_clean:
        if r.get("budget") and r.get("stage"):
            budget_stage_fallback.setdefault(_nb(r["budget"]), r["stage"])

    combo_map: dict = {}
    for r in results_clean:
        budget  = r.get("budget")
        orig    = r.get("orig")
        sup_num = r.get("sup_num")
        if not (budget and orig and sup_num):
            continue
        budget_n  = _nb(budget)
        eff_stage = r.get("stage") or budget_stage_fallback.get(budget_n, "")
        if not eff_stage:
            continue
        key = f"{sup_num}-{_na(orig[4])}-{orig[1]}-{_na(orig[11])}"
        combo_map[key] = (budget_n, eff_stage)
    return combo_map


def _split_gefen_by_combo(df_gefen, combo_map: dict) -> dict:
    """Returns {(budget_norm, stage): sub_df} by looking up each row's ichud in combo_map."""
    groups: dict = {}
    for idx, row in df_gefen.iterrows():
        combo = combo_map.get(row["ichud"])
        if combo is None:
            continue
        groups.setdefault(combo, []).append(idx)
    return {
        combo: df_gefen.loc[indices].reset_index(drop=True)
        for combo, indices in groups.items()
    }


def _stage_from_report_code(report_code, fallback_stage: str | None, academic_year: str | None = None) -> str | None:
    """TIKKON_ONLY codes → 'תיכון'; BEINAYIM_ONLY → fallback_stage (resolved from doch)."""
    tikkon_only, beinayim_only, _ = _lists_for_year(academic_year)
    try:
        c = int(str(report_code).strip())
    except (ValueError, TypeError):
        return fallback_stage
    if c in set(tikkon_only):
        return "תיכון"
    if c in set(beinayim_only):
        return fallback_stage
    return fallback_stage  # SHARED or unknown → defer to doch identification


def _get_fallback_stage(results_clean: list, budget_norm: str) -> str | None:
    """Returns the stage that results_clean identified for this budget (first match)."""
    from zihuy_core import normalize_budget_name as _nb
    for r in results_clean:
        if r.get("budget") and _nb(r["budget"]) == budget_norm and r.get("stage"):
            return r["stage"]
    return None


def _split_finance_kesafim(finance_paths: list, results_clean: list, academic_year: str | None = None) -> dict:
    """Returns {(budget_norm, stage): df} for Kesafim2000 files (either the classic
    .xls export or a genuine .xlsx re-save of it — see _read_kesafim_rows)."""
    import pandas as pd
    from zihuy_core import normalize_budget_name as _nb
    from logic.kesafim_processor import load_kesafim
    all_groups: dict = {}
    for fpath in finance_paths:
        try:
            rows = _read_kesafim_rows(str(fpath))
            if not rows:
                continue
            e1_val = _kesafim_declared_budget_raw(rows)
            budget_norm = _nb(e1_val) if e1_val else None
            if not budget_norm:
                continue
            fallback = _get_fallback_stage(results_clean, budget_norm)
            df = load_kesafim(str(fpath))
            df["_stage"] = df["report_code"].apply(
                lambda rc: _stage_from_report_code(rc, fallback, academic_year)
            )
            for stage_val, sub_df in df.groupby("_stage"):
                if stage_val:
                    all_groups.setdefault((budget_norm, stage_val), []).append(
                        sub_df.drop(columns=["_stage"])
                    )
        except Exception as exc:
            logger.warning("_split_finance_kesafim error for %s: %s", fpath, exc)
    return {
        combo: pd.concat(dfs, ignore_index=True).drop_duplicates()
        for combo, dfs in all_groups.items()
    }


def _payscool_sheet_budget(ws, sheet_name: str) -> str:
    """The normalized budget of one PaySchool sheet. The title above the column header
    ("תקציב גפ"ן-₪39,004.67", row 2) names it whatever the sheet is called — sheets are
    often renamed ("Data", "data", ...), and reading the sheet name alone lost every finance
    row of such a file (school 160481, 9.12.26). With no title naming a known budget it is
    exactly what it was before: normalize_budget_name(sheet_name), the raw name when that
    names no budget."""
    from zihuy_core import normalize_budget_name as _nb
    try:
        for row in ws.iter_rows(max_row=6, values_only=True):
            cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
            if "סעיף" in cells:
                break
            # Only the "תקציב <name>-<amount>" title: other cells above the header (a school
            # name, say) may contain a budget word by chance.
            for cell in cells:
                if not cell.startswith("תקציב"):
                    continue
                budget = _nb(cell.rsplit("-", 1)[0] if "-" in cell else cell)
                if budget in _KNOWN_BUDGET_NAMES:
                    return budget
    except Exception as exc:
        logger.warning("_payscool_sheet_budget: title of %s unreadable: %s", sheet_name, exc)
    return _nb(sheet_name)


def _load_payscool_sheet_df(fpath, sheet_name: str):
    """Load one PaySchool sheet as a reconcilable DataFrame (report_code + ichud).
    Replicates load_payscool logic for a named sheet. Returns None if unusable.
    """
    import re, pandas as pd
    from logic.gefen_processor import normalize_amount as _na

    def _rc(v):
        m = re.search(r'\((\d+)\)', str(v)) if pd.notna(v) else None
        return m.group(1) if m else None

    try:
        df = pd.read_excel(str(fpath), sheet_name=sheet_name, header=None)
        if df.empty:
            return None
        header_row = None
        for i in range(min(6, len(df))):
            if "סעיף" in {str(v).strip() for v in df.iloc[i] if pd.notna(v)}:
                header_row = i
                break
        if header_row is None:
            return None
        df.columns = df.iloc[header_row]
        df = df.iloc[header_row + 1:].reset_index(drop=True)
        if "סטטוס חשבונית" in df.columns:
            df = df[df["סטטוס חשבונית"] != "מבוטלת"].copy()
        if "סעיף" not in df.columns:
            return None
        df["report_code"] = df["סעיף"].apply(_rc)
        df = df[df["report_code"].notna()].copy()
        if df.empty:
            return None
        amt_col = next((c for c in df.columns if 'סה"כ' in str(c) and 'לסעיף' in str(c)), None)
        if amt_col is None or "ח.פ" not in df.columns or "מספר חשבונית" not in df.columns:
            return None
        df["ichud"] = (
            df["ח.פ"].apply(_na) + "-"
            + df["מספר חשבונית"].apply(canonical_payscool_invoice).apply(_na) + "-"
            + df["report_code"].astype(str) + "-"
            + df[amt_col].apply(_na)
        )
        return df
    except Exception as exc:
        logger.warning("_load_payscool_sheet_df %s/%s: %s", fpath, sheet_name, exc)
        return None


def _split_finance_payscool(finance_paths: list, results_clean: list, academic_year: str | None = None) -> dict:
    """Returns {(budget_norm, stage): df} for PaySchool files (one sheet per budget)."""
    import pandas as pd
    from zihuy_core import normalize_budget_name as _nb
    import openpyxl
    all_groups: dict = {}
    for fpath in finance_paths:
        try:
            wb = openpyxl.load_workbook(str(fpath), read_only=True)
            sheet_budgets = [(s, _payscool_sheet_budget(wb[s], s)) for s in wb.sheetnames]
            wb.close()
            for sname, budget_norm in sheet_budgets:
                if not budget_norm:
                    continue
                df = _load_payscool_sheet_df(fpath, sname)
                if df is None or df.empty:
                    continue
                fallback = _get_fallback_stage(results_clean, budget_norm)
                df["_stage"] = df["report_code"].apply(
                    lambda rc: _stage_from_report_code(rc, fallback, academic_year)
                )
                for stage_val, sub_df in df.groupby("_stage"):
                    if stage_val:
                        all_groups.setdefault((budget_norm, stage_val), []).append(
                            sub_df.drop(columns=["_stage"])
                        )
        except Exception as exc:
            logger.warning("_split_finance_payscool error for %s: %s", fpath, exc)
    return {
        combo: pd.concat(dfs, ignore_index=True).drop_duplicates()
        for combo, dfs in all_groups.items()
    }


def _split_finance_schoolcash(finance_paths: list, results_clean: list, academic_year: str | None = None) -> dict:
    """Returns {(budget_norm, stage): df} for SchoolCash files (budget in column index 8)."""
    import pandas as pd
    from zihuy_core import normalize_budget_name as _nb
    from logic.schoolcash_processor import load_schoolcash
    all_groups: dict = {}
    for fpath in finance_paths:
        try:
            df = load_schoolcash(str(fpath))
            df_raw = pd.read_excel(str(fpath), header=0)
            if len(df_raw.columns) <= 8:
                continue
            budget_col_name = df_raw.columns[8]
            report_col = 'סעיף תקציב גפ"ן'
            df_raw_filt = df_raw.dropna(subset=["עוסק מורשה", "מספר חשבונית", "סכום"]).copy()
            df_raw_filt["_rc_tmp"] = df_raw_filt[report_col].apply(
                lambda x: int(float(x)) if pd.notna(x) and str(x).strip() not in ("", "nan") else None
            )
            df_raw_filt = df_raw_filt[df_raw_filt["_rc_tmp"].notna()].reset_index(drop=True)
            df = df.reset_index(drop=True)
            if len(df) != len(df_raw_filt):
                logger.warning("_split_finance_schoolcash: row count mismatch for %s", fpath)
                continue
            df["_budget_norm"] = df_raw_filt[budget_col_name].apply(
                lambda x: _nb(str(x).strip()) if pd.notna(x) and str(x).strip() else None
            ).values
            df["_stage"] = df.apply(
                lambda row: _stage_from_report_code(
                    row["report_code"],
                    _get_fallback_stage(results_clean, row["_budget_norm"]) if row["_budget_norm"] else None,
                    academic_year,
                ),
                axis=1,
            )
            for (budget_norm, stage_val), sub_df in df.groupby(["_budget_norm", "_stage"]):
                if budget_norm and stage_val:
                    all_groups.setdefault((budget_norm, stage_val), []).append(
                        sub_df.drop(columns=["_budget_norm", "_stage"])
                    )
        except Exception as exc:
            logger.warning("_split_finance_schoolcash error for %s: %s", fpath, exc)
    return {
        combo: pd.concat(dfs, ignore_index=True).drop_duplicates()
        for combo, dfs in all_groups.items()
    }


def _get_finance_col_map(finance_type: str) -> list:
    if finance_type == "kesafim2000":
        return _KESAFIM_COL_MAP
    if finance_type == "schoolcash":
        return _SCHOOLCASH_COL_MAP
    return _PAYSCOOL_COL_MAP


def _get_school_stage(gefen_account_id: str | None) -> str | None:
    """The checked account's division_type — or "yesodi" for any account whose non-elyona part
    is יסודי alone (e.g. יסודי + עליונה), since its only effect downstream is relabeling the
    identifier's "חטיבת ביניים" rows as יסודי."""
    if not gefen_account_id:
        return None
    try:
        from supabase_client import get_admin_client as _gac
        acc = _gac().table("gefen_accounts").select("division_type, covers").eq("id", gefen_account_id).single().execute()
        row = acc.data or {}
        return "yesodi" if gefen_accounts.rewrites_to_yesodi(row) else row.get("division_type")
    except Exception:
        return None


def _school_accounts(school_id: str | None, academic_year: str | None) -> list[dict]:
    """The school's active Gefen accounts of the check's academic year (with catalog ids).
    Non-fatal — [] on failure (callers then keep the legacy, account-less behavior)."""
    if not school_id:
        return []
    try:
        view = gefen_accounts.year_view(get_admin_client(), school_id, academic_year or DEFAULT_ACADEMIC_YEAR)
        return view["active"]
    except Exception as exc:
        logger.warning("_school_accounts failed for %s: %s", school_id, exc)
        return []


def _resolve_gefen_account_id(school_id: str | None, division_type: str) -> str | None:
    """Look up the gefen_accounts row id for (school_id, division_type). Non-fatal —
    returns None on any failure, letting callers fall back to saving without an
    account id rather than crashing the whole background run."""
    if not school_id:
        return None
    try:
        db = get_admin_client()
        rows = (
            db.table("gefen_accounts").select("id")
            .eq("school_id", school_id).eq("division_type", division_type)
            .limit(1).execute()
        )
        return rows.data[0]["id"] if rows.data else None
    except Exception as exc:
        logger.warning("_resolve_gefen_account_id failed for %s/%s: %s", school_id, division_type, exc)
        return None


def _resolve_display_stage(school_id: str | None, gefen_account_id: str | None) -> str | None:
    """Best-effort, DISPLAY-ONLY resolution of יסודי/חטיבת ביניים for the UI.

    Does not affect reconciliation logic — used only to unify the "שלב" label
    shown across the סקירה / תקציב קבוע areas. Priority: (1) the specific
    gefen_account being checked, (2) any other non-tikkon gefen_account of the
    same school, (3) the school's own general stage. Returns None (stay
    ambiguous) when nothing definitive is found. Never raises.
    """
    try:
        stage_code = _get_school_stage(gefen_account_id)
        if stage_code not in ("yesodi", "beinayim") and school_id:
            db = get_admin_client()
            accs = (
                db.table("gefen_accounts").select("division_type")
                .eq("school_id", school_id)
                .in_("division_type", ["yesodi", "beinayim"])
                .limit(1).execute()
            )
            if accs.data:
                stage_code = accs.data[0]["division_type"]
        if stage_code not in ("yesodi", "beinayim") and school_id:
            db = get_admin_client()
            sch = db.table("schools").select("stage").eq("id", school_id).single().execute()
            s = (sch.data or {}).get("stage")
            if s in ("yesodi", "beinayim"):
                stage_code = s
        return {"yesodi": "יסודי", "beinayim": "חטיבת ביניים"}.get(stage_code)
    except Exception as exc:
        logger.warning("resolve_display_stage failed (non-fatal): %s", exc)
        return None


def _run_per_combo_reconciliation(
    df_gefen,
    finance_paths: list,
    finance_type: str,
    results_clean: list,
    finance_col_map: list,
    school_stage: str | None = None,
    academic_year: str | None = None,
) -> dict | None:
    """Splits doch + finance by (budget, stage) and reconciles each combo separately.
    Returns None when fewer than 2 combos are found or identification is incomplete.
    """
    from zihuy_core import normalize_budget_name as _nb

    if not results_clean:
        return None
    if not all(r.get("budget") for r in results_clean):
        return None

    # For יסודי accounts: BEINAYIM_ONLY codes default to "חטיבת ביניים" when no plan
    # stage marker is available, but every such code must be "יסודי" in a yesodi school.
    # Override here so that gefen_splits, finance_splits, and combos all use one stage.
    if school_stage == "yesodi":
        results_clean = [
            {**r, "stage": "יסודי"} if r.get("stage") == "חטיבת ביניים" else r
            for r in results_clean
        ]

    # Build per-budget fallback stage for SHARED code rows (stage="")
    budget_stage_fallback: dict = {}
    for r in results_clean:
        if r.get("budget") and r.get("stage"):
            budget_stage_fallback.setdefault(_nb(r["budget"]), r["stage"])

    def _eff_stage(r):
        s = r.get("stage", "")
        return s or budget_stage_fallback.get(_nb(r["budget"]), "") if r.get("budget") else ""

    combos = set((_nb(r["budget"]), _eff_stage(r)) for r in results_clean if r.get("budget") and _eff_stage(r))
    if len(combos) == 0:
        return None

    combo_map     = _build_gefen_combo_map(results_clean)
    gefen_splits  = _split_gefen_by_combo(df_gefen, combo_map)

    if finance_type == "kesafim2000":
        finance_splits = _split_finance_kesafim(finance_paths, results_clean, academic_year)
    elif finance_type == "payscool":
        finance_splits = _split_finance_payscool(finance_paths, results_clean, academic_year)
    else:
        finance_splits = _split_finance_schoolcash(finance_paths, results_clean, academic_year)

    # Build global ichud sets once for cross-budget mismatch filtering.
    # A finance/gefen row that is globally matched but under a different budget
    # should not be reported as a per-combo discrepancy.
    global_gefen_ichud: set = set(df_gefen["ichud"].dropna()) if "ichud" in df_gefen.columns else set()
    global_fin_ichud: set = set()
    for _sub_df in finance_splits.values():
        if "ichud" in _sub_df.columns:
            global_fin_ichud.update(_sub_df["ichud"].dropna())

    per_combo: dict = {}
    for combo in sorted(combos):
        budget_norm, stage = combo
        key      = f"{budget_norm}-{stage}"
        doch_sub = gefen_splits.get(combo)
        fin_sub  = finance_splits.get(combo)

        doch_empty = doch_sub is None or doch_sub.empty
        fin_empty  = fin_sub is None or fin_sub.empty
        if doch_empty and fin_empty:
            per_combo[key] = {
                "budget": budget_norm, "stage": stage,
                "not_checked": False,
                "in_finance_not_gefen": [], "in_gefen_not_finance": [],
                "division": "both", "finance_rows_checked": 0,
            }
            continue

        if fin_empty:
            # Finance file doesn't cover this budget — mark as not checked (not a false "0 discrepancies")
            per_combo[key] = {
                "budget": budget_norm, "stage": stage,
                "not_checked": True,
                "not_checked_reason": "missing_finance",
                "not_checked_text": f"לא נמצאו נתוני כספים עבור תקציב {budget_norm}",
                "in_finance_not_gefen": [],
                "in_gefen_not_finance": [],
                "division": "both",
                "finance_rows_checked": 0,
            }
            continue

        if doch_empty:
            # Nothing reported against this budget in Gefen (e.g. a doch listing only planned
            # responses — school 160481, 9.12.26): every finance row of it that Gefen has
            # nowhere is a gap. This used to answer "no gaps" without looking at finance.
            doch_sub = df_gefen.iloc[0:0]

        try:
            in_fng, in_gnf, division, fin_checked = reconcile(doch_sub, fin_sub, academic_year)

            # Remove cross-budget attribution rows: ichud present globally but assigned to a
            # different budget/stage in the other system. Not real discrepancies.
            if global_gefen_ichud and not in_fng.empty and "ichud" in in_fng.columns:
                in_fng = in_fng[~in_fng["ichud"].isin(global_gefen_ichud)].copy()
            if global_fin_ichud and not in_gnf.empty and "ichud" in in_gnf.columns:
                in_gnf = in_gnf[~in_gnf["ichud"].isin(global_fin_ichud)].copy()

            if finance_type == "kesafim2000":
                in_fng = in_fng.rename(columns=_KESAFIM_RENAME)
            else:
                in_fng = in_fng.rename(columns={"report_code": "קוד דיווח"})
            per_combo[key] = {
                "budget": budget_norm, "stage": stage,
                "not_checked": False,
                "in_finance_not_gefen": _build_display_records(in_fng, finance_col_map),
                "in_gefen_not_finance": _build_display_records(in_gnf, _GEFEN_COL_MAP),
                "division": division,
                "finance_rows_checked": fin_checked,
            }
        except Exception as exc:
            # Never a silent "no gaps": the screen and downloads print this text instead.
            logger.warning("per-combo reconciliation failed for %s: %s", key, exc, exc_info=True)
            per_combo[key] = {
                "budget": budget_norm, "stage": stage,
                "not_checked": True,
                "not_checked_reason": "error",
                "not_checked_text": f"לא ניתן היה לבצע השוואה עבור תקציב {budget_norm} — שגיאה בעיבוד הקבצים",
                "in_finance_not_gefen": [], "in_gefen_not_finance": [],
                "division": "both", "finance_rows_checked": 0,
            }

    return per_combo if len(per_combo) >= 1 else None


# ---------------------------------------------------------------------------
# Per-budget yozma (initiatives/needs) helpers
# ---------------------------------------------------------------------------

_YOZMA_CODES_TIKKON = {
    "106": ("נלוות",         1.0),
    "107": ("רכוש קבוע",    0.5),
    "105": ("כיבוד",         0.15),
    "108": ("תיקונים קלים", 0.10),
}
_YOZMA_CODES_BEINAYIM = {
    "69": ("נלוות",         1.0),
    "70": ("רכוש קבוע",    0.5),
    "68": ("כיבוד",         0.15),
    "71": ("תיקונים קלים", 0.10),
}


class _ComponentDedup:
    """Which "פירוט המענים" rows count toward a planned sum ("טרם דווח", "סכום חייב
    בדיווח", "ניהול ותפעול"). A response split between baskets (col F) lists each of its
    components under every basket — those copies count once, from the first basket
    (A-J group) that has them. Identical-looking components within one basket are each
    counted (school 212274: 743492 = 2 × "מרחבי למידה 40,000" = 80,000; both used to be
    collapsed into one). A row without a component cost (col N) counts once per A-J +
    code, as before."""

    def __init__(self):
        self._owner: dict = {}

    def counts(self, row, code: str) -> bool:
        group = tuple(str(x).strip() if x else "" for x in row[:10])
        n = row[13] if len(row) > 13 else None
        if n is None:
            key = (group, code)
            if key in self._owner:
                return False
            self._owner[key] = group
            return True
        key = tuple(str(row[i] or "").strip() if len(row) > i else "" for i in (9, 10, 11, 12)) + (n, code)
        return self._owner.setdefault(key, group) == group


def _planned_by_code(perut_rows: list, codes, budget_norm: str | None = None) -> dict:
    """Planned amount per report code (only `codes`) from "פירוט המענים" — the one rule
    for the "יוזמות וצרכים" table.

    A response's rows repeat columns A-J, and col P (עלות מתקציב) holds the WHOLE
    response's cost on each of them. A response with component costs (col N, עלות
    למרכיב) is counted component by component under each component's own code
    (757139 = כיבוד 2,000 + נלוות 11,000, school 681379). Every component row counts —
    two identical-looking rows are two components (2 × "הסעות 2,500"). A response split
    between baskets (col F) lists its components under each basket, so they are taken
    from its first basket only, and the response keeps the budget's cost: the sum of
    each basket's P (the components are scaled only when they don't add up to it).
    A response without component costs keeps the old rule: its first row's P under
    that row's code."""
    from zihuy_core import normalize_budget_name as _nb

    def _to_f(v):
        if v is None:
            return 0.0
        try:
            return float(str(v).replace(",", "").strip())
        except Exception:
            return 0.0

    groups: dict = {}
    for row in perut_rows[1:]:
        if not row:
            continue
        if budget_norm is not None and (not row[0] or _nb(str(row[0])) != budget_norm):
            continue
        key = tuple(str(x).strip() if x else "" for x in row[:10])
        groups.setdefault(key, []).append(row)

    # The same response in several baskets: columns A-J without F (index 5).
    plans: dict = {}
    for key, rows in groups.items():
        plans.setdefault(key[:5] + key[6:], []).append(rows)

    out: dict = {c: 0.0 for c in codes}

    def _code(r):
        return str(r[17] or "").strip() if len(r) > 17 else ""

    for basket_groups in plans.values():
        if any(len(r) > 13 and r[13] is not None for rows in basket_groups for r in rows):
            comps = [r for r in basket_groups[0] if len(r) > 13 and r[13] is not None]
            comps_total = sum(_to_f(r[13]) for r in comps)
            budget_total = sum(_to_f(rows[0][15]) if len(rows[0]) > 15 else 0.0 for rows in basket_groups)
            factor = 1.0
            if comps_total > 0 and budget_total > 0 and abs(comps_total - budget_total) > 1:
                factor = budget_total / comps_total
            for r in comps:
                if _code(r) in out:
                    out[_code(r)] += _to_f(r[13]) * factor
        else:
            for rows in basket_groups:
                first = rows[0]
                if _code(first) in out:
                    out[_code(first)] += _to_f(first[15]) if len(first) > 15 else 0.0
    return out


def _fix_root_yozma(tikhnun_result: dict, perut_rows: list) -> None:
    """Re-counts the root yozma_03/04 "בתכנון" (what a single-budget school's tab and the
    downloads show) with _planned_by_code. tikhnun_processor counted only a response's
    first row, crediting its code with the whole response. Caps and codes stay as
    computed; nothing changes for a file whose totals already agree."""
    flexible = float((tikhnun_result.get("overview") or {}).get("flexible_remaining") or 0)
    for mult in ("03", "04"):
        y = tikhnun_result.get(f"yozma_{mult}")
        if not isinstance(y, dict) or not y.get("detail"):
            continue
        by_code = _planned_by_code(perut_rows, [d["code"] for d in y["detail"]])
        if all(round(by_code.get(d["code"], 0.0)) == d.get("betikhnun") for d in y["detail"]):
            continue
        for d in y["detail"]:
            bt = round(by_code.get(d["code"], 0.0))
            diff = (d.get("cap") or 0) - bt
            d["betikhnun"] = bt
            d["hefresh"] = round(min(diff, flexible) if diff >= 0 else diff)
        total = round(sum(by_code.values()))
        y["betikhnun"] = total
        y["hefresh"] = (y.get("max") or 0) - total
        y["is_negative"] = y["hefresh"] < 0


def _compute_per_budget_yozma(
    budgets_list: list,
    perut_rows: list,
    results_clean: list | None,
) -> None:
    """Mutates each budget dict in budgets_list to add yozma_03 and yozma_04."""
    from zihuy_core import normalize_budget_name as _nb_yoz

    def _to_f(v):
        if v is None:
            return 0.0
        try:
            return float(str(v).replace(",", "").strip())
        except Exception:
            return 0.0

    for bdict in budgets_list:
        budget_norm = bdict.get("name", "")
        H = float((bdict.get("overview") or {}).get("budget") or 0)
        if not H:
            continue

        # Determine stage from results_clean (first matching row)
        stage = None
        if results_clean:
            for r in results_clean:
                if _nb_yoz(r.get("budget", "")) == budget_norm and r.get("stage"):
                    stage = r["stage"]
                    break
        yozma_map = _YOZMA_CODES_TIKKON if stage == "תיכון" else _YOZMA_CODES_BEINAYIM

        detail_betikhnun = _planned_by_code(perut_rows, list(yozma_map), budget_norm)
        betikhnun_total = sum(detail_betikhnun.values())

        # Sum doch execution amounts per yozma code (for "משויך" column)
        code_exec: dict = {c: 0.0 for c in yozma_map}
        if results_clean:
            for r in results_clean:
                if _nb_yoz(r.get("budget", "")) != budget_norm:
                    continue
                orig = r.get("orig", ())
                if len(orig) < 12:
                    continue
                cd = str(orig[1] or "").strip()
                if cd not in yozma_map:
                    continue
                code_exec[cd] = code_exec.get(cd, 0.0) + _to_f(orig[11])

        flexible = float((bdict.get("overview") or {}).get("flexible_remaining") or 0)

        for mult, pct in (("03", 0.3), ("04", 0.4)):
            mx = H * pct
            detail = []
            for code, (label, cap_pct) in yozma_map.items():
                cap = mx * cap_pct
                bt = detail_betikhnun.get(code, 0.0)
                diff = cap - bt
                hefresh_shanim = min(diff, flexible) if diff >= 0 else diff
                detail.append({
                    "label":      label,
                    "code":       code,
                    "cap":        int(cap),
                    "betikhnun":  int(bt),
                    "meshuyakh":  int(code_exec.get(code, 0.0)),
                    "hefresh":    int(hefresh_shanim),
                })
            bdict[f"yozma_{mult}"] = {
                "max":         int(mx),
                "betikhnun":   int(betikhnun_total),
                "hefresh":     int(mx - betikhnun_total),
                "is_negative": (mx - betikhnun_total) < 0,
                "detail":      detail,
            }


def _compute_per_budget_nihul_summary(
    budgets_list: list,
    perut_rows: list,
    results_clean: list | None,
) -> None:
    """Mutates each budget dict in budgets_list to add nihul_summary (max/betikhnun/hefresh)."""
    from zihuy_core import normalize_budget_name as _nb_nihul

    def _to_f(v):
        if v is None:
            return 0.0
        try:
            return float(str(v).replace(",", "").strip())
        except Exception:
            return 0.0

    for bdict in budgets_list:
        budget_norm = bdict.get("name", "")
        ov = bdict.get("overview") or {}
        H = float(ov.get("budget") or 0)
        if not H:
            continue
        # Base for the max-planning-budget formula includes "תקציב לליווי דיפרנציאלי"
        # (machozi_i), same enrichment used for יוזמות's max base in tikhnun_processor.py.
        H_base = H + float(ov.get("machozi_i") or 0)

        # Determine stage from results_clean (first matching row), like yozma
        stage = None
        if results_clean:
            for r in results_clean:
                if _nb_nihul(r.get("budget", "")) == budget_norm and r.get("stage"):
                    stage = r["stage"]
                    break
        nihul_code = _NIHUL_CODE_TIKKON if stage == "תיכון" else _NIHUL_CODE_BEINAYIM

        component_dedup = _ComponentDedup()
        betikhnun_total = 0.0
        for row in perut_rows[1:]:
            if not row[0] or _nb_nihul(str(row[0])) != budget_norm:
                continue
            code = str(row[17] or "").strip()
            if code != nihul_code:
                continue
            if not component_dedup.counts(row, code):
                continue
            _c13 = row[13] if len(row) > 13 else None
            betikhnun_total += _to_f(_c13) if _c13 is not None else _to_f(row[15])

        # Max planning budget: up to 500,000 -> flat 25,000; otherwise 5% of budget height
        mx = 25000.0 if H_base <= 500000 else H_base * 0.05

        bdict["nihul_summary"] = {
            "max":         int(mx),
            "betikhnun":   int(betikhnun_total),
            "hefresh":     int(mx - betikhnun_total),
            "is_negative": (mx - betikhnun_total) < 0,
        }


def _propagate_meshuyakh_to_root(tikhnun_result: dict) -> None:
    """Copy meshuyakh from per-budget yozma detail back to root yozma_03/yozma_04 detail.

    _compute_per_budget_yozma writes meshuyakh onto each tikhnun_result["budgets"][i]["yozma_03/04"].
    The frontend reads the ROOT tikhnun_result["yozma_03/04"] for single-budget schools (no pills).
    This function merges the meshuyakh values into the root detail by matching report codes.
    """
    budgets = tikhnun_result.get("budgets") or []
    if not budgets:
        return
    for mult in ("03", "04"):
        root_detail = (tikhnun_result.get(f"yozma_{mult}") or {}).get("detail") or []
        if not root_detail:
            continue
        code_to_idx = {item["code"]: i for i, item in enumerate(root_detail)}
        for item in root_detail:
            item["meshuyakh"] = 0
        for bdict in budgets:
            for bitem in (bdict.get(f"yozma_{mult}") or {}).get("detail") or []:
                cd = bitem.get("code", "")
                if cd in code_to_idx:
                    root_detail[code_to_idx[cd]]["meshuyakh"] += bitem.get("meshuyakh") or 0


def _build_and_attach_yozma_breakdown(budgets_list: list, perut_rows: list, results_clean: list) -> None:
    """Add yozma_breakdown to each budget dict — supplier totals and transactions per (plan, code)."""
    import re as _re
    from collections import defaultdict as _dd
    from zihuy_core import normalize_budget_name as _nb_yoz

    if not results_clean or not budgets_list:
        return

    def _to_f(v):
        if v is None: return 0.0
        try: return float(str(v).replace(",", "").strip())
        except Exception: return 0.0

    # (norm_budget, plan_num, code) → initiative name from פירוט המענים
    plan_code_to_name: dict = {}
    for row in perut_rows[1:]:
        if not row[0]:
            continue
        nb = _nb_yoz(str(row[0]))
        pn = str(row[9] or "").strip() if len(row) > 9 else ""
        cd = str(row[17] or "").strip() if len(row) > 17 else ""
        nm = str(row[8] or "").strip() if len(row) > 8 else ""
        if pn and cd and (nb, pn, cd) not in plan_code_to_name:
            plan_code_to_name[(nb, pn, cd)] = nm

    # Group doch rows: (norm_budget, plan_num, code) → sup_num → transaction list
    combo_sups: dict = _dd(lambda: _dd(list))
    for r in results_clean:
        if not r.get("budget"):
            continue
        nb = _nb_yoz(str(r["budget"]))
        pn = str(r.get("plan_num") or "")
        if not pn:
            continue
        orig = r.get("orig", ())
        if len(orig) < 12:
            continue
        cd = str(orig[1] or "").strip()
        sup_num = str(r.get("sup_num") or "").strip()
        sup_raw = str(orig[6] or "")
        sup_name = _re.sub(r'^\s*\d+\s*-\s*', '', sup_raw).strip()
        combo_sups[(nb, pn, cd)][sup_num].append({
            "date":          _normalize_date(str(orig[5])) if orig[5] is not None else "",
            "invoice":       str(orig[4] or "").strip(),
            "description":   str(orig[10] or "").strip(),
            "amount":        int(round(_to_f(orig[11]))),
            "supplier_name": sup_name,
        })

    for bdict in budgets_list:
        budget_norm = bdict.get("name", "")
        stage = None
        for r in results_clean:
            if _nb_yoz(r.get("budget", "")) == budget_norm and r.get("stage"):
                stage = r["stage"]
                break
        yozma_map = _YOZMA_CODES_TIKKON if stage == "תיכון" else _YOZMA_CODES_BEINAYIM

        items: list = []
        seen: set = set()
        for (nb, pn, cd), sup_dict in combo_sups.items():
            if nb != budget_norm or cd not in yozma_map:
                continue
            if (pn, cd) in seen:
                continue
            seen.add((pn, cd))
            init_name = plan_code_to_name.get((budget_norm, pn, cd), "")
            suppliers: list = []
            combo_total = 0.0
            for sup_num, txns in sup_dict.items():
                sup_total = sum(_to_f(t["amount"]) for t in txns)
                combo_total += sup_total
                suppliers.append({
                    "supplier_number": sup_num,
                    "supplier_name":   txns[0]["supplier_name"],
                    "total_amount":    int(round(sup_total)),
                    "transactions": [
                        {"date": t["date"], "invoice": t["invoice"],
                         "description": t["description"], "amount": t["amount"]}
                        for t in txns
                    ],
                })
            suppliers.sort(key=lambda x: -x["total_amount"])
            items.append({
                "plan_number":     pn,
                "code":            cd,
                "initiative_name": init_name,
                "total_amount":    int(round(combo_total)),
                "suppliers":       suppliers,
            })
        items.sort(key=lambda x: (int(x["code"]) if x["code"].isdigit() else 0, x["plan_number"]))
        if items:
            bdict["yozma_breakdown"] = items


_NIHUL_CODE_TIKKON   = "104"
_NIHUL_CODE_BEINAYIM = "67"


def _build_and_attach_nihul_breakdown(budgets_list: list, results_clean: list) -> None:
    """Add nihul_breakdown to each budget dict — supplier totals per (code 104 or 67)."""
    import re as _re
    from collections import defaultdict as _dd
    from zihuy_core import normalize_budget_name as _nb_nihul

    if not results_clean or not budgets_list:
        return

    def _to_f(v):
        if v is None: return 0.0
        try: return float(str(v).replace(",", "").strip())
        except Exception: return 0.0

    # Group all doch rows by (norm_budget, code) → sup_num → transaction list
    code_sups: dict = _dd(lambda: _dd(list))
    for r in results_clean:
        if not r.get("budget"):
            continue
        orig = r.get("orig", ())
        if len(orig) < 12:
            continue
        nb  = _nb_nihul(str(r["budget"]))
        cd  = str(orig[1] or "").strip()
        sup_num  = str(r.get("sup_num") or "").strip()
        sup_raw  = str(orig[6] or "")
        sup_name = _re.sub(r'^\s*\d+\s*-\s*', '', sup_raw).strip()
        code_sups[(nb, cd)][sup_num].append({
            "date":          _normalize_date(str(orig[5])) if orig[5] is not None else "",
            "invoice":       str(orig[4] or "").strip(),
            "description":   str(orig[10] or "").strip(),
            "amount":        int(round(_to_f(orig[11]))),
            "supplier_name": sup_name,
        })

    for bdict in budgets_list:
        budget_norm = bdict.get("name", "")
        # Determine stage to pick the correct nihul code
        stage = None
        for r in results_clean:
            if _nb_nihul(r.get("budget", "")) == budget_norm and r.get("stage"):
                stage = r["stage"]
                break
        nihul_code = _NIHUL_CODE_TIKKON if stage == "תיכון" else _NIHUL_CODE_BEINAYIM

        sup_dict = code_sups.get((budget_norm, nihul_code), {})
        if not sup_dict:
            continue

        suppliers: list = []
        total = 0.0
        for sup_num, txns in sup_dict.items():
            sup_total = sum(_to_f(t["amount"]) for t in txns)
            total += sup_total
            suppliers.append({
                "supplier_number": sup_num,
                "supplier_name":   txns[0]["supplier_name"],
                "total_amount":    int(round(sup_total)),
                "transactions": [
                    {"date": t["date"], "invoice": t["invoice"],
                     "description": t["description"], "amount": t["amount"]}
                    for t in txns
                ],
            })
        suppliers.sort(key=lambda x: -x["total_amount"])
        bdict["nihul_breakdown"] = [{
            "code":            nihul_code,
            "initiative_name": "ניהול ותפעול",
            "plan_number":     "",
            "total_amount":    int(round(total)),
            "suppliers":       suppliers,
        }]


def _compute_multi_budget_tikhnun(
    tikhnun_result: dict,
    plan_fpath: str,
    doch_paths: list,
    finance_paths: list | None = None,
    finance_type: str | None = None,
    academic_year: str | None = None,
) -> tuple[dict, list | None]:
    """
    Extract per-budget metrics from a planning file.
    When rows remain unidentified after zihuy + finance cross-reference,
    sets pending_identification=True and stores _zihuy_ctx for the classify endpoint.
    Returns (tikhnun_result, results_clean) — results_clean is non-None only when
    all rows are identified with certainty.
    """
    try:
        from openpyxl import load_workbook as _lw
        from zihuy_core import identify as _zihuy_identify, normalize_budget_name as _norm_bname

        wb = _lw(plan_fpath, read_only=True)
        hakol_ws_name = perut_ws_name = None
        for sh in wb.sheetnames:
            sh_s = sh.strip()
            if sh_s == "הכל":
                hakol_ws_name = sh
            elif sh_s == "פירוט המענים":
                perut_ws_name = sh
        if not hakol_ws_name or not perut_ws_name:
            for sh in wb.sheetnames:
                if sh == hakol_ws_name or sh == perut_ws_name:
                    continue
                peek = list(wb[sh].iter_rows(min_row=1, max_row=1, values_only=True))
                if not peek:
                    continue
                hdr = peek[0]
                if not hakol_ws_name and len(hdr) > 14 and hdr[10] == "השתתפות רשות/ בעלות":
                    hakol_ws_name = sh
                elif not perut_ws_name and len(hdr) > 15 and hdr[14] == "עלות מענה כוללת":
                    perut_ws_name = sh

        if not hakol_ws_name or not perut_ws_name:
            wb.close()
            return tikhnun_result, None

        hakol_rows = [list(r) for r in wb[hakol_ws_name].iter_rows(values_only=True)]
        perut_rows = [list(r) for r in wb[perut_ws_name].iter_rows(values_only=True)]
        wb.close()

        try:
            _fix_root_yozma(tikhnun_result, perut_rows)
        except Exception as _rye:
            logger.warning("root yozma component recount failed (non-fatal): %s", _rye)

        def _to_f(v):
            if v is None:
                return 0.0
            try:
                return float(str(v).replace(",", "").strip())
            except Exception:
                return 0.0

        def _fmt_pct(v):
            try:
                s = str(v).replace("%", "").strip()
                f = float(s)
                return f / 100 if f > 1 else f
            except Exception:
                return 0.0

        # Extract budgets from הכל
        budgets_raw = []
        seen_names: set = set()
        for row in hakol_rows[1:]:
            name = row[0] if row else None
            if not name:
                continue
            name_s = str(name).strip()
            if not name_s or "סה''כ" in name_s:
                continue
            if name_s in seen_names:
                continue
            seen_names.add(name_s)
            h_num = _to_f(row[7]) if len(row) > 7 else 0.0
            if h_num <= 0:
                continue
            # תקציב לליווי דיפרנציאלי מחוזי: שורה נפרדת עם אותו שם תקציב (עמודה A)
            # אך F מכילה "מחוזי"+"דיפרנציאלי"; הסכום נלקח מעמודה I. נוסף ל-H כבסיס
            # לחישובי "תקציב מקסימלי" (יוזמות / ניהול ותפעול), תואם ל-tikhnun_processor.py.
            machozi_i = 0.0
            for mrow in hakol_rows[1:]:
                mname = str(mrow[0]).strip() if mrow and mrow[0] else ""
                if mname != name_s:
                    continue
                mfval = str(mrow[5]).strip() if len(mrow) > 5 and mrow[5] else ""
                if "מחוזי" in mfval and "דיפרנציאלי" in mfval:
                    machozi_i = _to_f(mrow[8]) if len(mrow) > 8 else 0.0
                    break
            budgets_raw.append({
                "raw_name":   name_s,
                "norm_name":  _norm_bname(name_s),
                "H":          h_num,
                "L":          _to_f(row[11]) if len(row) > 11 else 0.0,
                "S":          _to_f(row[18]) if len(row) > 18 else 0.0,
                "T":          _fmt_pct(row[19]) if len(row) > 19 else 0.0,
                "sum_chayav": 0.0,
                "nikuy":      None,
                "pct_tanuz":  None,
                "machozi_i":  machozi_i,
            })

        if len(budgets_raw) == 0:
            return tikhnun_result, None

        # sum_chayav per budget from פירוט המענים
        name_to_idx    = {b["raw_name"]: i for i, b in enumerate(budgets_raw)}
        norm_to_idx    = {b["norm_name"]: i for i, b in enumerate(budgets_raw)}
        component_dedup = _ComponentDedup()
        for row in perut_rows[1:]:
            raw_bname = str(row[0]).strip() if row[0] else ""
            col_r     = row[17] if len(row) > 17 else None
            if not col_r:
                continue
            idx = name_to_idx.get(raw_bname)
            if idx is None:
                idx = norm_to_idx.get(_norm_bname(raw_bname))
            if idx is None:
                continue
            if not component_dedup.counts(row, str(row[17] or "").strip()):
                continue
            _sk13 = row[13] if len(row) > 13 else None
            budgets_raw[idx]["sum_chayav"] += _to_f(_sk13) if _sk13 is not None else (_to_f(row[15]) if len(row) > 15 else 0.0)

        # No doch files — build budgets list only (no nikuy/pct_tanuz)
        if not doch_paths:
            _finalize_tikhnun_metrics(tikhnun_result, [], budgets_raw, perut_rows)
            if tikhnun_result.get("budgets"):
                try:
                    _compute_per_budget_yozma(tikhnun_result["budgets"], perut_rows, None)
                except Exception as _ye:
                    logger.warning("per-budget yozma (no-doch) failed: %s", _ye)
                try:
                    _compute_per_budget_nihul_summary(tikhnun_result["budgets"], perut_rows, None)
                except Exception as _ns:
                    logger.warning("per-budget nihul summary (no-doch) failed: %s", _ns)
                try:
                    _propagate_meshuyakh_to_root(tikhnun_result)
                except Exception as _pe:
                    logger.warning("meshuyakh propagation (no-doch) failed: %s", _pe)
            return tikhnun_result, None

        # Run zihuy identification
        plan_budget_norms = [b["norm_name"] for b in budgets_raw]
        results_clean: list = []
        try:
            doch_str = [str(p) for p in doch_paths]
            results_clean, _warn, _miss, _all = _zihuy_identify(doch_str, [plan_fpath], academic_year)
            results_clean = _without_placeholder_doch_rows(results_clean)
        except Exception as exc:
            logger.error("Zihuy identification failed: %s", exc)
            _finalize_tikhnun_metrics(tikhnun_result, [], budgets_raw, perut_rows)
            return tikhnun_result, None

        # Finance cross-reference for unidentified rows
        covered_budgets: list[str] = []
        invalid_reason: str | None = None
        unidentified = [r for r in results_clean if not r.get("budget")]
        ichud_map, _fin_warnings, covered_budgets, invalid_reason = _build_finance_ichud_budget_map(
            list(finance_paths), finance_type, plan_budget_norms
        )
        if unidentified and ichud_map:
            for r in results_clean:
                if not r.get("budget"):
                    mapped = ichud_map.get(r.get("union_key", ""))
                    if mapped:
                        r["budget"] = mapped
                        try:
                            rc = int(str(r["orig"][1]).strip())
                        except Exception:
                            rc = 0
                        _tk_only, _bn_only, _ = _lists_for_year(academic_year)
                        if rc in _tk_only:
                            r["stage"] = "תיכון"
                        elif rc in _bn_only:
                            r["stage"] = "חטיבת ביניים"
                        else:
                            r["stage"] = ""
            unidentified = [r for r in results_clean if not r.get("budget")]

        # Last-resort retry: some report codes are shared across more than one budget
        # in the plan file, so zihuy's identification of those specific rows relies on
        # sequential context (nearby already-resolved rows in the merged doch
        # sequence) — which file happens to come first can change the outcome for
        # JUST those ambiguous rows. Confirmed by direct testing: reversing doch file
        # order never changes an already-uniquely-resolved row, only ones that were
        # ambiguous to begin with. Only worth trying with 2+ doch files, and only
        # when something is still stuck after the normal pass + finance cross-ref.
        if unidentified and len(doch_paths) >= 2:
            try:
                doch_str_rev = list(reversed(doch_str))
                results_clean_rev, _warn_rev, _miss_rev, _all_rev = _zihuy_identify(doch_str_rev, [plan_fpath], academic_year)
                results_clean_rev = _without_placeholder_doch_rows(results_clean_rev)
                unidentified_rev = [r for r in results_clean_rev if not r.get("budget")]
                if not unidentified_rev:
                    logger.info(
                        "Tikhnun identification resolved only via reversed doch file order (%d rows)",
                        len(results_clean_rev),
                    )
                    results_clean = results_clean_rev
                    unidentified = []
            except Exception as exc:
                logger.warning("Reversed-order zihuy retry failed (non-fatal): %s", exc)

        # Still unidentified — block tikhnun and store context for classify endpoint
        if unidentified:
            covered_set = set(covered_budgets)
            missing_budgets = [b for b in plan_budget_norms if b not in covered_set]
            needs_upload = bool(missing_budgets) or bool(invalid_reason)
            tikhnun_result["pending_identification"] = True
            tikhnun_result["needs_finance_upload"] = needs_upload
            tikhnun_result["missing_budgets"] = missing_budgets
            tikhnun_result["covered_budgets"] = covered_budgets
            tikhnun_result["finance_invalid_reason"] = invalid_reason
            tikhnun_result["unidentified_rows"] = [
                {
                    "union_key":   r.get("union_key", ""),
                    "invoice":     str(r["orig"][4]).strip()  if r.get("orig") and r["orig"][4]  is not None else "",
                    "date":        str(r["orig"][5]).strip()  if r.get("orig") and r["orig"][5]  is not None else "",
                    "supplier":    str(r["orig"][6]).strip()  if r.get("orig") and r["orig"][6]  is not None else "",
                    "amount":      str(r["orig"][11]).strip() if r.get("orig") and r["orig"][11] is not None else "",
                    "report_code": str(r["orig"][1]).strip()  if r.get("orig") and r["orig"][1]  is not None else "",
                }
                for r in unidentified
            ]
            tikhnun_result["available_budgets"] = plan_budget_norms
            tikhnun_result["_zihuy_ctx"] = {
                "results_clean": results_clean,
                "budgets_raw":   budgets_raw,
                "perut_rows":    perut_rows,
                "gefen_paths":   [str(p) for p in (doch_paths or [])],
                "finance_paths": [str(p) for p in (finance_paths or [])],
                "finance_type":  finance_type,
            }
            return tikhnun_result, None

        # All identified — compute full metrics
        _finalize_tikhnun_metrics(tikhnun_result, results_clean, budgets_raw, perut_rows)
        if tikhnun_result.get("budgets"):
            try:
                _compute_per_budget_yozma(tikhnun_result["budgets"], perut_rows, results_clean)
            except Exception as _ye:
                logger.warning("per-budget yozma failed: %s", _ye)
            try:
                _compute_per_budget_nihul_summary(tikhnun_result["budgets"], perut_rows, results_clean)
            except Exception as _ns:
                logger.warning("per-budget nihul summary failed: %s", _ns)
            try:
                _propagate_meshuyakh_to_root(tikhnun_result)
            except Exception as _pe:
                logger.warning("meshuyakh propagation failed: %s", _pe)
            try:
                _build_and_attach_yozma_breakdown(tikhnun_result["budgets"], perut_rows, results_clean)
            except Exception as _ybe:
                logger.warning("per-budget yozma breakdown failed: %s", _ybe)
            try:
                _build_and_attach_nihul_breakdown(tikhnun_result["budgets"], results_clean)
            except Exception as _nhe:
                logger.warning("per-budget nihul breakdown failed: %s", _nhe)
        try:
            # Always attach, even when empty — see comment in the "classify" branch above.
            tikhnun_result["per_budget_rejected"] = _build_rejected_from_results_clean(results_clean)
        except Exception as rej_exc:
            logger.warning("per_budget_rejected build failed: %s", rej_exc)
        try:
            tikhnun_result["per_budget_no_pdf"] = _build_no_pdf_from_results_clean(results_clean)
        except Exception as nopdf_exc:
            logger.warning("per_budget_no_pdf build failed: %s", nopdf_exc)
        return tikhnun_result, results_clean

    except Exception as exc:
        logger.error("Multi-budget tikhnun computation failed: %s", exc)
        return tikhnun_result, None


def _upload_excel_to_storage(run_id: str, excel_path: str) -> str | None:
    """Upload generated Excel file to Supabase Storage. Returns storage key or None on failure."""
    key = f"excel/{run_id}/hashvaa-gefen-ksafim.xlsx"
    try:
        db = get_admin_client()
        db.storage.from_("check-files").upload(key, Path(excel_path).read_bytes())
        logger.info("Excel uploaded to Storage: %s", key)
        return key
    except Exception as exc:
        logger.warning("Excel Storage upload failed for %s: %s", run_id, exc)
        return None


def _upload_files_to_storage(paths: list[Path], run_id: str) -> list[dict]:
    """Upload check files to Supabase Storage.
    Returns list of {"path": storage_path, "name": original_filename} dicts.
    Uses index-based ASCII storage keys to avoid Hebrew filename issues.
    Non-fatal on failure.
    """
    stored: list[dict] = []
    logger.info("Storage upload: starting for run %s, %d file(s): %s", run_id, len(paths), [p.name for p in paths])
    try:
        db = get_admin_client()
        for i, p in enumerate(paths):
            safe_key = f"file_{i:02d}{p.suffix.lower()}"
            storage_path = f"{run_id}/{safe_key}"
            try:
                db.storage.from_("check-files").upload(storage_path, p.read_bytes())
                stored.append({"path": storage_path, "name": p.name})
                logger.info("Storage upload: OK → %s (%s)", storage_path, p.name)
            except Exception as exc:
                logger.warning("Storage upload FAILED for %s (%s): %s", storage_path, p.name, exc)
    except Exception as exc:
        logger.warning("Storage upload skipped (client error): %s", exc)
    logger.info("Storage upload: done, %d/%d succeeded", len(stored), len(paths))
    return stored


def _build_division_run_data(
    df_gefen: pd.DataFrame,
    gefen_stat: dict,
    finance_paths: list[Path],
    finance_path: Path | None,
    finance_type: str | None,
    df_finance_raw: pd.DataFrame | None,
    finance_label: str | None,
    finance_file_stats: dict | None,
    tikhnun_result: dict | None,
    tikhnun_tikkon_result: dict | None,
    tikhnun_beinayim_result: dict | None,
    results_clean_for_recon: list | None,
    school_stage: str | None,
    stage_override: str | None,
    stored_file_paths: list,
    tikhnun_paths: list[Path],
    run_dir: Path,
    storage_run_id: str,
    academic_year: str | None = None,
    gefen_files: list[dict] | None = None,
) -> dict:
    """Builds one division's run_data dict + exports its own standalone Excel file.
    gefen_files: the uploaded files to list on the check, when they aren't just gefen_stat
    (a combined doch split per division).

    Mirrors the gefen-only / gefen+finance branches of _process() exactly (same
    export()/reconcile() calls, same display-record building), but scoped to a
    SINGLE, already-isolated division's df_gefen instead of a merged dataframe —
    this is the six-year split path's per-division counterpart of that existing code.
    Does not save to check_logs; the caller decides when/whether to save.
    """
    in_gefen_rejected, in_gefen_no_pdf = _extract_gefen_only_results(df_gefen)
    excel_path = str(run_dir / f"hashvaa-{storage_run_id}.xlsx")

    if finance_path is None:
        export(
            _for_excel(df_gefen), None, None, None, excel_path,
            finance_label=None,
            in_gefen_rejected=_for_excel(in_gefen_rejected),
            in_gefen_no_pdf=_for_excel(in_gefen_no_pdf),
            gefen_only=True,
        )
        excel_storage_key = _upload_excel_to_storage(storage_run_id, excel_path)
        return {
            "status": "saving",
            "gefen_only": True,
            "finance_type": None,
            "tikhnun": tikhnun_result,
            "tikhnun_tikkon": tikhnun_tikkon_result,
            "tikhnun_beinayim": tikhnun_beinayim_result,
            "tikhnun_filenames": [p.name for p in tikhnun_paths],
            "stored_file_paths": stored_file_paths or None,
            "excel_storage_key": excel_storage_key,
            "stage_override": stage_override,
            "summary": {
                "gefen_rows": len(df_gefen),
                "in_gefen_rejected": len(in_gefen_rejected),
                "in_gefen_no_pdf": len(in_gefen_no_pdf),
                "division": _detect_gefen_division(df_gefen, academic_year),
                "gefen_files": gefen_files or [gefen_stat],
                "gefen_merge_note": None,
            },
            "rows_gefen_rejected": _build_display_records(in_gefen_rejected, _GEFEN_REJECTED_COL_MAP),
            "rows_gefen_no_pdf": _build_display_records(in_gefen_no_pdf, _GEFEN_COL_MAP),
        }

    in_finance_not_gefen, in_gefen_not_finance, division, finance_rows_checked = reconcile(df_gefen, df_finance_raw, academic_year)
    unknown_codes, finance_rows_unknown = _unknown_report_codes_info(df_gefen, df_finance_raw, academic_year)

    if finance_type == "kesafim2000":
        df_finance = df_finance_raw.rename(columns=_KESAFIM_RENAME)
        in_finance_not_gefen = in_finance_not_gefen.rename(columns=_KESAFIM_RENAME)
    else:
        _payscool_rename = {"report_code": "קוד דיווח"}
        df_finance = df_finance_raw.rename(columns=_payscool_rename)
        in_finance_not_gefen = in_finance_not_gefen.rename(columns=_payscool_rename)

    export(
        _for_excel(df_gefen), _for_excel(df_finance), _for_excel(in_finance_not_gefen), _for_excel(in_gefen_not_finance),
        excel_path,
        finance_label=finance_label,
        in_gefen_rejected=_for_excel(in_gefen_rejected),
        in_gefen_no_pdf=_for_excel(in_gefen_no_pdf),
    )

    if finance_type == "kesafim2000":
        finance_col_map = _KESAFIM_COL_MAP
    elif finance_type == "schoolcash":
        finance_col_map = _SCHOOLCASH_COL_MAP
    else:
        finance_col_map = _PAYSCOOL_COL_MAP

    per_combo_results: dict | None = None
    if results_clean_for_recon:
        try:
            per_combo_results = _run_per_combo_reconciliation(
                df_gefen, finance_paths, finance_type,
                results_clean_for_recon, finance_col_map,
                school_stage=school_stage,
                academic_year=academic_year,
            )
        except Exception as exc:
            logger.warning("per_combo_results failed in division split (%s): %s", storage_run_id, exc)

    excel_storage_key = _upload_excel_to_storage(storage_run_id, excel_path)
    return {
        "status": "saving",
        "gefen_only": False,
        "finance_type": finance_type,
        "tikhnun": tikhnun_result,
        "tikhnun_tikkon": tikhnun_tikkon_result,
        "tikhnun_beinayim": tikhnun_beinayim_result,
        "tikhnun_filenames": [p.name for p in tikhnun_paths],
        "stored_file_paths": stored_file_paths or None,
        "excel_storage_key": excel_storage_key,
        "stage_override": stage_override,
        "summary": {
            "gefen_rows": len(df_gefen),
            "finance_rows_total": len(df_finance_raw),
            "finance_rows_checked": finance_rows_checked,
            "in_finance_not_gefen": len(in_finance_not_gefen),
            "in_gefen_not_finance": len(in_gefen_not_finance),
            "in_gefen_rejected": len(in_gefen_rejected),
            "in_gefen_no_pdf": len(in_gefen_no_pdf),
            "division": division,
            "gefen_files": gefen_files or [gefen_stat],
            "gefen_merge_note": None,
            "finance_file": {
                **(finance_file_stats or {}),
                "rows_total": len(df_finance_raw),
                "rows_checked": finance_rows_checked,
            },
            **_unknown_codes_fields(unknown_codes, finance_rows_unknown),
        },
        "rows_finance_not_gefen": _build_display_records(in_finance_not_gefen, finance_col_map),
        "rows_gefen_not_finance": _build_display_records(in_gefen_not_finance, _GEFEN_COL_MAP),
        "rows_gefen_rejected": _build_display_records(in_gefen_rejected, _GEFEN_REJECTED_COL_MAP),
        "rows_gefen_no_pdf": _build_display_records(in_gefen_no_pdf, _GEFEN_COL_MAP),
        "per_combo_results": per_combo_results,
    }


def _process(run_id: str, paths: list[Path], run_dir: Path, user_id: str = "", school_id: str | None = None, gefen_account_id: str | None = None, update_log_id: str | None = None, academic_year: str | None = None, acknowledged_roles: set[str] | None = None, stored_file_paths: list[dict] | None = None) -> None:
    run_data: dict = {"status": "processing"}
    try:
        # Upload source files to Supabase Storage for future "add file" retrieval — unless the
        # endpoint already did, before starting this task (see /upload).
        if stored_file_paths is None:
            stored_file_paths = _upload_files_to_storage(paths, run_id)
        if stored_file_paths:
            run_data["stored_file_paths"] = stored_file_paths

        # Fetch division_type for authoritative stage resolution in per-combo reconciliation
        school_stage: str | None = _get_school_stage(gefen_account_id)

        # Display-only: resolve יסודי/חטיבת ביניים for unified "שלב" labels in the UI
        stage_override: str | None = _resolve_display_stage(school_id, gefen_account_id)

        gefen_paths, finance_paths, finance_type, tikhnun_paths = _classify_files(paths)
        finance_path = finance_paths[0] if finance_paths else None

        # Load each gefen file individually (no merge yet) — needed both by the
        # pre-flight file-issues check below (per-file division) AND, further down,
        # by the six-year division-split detection. Loading it here (once) avoids
        # loading every gefen file twice.
        gefen_dfs, _gefen_dedup_flags, gefen_file_stats = _load_gefen_files_unmerged(gefen_paths, academic_year)

        # ── Verify tikhnun file(s) belong to this school (סמל מוסד) ──────────
        if tikhnun_paths and school_id:
            school_row = get_admin_client().table("schools").select("symbol, name").eq("id", school_id).single().execute().data
            expected_symbol = _normalize_symbol((school_row or {}).get("symbol"))
            if expected_symbol:
                for t_path in tikhnun_paths:
                    found_symbols = _read_tikhnun_institution_symbols(t_path)
                    if found_symbols and found_symbols != {expected_symbol}:
                        _update_run(run_id, {
                            "status": "error",
                            "error_code": "symbol_mismatch",
                            "error": (
                                f"שים לב - הקבצים שהועלו אינם שייכים לבית הספר "
                                f"{(school_row or {}).get('name', '')}, אנא העלה קבצים מתאימים."
                            ),
                        })
                        return

        # ── Determine requested_division (six-year/sheshshnati schools only) ──────
        # Meaningful only when the school has both תיכון and חטיבת ביניים divisions
        # AND a gefen_account_id was supplied (reflects the tab the advisor was on).
        # Any school with 2+ Gefen accounts: the tab's account says which file division
        # (tikkon / beinayim) it expects; a combined account accepts either.
        requested_division: str | None = None
        school_accounts = _school_accounts(school_id, academic_year or DEFAULT_ACADEMIC_YEAR) if school_id else []
        # An account removed for this year is an archive tab — read-only, no new checks on it.
        active_ids = {a["id"] for a in school_accounts if a.get("id")}
        if gefen_account_id and active_ids and gefen_account_id not in active_ids:
            _update_run(run_id, {
                "status": "error",
                "error_code": "inactive_account",
                "error": "חשבון גפן זה אינו פעיל בשנת הלימודים שנבחרה (לשונית ארכיון) — לא ניתן לבצע בו בדיקה חדשה.",
            })
            return
        tab_account = next((a for a in school_accounts if a["id"] == gefen_account_id), None)
        if len(school_accounts) >= 2 and tab_account:
            requested_division = gefen_accounts.requested_bucket(tab_account)

        # A combined doch (alone or next to other doch files) of a school whose divisions are
        # separate accounts is checked per division — see the split right after the pre-check.
        combined_split = bool(gefen_paths) and _needs_combined_gefen_split(
            gefen_dfs, gefen_file_stats, school_accounts, gefen_account_id, academic_year,
        )

        # ── Verify tikhnun/gefen/finance file(s) belong to the active academic year
        #     AND (for six-year schools) the active division/tab ──────────────────
        expected_year = academic_year or DEFAULT_ACADEMIC_YEAR
        file_issues = _collect_file_issues(
            tikhnun_paths, gefen_paths, gefen_file_stats, finance_paths, finance_type,
            expected_year, requested_division, acknowledged_roles,
            gefen_two_divisions=combined_split,
        )
        if file_issues:
            _update_run(run_id, {
                "status": "error",
                "error_code": "file_issues",
                "error": "שים לב: יש בעיה באחד או יותר מהקבצים שהועלו — בדוק את הפרטים למטה.",
                "file_issues": file_issues,
                "expected_academic_year": expected_year,
                "expected_division": requested_division,
            })
            return

        # ── Tikhnun-only run (no gefen doch) ─────────────────────────────────
        if not gefen_paths and tikhnun_paths:
            if len(tikhnun_paths) == 2:
                td0 = load_tikhnun(str(tikhnun_paths[0]))
                td1 = load_tikhnun(str(tikhnun_paths[1]))
                td0["filename"] = tikhnun_paths[0].name
                td1["filename"] = tikhnun_paths[1].name
                tikkon_data, beinayim_data = _assign_tikhnun_pair(td0, td1, tikhnun_paths, academic_year)
                tikkon_fpath   = str(tikhnun_paths[0]) if td0 is tikkon_data   else str(tikhnun_paths[1])
                beinayim_fpath = str(tikhnun_paths[0]) if td0 is beinayim_data else str(tikhnun_paths[1])
                tikkon_result   = build_tikhnun_result(tikkon_data)   if tikkon_data   else None
                beinayim_result = build_tikhnun_result(beinayim_data) if beinayim_data else None
                if tikkon_result:
                    tikkon_result, _   = _compute_multi_budget_tikhnun(tikkon_result,   tikkon_fpath,   [], academic_year=academic_year)
                if beinayim_result:
                    beinayim_result, _ = _compute_multi_budget_tikhnun(beinayim_result, beinayim_fpath, [], academic_year=academic_year)
                run_data = {
                    "status": "done",
                    "tikhnun_only": True,
                    "tikhnun": tikkon_result or beinayim_result,
                    "tikhnun_tikkon": tikkon_result,
                    "tikhnun_beinayim": beinayim_result,
                    "tikhnun_filenames": [p.name for p in tikhnun_paths],
                    "stored_file_paths": stored_file_paths or None,
                    "stage_override": stage_override,
                    "_school_ctx": {"user_id": user_id, "school_id": school_id, "gefen_account_id": gefen_account_id, "update_log_id": update_log_id, "academic_year": academic_year},
                }
            else:
                tikhnun_data = load_tikhnun(str(tikhnun_paths[0]))
                tikhnun_data["filename"] = tikhnun_paths[0].name
                tikhnun_result_only = build_tikhnun_result(tikhnun_data)
                tikhnun_result_only, _ = _compute_multi_budget_tikhnun(tikhnun_result_only, str(tikhnun_paths[0]), [], academic_year=academic_year)
                run_data = {
                    "status": "done",
                    "tikhnun_only": True,
                    "tikhnun": tikhnun_result_only,
                    "tikhnun_filenames": [p.name for p in tikhnun_paths],
                    "stored_file_paths": stored_file_paths or None,
                    "stage_override": stage_override,
                    "_school_ctx": {"user_id": user_id, "school_id": school_id, "gefen_account_id": gefen_account_id, "update_log_id": update_log_id, "academic_year": academic_year},
                }
            if school_id and not _any_tikhnun_pending(run_data):
                _save_check_log(run_id, user_id, school_id, gefen_account_id, update_log_id, run_data=run_data, academic_year=academic_year)
            _update_run(run_id, run_data)
            return

        # ── Normal run: gefen files present ──────────────────────────────────
        # A combined doch is rewritten as one file per division, so the regular six-year split
        # below runs on it. The pre-check above ran on the uploaded files themselves (its window
        # swaps files by their names). The split files are stored too — classifying a sub-run
        # later restores them by name; each check still lists the uploaded files it came from.
        split_gefen_files: list[dict] = []
        split_sources: dict[str, list[int]] = {}
        uploaded_gefen_dfs, uploaded_gefen_stats = gefen_dfs, gefen_file_stats
        if combined_split:
            split_paths, split_sources, split_error = _split_combined_gefen_files(
                gefen_paths, gefen_file_stats, academic_year, run_dir / "split_gefen",
            )
            if split_error:
                _update_run(run_id, {"status": "error", "error_code": "gefen_division_ambiguous", "error": split_error})
                return
            gefen_paths = split_paths
            gefen_dfs, _gefen_dedup_flags, gefen_file_stats = _load_gefen_files_unmerged(gefen_paths, academic_year)
            split_gefen_files = _upload_files_to_storage(gefen_paths, f"{run_id}-split")
        # gefen_dfs/gefen_file_stats were already loaded (unmerged) above, before the
        # pre-flight file-issues check — reused here to detect, BEFORE any merge
        # happens, whether this is a six-year school upload with exactly 2 gefen files
        # that cleanly classify into 2 DIFFERENT divisions (תיכון + חטיבת ביניים). That
        # case must be reconciled as two fully separate runs, never merged into one —
        # see plan section 1 ("השינוי הנדרש").
        split_divisions: tuple[str, str] | None = None  # (division of gefen_paths[0], of gefen_paths[1])
        if len(gefen_dfs) == 2:
            d0, d1 = gefen_file_stats[0]["division"], gefen_file_stats[1]["division"]
            if {d0, d1} == {"tikkon", "beinayim"}:
                split_divisions = (d0, d1)
            elif (d0 == "both") != (d1 == "both"):
                # Exactly one of the two files could not be cleanly classified while the
                # other was — genuinely ambiguous, can't safely merge OR split. Note that
                # "both files → the SAME single division" is intentionally NOT treated as
                # ambiguous here: that's the pre-existing, legitimate same-division
                # overlap/dedup upload pattern (see GefenFilesDetail's merge-note UI),
                # which must keep merging exactly as before for backward compatibility.
                _update_run(run_id, {
                    "status": "error",
                    "error_code": "gefen_division_ambiguous",
                    "error": (
                        "לא ניתן לקבוע בבירור לאיזו חטיבה (תיכון / חטיבת ביניים) משתייך כל אחד "
                        "מהקבצים שהועלו. אנא בדוק את הקבצים ונסה שוב."
                    ),
                })
                return

        # Which account each of the two files belongs to. Without accounts (schools saved before
        # every school had them) the split keeps its original account lookup by division.
        split_accounts: dict[str, dict] = {}
        if split_divisions is not None and school_accounts:
            for d in split_divisions:
                acc = gefen_accounts.resolve_bucket_account(school_accounts, d, gefen_account_id)
                if acc:
                    split_accounts[d] = acc
            if len(split_accounts) == 2 and split_accounts["tikkon"]["id"] == split_accounts["beinayim"]["id"]:
                # One combined account holds both files — a single check, not two.
                split_divisions = None
            elif len(split_accounts) != 2:
                _update_run(run_id, {
                    "status": "error",
                    "error_code": "gefen_division_ambiguous",
                    "error": (
                        "לבית הספר כמה חשבונות גפן, ולא ניתן לדעת לאיזה חשבון שייך כל אחד מהקבצים. "
                        "אנא העלו כל קובץ גפן מהלשונית של החשבון שלו."
                    ),
                })
                return

        if split_divisions is None:
            df_gefen, gefen_merge_note = _merge_gefen_dfs(gefen_dfs)
        in_gefen_rejected, in_gefen_no_pdf = (None, None) if split_divisions else _extract_gefen_only_results(df_gefen)
        excel_path = str(run_dir / "hashvaa-gefen-ksafim.xlsx")

        # Process tikhnun if present (cross-reference with matching-division gefen doch)
        tikhnun_result        = None
        tikhnun_tikkon_result  = None
        tikhnun_beinayim_result = None
        results_clean_for_recon: list | None = None
        rc_t: list | None = None
        rc_b: list | None = None
        single_plan_division: str | None = None

        if len(tikhnun_paths) == 1:
            try:
                tikhnun_data = load_tikhnun(str(tikhnun_paths[0]))
                tikhnun_data["filename"] = tikhnun_paths[0].name
                plan_gefen_paths = gefen_paths
                if split_divisions is not None:
                    # A split run checks the plan against its own division's doch only — the
                    # other division's rows would all be left unidentified against this plan.
                    single_plan_division = _tikhnun_division_of(tikhnun_data, tikhnun_paths[0], academic_year)
                    if single_plan_division not in ("tikkon", "beinayim"):
                        single_plan_division = "tikkon" if tikhnun_data.get("school_stage") == "תיכון" else "beinayim"
                    own_gpath = _find_gefen_path_for_division(gefen_paths, gefen_file_stats, single_plan_division)
                    if own_gpath:
                        plan_gefen_paths = [own_gpath]
                tikhnun_data = cross_reference_doch(tikhnun_data, str(plan_gefen_paths[0]))
                tikhnun_result = build_tikhnun_result(tikhnun_data)
                tikhnun_result, results_clean_for_recon = _compute_multi_budget_tikhnun(
                    tikhnun_result, str(tikhnun_paths[0]), plan_gefen_paths,
                    finance_paths=finance_paths, finance_type=finance_type,
                    academic_year=academic_year,
                )
            except Exception as exc:
                logger.error("Tikhnun processing error for run %s: %s", run_id, exc)
                tikhnun_result = {"error": str(exc)}
        elif len(tikhnun_paths) == 2:
            try:
                td0 = load_tikhnun(str(tikhnun_paths[0]))
                td1 = load_tikhnun(str(tikhnun_paths[1]))
                td0["filename"] = tikhnun_paths[0].name
                td1["filename"] = tikhnun_paths[1].name
                tikkon_data, beinayim_data = _assign_tikhnun_pair(td0, td1, tikhnun_paths, academic_year)
                tikkon_fpath   = str(tikhnun_paths[0]) if td0 is tikkon_data   else str(tikhnun_paths[1])
                beinayim_fpath = str(tikhnun_paths[0]) if td0 is beinayim_data else str(tikhnun_paths[1])
                if tikkon_data:
                    tikkon_gpath = _find_gefen_path_for_division(gefen_paths, gefen_file_stats, "tikkon")
                    if tikkon_gpath:
                        tikkon_data = cross_reference_doch(tikkon_data, str(tikkon_gpath))
                    tikhnun_tikkon_result = build_tikhnun_result(tikkon_data)
                    tikhnun_tikkon_result, rc_t = _compute_multi_budget_tikhnun(
                        tikhnun_tikkon_result, tikkon_fpath,
                        [tikkon_gpath] if tikkon_gpath else gefen_paths,
                        finance_paths=finance_paths, finance_type=finance_type,
                        academic_year=academic_year,
                    )
                if beinayim_data:
                    beinayim_gpath = _find_gefen_path_for_division(gefen_paths, gefen_file_stats, "beinayim")
                    if beinayim_gpath:
                        beinayim_data = cross_reference_doch(beinayim_data, str(beinayim_gpath))
                    tikhnun_beinayim_result = build_tikhnun_result(beinayim_data)
                    tikhnun_beinayim_result, rc_b = _compute_multi_budget_tikhnun(
                        tikhnun_beinayim_result, beinayim_fpath,
                        [beinayim_gpath] if beinayim_gpath else gefen_paths,
                        finance_paths=finance_paths, finance_type=finance_type,
                        academic_year=academic_year,
                    )
                results_clean_for_recon = (rc_t or []) + (rc_b or []) or None
                tikhnun_result = tikhnun_tikkon_result or tikhnun_beinayim_result
            except Exception as exc:
                logger.error("Tikhnun processing error for run %s: %s", run_id, exc)
                tikhnun_result = {"error": str(exc)}

        # ── Six-year split path: 2 gefen files, 2 distinct divisions ─────────
        # Run the rest of the pipeline (reconcile + export) TWICE, once per division,
        # on each division's own un-merged df_gefen — never on a merged dataframe.
        # Both divisions are "correct" relative to themselves, so (per plan decision,
        # case ג) both are saved immediately, with no tab-mismatch gate.
        if split_divisions is not None:
            df_finance_raw = finance_label = finance_file_stats = None
            if finance_path is not None:
                df_finance_raw, finance_label, finance_file_stats = _load_finance_raw(finance_paths, finance_type)

            # A single plan file belongs to its own division (the len==1 branch above checked
            # it against that division's doch only); the other division's tikhnun stays
            # empty. (The len==2 branch above is already fully division-aware via
            # tikhnun_tikkon_result/tikhnun_beinayim_result/rc_t/rc_b.)
            if len(tikhnun_paths) == 1:
                if single_plan_division == "tikkon":
                    tikhnun_tikkon_result, rc_t = tikhnun_result, results_clean_for_recon
                else:
                    tikhnun_beinayim_result, rc_b = tikhnun_result, results_clean_for_recon

            account_by_division = {
                d: (split_accounts[d]["id"] if d in split_accounts
                    else (_resolve_gefen_account_id(school_id, d) if school_id else None))
                for d in split_divisions
            }
            update_targets = _split_update_targets(update_log_id, school_id, split_divisions, account_by_division)

            division_run_ids: dict[str, str] = {}
            division_unknown_codes: list[tuple] = []  # (codes, account id, summary) per division
            for idx, division_type in enumerate(split_divisions):
                storage_run_id = f"{run_id}-{division_type}"
                # Each division's saved row must carry ONLY its own tikhnun_tikkon/tikhnun_beinayim
                # (never the sibling's) — otherwise every sub-tab that renders both when present
                # (e.g. YozmaTab's DualTikhnunSection pair) shows both divisions stacked together
                # inside what should be a single-division check. See plan follow-up investigation.
                run_data_div = _build_division_run_data(
                    gefen_dfs[idx], gefen_file_stats[idx],
                    finance_paths, finance_path, finance_type, df_finance_raw, finance_label, finance_file_stats,
                    tikhnun_tikkon_result if division_type == "tikkon" else tikhnun_beinayim_result,
                    tikhnun_tikkon_result if division_type == "tikkon" else None,
                    tikhnun_beinayim_result if division_type == "beinayim" else None,
                    rc_t if division_type == "tikkon" else rc_b,
                    ("yesodi" if gefen_accounts.rewrites_to_yesodi(split_accounts[division_type]) else split_accounts[division_type]["division_type"])
                    if division_type in split_accounts else school_stage,
                    stage_override, stored_file_paths, tikhnun_paths, run_dir, storage_run_id,
                    academic_year=academic_year,
                    gefen_files=_split_display_files(
                        gefen_dfs[idx], division_type, split_sources[division_type],
                        uploaded_gefen_dfs, uploaded_gefen_stats,
                    ) if split_sources else None,
                )
                # Shared key (the original, un-suffixed run_id) so the frontend can find this
                # row's sibling division from the same upload batch and switch between them
                # when the advisor toggles the תיכון/חטיבת ביניים tab inside an open check.
                run_data_div["summary"]["split_batch_id"] = run_id
                if split_gefen_files:
                    run_data_div["split_gefen_files"] = split_gefen_files
                resolved_account_id = account_by_division[division_type]
                target_log_id = update_targets.get(division_type)
                run_data_div["_school_ctx"] = {
                    "user_id": user_id, "school_id": school_id,
                    "gefen_account_id": resolved_account_id,
                    "update_log_id": target_log_id, "academic_year": academic_year,
                }
                if school_id and not _any_tikhnun_pending(run_data_div):
                    _save_check_log(storage_run_id, user_id, school_id, resolved_account_id, target_log_id, run_data=run_data_div, academic_year=academic_year)
                run_data_div["status"] = "done"
                _update_run(storage_run_id, run_data_div)
                division_run_ids[division_type] = storage_run_id
                division_unknown_codes.append((run_data_div["summary"].get("unknown_report_codes"), resolved_account_id, run_data_div["summary"]))

            # The frontend's upload-polling loop only ever polls the ORIGINAL run_id
            # (it has no reason to know about the two per-division sub-ids ahead of
            # time) — mark it done with pointers to both sub-runs so the frontend can
            # follow up (reload logs; fetch each sub-run's /analyze/result to check
            # for pending tikhnun identification) without any recomputation.
            split_unknown_codes = _merge_unknown_codes([codes for codes, _, _ in division_unknown_codes])
            _update_run(run_id, {
                "status": "done",
                "split_divisions": True,
                "division_run_ids": division_run_ids,
                # Only for the "unknown report code" popup — each division's check keeps its own.
                **({"unknown_report_codes": split_unknown_codes} if split_unknown_codes else {}),
            })
            for codes, account_id, div_summary in division_unknown_codes:
                _alert_unknown_codes_safely(run_id, codes, user_id, school_id, account_id, academic_year, div_summary)
            return

        # Gefen-only run (no finance) — skip reconciliation
        if finance_path is None:
            export(
                _for_excel(df_gefen),
                None,
                None,
                None,
                excel_path,
                finance_label=None,
                in_gefen_rejected=_for_excel(in_gefen_rejected),
                in_gefen_no_pdf=_for_excel(in_gefen_no_pdf),
                gefen_only=True,
            )
            excel_storage_key = _upload_excel_to_storage(run_id, excel_path)
            run_data = {
                "status": "saving",
                "gefen_only": True,
                "finance_type": None,
                "tikhnun": tikhnun_result,
                "tikhnun_tikkon": tikhnun_tikkon_result,
                "tikhnun_beinayim": tikhnun_beinayim_result,
                "tikhnun_filenames": [p.name for p in tikhnun_paths],
                "stored_file_paths": stored_file_paths or None,
                "excel_storage_key": excel_storage_key,
                "stage_override": stage_override,
                "summary": {
                    "gefen_rows": len(df_gefen),
                    "in_gefen_rejected": len(in_gefen_rejected),
                    "in_gefen_no_pdf": len(in_gefen_no_pdf),
                    "division": _detect_gefen_division(df_gefen, academic_year),
                    "gefen_files": gefen_file_stats,
                    "gefen_merge_note": gefen_merge_note,
                },
                "rows_gefen_rejected": _build_display_records(in_gefen_rejected, _GEFEN_REJECTED_COL_MAP),
                "rows_gefen_no_pdf": _build_display_records(in_gefen_no_pdf, _GEFEN_COL_MAP),
                "_school_ctx": {"user_id": user_id, "school_id": school_id, "gefen_account_id": gefen_account_id, "update_log_id": update_log_id, "academic_year": academic_year},
            }
            if school_id and not _any_tikhnun_pending(run_data):
                _save_check_log(run_id, user_id, school_id, gefen_account_id, update_log_id, run_data=run_data, academic_year=academic_year)
            run_data["status"] = "done"
            _update_run(run_id, run_data)
            return

        # Load raw finance df — kesafim2000 still has English column names here
        # so that reconciler._filter_by_division can access "report_code"
        df_finance_raw, finance_label, finance_file_stats = _load_finance_raw(finance_paths, finance_type)
        in_finance_not_gefen, in_gefen_not_finance, division, finance_rows_checked = reconcile(df_gefen, df_finance_raw, academic_year)
        unknown_codes, finance_rows_unknown = _unknown_report_codes_info(df_gefen, df_finance_raw, academic_year)

        # Rename report_code → קוד דיווח for all finance types after reconciliation.
        # Kesafim also renames its other English columns to Hebrew display names.
        if finance_type == "kesafim2000":
            df_finance = df_finance_raw.rename(columns=_KESAFIM_RENAME)
            in_finance_not_gefen = in_finance_not_gefen.rename(columns=_KESAFIM_RENAME)
        else:
            _payscool_rename = {"report_code": "קוד דיווח"}
            df_finance = df_finance_raw.rename(columns=_payscool_rename)
            in_finance_not_gefen = in_finance_not_gefen.rename(columns=_payscool_rename)

        export(
            _for_excel(df_gefen),
            _for_excel(df_finance),
            _for_excel(in_finance_not_gefen),
            _for_excel(in_gefen_not_finance),
            excel_path,
            finance_label=finance_label,
            in_gefen_rejected=_for_excel(in_gefen_rejected),
            in_gefen_no_pdf=_for_excel(in_gefen_no_pdf),
        )

        if finance_type == "kesafim2000":
            finance_col_map = _KESAFIM_COL_MAP
        elif finance_type == "schoolcash":
            finance_col_map = _SCHOOLCASH_COL_MAP
        else:
            finance_col_map = _PAYSCOOL_COL_MAP

        per_combo_results: dict | None = None
        if results_clean_for_recon:
            try:
                per_combo_results = _run_per_combo_reconciliation(
                    df_gefen, finance_paths, finance_type,
                    results_clean_for_recon, finance_col_map,
                    school_stage=school_stage,
                    academic_year=academic_year,
                )
            except Exception as exc:
                logger.warning("per_combo_results failed in _process: %s", exc)

        excel_storage_key = _upload_excel_to_storage(run_id, excel_path)
        run_data = {
            "status": "saving",
            "gefen_only": False,
            "finance_type": finance_type,
            "tikhnun": tikhnun_result,
            "tikhnun_tikkon": tikhnun_tikkon_result,
            "tikhnun_beinayim": tikhnun_beinayim_result,
            "tikhnun_filenames": [p.name for p in tikhnun_paths],
            "stored_file_paths": stored_file_paths or None,
            "excel_storage_key": excel_storage_key,
            "stage_override": stage_override,
            "summary": {
                "gefen_rows": len(df_gefen),
                "finance_rows_total": len(df_finance_raw),
                "finance_rows_checked": finance_rows_checked,
                "in_finance_not_gefen": len(in_finance_not_gefen),
                "in_gefen_not_finance": len(in_gefen_not_finance),
                "in_gefen_rejected": len(in_gefen_rejected),
                "in_gefen_no_pdf": len(in_gefen_no_pdf),
                "division": division,
                "gefen_files": gefen_file_stats,
                "gefen_merge_note": gefen_merge_note,
                "finance_file": {
                    **finance_file_stats,
                    "rows_total": len(df_finance_raw),
                    "rows_checked": finance_rows_checked,
                },
                **_unknown_codes_fields(unknown_codes, finance_rows_unknown),
            },
            "rows_finance_not_gefen": _build_display_records(in_finance_not_gefen, finance_col_map),
            "rows_gefen_not_finance": _build_display_records(in_gefen_not_finance, _GEFEN_COL_MAP),
            "rows_gefen_rejected": _build_display_records(in_gefen_rejected, _GEFEN_REJECTED_COL_MAP),
            "rows_gefen_no_pdf": _build_display_records(in_gefen_no_pdf, _GEFEN_COL_MAP),
            "per_combo_results": per_combo_results,
            "_school_ctx": {"user_id": user_id, "school_id": school_id, "gefen_account_id": gefen_account_id, "update_log_id": update_log_id, "academic_year": academic_year},
        }
        if school_id and not _any_tikhnun_pending(run_data):
            _save_check_log(run_id, user_id, school_id, gefen_account_id, update_log_id, run_data=run_data, academic_year=academic_year)
        run_data["status"] = "done"
        _update_run(run_id, run_data)
        _alert_unknown_codes_safely(run_id, unknown_codes, user_id, school_id, gefen_account_id, academic_year, run_data["summary"])

    except UnicodeDecodeError as exc:
        tb = traceback.format_exc()
        logger.error("Run %s encoding error:\n%s", run_id, tb)
        _update_run(run_id, {
            "status": "error",
            "user_message": _KESAFIM_UNREADABLE_MESSAGE,
            "error": str(exc),
        })
    except ValueError as exc:
        logger.error("Run %s validation error: %s", run_id, exc)
        _update_run(run_id, {"status": "error", "error": str(exc)})
        # A message written for the user (Hebrew: wrong files) is not a fault; a parser's own
        # error (English, from logic/) is.
        if not _HEBREW.search(str(exc)):
            _report_check_failure(run_id, user_id, school_id, gefen_account_id, academic_year, stored_file_paths,
                                  str(exc), traceback.format_exc())
    except Exception as exc:
        tb = traceback.format_exc()
        logger.error("Run %s unexpected error:\n%s", run_id, tb)
        _update_run(run_id, {"status": "error", "error": f"שגיאה פנימית: {exc}", "traceback": tb})
        _report_check_failure(run_id, user_id, school_id, gefen_account_id, academic_year, stored_file_paths,
                              f"שגיאה פנימית: {exc}", tb)
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


def _extract_gefen_only_results(df_gefen: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Extract rejected and no-PDF rows from a Gefen dataframe.

    Looks up columns by name (not by positional index) so the function is
    robust against files that have extra/blank columns or a different column
    count than the standard export.
    """
    # ── Rejected rows ────────────────────────────────────────────────────────
    if _GEFEN_STATUS_COL in df_gefen.columns:
        in_gefen_rejected = df_gefen[
            df_gefen[_GEFEN_STATUS_COL].astype(str).str.startswith("נדחה:")
        ].copy()
        in_gefen_rejected["סיבת הדחייה"] = (
            in_gefen_rejected[_GEFEN_STATUS_COL]
            .astype(str)
            .str.replace(r"^נדחה:\s*", "", regex=True)
        )
    else:
        in_gefen_rejected = df_gefen.iloc[0:0].copy()
        in_gefen_rejected["סיבת הדחייה"] = pd.Series([], dtype=str)

    # ── No-PDF rows ──────────────────────────────────────────────────────────
    if _GEFEN_PDF_COL in df_gefen.columns:
        data_cols = [c for c in _GEFEN_DATA_COLS if c in df_gefen.columns]
        if data_cols:
            has_data = (
                df_gefen[data_cols].notna().all(axis=1)
                & df_gefen[data_cols]
                .apply(lambda col: col.astype(str).str.strip() != "")
                .all(axis=1)
            )
        else:
            has_data = pd.Series(True, index=df_gefen.index)
        no_pdf = df_gefen[_GEFEN_PDF_COL].astype(str).str.strip() == "לא"
        in_gefen_no_pdf = df_gefen[has_data & no_pdf]
    else:
        in_gefen_no_pdf = df_gefen.iloc[0:0]

    return in_gefen_rejected, in_gefen_no_pdf


def _build_rejected_from_results_clean(results_clean: list) -> dict[str, list[dict]]:
    """Build per-budget rejected display records from identified zihuy results.

    Returns {normalized_budget_name: [display_record, ...]} where each record
    matches the 6-field structure of _GEFEN_REJECTED_COL_MAP.
    Only includes rows where orig[12] (status) starts with 'נדחה:'.
    """
    from zihuy_core import normalize_budget_name as _norm_bname
    per_budget: dict[str, list[dict]] = {}
    for r in results_clean:
        orig = r.get("orig")
        if not orig or len(orig) < 13:
            continue
        col_stat = str(orig[12]) if orig[12] is not None else ""
        if not col_stat.startswith("נדחה:"):
            continue
        budget_raw = r.get("budget") or ""
        budget_norm = _norm_bname(budget_raw) if budget_raw else budget_raw
        record = {
            "קוד דיווח":   str(orig[1]) if orig[1] is not None else "",
            "שם ספק":      str(orig[6]) if orig[6] is not None else "",
            "מספר אסמכתה": normalize_amount(orig[4]),
            "תאריך":       _normalize_date(str(orig[5])) if orig[5] is not None else "",
            "סכום":        _format_display_amount(str(orig[11])) if orig[11] is not None else "",
            "סיבת הדחייה": col_stat[len("נדחה:"):].strip(),
        }
        per_budget.setdefault(budget_norm, []).append(record)
    return per_budget


def _build_no_pdf_from_results_clean(results_clean: list) -> dict[str, list[dict]]:
    """Build per-budget no-PDF display records from identified zihuy results.

    Returns {normalized_budget_name: [display_record, ...]} where each record
    matches the 6-field structure of UNIFIED_COLS (frontend).
    Only includes rows where orig[13] (file_exists / 'האם קיים קובץ') == 'לא'.
    """
    from zihuy_core import normalize_budget_name as _norm_bname
    per_budget: dict[str, list[dict]] = {}
    for r in results_clean:
        orig = r.get("orig")
        if not orig or len(orig) < 14:
            continue
        col_file = str(orig[13]).strip() if orig[13] is not None else ""
        if col_file != "לא":
            continue
        if not normalize_amount(orig[11]):
            continue
        budget_raw = r.get("budget") or ""
        budget_norm = _norm_bname(budget_raw) if budget_raw else budget_raw
        record = {
            "קוד דיווח":   str(orig[1]) if orig[1] is not None else "",
            "שם ספק":      str(orig[6]) if orig[6] is not None else "",
            "מספר אסמכתה": normalize_amount(orig[4]),
            "תאריך":       _normalize_date(str(orig[5])) if orig[5] is not None else "",
            "סכום":        _format_display_amount(str(orig[11])) if orig[11] is not None else "",
            "תיאור":       str(orig[7]) if orig[7] is not None else "",
        }
        per_budget.setdefault(budget_norm, []).append(record)
    return per_budget


def _normalize_symbol(value) -> str | None:
    """Normalize a school symbol (סמל מוסד) for comparison, handling numeric/text mismatches
    (e.g. "123456", 123456, 123456.0 must all be treated as equal)."""
    if value is None or str(value).strip() == "":
        return None
    raw = str(value).strip()
    try:
        return str(int(float(raw)))
    except (ValueError, TypeError):
        return raw


def _read_tikhnun_institution_symbols(path: Path) -> set[str]:
    """Lightweight peek at column C (סמל מוסד) of the הכל sheet in a tikhnun planning
    file, across all data rows. Does not call into logic/tikhnun_processor.py.
    Returns an empty set if the sheet/column can't be identified or has no values."""
    try:
        wb = openpyxl.load_workbook(str(path), read_only=True)
        try:
            hakol_ws = None
            for sh in wb.sheetnames:
                rows_peek = list(wb[sh].iter_rows(min_row=1, max_row=1, values_only=True))
                if not rows_peek:
                    continue
                header = rows_peek[0]
                if len(header) > 14 and header[10] == "השתתפות רשות/ בעלות" and header[14] == "תאריך אחרון לאישור רשות":
                    hakol_ws = sh
                    break
            if not hakol_ws:
                return set()
            symbols: set[str] = set()
            for i, row in enumerate(wb[hakol_ws].iter_rows(values_only=True)):
                if i == 0:
                    continue  # skip header row
                if len(row) > 2:
                    norm = _normalize_symbol(row[2])
                    if norm is not None:
                        symbols.add(norm)
            return symbols
        finally:
            wb.close()
    except Exception as exc:
        logger.warning("Could not read institution symbols from tikhnun file %s: %s", path, exc)
        return set()


def _read_tikhnun_school_years(path: Path) -> set[int]:
    """Lightweight peek at the "שנת לימודים" column of the הכל sheet in a tikhnun
    planning file, across all data rows. The column is located by matching its header
    text in row 1 (not a fixed index — its position may change between file versions).
    Does not call into logic/tikhnun_processor.py. Returns an empty set if the sheet/
    column can't be identified or has no values."""
    try:
        wb = openpyxl.load_workbook(str(path), read_only=True)
        try:
            hakol_ws = None
            year_col = None
            for sh in wb.sheetnames:
                rows_peek = list(wb[sh].iter_rows(min_row=1, max_row=1, values_only=True))
                if not rows_peek:
                    continue
                header = rows_peek[0]
                if len(header) > 14 and header[10] == "השתתפות רשות/ בעלות" and header[14] == "תאריך אחרון לאישור רשות":
                    hakol_ws = sh
                    for idx, val in enumerate(header):
                        if val and str(val).strip() == "שנת לימודים":
                            year_col = idx
                            break
                    break
            if not hakol_ws or year_col is None:
                return set()
            years: set[int] = set()
            for i, row in enumerate(wb[hakol_ws].iter_rows(values_only=True)):
                if i == 0:
                    continue  # skip header row
                if len(row) > year_col and row[year_col] is not None:
                    try:
                        years.add(int(float(row[year_col])))
                    except (ValueError, TypeError):
                        pass
            return years
        finally:
            wb.close()
    except Exception as exc:
        logger.warning("Could not read school year from tikhnun file %s: %s", path, exc)
        return set()


# Minimum number of dated invoice rows before the 60%-majority rule is trusted to name
# a single academic year for a gefen "דיווח ביצוע" file. Below this, the file is treated
# as "empty" for this check (too few data points to classify reliably).
_GEFEN_YEAR_MIN_DATED_ROWS = 5
# Share of dated rows that must fall in one academic year for the file to be considered
# "belonging" to it — the Ministry of Education occasionally back/forward-dates a small
# number of invoices outside the official school-year range, so this isn't 100%.
_GEFEN_YEAR_MAJORITY_THRESHOLD = 0.6


def _dates_from_series(series: pd.Series) -> list[date]:
    """Extracts and normalizes real dates out of a pandas Series of raw invoice-date
    values (via the existing _normalize_date), skipping blanks/unparseable values."""
    dates: list[date] = []
    for val in series:
        if pd.isna(val):
            continue
        normalized = _normalize_date(str(val))
        m = re.match(r"^(\d{2})/(\d{2})/(\d{4})$", normalized)
        if not m:
            continue
        d, mo, y = m.groups()
        try:
            dates.append(date(int(y), int(mo), int(d)))
        except ValueError:
            pass
    return dates


def _read_gefen_invoice_dates(paths: list[Path]) -> list[date]:
    """Reads the "תאריך חשבונית" column across one or more gefen "דיווח ביצוע" files,
    via the existing load_gefen() loader (already used elsewhere in this module — this
    is not a logic/ file). A failure reading one file is logged and skipped rather than
    raised — the normal processing further down will surface a real error if the file
    is genuinely broken."""
    dates: list[date] = []
    for p in paths:
        try:
            df, _ = load_gefen(str(p))
        except Exception as exc:
            logger.warning("Could not load gefen file %s for year check: %s", p, exc)
            continue
        if "תאריך חשבונית" not in df.columns:
            continue
        dates.extend(_dates_from_series(df["תאריך חשבונית"]))
    return dates


# Finance-software loaders return the invoice-date column under different names:
# kesafim2000's load_kesafim() hasn't been Hebrew-renamed at this point (that rename
# happens later in _process, via _KESAFIM_RENAME) — payscool/schoolcash already carry
# the Hebrew header as their real column name straight out of their loaders.
_FINANCE_DATE_COLUMN = {
    "kesafim2000": "invoice_date",
    "payscool": "תאריך חשבונית",
    "schoolcash": "תאריך חשבונית",
}


def _read_finance_invoice_dates(paths: list[Path], finance_type: str) -> list[date]:
    """Reads the invoice-date column across one or more finance-software files
    (kesafim2000/payscool/schoolcash), via the existing load_kesafim/load_payscool/
    load_schoolcash loaders (already imported in this module — not a logic/ edit).
    A failure reading one file is logged and skipped rather than raised — same
    fail-open pattern as _read_gefen_invoice_dates/_read_tikhnun_school_years."""
    date_col = _FINANCE_DATE_COLUMN.get(finance_type)
    if not date_col:
        return []
    dates: list[date] = []
    for p in paths:
        try:
            if finance_type == "kesafim2000":
                df = load_kesafim(str(p))
            elif finance_type == "schoolcash":
                df = load_schoolcash(str(p))
            else:
                df, _cancelled = load_payscool(str(p))
        except Exception as exc:
            logger.warning("Could not load %s file %s for year check: %s", finance_type, p, exc)
            continue
        if date_col not in df.columns:
            continue
        dates.extend(_dates_from_series(df[date_col]))
    return dates


def _classify_file_year(dates: list[date]) -> dict:
    """Classifies a list of invoice dates into a single academic year using a
    majority-share rule (see _GEFEN_YEAR_MAJORITY_THRESHOLD) once there are at least
    _GEFEN_YEAR_MIN_DATED_ROWS dated rows. Below that threshold, a small but internally
    CONSISTENT sample (all dates agree on one academic year) is still trusted outright —
    this covers legitimately tiny budgets (e.g. תקומה/פל"ג) that may never accumulate 5
    dated invoices in a whole year. A genuinely empty file, or a small sample that
    disagrees with itself, is handled by the caller (see _entry_severity) rather than
    silently dropped here.
    Returns {"status": "empty"} | {"status": "mixed_years"} | {"status": "unrecognized"}
    | {"status": "recognized", "academic_year": ...}."""
    if not dates:
        return {"status": "empty"}
    if len(dates) < _GEFEN_YEAR_MIN_DATED_ROWS:
        years = {get_academic_year_for_date(d) for d in dates}
        years.discard(None)
        if len(years) == 1:
            return {"status": "recognized", "academic_year": next(iter(years))}
        if not years:
            # None of the dates map to any known academic year at all — not "a small
            # sample disagreeing with itself", just no usable signal. Consistent with
            # the 5+-row branch below (no counts -> "unrecognized"), always blocking.
            return {"status": "unrecognized"}
        return {"status": "mixed_years"}
    counts: dict[str, int] = {}
    for d in dates:
        year = get_academic_year_for_date(d)
        if year:
            counts[year] = counts.get(year, 0) + 1
    if not counts:
        return {"status": "unrecognized"}
    best_year, best_count = max(counts.items(), key=lambda kv: kv[1])
    if best_count / len(dates) >= _GEFEN_YEAR_MAJORITY_THRESHOLD:
        return {"status": "recognized", "academic_year": best_year}
    return {"status": "unrecognized"}


def _is_empty_file_suspicious(academic_year: str) -> bool:
    """A "דיווח ביצוע"/finance file with no (or too few) dated invoice rows is expected
    early in an academic year — it only becomes suspicious from May 31 of the year the
    academic year ends in onward. This also naturally always fires for a past/closed
    academic year, since "today" is already well past its own May 31."""
    start, _ = get_academic_year_date_range(academic_year)
    cutoff = date(start.year + 1, 5, 31)
    return date.today() >= cutoff


def _tikhnun_year_entry(t_path: Path, expected_year: str) -> dict:
    found_years = _read_tikhnun_school_years(t_path)
    mapped_years = {get_academic_year_for_calendar_year(y) for y in found_years}
    mapped_years.discard(None)
    if not mapped_years:
        return {"file_role": "tikhnun", "filenames": [t_path.name], "status": "unrecognized", "detected_academic_year": None}
    detected = expected_year if expected_year in mapped_years else sorted(mapped_years)[0]
    return {"file_role": "tikhnun", "filenames": [t_path.name], "status": "recognized", "detected_academic_year": detected}


def _dated_file_entry(file_role: str, filenames: list[str], dates: list[date]) -> dict:
    result = _classify_file_year(dates)
    if result["status"] == "recognized":
        return {"file_role": file_role, "filenames": filenames, "status": "recognized", "detected_academic_year": result["academic_year"]}
    return {"file_role": file_role, "filenames": filenames, "status": result["status"], "detected_academic_year": None}


_KESAFIM_UNREADABLE_MESSAGE = (
    "המערכת לא הצליחה לעבד את קובץ כספים2000. "
    "במידה והקובץ אינו הקובץ הגולמי כפי שהורד מהמערכת, יש לנסות מחדש עם הקובץ הגולמי."
)


def _entry_severity(entry: dict, expected_year: str) -> str:
    """Returns "none" | "warn" | "block" for a file-issues entry.
    "block" can only be resolved by swapping/removing the file. "warn" can ALSO be
    resolved by the user explicitly acknowledging it (see acknowledged_roles in
    _collect_file_issues) — reserved for the two cases where we genuinely can't tell
    if the file is wrong, vs. it just legitimately has very little data."""
    if entry["status"] == "missing":
        return "block"
    if entry["status"] in ("unscoped_budget", "unreadable_raw_file", "unrecognized"):
        return "block"
    if entry["status"] == "recognized":
        return "block" if entry["detected_academic_year"] != expected_year else "none"
    if entry["status"] == "mixed_years":
        return "warn"
    # "empty" — only a problem once suspicious for the expected year, and even then
    # only a warning (a legitimately tiny/unused budget can stay empty all year).
    return "warn" if _is_empty_file_suspicious(expected_year) else "none"


def _entry_has_issue(entry: dict, expected_year: str) -> bool:
    """Plain-bool wrapper around _entry_severity for callers with no acknowledgment
    path of their own (e.g. meeting_upload_router's per-file portal validation,
    which just rejects a file outright with a message — there's no modal/checkbox
    there to resolve a "warn" the way the main file-issues flow does)."""
    return _entry_severity(entry, expected_year) != "none"


# The 8 canonical budget names the app recognizes (mirrors zihuy_core.BUDGET_NAME_MAP's
# normalized targets). A finance file whose declared "סוג תקציב" doesn't normalize to
# one of these is a "כללי" (general/unfiltered) export — normalize_budget_name() falls
# back to returning the raw text unchanged when nothing matches, so membership in this
# set (not mere truthiness) is what actually tells "recognized" apart from "unfiltered".
_KNOWN_BUDGET_NAMES = {
    "גפן חירום", "גפן", "תנופה", "תקומה", "דוקאטי",
    "חינוך לסובלנות", "קולות קוראים", 'פל"ג',
}


def _kesafim_is_unreadable_binary(path: Path) -> bool:
    """True when the kesafim2000 file (either the classic TSV/iso-8859-8 .xls export,
    or a genuine .xlsx re-save of it) cannot actually be read by load_kesafim().
    _read_rows() (shared with kesafim_processor.load_kesafim) picks the right reader
    for the extension, so a valid .xlsx export is no longer mistaken for the old
    "binary file sent as .xls" failure mode. Surfacing this immediately in the
    pre-check modal, with the identical message, avoids a confusing detour through a
    misleading "empty file" warning."""
    try:
        _read_kesafim_rows(str(path))
        return False
    except UnicodeDecodeError:
        return True
    except Exception:
        return False


def _kesafim_budget_scoped(path: Path) -> bool:
    """Checks the "סוג תקציב" value declared for the file against the known budget
    names. This is a whole-file/export-level property, not per-row/per-block —
    verified against a real 15-block sample where every block declared the same
    value, and likewise every row of a flat-layout export declares the same value.
    Fail-open (True) on any read error or if no declaration is found at all — a
    genuinely broken file is the normal pipeline's problem to report, not this
    check's. Uses the same _read_rows() as load_kesafim() so this works for both
    the classic .xls export and a genuine .xlsx re-save of it, in either the
    block layout or the flat layout (see kesafim_processor._is_flat_layout)."""
    try:
        from zihuy_core import normalize_budget_name

        rows = _read_kesafim_rows(str(path))
        raw = _kesafim_declared_budget_raw(rows)
        if raw is not None:
            return normalize_budget_name(raw) in _KNOWN_BUDGET_NAMES
    except Exception as exc:
        logger.warning("Could not check budget scoping for kesafim file %s: %s", path, exc)
    return True


def _payscool_budget_scoped(path: Path) -> bool:
    """Locates the same sheet load_payscool() would pick (first sheet whose row 4
    contains "סעיף" anywhere), then checks that its first three columns are EXACTLY
    "סעיף"/"שם ספק"/"ח.פ" in that order — the signature of PaySchool's "לפי סוג תקציב"
    report. A generic "פירוט הוצאות" export contains the same header cells but in a
    different order/layout (verified against real samples), so it still passes the
    existing loader's loose header-presence check but fails this stricter one."""
    try:
        wb = openpyxl.load_workbook(str(path), read_only=True)
        try:
            for sh in wb.sheetnames:
                rows = list(wb[sh].iter_rows(min_row=4, max_row=4, values_only=True))
                if not rows:
                    continue
                row4 = rows[0]
                cellset = {str(v).strip() for v in row4 if v is not None}
                if "סעיף" not in cellset:
                    continue
                first3 = [str(v).strip() if v is not None else "" for v in row4[:3]]
                return first3 == ["סעיף", "שם ספק", "ח.פ"]
        finally:
            wb.close()
    except Exception as exc:
        logger.warning("Could not check budget scoping for payscool file %s: %s", path, exc)
    return True


def _finance_budget_scoped(paths: list[Path], finance_type: str) -> bool:
    if finance_type == "kesafim2000":
        return all(_kesafim_budget_scoped(p) for p in paths)
    if finance_type == "payscool":
        return all(_payscool_budget_scoped(p) for p in paths)
    return True  # schoolcash — not checked yet


def _tikhnun_division_from(stage: str | None, codes: set[int], academic_year: str | None = None) -> str | None:
    """Which division a planning file belongs to. Its "שלב מוסד" is the WHOLE institution's
    stage, so a combined stage ('חט"ב + עליונה', "יסודי ועליונה", …) shows on each account's
    file alike — then the file's own report codes decide (the doch's rule, _detect_gefen_division):
    elyona codes only → tikkon, others only → beinayim, both → "both", none → None (never
    guessed). A stage that is "תיכון" (עליונה בלבד) or names no elyona keeps the old mapping.
    (2026-12-23, school 420463: an elyona-only plan of "יסודי ועליונה" read as beinayim.)"""
    stage = (stage or "").strip()
    if stage == "תיכון":
        return "tikkon"
    if "עליונה" not in stage:
        return "beinayim"
    tikkon_only, beinayim_only, _ = _lists_for_year(academic_year)
    has_tikkon = bool(codes & set(tikkon_only))
    has_beinayim = bool(codes & set(beinayim_only))
    if has_tikkon and has_beinayim:
        return "both"
    if has_tikkon:
        return "tikkon"
    return "beinayim" if has_beinayim else None


def _tikhnun_plan_codes(path: Path) -> set[int]:
    """Report codes (col R) of the "פירוט המענים" sheet; empty on any read problem."""
    codes: set[int] = set()
    try:
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        try:
            for row in wb["פירוט המענים"].iter_rows(min_row=2, values_only=True):
                if len(row) > 17 and row[17] not in (None, ""):
                    try:
                        codes.add(int(float(str(row[17]).strip())))
                    except ValueError:
                        pass
        finally:
            wb.close()
    except Exception as exc:
        logger.warning("_tikhnun_plan_codes failed for %s: %s", path, exc)
    return codes


def _tikhnun_division_of(td: dict, path: Path | str, academic_year: str | None = None) -> str | None:
    """_tikhnun_division_from for a loaded plan — reads the codes only for a combined stage."""
    stage = td.get("school_stage")
    if (stage or "").strip() != "תיכון" and "עליונה" in (stage or ""):
        return _tikhnun_division_from(stage, _tikhnun_plan_codes(Path(path)), academic_year)
    return _tikhnun_division_from(stage, set(), academic_year)


def _detect_tikhnun_division(path: Path, academic_year: str | None = None) -> str | None:
    """Detect which division (תיכון / חטיבת ביניים) a tikhnun planning file belongs to —
    see _tikhnun_division_from. Fail-open (None) on any read error; a genuinely broken
    file is the normal pipeline's problem to report, not this pre-flight check's."""
    try:
        return _tikhnun_division_of(load_tikhnun(str(path)), path, academic_year)
    except Exception as exc:
        logger.warning("_detect_tikhnun_division failed for %s: %s", path, exc)
        return None


def _division_status(detected: str | None, requested_division: str | None, exempt: bool) -> str | None:
    """Computes a single gefen/tikhnun entry's division_status against
    requested_division. Returns None when division isn't meaningful for this entry
    (not a six-year/sheshshnati school, no requested_division, division couldn't be
    detected, or this file is part of a legitimate "both divisions at once" upload —
    see gefen_both/tikhnun_both in _collect_file_issues). 'ambiguous' (detected ==
    "both") never blocks, same as an unreadable year doesn't necessarily block."""
    if not requested_division or detected is None or exempt:
        return None
    if detected == "both":
        return "ambiguous"
    return "match" if detected == requested_division else "mismatch"


def _entry_has_division_issue(entry: dict) -> bool:
    return entry.get("division_status") == "mismatch"


def _collect_file_issues(
    tikhnun_paths: list[Path],
    gefen_paths: list[Path],
    gefen_file_stats: list[dict],
    finance_paths: list[Path],
    finance_type: str | None,
    expected_year: str,
    requested_division: str | None,
    acknowledged_roles: set[str] | None = None,
    gefen_two_divisions: bool = False,
) -> list[dict]:
    """Builds one entry per uploaded tikhnun/gefen/finance file (or file group) —
    unconditionally, whether it matches expected_year/requested_division or not. If at
    least one entry is actually a problem (year mismatch OR division mismatch OR a
    missing tikhnun file), returns the FULL list (so the frontend's unified
    file-issues modal can show every uploaded file's status together, not just the
    offenders). If everything matches, returns an empty list and the check proceeds
    normally. Finance files are grouped into a single entry (multiple
    kesafim2000/schoolcash files already get merged into one logical ledger elsewhere
    in the app) and never carry division keys — division only applies to
    gefen/tikhnun files. Replaces the former year-only, same-named helper that didn't
    account for division.

    A tikhnun file is mandatory on every run (not just the first one for a division) —
    callers only ever reach here with tikhnun_paths empty in the normal gefen/finance
    flow; the separate tikhnun-only run mode (_classify_files's early return) always
    has tikhnun_paths non-empty, so the synthetic "missing" entry below never fires
    there."""
    tikhnun_divisions = [_detect_tikhnun_division(p, expected_year) for p in tikhnun_paths]
    # Exactly 2 tikhnun files, one of each division — a legitimate "both divisions at
    # once" upload (mirrors the gefen split_divisions case below); never flag either
    # file's division as a mismatch in that case, regardless of the active tab.
    tikhnun_both = len(tikhnun_paths) == 2 and set(tikhnun_divisions) == {"tikkon", "beinayim"}

    gefen_divisions = [s["division"] for s in gefen_file_stats] if gefen_file_stats else []
    gefen_both = len(gefen_divisions) == 2 and set(gefen_divisions) == {"tikkon", "beinayim"}
    # A combined doch that _process splits into the two divisions (gefen_two_divisions) is a
    # two-division upload too — no doch file of it is checked against the tab's division.
    gefen_both = gefen_both or gefen_two_divisions

    entries: list[dict] = []
    for p, det in zip(tikhnun_paths, tikhnun_divisions):
        entry = _tikhnun_year_entry(p, expected_year)
        entry["detected_division"] = det
        entry["division_status"] = _division_status(det, requested_division, tikhnun_both)
        entries.append(entry)

    for p, det in zip(gefen_paths, gefen_divisions):
        entry = _dated_file_entry("gefen", [p.name], _read_gefen_invoice_dates([p]))
        entry["detected_division"] = det
        entry["division_status"] = _division_status(det, requested_division, gefen_both)
        entries.append(entry)

    if finance_paths and finance_type:
        filenames = [p.name for p in finance_paths]
        if finance_type == "kesafim2000" and any(_kesafim_is_unreadable_binary(p) for p in finance_paths):
            entries.append({"file_role": finance_type, "filenames": filenames, "status": "unreadable_raw_file", "detected_academic_year": None})
        elif not _finance_budget_scoped(finance_paths, finance_type):
            entries.append({"file_role": finance_type, "filenames": filenames, "status": "unscoped_budget", "detected_academic_year": None})
        else:
            entries.append(_dated_file_entry(finance_type, filenames, _read_finance_invoice_dates(finance_paths, finance_type)))

    if not tikhnun_paths:
        entries.append({
            "file_role": "tikhnun", "filenames": [], "status": "missing",
            "detected_academic_year": None, "detected_division": None, "division_status": None,
        })

    acknowledged_roles = acknowledged_roles or set()
    blocking = False
    for e in entries:
        severity = _entry_severity(e, expected_year)
        if _entry_has_division_issue(e):
            severity = "block"
        e["severity"] = severity
        if severity == "block" or (severity == "warn" and e["file_role"] not in acknowledged_roles):
            blocking = True

    if blocking:
        return entries
    return []


def _classify_files(paths: list[Path]) -> tuple[list[Path], list[Path], str | None, list[Path]]:
    gefen: list[Path] = []
    finance_list: list[Path] = []
    finance_type: str | None = None
    tikhnun_paths: list[Path] = []

    for p in paths:
        ftype = identify_file(str(p))
        if ftype == "gefen":
            gefen.append(p)
        elif ftype in ("kesafim2000", "payscool", "schoolcash"):
            if finance_list:
                # Multiple files of one finance software are allowed and will be merged
                if ftype != finance_type:
                    raise ValueError("התקבלו קבצי כספים מסוגים שונים. אנא העלה קבצי כספים מאותו סוג בלבד.")
            finance_list.append(p)
            finance_type = ftype
        elif ftype == "tikhnun":
            tikhnun_paths.append(p)
            if len(tikhnun_paths) > 2:
                raise ValueError("התקבלו יותר משני קבצי תכנון. אנא העלה עד שני קבצי תכנון.")
        else:
            raise ValueError(
                f"הקובץ '{p.name}' אינו בצורתו הגולמית כפי שהורד מהמערכת. "
                "אנא העלה את הקבצים בצורתם הגולמית כפי שהורדו מהמערכות השונות, ללא שינויים."
            )

    # tikhnun only (with or without finance) — treat as tikhnun-only
    if tikhnun_paths and not gefen:
        return [], [], None, tikhnun_paths

    if not gefen and finance_list:
        raise ValueError("לא ניתן לבצע את הבדיקה עם קובץ מתוכנת הכספים בלבד.")
    if not gefen:
        raise ValueError("לא קיבלתי קבצים מזוהים.")
    if len(gefen) > 5:
        raise ValueError("התקבלו יותר מחמישה קבצי גפן. אנא העלה עד חמישה קבצי גפן.")

    return gefen, finance_list, finance_type, tikhnun_paths


def _assign_tikhnun_pair(td0: dict, td1: dict, paths: list | None = None,
                         academic_year: str | None = None) -> tuple[dict | None, dict | None]:
    """Assign two loaded tikhnun dicts to (tikkon, beinayim): by _tikhnun_division_of when the
    two files come out as one of each division (a combined "שלב מוסד" on both), else by
    school_stage as before."""
    if paths and len(paths) == 2:
        d0 = _tikhnun_division_of(td0, paths[0], academic_year)
        d1 = _tikhnun_division_of(td1, paths[1], academic_year)
        if {d0, d1} == {"tikkon", "beinayim"}:
            return (td0, td1) if d0 == "tikkon" else (td1, td0)
    tikkon, beinayim = None, None
    for td in (td0, td1):
        if td.get("school_stage") == "תיכון":
            tikkon = td
        else:
            beinayim = td
    return tikkon, beinayim


def _find_gefen_path_for_division(
    gefen_paths: list[Path], stats: list[dict], division: str
) -> Path | None:
    """Return the gefen path whose division matches the requested division, or None."""
    for i, stat in enumerate(stats):
        if stat["division"] == division or stat["division"] == "both":
            return gefen_paths[i]
    return None


def _detect_gefen_division(df: pd.DataFrame, academic_year: str | None = None) -> str:
    tikkon_only, beinayim_only, _ = _lists_for_year(academic_year)
    codes = set(df["report_code"].dropna().astype(int).tolist())
    has_tikkon   = bool(codes & set(tikkon_only))
    has_beinayim = bool(codes & set(beinayim_only))
    if has_tikkon and not has_beinayim:
        return "tikkon"
    if has_beinayim and not has_tikkon:
        return "beinayim"
    return "both"


def _detect_finance_division(path: Path, finance_type: str, academic_year: str | None = None) -> str | None:
    """Which division(s) a finance file serves, from its report codes — the same codes
    reconcile() later filters it by, so a combined file really does serve both. None when no
    code is division-specific, or on any read error (a broken file is the pipeline's to report)."""
    try:
        df, _label, _stats = _load_finance_raw([path], finance_type)
        tikkon_only, beinayim_only, _ = _lists_for_year(academic_year)
        codes = set(pd.to_numeric(df["report_code"], errors="coerce").dropna().astype(int).tolist())
    except Exception as exc:
        logger.warning("_detect_finance_division failed for %s: %s", path, exc)
        return None
    has_tikkon = bool(codes & set(tikkon_only))
    has_beinayim = bool(codes & set(beinayim_only))
    if has_tikkon and has_beinayim:
        return "both"
    if has_tikkon:
        return "tikkon"
    return "beinayim" if has_beinayim else None


def _load_gefen_files_unmerged(paths: list[Path], academic_year: str | None = None) -> tuple[list[pd.DataFrame], list[bool], list[dict]]:
    """Loads each gefen file individually, WITHOUT merging — used both by
    _load_gefen_files() (which merges afterwards, for the legacy/default path) and by
    _process()'s six-year division-split detection, which needs per-file division
    classification before deciding whether to merge at all."""
    loaded = [load_gefen(str(p)) for p in paths]
    dfs = [df for df, _ in loaded]
    dedup_flags = [was_dedup for _, was_dedup in loaded]
    per_file_stats = [
        {
            "filename": p.name,
            "division": _detect_gefen_division(df, academic_year),
            "rows": len(df),
            "was_deduplicated": was_dedup,
        }
        for p, df, was_dedup in zip(paths, dfs, dedup_flags)
    ]
    return dfs, dedup_flags, per_file_stats


_DIVISION_FILE_LABELS = {"tikkon": "חטיבה עליונה", "beinayim": "חטיבת ביניים"}


def _has_rows_of_both_divisions(df: pd.DataFrame, academic_year: str | None) -> bool:
    """_detect_gefen_division says "both" also for a file with no division code at all;
    only a file with rows of each division is really combined."""
    tikkon_only, beinayim_only, _ = _lists_for_year(academic_year)
    codes = set(df["report_code"].dropna().astype(int).tolist())
    return bool(codes & set(tikkon_only)) and bool(codes & set(beinayim_only))


def _needs_combined_gefen_split(
    gefen_dfs: list[pd.DataFrame], gefen_file_stats: list[dict], school_accounts: list[dict],
    tab_account_id: str | None, academic_year: str | None,
) -> bool:
    """A combined (both-divisions) doch — alone or next to other doch files — for a school
    whose two divisions are separate accounts: each division gets its own check."""
    combined = [df for df, s in zip(gefen_dfs, gefen_file_stats) if s["division"] == "both"]
    if not combined or not all(_has_rows_of_both_divisions(df, academic_year) for df in combined):
        return False
    tikkon_acc = gefen_accounts.resolve_bucket_account(school_accounts, "tikkon", tab_account_id)
    beinayim_acc = gefen_accounts.resolve_bucket_account(school_accounts, "beinayim", tab_account_id)
    return bool(tikkon_acc and beinayim_acc and tikkon_acc["id"] != beinayim_acc["id"])


def _split_combined_gefen_files(
    gefen_paths: list[Path], gefen_file_stats: list[dict], academic_year: str | None, out_dir: Path,
) -> tuple[list[Path] | None, dict[str, list[int]] | None, str | None]:
    """Rewrites the uploaded doch files as one raw doch file per division, so the rest of the
    pipeline sees the regular "one file per division" pair. A single-division file goes whole to
    its division; a combined file is split row by row: a division-only report code decides, and
    any other row (placeholder rows, codes of neither list) goes with the division block it sits
    in. An invoice row (supplier + invoice + amount, the rows load_gefen keeps) sitting between
    the two blocks can't be placed — returns (None, None, message) then.
    Several files of one division merge like _merge_gefen_dfs: an invoice row is kept from the
    first file that has its ichud (the same invoice downloaded twice, e.g. once with a newer
    status, is counted once); identical lines within one file all stay, as in loading it alone.
    Returns (paths in tikkon, beinayim order, {division: indexes of its source files}, None)."""
    tikkon_only, beinayim_only, _ = _lists_for_year(academic_year)
    tikkon_set, beinayim_set = set(tikkon_only), set(beinayim_only)

    def read_rows(path: Path) -> tuple[list, list[tuple]]:
        wb = openpyxl.load_workbook(str(path), read_only=True)
        try:
            rows = list(wb["דיווח ביצוע"].iter_rows(values_only=True))
        finally:
            wb.close()
        data = [tuple(r) for r in rows[1:] if any(v not in (None, "") for v in r)]
        # The same export doubled (first half == second half) — load_gefen's _deduplicate.
        half = len(data) // 2
        if data and len(data) % 2 == 0 and data[:half] == data[half:]:
            data = data[:half]
        return (list(rows[0]) if rows else []), data

    files = [read_rows(p) for p in gefen_paths]
    header = files[0][0] if files else []
    col = {name: i for i, name in enumerate(header)}
    code_i = col.get("קוד דווח")
    supplier_i, invoice_i, amount_i = col.get("קוד ושם ספק"), col.get("מספר חשבונית"), col.get("סכום פריט")

    def aligned(file_header: list, rows: list[tuple]) -> list[tuple]:
        # Columns by name, in the first file's order — files of another export version may
        # order them differently.
        if file_header == header:
            return rows
        pos = {name: i for i, name in enumerate(file_header)}
        return [tuple(r[pos[name]] if name in pos and pos[name] < len(r) else None for name in header) for r in rows]

    def cell(row: tuple, i: int | None):
        return row[i] if i is not None and i < len(row) else None

    def invoice_key(row: tuple) -> str | None:
        """ichud of an invoice row (as load_gefen builds it); None for a placeholder row."""
        supplier, invoice, amount = cell(row, supplier_i), cell(row, invoice_i), cell(row, amount_i)
        if any(v in (None, "") for v in (supplier, invoice, amount)):
            return None
        try:
            code = str(int(float(cell(row, code_i))))
        except (TypeError, ValueError):
            code = ""
        return f"{_extract_supplier_number(supplier)}-{normalize_amount(invoice)}-{code}-{normalize_amount(amount)}"

    def row_division(row: tuple) -> str | None:
        try:
            code = int(float(cell(row, code_i)))
        except (TypeError, ValueError):
            return None
        if code in tikkon_set and code not in beinayim_set:
            return "tikkon"
        if code in beinayim_set and code not in tikkon_set:
            return "beinayim"
        return None

    by_division: dict[str, list[list[tuple]]] = {"tikkon": [], "beinayim": []}
    sources: dict[str, list[int]] = {"tikkon": [], "beinayim": []}
    combined_name: str | None = None
    unplaced: list[str] = []
    for file_i, ((file_header, raw_rows), path, stat) in enumerate(zip(files, gefen_paths, gefen_file_stats)):
        rows = aligned(file_header, raw_rows)
        if stat["division"] in by_division:
            by_division[stat["division"]].append(rows)
            sources[stat["division"]].append(file_i)
            continue
        combined_name = combined_name or path.name
        own = [row_division(r) for r in rows]
        prev_div: list[str | None] = []
        last = None
        for d in own:
            last = d or last
            prev_div.append(last)
        next_div: list[str | None] = [None] * len(own)
        last = None
        for i in range(len(own) - 1, -1, -1):
            last = own[i] or last
            next_div[i] = last
        file_rows: dict[str, list[tuple]] = {"tikkon": [], "beinayim": []}
        for i, row in enumerate(rows):
            division = own[i]
            if division is None:
                before, after = prev_div[i], next_div[i]
                if before and after and before != after:
                    if invoice_key(row) is not None:
                        code = cell(row, code_i)
                        unplaced.append("" if code is None else str(code))
                        continue
                division = before or after
            file_rows[division].append(row)
        for division, division_rows in file_rows.items():
            by_division[division].append(division_rows)
            sources[division].append(file_i)

    if unplaced:
        codes = ", ".join(sorted({c for c in unplaced if c}))
        return None, None, (
            f"בקובץ הדיווח המשולב ({combined_name}) יש {len(unplaced)} שורות שלא ניתן לדעת לאיזו חטיבה "
            f"(עליונה / ביניים) הן שייכות{f' (קוד דיווח {codes})' if codes else ''}. "
            "אנא העלו קובץ דיווח נפרד לכל חטיבה."
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    out_paths: list[Path] = []
    for division in ("tikkon", "beinayim"):
        out_rows: list[tuple] = []
        earlier_keys: set[str] = set()
        placeholder_counts: dict[tuple, int] = {}
        for file_rows_list in by_division[division]:
            file_keys: set[str] = set()
            file_placeholders: dict[tuple, int] = {}
            for row in file_rows_list:
                key = invoice_key(row)
                if key is None:
                    # A placeholder line: kept as many times as the file holding it most often has it.
                    file_placeholders[row] = file_placeholders.get(row, 0) + 1
                    if file_placeholders[row] > placeholder_counts.get(row, 0):
                        out_rows.append(row)
                    continue
                if key in earlier_keys:
                    continue
                file_keys.add(key)
                out_rows.append(row)
            earlier_keys |= file_keys
            for row, n in file_placeholders.items():
                placeholder_counts[row] = max(placeholder_counts.get(row, 0), n)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "דיווח ביצוע"
        ws.append(header)
        for row in out_rows:
            ws.append(list(row))
        out = out_dir / f"{_DIVISION_FILE_LABELS[division]} - {combined_name}"
        wb.save(str(out))
        out_paths.append(out)
    return out_paths, sources, None


def _split_display_files(
    division_df: pd.DataFrame, division: str, source_indexes: list[int],
    gefen_dfs: list[pd.DataFrame], gefen_file_stats: list[dict],
) -> list[dict]:
    """The uploaded files a split division's check came from, as the check shows them (their
    real names — the file links download them from stored_file_paths), with this division's rows."""
    ichud = set(division_df["ichud"])
    return [
        {
            **gefen_file_stats[i],
            "division": division,
            "rows": int(gefen_dfs[i]["ichud"].isin(ichud).sum()),
        }
        for i in source_indexes
    ]


def _split_update_targets(
    update_log_id: str | None, school_id: str | None,
    split_divisions: tuple[str, str], account_by_division: dict[str, str | None],
) -> dict[str, str]:
    """Updating a check (add file / re-upload) whose files split into two divisions: the
    check being updated takes its own division (by account, else by its saved division, else
    the first), and the other division updates the sibling check of the same upload
    (summary.split_batch_id) when there is one — else it is saved as a new check. Without this
    every update of a split check left the old checks and added two new ones."""
    if not update_log_id:
        return {}
    try:
        db = get_admin_client()
        rows = (
            db.table("check_logs")
            .select("id, school_id, gefen_account_id, summary->>split_batch_id, summary->>division")
            .eq("id", update_log_id).execute().data
        )
        log = rows[0] if rows else None
        if not log or log.get("school_id") != school_id:
            return {}
        own = next((d for d in split_divisions if log.get("gefen_account_id") and account_by_division.get(d) == log["gefen_account_id"]), None)
        own = own or (log.get("division") if log.get("division") in split_divisions else split_divisions[0])
        targets = {own: update_log_id}
        other = next(d for d in split_divisions if d != own)
        batch_id = log.get("split_batch_id")
        if batch_id and account_by_division.get(other):
            siblings = (
                db.table("check_logs").select("id")
                .eq("school_id", school_id)
                .eq("gefen_account_id", account_by_division[other])
                .eq("summary->>split_batch_id", batch_id)
                .neq("id", update_log_id)
                .execute().data
            )
            if siblings:
                targets[other] = siblings[0]["id"]
        return targets
    except Exception as exc:
        logger.warning("split update targets for log %s failed (non-fatal): %s", update_log_id, exc)
        return {}


def _merge_gefen_dfs(dfs: list[pd.DataFrame]) -> tuple[pd.DataFrame, dict | None]:
    """Merges already-loaded gefen dataframes (dedup by 'ichud'). Extracted from the
    old _load_gefen_files() body unchanged, so the merged-path behavior is identical."""
    if len(dfs) == 1:
        return dfs[0], None

    if len(dfs) == 2:
        # Two gefen files — compute overlap, merge with dedup
        set0    = set(dfs[0]["ichud"])
        set1    = set(dfs[1]["ichud"])
        overlap = len(set0 & set1)

        if set0 >= set1:
            merged = dfs[0]
        elif set1 >= set0:
            merged = dfs[1]
        else:
            merged = (
                pd.concat([dfs[0], dfs[1]], ignore_index=True)
                .drop_duplicates(subset=["ichud"])
                .reset_index(drop=True)
            )

        merge_note = {
            "overlap": overlap,
            "unique": len(set0 | set1),
            "file0_rows": len(dfs[0]),
            "file1_rows": len(dfs[1]),
        }
        return merged, merge_note

    # Three or more gefen files — merge all with dedup
    merged = (
        pd.concat(dfs, ignore_index=True)
        .drop_duplicates(subset=["ichud"])
        .reset_index(drop=True)
    )
    merge_note = {"unique": len(merged)}
    return merged, merge_note


def _load_gefen_files(paths: list[Path], academic_year: str | None = None) -> tuple[pd.DataFrame, list[dict], dict | None]:
    dfs, _dedup_flags, per_file_stats = _load_gefen_files_unmerged(paths, academic_year)
    merged, merge_note = _merge_gefen_dfs(dfs)
    return merged, per_file_stats, merge_note


def _load_finance_raw(paths: list[Path], ftype: str) -> tuple[pd.DataFrame, str, dict]:
    """Load finance file(s) without renaming columns — reconciler needs 'report_code' intact.
    Multiple paths are concatenated and deduplicated.
    """
    if ftype == "kesafim2000":
        dfs = [load_kesafim(str(p)) for p in paths]
        df = pd.concat(dfs, ignore_index=True).drop_duplicates()
        filename = ", ".join(p.name for p in paths)
        stats = {"filename": filename, "software": "כספים2000", "cancelled_rows": None}
        return df, "כספים", stats
    if ftype == "schoolcash":
        dfs = [load_schoolcash(str(p)) for p in paths]
        df = pd.concat(dfs, ignore_index=True).drop_duplicates()
        filename = ", ".join(p.name for p in paths)
        stats = {"filename": filename, "software": "סקולקאש", "cancelled_rows": None}
        return df, "סקולקאש", stats
    loaded = [load_payscool(str(p)) for p in paths]
    df = loaded[0][0] if len(loaded) == 1 else pd.concat([d for d, _ in loaded], ignore_index=True).drop_duplicates()
    cancelled = sum(c for _, c in loaded)
    paren_normalized = 0
    if "מספר חשבונית" in df.columns:
        paren_normalized = int(df["מספר חשבונית"].apply(
            lambda v: canonical_payscool_invoice(v) != ("" if v is None else str(v).strip())
        ).sum())
    stats = {
        "filename": ", ".join(p.name for p in paths),
        "software": "פייסקול",
        "cancelled_rows": cancelled,
        "paren_invoice_normalized": paren_normalized,
    }
    return df, "פייסקול", stats


def _for_excel(df: pd.DataFrame) -> pd.DataFrame:
    """Return df with internal/computed columns removed.

    Only strip the raw internal names (report_code, ichud, etc.) — NOT their
    Hebrew renamed equivalents like קוד דיווח, which are display columns that
    belong in the Excel output.
    """
    keep = [c for c in df.columns if c not in _STRIP_COLS]
    return df[keep]


def _build_display_records(
    df: pd.DataFrame,
    col_map: list[tuple],
) -> list[dict]:
    """Build JSON records with unified display column names and value transforms."""
    result: dict[str, list] = {}
    for src_col, display_col, transform in col_map:
        if src_col in df.columns:
            series = df[src_col].fillna("").astype(str).replace("nan", "")
            if transform:
                series = series.apply(lambda v: transform(v) if v else "")
        else:
            series = pd.Series([""] * len(df))
        result[display_col] = series.tolist()

    # Transpose to list of dicts
    keys = [display_col for _, display_col, _ in col_map]
    return [
        {k: result[k][i] for k in keys}
        for i in range(len(df))
    ]
