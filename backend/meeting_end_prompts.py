"""The end-of-meeting popup ("עדכון סטטוס פגישה") — when it is due, for whom, and what it saved.

The owner sets it in ניהול → פגישות → "אוטומציות" (organizations.end_prompt_*; NULL = exactly the
behavior before these settings existed):
- scope    'scheduled' (only a meeting still "נקבעה") | 'always' (also a completed one, until the
           advisor reported offline work for it)
- delay    minutes after the planned end: 0 / 15 / 30 / 60 (NULL = 60 when auto-completion is on, else 0)
- mode     'times' (the answer writes the meeting's hours, as before) | 'offline' (the planned hours
           stay; the answer is reported as the advisor's own offline work, split around the calls)
- dismiss  'allow' (✕ closes it for good) | 'until_answered' (✕ = "אחר כך": back after 30 minutes /
           the next login, up to 7 days back, for meetings that ended after end_prompt_since)

Asked of each performing advisor (meetings.advisor_ids) separately. State per meeting + user in
meeting_end_prompts (service_role only, deny-all RLS); `meeting_key` (date|start|end) — a meeting
moved to other hours is asked again.
"""
import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

IL = ZoneInfo("Asia/Jerusalem")
SETTINGS_COLS = "end_prompt_scope, end_prompt_delay_minutes, end_prompt_mode, end_prompt_dismiss, end_prompt_since, auto_complete_meetings_from_activity_enabled"
SCOPES = ("scheduled", "always")
DELAYS = (0, 15, 30, 60)
MODES = ("times", "offline")
DISMISS = ("allow", "until_answered")
ANSWERS = ("yes", "other_time", "calls_only", "calls_pending", "no", "dismissed")
# "רק השיחות שזוהו" answered before any call of the advisor was linked: the meeting stays
# "נקבעה" and becomes "בוצעה" when the first such call is linked (complete_waiting_for_calls);
# if none ever comes it stays open, for the daily "פגישות שהתאריך שלהן עבר" alert.
CALLS_PENDING = "calls_pending"
SNOOZE_MINUTES = 30
LOOKBACK_DAYS = 7
# Without "until answered", a popup is shown only this long after it became due (as before: 2 hours).
SHOW_WINDOW_MINUTES = 120
AUTO_REPORT_NOTE = "דווח מחלונית סוף פגישה"


def settings_of(org: dict | None) -> dict:
    org = org or {}
    auto_on = bool(org.get("auto_complete_meetings_from_activity_enabled"))
    delay = org.get("end_prompt_delay_minutes")
    return {
        "scope": org.get("end_prompt_scope") if org.get("end_prompt_scope") in SCOPES else "scheduled",
        # Before the setting: 1 hour after the end when auto-completion is on (it gets a chance to
        # close the meeting first), right at the end otherwise.
        "delay_minutes": delay if delay in DELAYS else (60 if auto_on else 0),
        "mode": org.get("end_prompt_mode") if org.get("end_prompt_mode") in MODES else "times",
        "dismiss": org.get("end_prompt_dismiss") if org.get("end_prompt_dismiss") in DISMISS else "allow",
        "since": org.get("end_prompt_since"),
    }


def meeting_key(m: dict) -> str:
    return f"{m.get('meeting_date')}|{(m.get('start_time') or '')[:5]}|{(m.get('end_time') or '')[:5]}"


def _end_at(m: dict) -> datetime | None:
    try:
        d = date.fromisoformat(str(m["meeting_date"])[:10])
        h, mi = (int(x) for x in str(m.get("end_time") or "")[:5].split(":"))
    except (KeyError, TypeError, ValueError):
        return None
    return datetime(d.year, d.month, d.day, h, mi, tzinfo=IL)


