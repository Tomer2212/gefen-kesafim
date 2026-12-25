import logging
import os
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel

import admin_access
import graph_client
import planned_meetings
from auth import get_current_user
from routers.schools_router import _reconcile_meeting_from_outlook
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

APP_URL = os.getenv("APP_URL", "http://localhost:5173")
CRON_SECRET = os.getenv("CRON_SECRET", "")


def _require_manager(user: dict):
    if user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")


@router.get("/connection")
def get_connection_status(user: Annotated[dict, Depends(get_current_user)]):
    for attempt in range(2):
        try:
            db = get_admin_client()
            org_conn = graph_client.get_org_connection(db, user["org_id"])
            user_conn = graph_client.get_user_connection(db, user["org_id"], user["id"])
            return {
                "org": {"status": org_conn["status"]} if org_conn else {"status": "disconnected"},
                "personal": {"status": user_conn["status"]} if user_conn else {"status": "disconnected"},
            }
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.warning("get_connection_status failed after 2 attempts: %s", exc)
                return {"org": {"status": "disconnected"}, "personal": {"status": "disconnected"}}


@router.get("/connect/microsoft/admin-consent-url")
def admin_consent_url(user: Annotated[dict, Depends(get_current_user)]):
    _require_manager(user)
    state = graph_client.make_state_token(user["org_id"], user["id"])
    return {"url": graph_client.get_admin_consent_url(state)}


@router.get("/connect/microsoft/callback")
def microsoft_admin_consent_callback(
    tenant: str | None = None,
    admin_consent: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    """Browser redirect target from Microsoft's admin-consent flow — no bearer token available here."""
    if error or not tenant or not state:
        return RedirectResponse(f"{APP_URL}/admin?tab=integrations&calendar=error")

    try:
        parsed = graph_client.parse_state_token(state)
    except Exception:
        return RedirectResponse(f"{APP_URL}/admin?tab=integrations&calendar=error")

    org_id = parsed["org_id"]
    user_id = parsed["user_id"]

    try:
        db = get_admin_client()
        existing = graph_client.get_org_connection(db, org_id)
        # Guard against two different orgs (tenants in this app's sense) ever sharing the
        # same real Microsoft 365 tenant_id — if they did, _get_app_only_token would hand
        # both orgs a token for the SAME real Microsoft tenant, and an advisor_id that
        # happens to resolve to a real user in that shared tenant could have their Outlook
        # mailbox written to by either org. Each org isolating to its own distinct tenant_id
        # is what currently makes the org_id check in _resolve_advisor_email meaningful.
        conflicting = (
            db.table("calendar_connections")
            .select("org_id")
            .eq("tenant_id", tenant)
            .eq("status", "connected")
            .neq("org_id", org_id)
            .execute()
        )
        if conflicting.data:
            logger.error(
                "Microsoft tenant %s is already connected to a different org (%s) — refusing to "
                "also connect it to org %s to avoid shared-mailbox cross-org leakage",
                tenant, conflicting.data[0]["org_id"], org_id,
            )
            return RedirectResponse(f"{APP_URL}/admin?tab=integrations&calendar=tenant_conflict")
        payload = {
            "org_id": org_id,
            "scope": "org",
            "provider": "microsoft",
            "tenant_id": tenant,
            "status": "connected",
            "connected_by": user_id,
        }
        if existing:
            db.table("calendar_connections").update(payload).eq("id", existing["id"]).execute()
        else:
            db.table("calendar_connections").insert(payload).execute()
    except Exception as exc:
        logger.error("failed to persist org calendar connection: %s", exc, exc_info=True)
        return RedirectResponse(f"{APP_URL}/admin?tab=integrations&calendar=error")

    return RedirectResponse(f"{APP_URL}/admin?tab=integrations&calendar=connected")


@router.get("/connect/microsoft/personal/start")
def personal_oauth_start(user: Annotated[dict, Depends(get_current_user)]):
    """Delegated OAuth fallback for a solo advisor without an org-wide admin connection."""
    state = graph_client.make_state_token(user["org_id"], user["id"])
    return {"url": graph_client.get_personal_oauth_url(state)}


@router.get("/connect/microsoft/personal/callback")
def personal_oauth_callback(code: str | None = None, state: str | None = None, error: str | None = None):
    if error or not code or not state:
        return RedirectResponse(f"{APP_URL}/notifications?calendar=error")

    try:
        parsed = graph_client.parse_state_token(state)
        token_data = graph_client.exchange_personal_code(code)
    except Exception as exc:
        logger.warning("personal Outlook OAuth exchange failed: %s", exc)
        return RedirectResponse(f"{APP_URL}/notifications?calendar=error")

    org_id = parsed["org_id"]
    user_id = parsed["user_id"]

    try:
        from datetime import datetime, timedelta, timezone
        db = get_admin_client()
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=token_data.get("expires_in", 3600))
        payload = {
            "org_id": org_id,
            "scope": "user",
            "provider": "microsoft",
            "user_id": user_id,
            "status": "connected",
            "access_token": graph_client.encrypt_token(token_data["access_token"]),
            "refresh_token": graph_client.encrypt_token(token_data["refresh_token"]),
            "expires_at": expires_at.isoformat(),
            "connected_by": user_id,
        }
        existing = graph_client.get_user_connection(db, org_id, user_id)
        if existing:
            db.table("calendar_connections").update(payload).eq("id", existing["id"]).execute()
        else:
            db.table("calendar_connections").insert(payload).execute()
    except Exception as exc:
        logger.error("failed to persist personal calendar connection: %s", exc, exc_info=True)
        return RedirectResponse(f"{APP_URL}/notifications?calendar=error")

    return RedirectResponse(f"{APP_URL}/notifications?calendar=connected")


