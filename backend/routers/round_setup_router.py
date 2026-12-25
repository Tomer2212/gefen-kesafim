"""Preparing a "סבב פגישות" before it exists: saved drafts (meeting_round_drafts) and the school-choice
step (which schools answer the filter, and why the others don't). A draft is a separate row, never a
round: nothing counts it, sends from it or overlaps with it. Every manager of the org sees it."""
import json
import logging
import time
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import round_membership
import task_logic
from academic_years import DEFAULT_ACADEMIC_YEAR
from auth import get_current_user
from routers.rounds_router import _require_tasks_manage, _require_tasks_view
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
# Registered in main.py before rounds_router, whose GET /{round_id} would take "/drafts".
router = APIRouter(tags=["rounds"])

MAX_PAYLOAD_CHARS = 2_000_000


class DraftIn(BaseModel):
    name: str | None = None
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    payload: dict
    # The updated_at this copy was opened with; None = save over whatever is there.
    expected_updated_at: str | None = None


class AudienceExplainIn(BaseModel):
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    criteria: dict | None = None  # None / no conditions = every school, no reasons


def _clean(body: DraftIn, user: dict) -> dict:
    if len(json.dumps(body.payload)) > MAX_PAYLOAD_CHARS:
        raise HTTPException(status_code=413, detail="הטיוטה גדולה מדי")
    return {"name": (body.name or "").strip()[:200] or None, "academic_year": body.academic_year, "payload": body.payload,
            "updated_by": user["id"], "updated_at": datetime.now(timezone.utc).isoformat()}


def _with_names(db, rows: list[dict]) -> list[dict]:
    try:
        ids = list({r["updated_by"] for r in rows if r.get("updated_by")})
        names = {p["id"]: p.get("full_name") or p.get("email") or ""
                 for p in db.table("profiles").select("id, full_name, email").in_("id", ids).execute().data or []} if ids else {}
        for r in rows:
            r["updated_by_name"] = names.get(r.get("updated_by"), "")
    except Exception as exc:
        logger.warning("draft names failed (non-fatal): %s", exc)
    return rows


def _get_draft(db, user: dict, draft_id: str) -> dict:
    rows = db.table("meeting_round_drafts").select("*").eq("id", draft_id).eq("org_id", user["org_id"]).execute().data
    if not rows:
        raise HTTPException(status_code=404, detail="הטיוטה לא נמצאה")
    return rows[0]


