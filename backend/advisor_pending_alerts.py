"""Daily alert to owners and managers: client schools whose accompanying advisor is "טרם הוגדר"
(advisor_pending.py) — or simply missing although the school is an active client.

Always on, every org, no settings: Sunday–Thursday from 08:00 Israel time, only when the list isn't
empty. Run by the 5-minute task cron (tasks_router.recompute_tasks_progress), but it works only in
the first ticks of each hour (`hourly_tick`): 08:00 sends, a missed hour is caught up at the next
one (until 20:00), and clearing an emptied list waits up to an hour. Every other tick does nothing
— not even a query — since a whole-org school list every 5 minutes would only add load.

- Which schools: status 'active' client schools (client_type 'school') whose client_status for
  DEFAULT_ACADEMIC_YEAR (inherited from earlier years) is 'active', with a required advisor type
  (by service type) that has no advisor — marked "טרם הוגדר" or not (`pending` vs `missing`).
- Who: every owner and manager of the org.
- One bell notification per user per day (their older one is marked read) and a popup the first
  time they are active from then on (`popup_shown_at`). The list itself is always read live.
- advisor_pending_alerts (UNIQUE org+user+date+kind) is the claim: two overlapping cron runs never
  alert twice; a failed notification insert deletes the claim so the next run retries.
- When the list empties, open alerts are marked read and unshown popups shown — checked only while
  the org has an open alert.
"""
import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import advisor_pending
from academic_years import DEFAULT_ACADEMIC_YEAR, resolve_inherited_year_admin

logger = logging.getLogger(__name__)

_IL_TZ = ZoneInfo("Asia/Jerusalem")
ALERTS_TABLE = "advisor_pending_alerts"
NOTIFICATION_TYPE = "advisor_pending_daily"
KIND = "daily"
SEND_DAYS = (0, 1, 2, 3, 4)  # Sunday–Thursday (0 = Sunday)
SEND_FROM_HOUR = 8
SEND_UNTIL_HOUR = 20  # not caught up after this — tomorrow's alert will do
HOURLY_TICK_MINUTES = 10  # the 5-minute cron's first two ticks of each hour (claims stop doubles)
POPUP_MAX_AGE_DAYS = 7
_ADVISOR_TABLES = {"gefen": "school_advisors_gefen", "current": "school_advisors_current",
                   "district": "school_advisors_district"}
_RECIPIENT_ROLES = ("owner", "manager")