class SyncEmailIn(BaseModel):
    calendar_sync_email: str | None = None


@router.get("/sync-email")
def get_sync_email(user: Annotated[dict, Depends(get_current_user)]):
    for attempt in range(2):
        try:
            db = get_admin_client()
            res = db.table("profiles").select("email, calendar_sync_email").eq("id", user["id"]).execute()
            row = res.data[0] if res.data else {}
            return {"email": row.get("email"), "calendar_sync_email": row.get("calendar_sync_email")}
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.warning("get_sync_email failed after 2 attempts: %s", exc)
                return {"email": None, "calendar_sync_email": None}


@router.patch("/sync-email")
def set_sync_email(body: SyncEmailIn, user: Annotated[dict, Depends(get_current_user)]):
    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("profiles").update({"calendar_sync_email": body.calendar_sync_email}).eq("id", user["id"]).execute()
            return {"ok": True}
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("set_sync_email failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


def _busy_view_for(user: dict, advisor_id: str, blocks: list[dict]) -> list[dict]:
    """An advisor sees another person's calendar only as busy times ("תפוס") — enough for the
    overlap warning and the busy-day colors, never what the event is (decided 2026-12-18). Their
    own calendar, and every calendar for an owner/manager (ביצועים), stays as Outlook has it."""
    if _sees_full_calendar(user, advisor_id):
        return blocks
    return [{**b, "subject": "תפוס", "private": True} for b in blocks]


def _sees_full_calendar(user: dict, advisor_id: str) -> bool:
    """Also an advisor granted ניהול → ביצועים ("הרשאות ניהול") — that tab shows every
    advisor's planned day in full."""
    if user.get("role") in ("owner", "manager") or advisor_id == user.get("id"):
        return True
    return user.get("role") == "advisor" and admin_access.has_admin_access(
        get_admin_client(), user, "admin_tab_performance")


def _with_meeting_status(db, org_id: str, advisor_id: str, blocks: list[dict], start: str, end: str) -> list[dict]:
    """ביצועים (raw): each meeting's block carries its status (colored by it), and the advisor's
    meetings Outlook doesn't return (a cancelled one is "free"; a failed sync has no event) are
    added from our table. Only for a caller who sees the calendar in full."""
    meeting_of = planned_meetings.meetings_of_events(db, [b.get("id") for b in blocks])
    out = []
    for b in blocks:
        m = (meeting_of or {}).get(b.get("id"))
        out.append({**b, "meeting_id": m["meeting_id"], "meeting_status": m["status"]} if m else b)
    for m in planned_meetings.missing_meetings(db, org_id, advisor_id, start[:10], end[:10], meeting_of):
        out.append({
            "id": f"meeting-{m['id']}", "start": f"{m['date']}T{m['start']}:00", "end": f"{m['date']}T{m['end']}:00",
            "subject": planned_meetings.meeting_subject(m), "private": False,
            "meeting_id": m["id"], "meeting_status": m["status"],
        })
    return out


@router.get("/freebusy")
def freebusy(
    advisor_id: str,
    start: str = Query(..., description="ISO datetime, e.g. 2026-07-20T00:00:00"),
    end: str = Query(..., description="ISO datetime, e.g. 2026-07-21T00:00:00"),
    raw: bool = Query(False, description="Skip reconcile_busy_blocks — return the calendar exactly as Outlook shows it, including events tied to meetings we've since marked completed/cancelled. Used by the 'ביצועים' historical view; the scheduling popovers (DayScheduleBlocks) must keep the reconciled version so a stale event doesn't block re-booking a slot."),
    user: Annotated[dict, Depends(get_current_user)] = None,
):
    for attempt in range(2):
        try:
            db = get_admin_client()
            blocks = graph_client.get_freebusy(db, user["org_id"], advisor_id, start, end)
            # blocks is None means the Graph check itself failed — surface that as
            # ok:False rather than silently returning an empty (indistinguishable from
            # "confirmed free") list. The frontend must never render a failed check as
            # if the advisor were genuinely free.
            if blocks is None:
                return {"busy": [], "ok": False}
            if raw:
                if _sees_full_calendar(user, advisor_id):
                    blocks = _with_meeting_status(db, user["org_id"], advisor_id, blocks, start, end)
                return {"busy": _busy_view_for(user, advisor_id, blocks), "ok": True}
            return {"busy": _busy_view_for(user, advisor_id, graph_client.reconcile_busy_blocks(db, blocks)), "ok": True}
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.warning("freebusy failed after 2 attempts: %s", exc)
                return {"busy": [], "ok": False}


def _handle_notification(db, notif: dict) -> None:
    """One Graph change notification -> reconcile the meeting it belongs to.

    clientState is the only thing protecting this endpoint from spoofed calls
    (there's no way to require an Authorization header on a Graph webhook), so
    it's verified before anything else. Events that aren't in our index (e.g.
    an advisor's unrelated personal calendar event, since a subscription covers
    their whole mailbox) are silently ignored — not every notification is ours."""
    subscription_id = notif.get("subscriptionId")
    event_id = (notif.get("resourceData") or {}).get("id")
    if not subscription_id or not event_id:
        return
    advisor_id = graph_client.verify_client_state(db, subscription_id, notif.get("clientState") or "")
    if not advisor_id:
        logger.warning("webhook notification failed clientState verification for subscription %s", subscription_id)
        return

    idx = db.table("calendar_event_index").select("meeting_id").eq("external_event_id", event_id).execute()
    if not idx.data:
        return  # not an event tied to any meeting we track
    meeting_row = (
        db.table("meetings")
        .select("id, school_id, meeting_date, start_time, end_time, status, calendar_sync, advisor_ids, advisor_id")
        .eq("id", idx.data[0]["meeting_id"])
        .execute()
    )
    if not meeting_row.data:
        return
    meeting = meeting_row.data[0]
    if meeting.get("status") != "scheduled":
        return

    school_row = db.table("schools").select("org_id").eq("id", meeting.get("school_id")).execute()
    org_id = school_row.data[0]["org_id"] if school_row.data else None
    if not org_id:
        return
    _reconcile_meeting_from_outlook(db, org_id, meeting)


@router.post("/webhook/microsoft")
async def microsoft_webhook(request: Request, validationToken: str | None = None):
    """Public endpoint — Microsoft Graph calls this directly the moment a synced
    advisor's calendar changes, no bearer token possible on their side. Two request
    shapes hit this same URL:
    - Subscription-creation handshake: a bare validationToken query param that must
      be echoed back as plain text within 10 seconds (Graph's proof the endpoint is real).
    - Real change notifications: a JSON body with a `value` array of notifications.
    """
    if validationToken is not None:
        return PlainTextResponse(validationToken, status_code=200)
    try:
        body = await request.json()
    except Exception:
        return Response(status_code=202)
    db = get_admin_client()
    for notif in body.get("value", []):
        try:
            _handle_notification(db, notif)
        except Exception as exc:
            logger.warning("webhook notification handling failed (non-fatal): %s", exc)
    return Response(status_code=202)


@router.post("/renew-subscriptions")
def renew_subscriptions(request: Request):
    """Cron-triggered (daily). Subscriptions expire after ~3 days regardless of how
    reliably the cron actually fires — see graph_client.renew_all_subscriptions_expiring_soon."""
    if not CRON_SECRET or request.headers.get("X-Cron-Secret") != CRON_SECRET:
        raise HTTPException(status_code=401, detail="unauthorized")
    db = get_admin_client()
    try:
        return graph_client.renew_all_subscriptions_expiring_soon(db)
    except Exception as exc:
        logger.error("renew_subscriptions failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת")