@router.get("/drafts")
def list_drafts(user: Annotated[dict, Depends(get_current_user)], academic_year: str = DEFAULT_ACADEMIC_YEAR):
    _require_tasks_view(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (db.table("meeting_round_drafts").select("id, name, academic_year, updated_by, updated_at")
                    .eq("org_id", user["org_id"]).eq("academic_year", academic_year)
                    .order("updated_at", desc=True).execute().data or [])
            return _with_names(db, rows)
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_drafts attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("list_drafts failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.get("/drafts/{draft_id}")
def get_draft(draft_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_view(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            return _with_names(db, [_get_draft(db, user, draft_id)])[0]
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_draft attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_draft failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.post("/drafts")
def create_draft(body: DraftIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    row = {**_clean(body, user), "org_id": user["org_id"], "created_by": user["id"]}
    return get_admin_client().table("meeting_round_drafts").insert(row).execute().data[0]


@router.put("/drafts/{draft_id}")
def save_draft(draft_id: str, body: DraftIn, user: Annotated[dict, Depends(get_current_user)]):
    """409 draft_changed when someone saved it since this copy was opened."""
    _require_tasks_manage(user)
    db = get_admin_client()
    _get_draft(db, user, draft_id)
    query = db.table("meeting_round_drafts").update(_clean(body, user)).eq("id", draft_id).eq("org_id", user["org_id"])
    if body.expected_updated_at:
        query = query.eq("updated_at", body.expected_updated_at)
    saved = query.execute().data
    if not saved:
        now = _with_names(db, [_get_draft(db, user, draft_id)])[0]
        raise HTTPException(status_code=409, detail={
            "code": "draft_changed", "updated_at": now["updated_at"], "updated_by_name": now.get("updated_by_name") or ""})
    return saved[0]


@router.delete("/drafts/{draft_id}")
def delete_draft(draft_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    db = get_admin_client()
    _get_draft(db, user, draft_id)
    db.table("meeting_round_drafts").delete().eq("id", draft_id).eq("org_id", user["org_id"]).execute()
    return {"ok": True}


def _failed_conditions(criteria: dict, school: dict, meetings: list[dict], year_row: dict | None,
                       goals: list[dict], letters: list[dict]) -> list[dict] | None:
    """None = the school answers the filter (task_logic.evaluate_tree); otherwise the conditions it
    doesn't answer, of the filter's closest "או" group."""
    closest: list[dict] | None = None
    for group in criteria.get("groups") or []:
        conditions = group.get("conditions") or []
        if not conditions:
            continue
        failed = [c for c in conditions
                  if not task_logic._eval_condition_for_matching(c, school, meetings, year_row, goals, letters)]
        if not failed:
            return None
        if closest is None or len(failed) < len(closest):
            closest = failed
    return closest or []


def _reason(cond: dict, school: dict, year_row: dict | None, names: dict[str, str]) -> dict:
    if cond.get("type") in ("meeting", "goal", "control_letter"):
        return {"label": "תנאי נוסף בסינון", "value": None}
    field = cond.get("field") or ""
    if field in ("advisor_gefen", "advisor_current", "advisor_district"):
        people = [names[a] for a in school.get(field) or [] if names.get(a)]
        return {"label": task_logic.FIELD_LABELS.get(field, field), "value": ", ".join(people) or "לא הוגדר"}
    out = round_membership._reason(field, school, year_row)
    if isinstance(school.get(field), bool) or isinstance((year_row or {}).get(field), bool):
        out["value"] = "כן" if (school.get(field) or (year_row or {}).get(field)) else "לא"
    return {"label": out["label"], "value": out["value"]}


@router.post("/audience-explain")
def audience_explain(body: AudienceExplainIn, user: Annotated[dict, Depends(get_current_user)]):
    """Every active school of the org: does it answer the filter, and if not — which details don't."""
    _require_tasks_manage(user)
    criteria = body.criteria or {}
    filtered = any(g.get("conditions") for g in criteria.get("groups") or [])
    schools, meetings, year_map, goals, letters = task_logic._fetch_schools_and_meetings(
        user["org_id"], body.academic_year, details_only=task_logic.only_field_conditions(criteria))
    names: dict[str, str] = {}
    try:
        names = {p["id"]: p.get("full_name") or p.get("email") or "" for p in
                 get_admin_client().table("profiles").select("id, full_name, email").eq("org_id", user["org_id"]).execute().data or []}
    except Exception as exc:
        logger.warning("audience_explain names failed (non-fatal): %s", exc)
    same_person: dict[str, bool] = {}
    try:
        six_year = [s["id"] for s in schools if s.get("stage") == "sheshshnati"]
        if six_year:
            same_person = {r["id"]: r.get("principal_same_person") for r in
                           get_admin_client().table("schools").select("id, principal_same_person").in_("id", six_year).execute().data or []}
    except Exception as exc:
        logger.warning("audience_explain principal_same_person failed (non-fatal): %s", exc)
    by_school: dict[str, list[dict]] = {}
    for m in meetings:
        by_school.setdefault(m["school_id"], []).append(m)
    # גפן+שוטף schools: their meeting coordinators for גפן and for שוטף (the "התאמה אישית" window
    # flags the ones that differ — a combined meeting then needs a choice of whom to send it to).
    gc_coordinators: dict[str, dict] = {}
    try:
        gc_ids = [s["id"] for s in schools if (year_map.get(s["id"]) or {}).get("service_type") == "gefen_current"]
        if gc_ids:
            from routers import tasks_router
            for row in (get_admin_client().table("schools").select("*").eq("org_id", user["org_id"])
                        .in_("id", gc_ids).execute().data or []):
                g, c = tasks_router._gefen_current_coordinators(row, None)
                gc_coordinators[row["id"]] = {
                    "gefen": (g or {}).get("name") or (g or {}).get("email"), "current": (c or {}).get("name") or (c or {}).get("email"),
                    "differ": bool(g and c and not tasks_router._same_coordinator(g, c)),
                }
    except Exception as exc:
        logger.warning("audience_explain gefen+current coordinators failed (non-fatal): %s", exc)
    out = []
    for s in schools:
        sid = s["id"]
        year_row = year_map.get(sid)
        failed = _failed_conditions(criteria, s, by_school.get(sid, []), year_row,
                                    goals.get(sid) or [], letters.get(sid) or []) if filtered else []
        out.append({
            "school_id": sid, "school_name": s.get("name"), "symbol": s.get("symbol"), "city": s.get("city"),
            "authority": s.get("authority"), "stage": s.get("stage"),
            "matches": filtered and failed is None,
            "service_type": (year_row or {}).get("service_type"),
            "advisors": task_logic.school_advisor_lists(s),
            "principal_same_person": bool(same_person.get(sid)),
            "gc_same": bool(s.get("advisor_gefen_current_same")),
            "gc_separate_card": task_logic.gefen_current_separate(year_row),
            "gc_coordinators": gc_coordinators.get(sid),
            "reasons": [_reason(c, s, year_row, names) for c in failed or []],
        })
    out.sort(key=lambda r: r["school_name"] or "")
    return {"schools": out}