def il_now(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(_IL_TZ)


def il_weekday(d: date) -> int:
    """0 = Sunday … 6 = Saturday."""
    return (d.weekday() + 1) % 7


def hourly_tick(now_il: datetime) -> bool:
    return now_il.minute < HOURLY_TICK_MINUTES


def send_window_open(now_il: datetime) -> bool:
    return il_weekday(now_il.date()) in SEND_DAYS and SEND_FROM_HOUR <= now_il.hour < SEND_UNTIL_HOUR


def schools_without_advisor(db, org_id: str) -> list[dict]:
    """Active client schools with a required advisor type that has no advisor, sorted by name:
    [{school_id, school_name, symbol, city, service_type, pending: [types], missing: [types],
      advisors: {type: [ids]}}]."""
    schools = (
        db.table("schools").select("id, name, symbol, city, client_type, advisor_pending_types")
        .eq("org_id", org_id).eq("status", "active").execute().data or []
    )
    schools = [s for s in schools if (s.get("client_type") or "school") == "school"]
    if not schools:
        return []
    ids = [s["id"] for s in schools]
    year = resolve_inherited_year_admin(db, ids, DEFAULT_ACADEMIC_YEAR)
    active = [s for s in schools if (year.get(s["id"]) or {}).get("client_status") == "active"
              and advisor_pending.required_types((year.get(s["id"]) or {}).get("service_type"))]
    if not active:
        return []
    active_ids = [s["id"] for s in active]
    lists: dict[str, dict[str, list[str]]] = {sid: {t: [] for t in _ADVISOR_TABLES} for sid in active_ids}
    for t, table in _ADVISOR_TABLES.items():
        for r in db.table(table).select("school_id, advisor_id").in_("school_id", active_ids).execute().data or []:
            lists[r["school_id"]][t].append(r["advisor_id"])
    out = []
    for s in active:
        service_type = (year.get(s["id"]) or {}).get("service_type")
        gaps = advisor_pending.required_gaps(service_type, "active", lists[s["id"]], s.get("advisor_pending_types"))
        if gaps["pending"] or gaps["missing"]:
            out.append({
                "school_id": s["id"], "school_name": s.get("name") or "", "symbol": s.get("symbol"),
                "city": s.get("city"), "service_type": service_type,
                "pending": gaps["pending"], "missing": gaps["missing"], "advisors": lists[s["id"]],
            })
    out.sort(key=lambda r: r["school_name"])
    return out


def _title(count: int) -> str:
    if count == 1:
        return "יש בית ספר אחד שהיועץ המלווה שלו טרם הוגדר. כל עוד לא הוגדר יועץ, לא יישלח אליו קישור לקביעת פגישה."
    return f"יש {count} בתי ספר שהיועץ המלווה שלהם טרם הוגדר. כל עוד לא הוגדר יועץ, לא יישלח אליהם קישור לקביעת פגישה."


def _recipients(db, org_id: str) -> list[str]:
    rows = db.table("profiles").select("id, role").eq("org_id", org_id).in_("role", list(_RECIPIENT_ROLES)).execute().data or []
    return [str(r["id"]) for r in rows]


def run_advisor_pending_alerts(db, now: datetime | None = None) -> dict:
    """One pass over every org. Never raises; a failing org is retried next run."""
    now_il = il_now(now)
    summary = {"orgs": 0, "sent": 0, "cleared": 0, "failed_orgs": 0}
    if not hourly_tick(now_il):
        return summary
    try:
        orgs = db.table("organizations").select("id").execute().data or []
    except Exception as exc:
        logger.warning("advisor pending alerts: org lookup failed (retried next run): %s", exc)
        return summary
    for org in orgs:
        summary["orgs"] += 1
        try:
            sent, cleared = _process_org(db, org["id"], now_il)
            summary["sent"] += sent
            summary["cleared"] += cleared
        except Exception as exc:
            summary["failed_orgs"] += 1
            logger.warning("advisor pending alerts failed for org %s (retried next run): %s", org.get("id"), exc)
    return summary


def _process_org(db, org_id: str, now_il: datetime) -> tuple[int, int]:
    today = now_il.date().isoformat()
    to_send: list[str] = []
    if send_window_open(now_il):
        recipients = _recipients(db, org_id)
        if recipients:
            done = {str(r["user_id"]) for r in (
                db.table(ALERTS_TABLE).select("user_id").eq("org_id", org_id).eq("kind", KIND)
                .eq("alert_date", today).in_("user_id", recipients).execute().data or [])}
            to_send = [u for u in recipients if u not in done]
    has_open = _has_open_alerts(db, org_id, now_il)
    if not to_send and not has_open:
        return 0, 0  # nothing to send and nothing to clear — no need to read the schools
    rows = schools_without_advisor(db, org_id)
    cleared = 0 if rows else _clear(db, org_id, now_il)
    sent = _send(db, org_id, to_send, len(rows), now_il) if rows and to_send else 0
    return sent, cleared


def _has_open_alerts(db, org_id: str, now_il: datetime) -> bool:
    since = (now_il.date() - timedelta(days=POPUP_MAX_AGE_DAYS - 1)).isoformat()
    rows = (db.table(ALERTS_TABLE).select("id").eq("org_id", org_id).gte("alert_date", since)
            .is_("popup_shown_at", "null").limit(1).execute().data or [])
    if rows:
        return True
    users = [str(p["id"]) for p in db.table("profiles").select("id").eq("org_id", org_id).execute().data or []]
    if not users:
        return False
    unread = (db.table("notifications").select("id").eq("type", NOTIFICATION_TYPE).in_("recipient_id", users)
              .is_("read_at", "null").limit(1).execute().data or [])
    return bool(unread)


def _clear(db, org_id: str, now_il: datetime) -> int:
    """The list emptied: open bell alerts are marked read and unshown popups shown."""
    now_iso = now_il.astimezone(timezone.utc).isoformat()
    db.table(ALERTS_TABLE).update({"popup_shown_at": now_iso}).eq("org_id", org_id).is_("popup_shown_at", "null").execute()
    users = [str(p["id"]) for p in db.table("profiles").select("id").eq("org_id", org_id).execute().data or []]
    if not users:
        return 0
    res = (db.table("notifications").update({"read_at": now_iso}).eq("type", NOTIFICATION_TYPE)
           .in_("recipient_id", users).is_("read_at", "null").execute())
    return len(res.data or [])


def _send(db, org_id: str, user_ids: list[str], count: int, now_il: datetime) -> int:
    today = now_il.date().isoformat()
    res = db.table(ALERTS_TABLE).upsert(
        [{"org_id": org_id, "user_id": u, "alert_date": today, "kind": KIND, "school_count": count} for u in user_ids],
        on_conflict="org_id,user_id,alert_date,kind", ignore_duplicates=True,
    ).execute()
    claimed = [str(r["user_id"]) for r in (res.data or [])]
    if not claimed:
        return 0
    now_iso = now_il.astimezone(timezone.utc).isoformat()
    try:
        db.table("notifications").update({"read_at": now_iso}).eq("type", NOTIFICATION_TYPE) \
            .in_("recipient_id", claimed).is_("read_at", "null").execute()
        db.table("notifications").insert([
            {"recipient_id": u, "type": NOTIFICATION_TYPE,
             "data": {"title": _title(count), "count": count, "deeplink": "/notifications"}}
            for u in claimed
        ]).execute()
    except Exception:
        try:
            db.table(ALERTS_TABLE).delete().eq("org_id", org_id).eq("kind", KIND).eq("alert_date", today) \
                .in_("user_id", claimed).execute()
        except Exception as exc:
            logger.warning("advisor pending alerts: undo of claims failed: %s", exc)
        raise
    return len(claimed)


def popup_due(db, org_id: str, user_id: str, now_il: datetime | None = None) -> bool:
    """One small query — polled by the sidebar together with the overdue-meetings popups."""
    now_il = now_il or il_now()
    since = (now_il.date() - timedelta(days=POPUP_MAX_AGE_DAYS - 1)).isoformat()
    rows = (db.table(ALERTS_TABLE).select("id").eq("org_id", org_id).eq("user_id", user_id)
            .is_("popup_shown_at", "null").gte("alert_date", since).limit(1).execute().data or [])
    return bool(rows)


def mark_popup_shown(db, org_id: str, user_id: str) -> None:
    db.table(ALERTS_TABLE).update({"popup_shown_at": datetime.now(timezone.utc).isoformat()}) \
        .eq("org_id", org_id).eq("user_id", user_id).is_("popup_shown_at", "null").execute()
