"""Daily reminder to fill the attendance clock ("שעון נוכחות") for days already past.

On by default for every org (decided 2026-12-25; ניהול → הגדרות, owner only):
organizations.attendance_reminder_enabled (default true) + attendance_reminder_hour (start hour of
a one-hour window, 7–19; NULL = 8) + attendance_reminder_audience {mode: all|roles|users, roles,
user_ids} (NULL = DEFAULT_AUDIENCE: advisors + managers). Each user may turn it off for
themselves (profiles.notification_preferences.notify_attendance_reminder = false — the popup's
"אל תזכיר לי", back on in התראות → התאמה אישית or the "שעון נוכחות" tab). Run by the 5-minute task
cron (tasks_router.recompute_tasks_progress).

- Which days (`missing_days`, also behind GET /attendance/my/missing): on most days from the 1st
  of the current month (Israel) up to yesterday — never today. On the user's FIRST WORKING DAY of
  the month (`reminder_month` — the 1st, or e.g. Sunday the 3rd when the 1st is a Friday) the
  WHOLE previous month instead: its final reminder before payroll, worded as the last one
  (`final`); after that day an ended month is never asked about again. Only working days of the user (their own week in organizations.work_hours, else the org's, else
  Sun–Thu) that aren't filled, from the day the user was added (profiles.created_at) — a user who
  joined mid-month is never asked about days before it. Filled (`is_filled`): any saved row, except work_home / field, which
  also need a start and an end time. A locked month (attendance_month_locks) → nothing is asked.
- When: in the chosen hour (a missed hour is caught up on the first ticks of each later hour until
  20:00), only on a working day of the user: one bell
  notification (their older one is marked read) and a popup the first time they are active from
  then on (`popup_shown_at`).
- attendance_reminder_alerts (UNIQUE org+user+date, `month` = the month asked about) is the claim
  that keeps two overlapping cron runs from alerting twice; a failed notification insert releases it.
- Clearing (in the window, and on the first ticks of every hour): a user with nothing missing any
  more in the month of their latest alert gets their notification marked read and any unshown
  popup marked shown.
"""
import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import work_hours

logger = logging.getLogger(__name__)

_IL_TZ = ZoneInfo("Asia/Jerusalem")
ALERTS_TABLE = "attendance_reminder_alerts"
NOTIFICATION_TYPE = "attendance_missing_daily"
POPUP_KIND = "attendance"

ALERT_HOURS = list(range(7, 20))  # window start hours: 07:00–08:00 … 19:00–20:00
DEFAULT_HOUR = 8
AUDIENCE_MODES = ("all", "roles", "users")
ROLES = ("advisor", "manager", "owner")
WORK_TYPES = ("work_home", "field")
POPUP_MAX_AGE_DAYS = 7
CLEAR_TICK_MINUTES = 10
SEND_UNTIL_HOUR = 20  # a missed reminder is caught up on the hourly ticks until 20:00
DEEPLINK = "/profile?tab=attendance"
DEFAULT_AUDIENCE = {"mode": "roles", "roles": ["advisor", "manager"]}
PREF_KEY = "notify_attendance_reminder"  # profiles.notification_preferences — False = off for this user
_HE_MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר",
              "נובמבר", "דצמבר"]