def _parse_ts(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def reported_offline(m: dict, user_id: str) -> bool:
    """The user already reported offline work for this meeting (a span or a legacy entry)."""
    for item in (m.get("offline_work_blocks") or []) + (m.get("offline_work_entries") or []):
        users = {str(u) for u in (item.get("user_ids") or [])} | {str(item.get("created_by") or "")}
        if str(user_id) in users:
            return True
    return False


def is_due(m: dict, state: dict | None, settings: dict, user_id: str, now: datetime) -> bool:
    """Pure: should this user be asked about this meeting now?"""
    status = m.get("status")
    if status != "scheduled" and not (settings["scope"] == "always" and status == "completed"):
        return False
    if settings["scope"] == "always" and status == "completed" and reported_offline(m, user_id):
        return False
    end = _end_at(m)
    if end is None:
        return False
    due_at = end + timedelta(minutes=settings["delay_minutes"])
    if now < due_at:
        return False
    until_answered = settings["dismiss"] == "until_answered"
    if until_answered:
        since = _parse_ts(settings.get("since"))
        if now - due_at > timedelta(days=LOOKBACK_DAYS) or (since and end < since):
            return False
    elif now - due_at > timedelta(minutes=SHOW_WINDOW_MINUTES):
        return False
    if state and state.get("meeting_key") == meeting_key(m):
        if state.get("answered_at"):
            return False
        if until_answered:
            snoozed = _parse_ts(state.get("snoozed_until"))
            if snoozed and snoozed > now:
                return False
        elif state.get("shown_at"):
            return False
    return True


def due_for_user(db, org: dict, org_id: str, user_id: str, now: datetime | None = None) -> list[dict]:
    """The meetings this user should be asked about now, oldest first."""
    now = now or datetime.now(IL)
    settings = settings_of(org)
    statuses = ["scheduled", "completed"] if settings["scope"] == "always" else ["scheduled"]
    back = LOOKBACK_DAYS + 1 if settings["dismiss"] == "until_answered" else 1
    meetings = (
        db.table("meetings")
        .select("id, school_id, meeting_date, start_time, end_time, status, advisor_ids, "
                "offline_work_blocks, offline_work_entries, calls_duration_seconds, schools!inner(org_id, name)")
        .eq("schools.org_id", org_id)
        .filter("advisor_ids", "cs", f'["{user_id}"]')
        .in_("status", statuses)
        .gte("meeting_date", (now.date() - timedelta(days=back)).isoformat())
        .lte("meeting_date", now.date().isoformat())
        .execute().data or []
    )
    # Only meetings whose time came are looked up in meeting_end_prompts — most polls end here.
    meetings = [m for m in meetings if is_due(m, None, settings, user_id, now)]
    if not meetings:
        return []
    states = {
        r["meeting_id"]: r for r in (
            db.table("meeting_end_prompts").select("meeting_id, meeting_key, shown_at, snoozed_until, answered_at")
            .eq("user_id", user_id).in_("meeting_id", [m["id"] for m in meetings]).execute().data or []
        )
    }
    out = []
    for m in meetings:
        if not is_due(m, states.get(m["id"]), settings, user_id, now):
            continue
        out.append({
            "id": m["id"], "school_id": m["school_id"], "school_name": (m.get("schools") or {}).get("name", ""),
            "meeting_date": m["meeting_date"], "start_time": (m.get("start_time") or "")[:5],
            "end_time": (m.get("end_time") or "")[:5], "status": m.get("status"),
            "advisor_ids": m.get("advisor_ids") or [], "my_calls_count": 0, "my_calls_seconds": 0,
        })
    if out:
        # "נקלטו 2 שיחות", "רק השיחות שזוהו".
        counts = my_calls(db, [p["id"] for p in out], user_id)
        for p in out:
            p["my_calls_count"], p["my_calls_seconds"] = counts.get(p["id"], (0, 0))
    return sorted(out, key=lambda x: (x["meeting_date"], x["end_time"]))


def _is_side(link: dict, user_id: str) -> bool:
    return str(user_id) in {str(link.get("advisor_id") or ""), str(link.get("counterpart_user_id") or "")}


def my_calls(db, meeting_ids: list[str], user_id: str) -> dict[str, tuple[int, int]]:
    """{meeting_id: (count, seconds)} of the user's own calls linked to each meeting. Non-fatal."""
    out: dict[str, tuple[int, int]] = {}
    if not meeting_ids:
        return out
    try:
        links = (
            db.table("meeting_call_links").select("meeting_id, advisor_id, counterpart_user_id, duration_seconds")
            .in_("meeting_id", meeting_ids).execute().data or []
        )
    except Exception as exc:
        logger.warning("meeting_end_prompts: calls lookup failed (non-fatal): %s", exc)
        return out
    for link in links:
        if _is_side(link, user_id):
            count, seconds = out.get(link["meeting_id"], (0, 0))
            out[link["meeting_id"]] = (count + 1, seconds + int(link.get("duration_seconds") or 0))
    return out


def waiting_users(db, meeting_id: str, links: list[dict]) -> list[dict]:
    """The "calls_pending" answers of this meeting whose user is now a side of a linked call."""
    rows = (
        db.table("meeting_end_prompts").select("id, org_id, user_id")
        .eq("meeting_id", meeting_id).eq("answer", CALLS_PENDING).execute().data or []
    )
    return [r for r in rows if any(_is_side(link, r["user_id"]) for link in links)]


def record(db, *, org_id: str, meeting: dict, user_id: str, action: str, answer: str | None = None,
           settings: dict | None = None) -> None:
    """action: 'shown' | 'later' | 'answered'. Never raises."""
    now = datetime.now(timezone.utc)
    row = {"org_id": org_id, "meeting_id": meeting["id"], "user_id": user_id,
           "meeting_key": meeting_key(meeting), "updated_at": now.isoformat()}
    until_answered = (settings or {}).get("dismiss") == "until_answered"
    if action == "shown":
        # Shown only when not answered for this key, so an older answer (the meeting's previous
        # hours) is cleared here.
        row.update(shown_at=now.isoformat(), answered_at=None, answer=None,
                   # Another tab / the next poll doesn't ask again meanwhile.
                   snoozed_until=(now + timedelta(minutes=SNOOZE_MINUTES)).isoformat())
    elif action == "later":
        if until_answered:
            row["snoozed_until"] = (now + timedelta(minutes=SNOOZE_MINUTES)).isoformat()
        else:
            row["answered_at"], row["answer"] = now.isoformat(), "dismissed"
    else:
        row["answered_at"], row["answer"] = now.isoformat(), answer if answer in ANSWERS else None
    try:
        db.table("meeting_end_prompts").upsert(row, on_conflict="meeting_id,user_id").execute()
    except Exception as exc:
        logger.warning("meeting_end_prompts.record failed (non-fatal): %s", exc)
