import logging
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

import admin_access
from auth import get_current_user
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

_MANAGER_ROLES = ("owner", "manager")


def _require_manager(user: dict) -> None:
    if user["role"] not in _MANAGER_ROLES:
        raise HTTPException(status_code=403, detail="אין הרשאה")


@router.get("/offline-work")
def get_offline_work(
    advisor_id: str,
    date_from: str,
    date_to: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Offline-work entries (`meetings.offline_work_entries`) attributed to one advisor
    across ALL schools in the org, within a date range — used by the "ביצועים" admin tab.
    Filtering happens entirely in Postgres via `get_offline_work_for_advisor` (unnests the
    JSONB array server-side) — never fetch every meeting into Python and filter here."""
    admin_access.require_admin_access(get_admin_client(), user, "admin_tab_performance")
    for attempt in range(2):
        try:
            db = get_admin_client()
            res = db.rpc("get_offline_work_for_advisor", {
                "p_org_id": user["org_id"],
                "p_advisor_id": advisor_id,
                "p_date_from": date_from,
                "p_date_to": date_to,
            }).execute()
            return {"entries": res.data or []}
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_offline_work attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_offline_work failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.get("/office-work")
def get_office_work(
    advisor_id: str,
    date_from: str,
    date_to: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    """"עבודה כללית" an advisor reported from אזור אישי → ראשי (`personal_calendar_events`,
    kind office_work) — the "בפועל" column of ביצועים. Scoped by the caller's org, so another
    org's advisor id just returns nothing."""
    admin_access.require_admin_access(get_admin_client(), user, "admin_tab_performance")
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("personal_calendar_events")
                .select("id, event_date, start_time, end_time, title, details")
                .eq("org_id", user["org_id"]).eq("user_id", advisor_id).eq("kind", "office_work")
                .gte("event_date", date_from).lte("event_date", date_to)
                .order("event_date").order("start_time").execute().data or []
            )
            return {"entries": rows}
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_office_work attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_office_work failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