def il_now(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(_IL_TZ)


def clean_hour(value) -> int | None:
    try:
        h = int(value)
    except (TypeError, ValueError):
        return None
    return h if h in ALERT_HOURS else None


def clean_audience(value, org_user_ids=None) -> dict:
    """{mode, roles, user_ids}; nothing chosen yet (NULL) = DEFAULT_AUDIENCE (advisors + managers —
    the roles that have the "שעון נוכחות" tab); unknown mode → all; user ids kept only when they
    are the org's."""
    if not isinstance(value, dict):
        value = DEFAULT_AUDIENCE
    mode = value.get("mode") if value.get("mode") in AUDIENCE_MODES else "all"
    roles = sorted({r for r in (value.get("roles") or []) if r in ROLES})
    ids = [str(u) for u in (value.get("user_ids") or []) if u]
    if org_user_ids is not None:
        allowed = {str(u) for u in org_user_ids}
        ids = [u for u in ids if u in allowed]
    return {"mode": mode, "roles": roles, "user_ids": sorted(set(ids))}


def opted_out(profile: dict | None) -> bool:
    """The user turned the reminder off for themselves (the popup's "אל תזכיר לי", or
    התראות → התאמה אישית — where it is turned back on). Missing = on."""
    return ((profile or {}).get("notification_preferences") or {}).get(PREF_KEY) is False


def recipients(org: dict, profiles: dict[str, dict]) -> list[str]:
    aud = clean_audience(org.get("attendance_reminder_audience"), profiles)
    if aud["mode"] == "roles":
        out = [pid for pid, p in profiles.items() if p.get("role") in aud["roles"]]
    elif aud["mode"] == "users":
        out = list(aud["user_ids"])
    else:
        out = list(profiles)
    return [u for u in out if not opted_out(profiles.get(u))]


def is_filled(entry: dict | None) -> bool:
    if not entry:
        return False
    if (entry.get("day_type") or "work_home") in WORK_TYPES:
        return bool(entry.get("start_time")) and bool(entry.get("end_time"))
    return True


def is_working_day(week: dict, d: date) -> bool:
    return work_hours.day_window(week, d) is not None


def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def month_label(month: str) -> str:
    y, m = month.split("-")
    return f"{_HE_MONTHS[int(m) - 1]} {y}"


def first_working_day(week: dict | None, today: date) -> date:
    """The user's first working day of today's month (the 1st when none / no week given)."""
    d = today.replace(day=1)
    if week is None:
        return d
    while d.month == today.month:
        if is_working_day(week, d):
            return d
        d += timedelta(days=1)
    return today.replace(day=1)


def reminder_month(today: date, week: dict | None = None) -> str:
    """The month a reminder of `today` asks about: up to the user's first working day of the month
    the whole previous month (its last, final reminder — before it goes to payroll; e.g. Sunday
    the 3rd when the 1st is a Friday), after it the current month so far. The days skipped before
    that first working day are by definition not working days, so nothing of the new month is lost."""
    first = first_working_day(week, today)
    return month_key(today.replace(day=1) - timedelta(days=1)) if today <= first else month_key(today)


def is_final(month: str, today: date) -> bool:
    return month != month_key(today)


def month_range(month: str, today: date) -> tuple[date, date]:
    """[start, end) of the days asked about: an ended month whole, the current one up to yesterday."""
    y, m = (int(x) for x in month.split("-"))
    start = date(y, m, 1)
    if month == month_key(today):
        return start, today
    return start, (date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1))


def valid_month(month: str | None, today: date) -> str:
    """A month the popup may ask about: the current one, or the previous one (the 1st's final
    reminder, opened from the bell a few days later) — never anything else."""
    if month in (month_key(today), month_key(today.replace(day=1) - timedelta(days=1))):
        return month
    return month_key(today)


def missing_days(entries: list[dict], week: dict, start: date, end: date, locked: bool = False) -> list[str]:
    """Working days in [start, end) with no filled entry (ISO dates, ascending)."""
    if locked:
        return []
    by_date = {str(e.get("entry_date"))[:10]: e for e in entries or []}
    out, d = [], start
    while d < end:
        if is_working_day(week, d) and not is_filled(by_date.get(d.isoformat())):
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def fetch_user_missing(db, org_id: str, user_id: str, today: date, month: str | None = None) -> dict:
    """What the popup shows: {month, final, days, locked} for one user (the same rule as the cron).
    No month = the month a reminder of today asks about."""
    week = work_hours.advisor_week(work_hours.fetch(db, org_id), user_id)
    mk = valid_month(month, today) if month else reminder_month(today, week)
    start, end = month_range(mk, today)
    prof = db.table("profiles").select("created_at").eq("id", user_id).limit(1).execute().data or []
    joined = joined_on(prof[0] if prof else None)
    if joined and joined > start:
        start = joined
    locked = bool(db.table("attendance_month_locks").select("id").eq("user_id", user_id)
                  .eq("month", mk).limit(1).execute().data)
    entries = (db.table("attendance_entries").select("entry_date, day_type, start_time, end_time")
               .eq("user_id", user_id).eq("org_id", org_id)
               .gte("entry_date", start.isoformat()).lt("entry_date", end.isoformat())
               .execute().data or [])
    return {"month": mk, "final": is_final(mk, today),
            "days": missing_days(entries, week, start, end, locked), "locked": locked}


def _title(count: int, month: str, final: bool) -> str:
    what = "יום אחד" if count == 1 else f"{count} ימים"
    if final:
        verb = "לא מולא" if count == 1 else "לא מולאו"
        return (f"תזכורת אחרונה לחודש {month_label(month)}: {what} בשעון הנוכחות {verb}. "
                "החודש עובר לשכר — זו התזכורת האחרונה שתקבלו עליו.")
    verb = "עוד לא מולא" if count == 1 else "עוד לא מולאו"
    return f"{what} בשעון הנוכחות של החודש {verb}. כדאי למלא עכשיו."


def run_attendance_reminders(db, now: datetime | None = None) -> dict:
    """One pass over every org with the feature on. Never raises; a failing org is retried next run."""
    now_il = il_now(now)
    summary = {"orgs": 0, "sent": 0, "cleared": 0, "failed_orgs": 0}
    try:
        orgs = (db.table("organizations")
                .select("id, attendance_reminder_hour, attendance_reminder_audience, work_hours")
                .eq("attendance_reminder_enabled", True).execute().data or [])
    except Exception as exc:
        logger.warning("attendance reminders: org lookup failed (retried next run): %s", exc)
        return summary
    for org in orgs:
        summary["orgs"] += 1
        try:
            sent, cleared = _process_org(db, org, now_il)
            summary["sent"] += sent
            summary["cleared"] += cleared
        except Exception as exc:
            summary["failed_orgs"] += 1
            logger.warning("attendance reminders failed for org %s (retried next run): %s", org.get("id"), exc)
    return summary


def _open_alert_months(db, org_id: str, today: date) -> set[tuple[str, str]]:
    """{(user, month)} of the alerts sent this month — what clearing re-checks, each month on its
    own (the final reminder of last month and this month's reminders live side by side)."""
    rows = (db.table(ALERTS_TABLE).select("user_id, month").eq("org_id", org_id)
            .gte("alert_date", today.replace(day=1).isoformat()).execute().data or [])
    return {(str(r["user_id"]), r.get("month") or month_key(today)) for r in rows}


def joined_on(profile: dict | None) -> date | None:
    """The Israel date the user was added (profiles.created_at) — days before it were never theirs."""
    raw = (profile or {}).get("created_at")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(_IL_TZ).date()
    except ValueError:
        return None


def _send_window_open(hour: int, now_il: datetime) -> bool:
    """The chosen hour, plus the first ticks of every later hour until 20:00 — so a missed cron
    hour never costs the day's reminder (above all the month's final one). The claim keeps it once."""
    if now_il.hour == hour:
        return True
    return hour < now_il.hour < SEND_UNTIL_HOUR and now_il.minute < CLEAR_TICK_MINUTES


def _alerted_today(db, org_id: str, today: date) -> set[str]:
    rows = (db.table(ALERTS_TABLE).select("user_id").eq("org_id", org_id)
            .eq("alert_date", today.isoformat()).execute().data or [])
    return {str(r["user_id"]) for r in rows}


def _process_org(db, org: dict, now_il: datetime) -> tuple[int, int]:
    org_id = org["id"]
    today = now_il.date()
    hour = clean_hour(org.get("attendance_reminder_hour")) or DEFAULT_HOUR
    sending = _send_window_open(hour, now_il)
    # Clearing (users alerted this month who filled what was missing) runs on the first ticks of
    # each hour only — a check every 5 minutes would only add load.
    clearing = now_il.minute < CLEAR_TICK_MINUTES
    if not sending and not clearing:
        return 0, 0
    wh = work_hours.normalize(org.get("work_hours"))
    week_of = lambda uid: work_hours.advisor_week(wh, uid)  # noqa: E731
    to_send: dict[str, str] = {}
    if sending:
        already = _alerted_today(db, org_id, today)
        profiles = {str(p["id"]): p for p in (db.table("profiles").select("id, role, created_at, notification_preferences")
                                              .eq("org_id", org_id).execute().data or [])}
        # Only users for whom today is a working day get a reminder (the final one too: it waits
        # for their first working day of the month).
        to_send = {u: reminder_month(today, week_of(u)) for u in recipients(org, profiles)
                   if u in profiles and u not in already and is_working_day(week_of(u), today)}
    to_clear = _open_alert_months(db, org_id, today) if clearing else set()
    checks = {(u, mk) for u, mk in to_send.items()} | to_clear
    if not checks:
        return 0, 0
    users = sorted({u for u, _ in checks})
    if not sending:
        profiles = {str(p["id"]): p for p in (db.table("profiles").select("id, role, created_at, notification_preferences")
                                              .in_("id", users).execute().data or [])}
    month_set = sorted({mk for _, mk in checks})
    locked = {(str(r["user_id"]), r["month"])
              for r in (db.table("attendance_month_locks").select("user_id, month")
                        .in_("month", month_set).in_("user_id", users).execute().data or [])}
    first = min(month_range(mk, today)[0] for mk in month_set)
    entries = (db.table("attendance_entries").select("user_id, entry_date, day_type, start_time, end_time")
               .eq("org_id", org_id).in_("user_id", users)
               .gte("entry_date", first.isoformat()).lt("entry_date", today.isoformat())
               .execute().data or [])
    by_user: dict[str, list[dict]] = {}
    for e in entries:
        by_user.setdefault(str(e["user_id"]), []).append(e)

    def count(uid: str, mk: str) -> int:
        start, end = month_range(mk, today)
        joined = joined_on(profiles.get(uid))
        if joined and joined > start:
            start = joined
        return len(missing_days(by_user.get(uid, []), week_of(uid), start, end, (uid, mk) in locked))

    done = [(u, mk) for u, mk in to_clear if not count(u, mk)]
    cleared = _clear(db, org_id, done, now_il) if done else 0
    due = {}
    for uid, mk in to_send.items():
        n = count(uid, mk)
        if n:
            due[uid] = (n, mk)
    return (_send(db, org_id, due, now_il) if due else 0), cleared


def _clear(db, org_id: str, done: list[tuple[str, str]], now_il: datetime) -> int:
    """(user, month) pairs with nothing missing any more: that month's bell alert is marked read
    and its unshown popup shown — another month's alert of the user is left alone."""
    now_iso = now_il.astimezone(timezone.utc).isoformat()
    by_month: dict[str, list[str]] = {}
    for uid, mk in done:
        by_month.setdefault(mk, []).append(uid)
    cleared = 0
    for mk, user_ids in by_month.items():
        res = (db.table("notifications").update({"read_at": now_iso}).eq("type", NOTIFICATION_TYPE)
               .eq("data->>month", mk).in_("recipient_id", user_ids).is_("read_at", "null").execute())
        db.table(ALERTS_TABLE).update({"popup_shown_at": now_iso}).eq("org_id", org_id).eq("month", mk) \
            .in_("user_id", user_ids).is_("popup_shown_at", "null").execute()
        cleared += len(res.data or [])
    return cleared


def _send(db, org_id: str, due: dict[str, tuple[int, str]], now_il: datetime) -> int:
    """due = {user: (missing count, month asked about)}."""
    rows = [{"org_id": org_id, "user_id": uid, "alert_date": now_il.date().isoformat(), "month": mk,
             "missing_count": n} for uid, (n, mk) in due.items()]
    res = db.table(ALERTS_TABLE).upsert(rows, on_conflict="org_id,user_id,alert_date",
                                        ignore_duplicates=True).execute()
    claimed = [str(r["user_id"]) for r in (res.data or [])]
    if not claimed:
        return 0
    today = now_il.date()
    now_iso = now_il.astimezone(timezone.utc).isoformat()
    prev = month_key(today.replace(day=1) - timedelta(days=1))
    try:
        # The bell holds the latest alert of each month: an older one of the same month is replaced.
        # Last month's alert (its final reminder) stays until that month is filled (_clear) — a
        # regular reminder of the new month never hides it; anything older is put away.
        db.table("notifications").update({"read_at": now_iso}).eq("type", NOTIFICATION_TYPE) \
            .in_("recipient_id", claimed).is_("read_at", "null").neq("data->>month", prev).execute()
        db.table("notifications").insert([
            {"recipient_id": uid, "type": NOTIFICATION_TYPE,
             "data": {"title": _title(due[uid][0], due[uid][1], is_final(due[uid][1], today)),
                      "count": due[uid][0], "month": due[uid][1], "final": is_final(due[uid][1], today),
                      "deeplink": DEEPLINK}}
            for uid in claimed
        ]).execute()
    except Exception:
        try:
            db.table(ALERTS_TABLE).delete().eq("org_id", org_id).eq("alert_date", now_il.date().isoformat()) \
                .in_("user_id", claimed).execute()
        except Exception as exc:
            logger.warning("attendance reminders: undo of claims failed: %s", exc)
        raise
    return len(claimed)


def popup_due(db, org_id: str, user_id: str, now_il: datetime) -> list[str]:
    """The months of alerts not shown yet as a popup, oldest first ([] = none) — one popup each,
    so a final reminder the user missed (absent on that day) still opens next to the new month's.
    One small query (polled by the sidebar with the overdue-meetings popups). Only alerts sent
    this month count, so no new month ever re-asks about an older one."""
    today = now_il.date()
    since = max(today.replace(day=1), today - timedelta(days=POPUP_MAX_AGE_DAYS - 1)).isoformat()
    rows = (db.table(ALERTS_TABLE).select("month").eq("org_id", org_id).eq("user_id", user_id)
            .is_("popup_shown_at", "null").gte("alert_date", since).execute().data or [])
    return sorted({r.get("month") or month_key(today) for r in rows})


def mark_popup_shown(db, org_id: str, user_id: str) -> None:
    db.table(ALERTS_TABLE).update({"popup_shown_at": datetime.now(timezone.utc).isoformat()}) \
        .eq("org_id", org_id).eq("user_id", user_id).is_("popup_shown_at", "null").execute()


def close_for_user(db, user_id: str) -> None:
    """The user turned the reminder off for themselves: their pending popup and bell alert go."""
    now_iso = datetime.now(timezone.utc).isoformat()
    db.table(ALERTS_TABLE).update({"popup_shown_at": now_iso}).eq("user_id", user_id) \
        .is_("popup_shown_at", "null").execute()
    db.table("notifications").update({"read_at": now_iso}).eq("type", NOTIFICATION_TYPE) \
        .eq("recipient_id", user_id).is_("read_at", "null").execute()


def close_pending(db, org_id: str) -> None:
    """The org turned the reminder off: pending popups dropped, bell alerts marked read."""
    now_iso = datetime.now(timezone.utc).isoformat()
    db.table(ALERTS_TABLE).update({"popup_shown_at": now_iso}).eq("org_id", org_id) \
        .is_("popup_shown_at", "null").execute()
    user_ids = [str(p["id"]) for p in (db.table("profiles").select("id").eq("org_id", org_id).execute().data or [])]
    if user_ids:
        db.table("notifications").update({"read_at": now_iso}).eq("type", NOTIFICATION_TYPE) \
            .in_("recipient_id", user_ids).is_("read_at", "null").execute()
