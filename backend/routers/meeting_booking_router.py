import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException

import booking_lock
import booking_requests
import graph_client
import school_directory
import meeting_activity
import meeting_rounds
import meeting_rules
import slot_policy
import work_hours
import task_logic
from academic_years import DEFAULT_ACADEMIC_YEAR
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()
_IL_TZ = ZoneInfo("Asia/Jerusalem")


def _now_il() -> datetime:
    return datetime.now(_IL_TZ)


def _upcoming_dates(dates: list[str]) -> list[str]:
    """A link lives for weeks, so its date range may already have started: past days are never
    offered (today is, from the current time on — see _not_started_yet)."""
    today = _now_il().date().isoformat()
    return [d for d in dates if d >= today]


def _not_started_yet(meeting_date: str, start_time: str) -> bool:
    now = _now_il()
    return (meeting_date, start_time) > (now.date().isoformat(), now.strftime("%H:%M"))


def _get_valid_token(db, token: str, allow_closed: bool = False) -> dict:
    """allow_closed: the page itself still loads a link closed by the staff (closed_message —
    e.g. a request sent by mistake) to show its message; nothing can be booked through it."""
    res = db.table("meeting_booking_tokens").select("*").eq("token", token).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="קישור לא נמצא")
    row = res.data[0]
    expires_at = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
    if datetime.now(timezone.utc) > expires_at:
        raise HTTPException(status_code=410, detail="פג תוקפו של קישור זה")
    if row.get("closed_message") and not allow_closed:
        raise HTTPException(status_code=410, detail=row["closed_message"])
    _limit_to_round(db, row)
    return row


def _limit_to_round(db, token_row: dict) -> None:
    """A link of a round's task follows the round as it is now, however old the link: kept on the
    row as _round_rule (meeting_rounds.school_rule), and its not-yet-booked requests offer only
    dates inside the round. Never written back. Non-fatal: on failure the link works as sent."""
    if not token_row.get("task_id") or not token_row.get("date_ranges"):
        return
    try:
        tasks = (
            db.table("org_tasks").select("id, round_id, round_exceptions, academic_year")
            .eq("id", token_row["task_id"]).execute().data or []
        )
        if not tasks or not tasks[0].get("round_id"):
            return
        token_row["_round_rule"] = rule = _round_rule(db, token_row, tasks[0])
        if not rule:
            return
        booked = set(token_row.get("booked_ranges") or [])
        token_row["date_ranges"] = [
            r if r.get("key") in booked
            else {**r, "segments": meeting_rounds.trim_segments(_range_segments(r), rule["window"], "start_date", "end_date")}
            for r in token_row["date_ranges"]
        ]
    except Exception as exc:
        logger.warning("round lookup failed for token %s (non-fatal): %s", token_row.get("id"), exc)


def _round_rule(db, token_row: dict, task: dict) -> dict | None:
    ctx = meeting_rounds.load_context(db, task["round_id"], token_row["org_id"], token_row["school_id"])
    if not ctx:
        return None
    schools, meetings, year_map, _g, _c = task_logic._fetch_schools_and_meetings(
        token_row["org_id"], ctx["round"]["academic_year"], only_school_ids=[token_row["school_id"]],
    )
    if not schools:
        return None
    rule = meeting_rounds.school_rule(ctx, task, schools[0], meetings, year_map.get(token_row["school_id"]))
    return {**rule, "school": schools[0], "task": task, "meetings": meetings,
            "dates": (ctx["round"]["start_date"], ctx["round"]["end_date"])}


NOT_NEEDED_MESSAGE = "אין צורך לקבוע פגישה דרך קישור זה. תודה!"


def _round_blocking(token_row: dict, range_row: dict) -> bool:
    """The round no longer needs this request: the school left it, the round was closed, none of
    its dates is in the round, or the meeting is booked as far as the round is concerned (e.g.
    booked through the link and later moved to a date the link never offered)."""
    rule = token_row.get("_round_rule")
    if not rule:
        return False
    if rule["out"] or rule["closed"] or meeting_rounds.has_no_dates(range_row.get("segments"), "start_date"):
        return True
    cond = {"type": "meeting", "meeting_service_type": range_row.get("service_type"), "stage_scope": range_row.get("stage_scope")}
    return task_logic.round_covers(meeting_rounds.apply_round_rule(rule, cond), rule["school"])


def _round_has_meeting(rule: dict, range_row: dict) -> bool:
    """The school holds a meeting of this request's type in the round (whatever its date)."""
    parts = set(task_logic.meeting_parts(range_row.get("service_type")))
    start, end = rule["dates"]
    return any(parts & set(task_logic.meeting_parts(m.get("meeting_service_type"))) and start <= (m.get("meeting_date") or "")[:10] <= end
               and meeting_rules.counts_in_round(m, rule.get("counting")) for m in rule["meetings"])


def _round_blocking_now(db, token_row: dict, range_row: dict) -> bool:
    """_round_blocking against the meetings as they are now (the booking's own last check, inside
    its lock, must see one another booking just made)."""
    rule = token_row.get("_round_rule")
    if not rule:
        return False
    try:
        fresh = _round_rule(db, token_row, rule["task"])
    except Exception as exc:
        logger.warning("round re-check failed for token %s (non-fatal): %s", token_row.get("id"), exc)
        fresh = rule
    return bool(fresh) and _round_blocking({**token_row, "_round_rule": fresh}, range_row)


def _open_months(token_row: dict) -> list[str]:
    booked = set(token_row.get("booked_months") or [])
    return [m for m in (token_row.get("months") or []) if m not in booked]


def _is_range_mode(token_row: dict) -> bool:
    return bool(token_row.get("date_ranges"))


def _range_by_key(token_row: dict, range_key: str) -> dict:
    for r in (token_row.get("date_ranges") or []):
        if r["key"] == range_key:
            return r
    raise HTTPException(status_code=404, detail="טווח לא נמצא")


def _range_is_booked(token_row: dict, range_key: str) -> bool:
    return range_key in set(token_row.get("booked_ranges") or [])


def _range_segments(range_row: dict) -> list[dict]:
    """A range's OR'd date segments — `segments` for ranges created after the multi-range
    feature; falls back to the single start_date/end_date pair for older tokens that predate
    it, so they keep working unchanged."""
    return range_row.get("segments") or [{"start_date": range_row["start_date"], "end_date": range_row["end_date"]}]


def _is_remote(range_row: dict) -> bool:
    return (range_row.get("meeting_type") or "remote") != "physical"


def _field_day_blocks(db, advisor_ids: list[str], start_iso: str, end_iso: str) -> dict[str, list[dict]]:
    """Advisors' field days (advisor_field_days, set from a "סבב פגישות") as all-day busy blocks:
    an advisor out in the field is never offered for a remote meeting that day, on any link.
    Physical ranges skip this (their dates ARE the field days). Non-fatal: on failure no day is
    blocked, as before field days existed."""
    if not advisor_ids:
        return {}
    try:
        rows = (
            db.table("advisor_field_days").select("advisor_id, day")
            .in_("advisor_id", advisor_ids).gte("day", start_iso[:10]).lte("day", end_iso[:10])
            .execute().data or []
        )
    except Exception as exc:
        logger.warning("field days lookup failed (non-fatal, no day blocked): %s", exc)
        return {}
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r["advisor_id"], []).append({"start": f"{r['day']}T00:00:00", "end": f"{r['day']}T23:59:00"})
    return out


def _off_hours_by_advisor(db, org_id: str | None, advisor_ids: list[str], start_iso: str, end_iso: str) -> dict[str, list[dict]]:
    """Each advisor's time outside their working hours (work_hours.py: the org's week, or their
    own override) as busy blocks — so a link never offers it, whoever else is on the meeting."""
    if not org_id or not advisor_ids:
        return {}
    wh = work_hours.fetch(db, org_id)
    return {aid: work_hours.off_hours_blocks(work_hours.advisor_week(wh, aid), start_iso, end_iso) for aid in advisor_ids}


def _travel_by_advisor_day(db, advisor_ids: list[str], start_iso: str, end_iso: str) -> dict[tuple[str, str], int]:
    """{(advisor, day): minutes} — the travel time between meetings set for a field day ("ימי שטח",
    advisor_field_days.travel_minutes). Non-fatal: on failure no gap, as before it existed."""
    if not advisor_ids:
        return {}
    try:
        rows = (
            db.table("advisor_field_days").select("advisor_id, day, travel_minutes")
            .in_("advisor_id", advisor_ids).gte("day", start_iso[:10]).lte("day", end_iso[:10])
            .gt("travel_minutes", 0).execute().data or []
        )
    except Exception as exc:
        logger.warning("field-day travel lookup failed (non-fatal, no gap): %s", exc)
        return {}
    return {(r["advisor_id"], r["day"][:10]): int(r["travel_minutes"]) for r in rows if r.get("travel_minutes")}


def _padded(meeting: dict, minutes: int) -> dict:
    """A meeting as a busy block, widened by the travel time on both sides (inside its day)."""
    def at(hhmm: str, delta: int) -> str:
        m = max(0, min(24 * 60 - 1, int(hhmm[:2]) * 60 + int(hhmm[3:5]) + delta))
        return f"{m // 60:02d}:{m % 60:02d}"
    day = meeting["meeting_date"]
    return {"start": f"{day}T{at(meeting['start_time'], -minutes)}:00", "end": f"{day}T{at(meeting['end_time'], minutes)}:00"}


def _local_meeting_busy_blocks(db, advisor_ids: list[str], start_iso: str, end_iso: str, remote: bool = True,
                               org_id: str | None = None) -> list[dict]:
    """Round 9 — the local counterpart to graph_client.get_freebusy: meetings already written to
    our own `meetings` table (status="scheduled") for any of these advisors, overlapping the
    given date range. Consulted alongside Graph's freebusy so a just-booked meeting is excluded
    from slot generation / re-checked at confirm time even before its Outlook sync completes
    (that sync is best-effort and can lag a few seconds) — this closes the double-booking race
    window that relying on Graph alone would leave open, since two nearly-simultaneous confirm
    requests both hit this same fast local check before either one's calendar sync finishes.
    Same busy-block shape as get_freebusy's return value: [{"start": iso, "end": iso}].
    Advisor membership is checked in Python (mirrors the existing pattern at
    schools_router.py's meetings-listing endpoint) rather than a DB-side array-overlap query —
    the date-range + status filters already keep the fetched row count small."""
    if not advisor_ids:
        return []
    rows = (
        db.table("meetings").select("meeting_date, start_time, end_time, advisor_ids")
        .eq("status", "scheduled")
        .gte("meeting_date", start_iso[:10]).lte("meeting_date", end_iso[:10])
        .execute().data or []
    )
    advisor_set = set(advisor_ids)
    # An in-person request on a field day: the advisors' other meetings that day keep the day's
    # travel time free around them ("זמן נסיעה" — the largest of the meeting's advisors).
    travel = {} if remote else _travel_by_advisor_day(db, advisor_ids, start_iso, end_iso)
    blocks = []
    for m in rows:
        if advisor_set.isdisjoint(m.get("advisor_ids") or []):
            continue
        gap = max([travel.get((a, m["meeting_date"]), 0) for a in m.get("advisor_ids") or [] if a in advisor_set] or [0])
        blocks.append(_padded(m, gap) if gap and m.get("start_time") and m.get("end_time")
                      else {"start": f"{m['meeting_date']}T{m['start_time']}:00", "end": f"{m['meeting_date']}T{m['end_time']}:00"})
    if remote:
        for field_blocks in _field_day_blocks(db, advisor_ids, start_iso, end_iso).values():
            blocks.extend(field_blocks)
    for off in _off_hours_by_advisor(db, org_id, advisor_ids, start_iso, end_iso).values():
        blocks.extend(off)
    return blocks


def _uses_slot_policy(range_row: dict) -> bool:
    """Ranges created with the "יומן יעיל" questions (min_free_window_minutes set, 0 included)
    go through slot_policy; older links keep the original earliest-slot behavior untouched."""
    return range_row.get("min_free_window_minutes") is not None


def _outlook_busy_by_advisor(db, org_id: str, advisor_ids: list[str], start_iso: str, end_iso: str) -> dict[str, list[dict]] | None:
    """Each advisor's own Outlook busy blocks. None when any advisor's calendar can't be read."""
    out: dict[str, list[dict]] = {}
    for advisor_id in advisor_ids:
        advisor_busy = graph_client.get_freebusy(db, org_id, advisor_id, start_iso, end_iso)
        if advisor_busy is None:
            return None
        out[advisor_id] = graph_client.reconcile_busy_blocks(db, advisor_busy)
    return out


def _busy_by_advisor(db, org_id: str, advisor_ids: list[str], start_iso: str, end_iso: str, remote: bool = True) -> dict[str, list[dict]] | None:
    """Each advisor's own busy blocks (Outlook + our scheduled meetings) — slot_policy checks
    every advisor's calendar separately. None when any advisor's calendar can't be read."""
    out = _outlook_busy_by_advisor(db, org_id, advisor_ids, start_iso, end_iso)
    if out is None:
        return None
    for advisor_id, blocks in _local_meeting_busy_by_advisor(db, advisor_ids, start_iso, end_iso, remote, org_id).items():
        out[advisor_id] = out[advisor_id] + blocks
    return out


def _local_meeting_busy_by_advisor(db, advisor_ids: list[str], start_iso: str, end_iso: str, remote: bool = True,
                                   org_id: str | None = None) -> dict[str, list[dict]]:
    """_local_meeting_busy_blocks split per advisor, with one query for all of them."""
    out: dict[str, list[dict]] = {aid: [] for aid in advisor_ids}
    rows = (
        db.table("meetings").select("meeting_date, start_time, end_time, advisor_ids")
        .eq("status", "scheduled")
        .gte("meeting_date", start_iso[:10]).lte("meeting_date", end_iso[:10])
        .execute().data or []
    )
    travel = {} if remote else _travel_by_advisor_day(db, advisor_ids, start_iso, end_iso)  # see _local_meeting_busy_blocks
    for m in rows:
        block = {"start": f"{m['meeting_date']}T{m['start_time']}:00", "end": f"{m['meeting_date']}T{m['end_time']}:00"}
        for aid in m.get("advisor_ids") or []:
            if aid in out:
                gap = travel.get((aid, m["meeting_date"]), 0)
                out[aid].append(_padded(m, gap) if gap and m.get("start_time") and m.get("end_time") else block)
    if remote:
        for aid, blocks in _field_day_blocks(db, advisor_ids, start_iso, end_iso).items():
            out[aid].extend(blocks)
    for aid, blocks in _off_hours_by_advisor(db, org_id, advisor_ids, start_iso, end_iso).items():
        out[aid].extend(blocks)
    return out


def _with_elapsed_time(day_iso: str, busy_today: dict[str, list[tuple[int, int]]], start_grid: int) -> dict[str, list[tuple[int, int]]]:
    """On today's date the time already gone (rounded up to the start-time grid, so "now" never
    becomes an odd start like 10:21) counts as busy: the rule treats it like the start of the
    working day instead of offering, or counting gaps in, the past."""
    now = _now_il()
    if day_iso != now.date().isoformat():
        return busy_today
    elapsed = (0, -(-(now.hour * 60 + now.minute + 1) // start_grid) * start_grid)
    return {aid: [elapsed, *intervals] for aid, intervals in busy_today.items()}


def _policy_args(token_row: dict, range_row: dict) -> tuple[int, int, int, int, int]:
    sched = token_row["scheduling_window"]
    return (
        sched["start_hour"] * 60, sched["end_hour"] * 60, range_row["duration_minutes"],
        int(range_row.get("min_free_window_minutes") or 0), int(range_row.get("start_grid_minutes") or 30),
    )


def _pending_demand(db, token_row: dict, range_row: dict, advisor_ids: list[str], date_from: str, date_to: str) -> list[dict]:
    """"אוטומטי" (slot_policy.AUTO_MIN_FREE_WINDOW): every booking request still waiting for these
    advisors in these dates — any active task's or direct-coordination link, the school's own
    request excluded. Non-fatal: on failure the window falls back to the meeting's own length."""
    try:
        db = get_admin_client()
        rows = db.rpc("pending_booking_demand", {
            "p_org_id": token_row["org_id"], "p_advisor_ids": advisor_ids, "p_from": date_from, "p_to": date_to,
        }).execute().data or []
        rows = [r for r in rows if not (str(r["token_id"]) == str(token_row["id"]) and r["range_key"] == range_row["key"])]
        filled = booking_requests.requests_already_filled(db, rows)
    except Exception as exc:
        logger.warning("pending booking demand lookup failed (non-fatal, own length used): %s", exc)
        return []
    return [
        {"advisor_ids": r.get("advisor_ids") or [], "start_date": r["range_row"].get("start_date"),
         "end_date": r["range_row"].get("end_date"), "duration_minutes": r["range_row"].get("duration_minutes")}
        for r in rows if (str(r["token_id"]), r["range_key"]) not in filled
    ]


def _day_window(min_window: int, pending: list[dict] | None, day_iso: str, advisor_ids: list[str], duration: int) -> int | dict[str, int]:
    if min_window == slot_policy.AUTO_MIN_FREE_WINDOW:
        return slot_policy.auto_window_by_advisor(pending or [], day_iso, advisor_ids, duration)
    return min_window


def _day_hours(range_row: dict, day: str) -> tuple[int, int] | None:
    """The hours (minutes from midnight) a range may be booked in on `day`: set by a round's
    "ימי שטח" board on one-day segments (start_time/end_time, tasks_router._build_meeting_ranges).
    None = the whole working day (a segment of that day without hours, or none at all)."""
    found = None
    for seg in _range_segments(range_row):
        if not (seg.get("start_date") or "") <= day <= (seg.get("end_date") or ""):
            continue
        lo, hi = _parse_hhmm_to_minutes(seg.get("start_time")), _parse_hhmm_to_minutes(seg.get("end_time"))
        if lo is None or hi is None:
            return None
        found = (lo, hi) if found is None else (min(found[0], lo), max(found[1], hi))
    return found


def _clip_to_day(range_row: dict, day: str, start: int, end: int) -> tuple[int, int]:
    hours = _day_hours(range_row, day)
    return (max(start, hours[0]), min(end, hours[1])) if hours else (start, end)


def _policy_dates(token_row: dict, range_row: dict) -> set[str]:
    """The dates the range may be booked on (its segments x the working days). Blocked dates are
    checked separately by the booking endpoint (_find_blocking_rule)."""
    days_of_week = token_row["scheduling_window"]["days_of_week"]
    return {d for seg in _range_segments(range_row) for d in _range_dates_in_window(seg["start_date"], seg["end_date"], days_of_week)}


def _find_existing_meeting(db, school_id: str, service_type: str, start_date: str, end_date: str,
                            stage_scope: str | None = None, excluded_ids: frozenset = frozenset()) -> dict | None:
    """Round-7 live check — a school may already have a genuine scheduled meeting of this
    service_type overlapping the requested range (booked another way entirely, e.g. by phone,
    or via a different token) even though THIS token's own booked_ranges never recorded one.
    "scheduled" is the codebase's own convention for "a real, non-cancelled booking" (matches
    schools_router.py's existing filters, e.g. line 794/2909/3195) — "cancelled"/"postponed"/
    "other" must not count. Checked live on every page load, not baked into the token at
    creation time, so it also catches a meeting scheduled AFTER the link was sent.

    Round 17: stage_scope=("tichon"|"chativa") scopes the check to meetings for that specific
    principal (or a "both"/unset legacy meeting, which covers either) — without this, a
    "separate" split condition's two ranges (same school/type/date-window, different principal)
    were indistinguishable, so booking either one falsely "existing_meeting"-blocked the other.
    stage_scope=None (the normal, non-split case) keeps the exact original behavior.
    excluded_ids: meetings the staff marked as "additional" to this request (_range_existing_meeting)."""
    query = (
        db.table("meetings").select("id, meeting_date, start_time, end_time")
        .eq("school_id", school_id).eq("meeting_service_type", service_type).eq("status", "scheduled")
        .gte("meeting_date", start_date).lte("meeting_date", end_date)
    )
    if stage_scope in ("tichon", "chativa"):
        query = query.or_(f"stage_scope.eq.{stage_scope},stage_scope.eq.both,stage_scope.is.null")
    rows = [r for r in (query.limit(len(excluded_ids) + 1).execute().data or []) if r.get("id") not in excluded_ids]
    return {k: rows[0].get(k) for k in ("meeting_date", "start_time", "end_time")} if rows else None


def _find_existing_meeting_explicit_scope(db, school_id: str, service_type: str, segments: list[dict], stage_scope: str,
                                          excluded_ids: frozenset = frozenset()) -> dict | None:
    """The live check for a range minted with explicit_stage_scope_only, using the same
    stage_scope_is_covered rule as compute_task_progress so the booking page and the task's
    progress can't disagree: an unmarked meeting doesn't block booking here and doesn't count there.
    Completed meetings count too, as in progress: auto-completion closes a meeting soon after it
    happens, and a school opening its link afterwards must not be offered a duplicate."""
    rows = []
    for seg in segments:
        rows.extend(
            db.table("meetings").select("id, meeting_date, start_time, end_time, stage_scope")
            .eq("school_id", school_id).eq("meeting_service_type", service_type).in_("status", ["scheduled", "completed"])
            .gte("meeting_date", seg["start_date"]).lte("meeting_date", seg["end_date"])
            .execute().data or []
        )
    rows = [r for r in rows if r.get("id") not in excluded_ids]
    if not task_logic.stage_scope_is_covered(stage_scope, [r.get("stage_scope") for r in rows]):
        return None
    counted = (stage_scope, "both") if stage_scope in ("tichon", "chativa") else ("tichon", "chativa", "both")
    covering = next(r for r in rows if r.get("stage_scope") in counted)
    return {k: covering[k] for k in ("meeting_date", "start_time", "end_time")}


def _find_existing_meeting_any_segment(db, school_id: str, service_type: str, segments: list[dict],
                                        stage_scope: str | None = None, explicit_scope_only: bool = False,
                                        excluded_ids: frozenset = frozenset()) -> dict | None:
    """OR's _find_existing_meeting across every one of a range's date segments — a school
    already has a real scheduled meeting for this range if ANY of the offered "או" windows
    already has one. explicit_scope_only: the range's own flag, set only on ranges of tasks created
    under the explicit-division rule; direct-coordination links and older links keep this check."""
    if explicit_scope_only and stage_scope in ("tichon", "chativa", "both"):
        return _find_existing_meeting_explicit_scope(db, school_id, service_type, segments, stage_scope, excluded_ids)
    for seg in segments:
        m = _find_existing_meeting(db, school_id, service_type, seg["start_date"], seg["end_date"], stage_scope, excluded_ids)
        if m:
            return m
    return None


def _additional_meeting_ids(db, token_id: str, range_key: str) -> frozenset:
    """Meetings the staff marked as "additional" to this request ("מחליפה או נוספת?") — they
    never count as already filling it. Non-fatal: a failed lookup keeps the old behavior."""
    try:
        rows = (
            db.table("meeting_request_resolutions").select("meeting_id")
            .eq("token_id", token_id).eq("range_key", range_key).eq("decision", "additional")
            .execute().data or []
        )
        return frozenset(r["meeting_id"] for r in rows)
    except Exception as exc:
        logger.warning("additional-meeting lookup failed for %s/%s (non-fatal): %s", token_id, range_key, exc)
        return frozenset()


def _range_existing_meeting(db, token_row: dict, range_row: dict) -> dict | None:
    """The school's existing meeting that already fills this request, if any (same rule as task
    progress). Meetings marked "additional" to the request don't count, nor — for a round's link —
    those the round doesn't count as a meeting (meeting_rules)."""
    rule = token_row.get("_round_rule") or {}
    uncounted = frozenset(
        m["id"] for m in rule.get("meetings") or []
        if not meeting_rules.counts_in_round(m, rule.get("counting"))
    )
    return _find_existing_meeting_any_segment(
        db, token_row["school_id"], range_row["service_type"], _range_segments(range_row),
        range_row.get("stage_scope"), range_row.get("explicit_stage_scope_only"),
        excluded_ids=_additional_meeting_ids(db, token_row["id"], range_row["key"]) | uncounted,
    )


def _same_task_booked_meeting(db, token_row: dict, range_row: dict) -> dict | None:
    """"בקש לקבוע פגישה נוספת": a meeting that existed before the task never blocks the range,
    but one the school already booked through ANY link of the same task (an earlier request or
    reminder) does — otherwise every reminder link would let it book the same meeting again.
    The rule itself: booking_requests.same_task_fillers. Non-fatal: on failure nothing blocks,
    as before."""
    if not token_row.get("task_id"):
        return None
    row = {"token_id": token_row["id"], "school_id": token_row["school_id"], "range_key": range_row["key"],
           "range_row": range_row, "task_id": token_row["task_id"]}
    try:
        m = booking_requests.same_task_fillers(db, [row]).get((str(token_row["id"]), range_row["key"]))
    except Exception as exc:
        logger.warning("same-task booked meeting lookup failed for token %s (non-fatal): %s", token_row.get("id"), exc)
        return None
    return {k: m.get(k) for k in ("meeting_date", "start_time", "end_time")} if m else None


def _round_plan_block(db, token_row: dict, range_row: dict, cache: dict | None = None) -> dict | None:
    """A request of a round "לפי תוכנית" (one of several of the same type, each with its own dates)
    stays open while the school still needs a meeting of its type in the round — counted live, so
    a meeting booked by phone, another link or another task closes it too, and an older reminder
    link can never book more than the school needs. Returns the school's latest such meeting once
    nothing is needed (shown as "already booked"). Non-fatal: on failure nothing blocks."""
    key = (range_row.get("round_id"), range_row.get("service_type"))
    if cache is not None and key in cache:
        return cache[key]
    blocking = None
    try:
        rows = (
            db.table("meeting_rounds").select("*").eq("id", range_row.get("round_id"))
            .eq("org_id", token_row["org_id"]).execute().data or []
        ) if range_row.get("round_id") else []
        if rows:
            left, latest = meeting_rounds.remaining_need(db, rows[0], token_row["school_id"], range_row["service_type"])
            if left <= 0:
                blocking = {k: (latest or {}).get(k) for k in ("meeting_date", "start_time", "end_time")}
    except Exception as exc:
        logger.warning("round-plan need lookup failed for token %s (non-fatal): %s", token_row.get("id"), exc)
    if cache is not None:
        cache[key] = blocking
    return blocking


def _range_blocking_meeting(db, token_row: dict, range_row: dict, recheck_round: bool = False) -> dict | None:
    """The meeting that already fills this range, so it can't be booked again: any existing one
    of the school (_range_existing_meeting), or — for "בקש לקבוע פגישה נוספת" — only one booked
    through this same task (_same_task_booked_meeting), or — for a round-plan request — none
    while the school still needs a meeting of its type in the round (_round_plan_block). A link of
    any round's task is also blocked once the round needs nothing more of it (_round_blocking);
    recheck_round reads the round's state again (inside the booking lock)."""
    if _round_blocking_now(db, token_row, range_row) if recheck_round else _round_blocking(token_row, range_row):
        return {"meeting_date": None, "start_time": None, "end_time": None}
    if range_row.get("round_plan_request"):
        return _round_plan_block(db, token_row, range_row)
    if range_row.get("require_additional_meeting"):
        return _same_task_booked_meeting(db, token_row, range_row)
    return _range_existing_meeting(db, token_row, range_row)


def _time_overlaps(s1: str, e1: str, s2: str, e2: str) -> bool:
    return s1 < e2 and s2 < e1


def _filter_blocked_dates(db, org_id: str, school_id: str, dates: list[str]) -> list[str]:
    """Drops any date covered by an org-wide or school-scoped blocked_dates row — a blocked
    date must never appear as a bookable slot on the public self-scheduling page. Fetches the
    school's scope fields + all overlapping blocked_dates rows once (not per-date) to keep this
    cheap even for a full month/range of candidate dates."""
    if not dates:
        return dates
    from routers.schools_router import BLOCKED_DATE_SCOPE_FIELDS
    school_res = db.table("schools").select(",".join(("id",) + BLOCKED_DATE_SCOPE_FIELDS)).eq("id", school_id).execute().data
    school = school_res[0] if school_res else None
    rules = (
        db.table("blocked_dates").select("*").eq("org_id", org_id)
        .lte("start_date", dates[-1]).gte("end_date", dates[0])
        .execute().data or []
    )
    if not rules:
        return dates

    def is_blocked(d):
        for r in rules:
            if not (r["start_date"] <= d <= r["end_date"]):
                continue
            if not r.get("scope_field"):
                return True
            if school and school.get(r["scope_field"]) in (r.get("scope_values") or []):
                return True
        return False

    return [d for d in dates if not is_blocked(d)]


def _month_dates_in_window(month: str, days_of_week: list[int]) -> list[str]:
    """All calendar dates in `month` (YYYY-MM) whose weekday is in days_of_week.
    Convention: 0=Sunday .. 6=Saturday (Israeli work week), matching Python's
    weekday() shifted by one (Python: 0=Monday..6=Sunday -> iso: (py_weekday+1)%7)."""
    year, mon = int(month[:4]), int(month[5:7])
    d = date(year, mon, 1)
    out = []
    while d.month == mon:
        israeli_weekday = (d.weekday() + 1) % 7
        if israeli_weekday in days_of_week:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _range_dates_in_window(start_date: str, end_date: str, days_of_week: list[int]) -> list[str]:
    """All calendar dates from start_date to end_date (inclusive, both YYYY-MM-DD) whose
    weekday is in days_of_week. Same weekday convention as _month_dates_in_window."""
    d = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    out = []
    while d <= end:
        israeli_weekday = (d.weekday() + 1) % 7
        if israeli_weekday in days_of_week:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _slots_for_day(day_iso: str, window: dict, busy_blocks: list[dict]) -> list[dict]:
    """Round 9: returns at most ONE slot per day — the earliest point in the window with enough
    contiguous free time for the full meeting duration. Previously enumerated every 30-minute
    grid position across the whole window regardless of duration, which let a school pick a
    time that left a gap too short for the advisor to ever book anything else into (e.g. a
    lone 30-minute hole before/after an existing meeting).

    window uses minute-of-day precision (start_minute/end_minute, same convention as
    advisor_finder_router._all_slots_for_day) rather than whole hours — needed so a school's
    "אפשרויות נוספות" narrowed re-search (e.g. 14:30-16:00) isn't rounded to the hour."""
    cur_minutes, end_minutes, duration = window["start_minute"], window["end_minute"], window["duration_minutes"]
    day_busy = [b for b in busy_blocks if b.get("start", "").startswith(day_iso)]
    slots = []
    while cur_minutes + duration <= end_minutes:
        slot_start = f"{cur_minutes // 60:02d}:{cur_minutes % 60:02d}"
        slot_end_min = cur_minutes + duration
        slot_end = f"{slot_end_min // 60:02d}:{slot_end_min % 60:02d}"
        overlap = any(
            _time_overlaps(slot_start, slot_end, b["start"][11:16], b["end"][11:16])
            for b in day_busy
        )
        if not overlap:
            slots.append({"start_time": slot_start, "end_time": slot_end})
            break
        cur_minutes += 30  # offer slots on a 30-min grid regardless of meeting duration
    return slots


# ---------------------------------------------------------------------------
# Public (unauthenticated, token-gated) endpoints
# ---------------------------------------------------------------------------

@router.get("/public/meeting-booking/{token}")
def get_booking_info(token: str):
    db = get_admin_client()
    token_row = _get_valid_token(db, token, allow_closed=True)
    if token_row.get("closed_message"):
        school_res = db.table("schools").select("id, org_id, name").eq("id", token_row["school_id"]).execute()
        closed_school = (school_res.data or [{}])[0]
        return {"mode": "closed", "message": token_row["closed_message"],
                "school_name": school_directory.official_name(db, closed_school.get("org_id"), closed_school) or None}

    # Round-7: record the first time this link is actually opened — a 100%-reliable "link
    # clicked" signal for TaskPanel's send-status tooltip (unlike email-open pixel tracking,
    # which the product owner explicitly declined for its structural unreliability). Genuinely
    # non-fatal — this is a nice-to-have signal, not something that guards data integrity.
    if not token_row.get("first_viewed_at"):
        try:
            db.table("meeting_booking_tokens").update({"first_viewed_at": datetime.now(timezone.utc).isoformat()}).eq("id", token_row["id"]).execute()
        except Exception as exc:
            logger.warning("failed to record first_viewed_at for token %s (non-fatal): %s", token_row["id"], exc)

    school_res = db.table("schools").select("id, org_id, name").eq("id", token_row["school_id"]).execute()
    if not school_res.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    school = school_res.data[0]
    # The page is the school's: its official directory name, never the org's internal nickname.
    school_name = school_directory.official_name(db, school.get("org_id"), school)

    if _is_range_mode(token_row):
        rule = token_row.get("_round_rule")
        booked_keys = set(token_row.get("booked_ranges") or [])
        all_ranges = token_row.get("date_ranges") or []
        if rule and (rule["out"] or rule["closed"] or (
            # Nothing booked through it and every request is one the round no longer asks for at all.
            not booked_keys and all(_round_blocking(token_row, r) and not _range_existing_meeting(db, token_row, r)
                                    and not _round_has_meeting(rule, r) for r in all_ranges)
        )):
            return {"mode": "closed", "message": NOT_NEEDED_MESSAGE, "school_name": school_name}
        advisor_ids = token_row.get("advisor_ids") or [token_row["advisor_id"]]
        advisor_res = db.table("profiles").select("id, full_name").in_("id", advisor_ids).execute()
        advisor_names_by_id = {a["id"]: a["full_name"] for a in (advisor_res.data or [])}
        advisor_names = list(advisor_names_by_id.values())
        booked = set(token_row.get("booked_ranges") or [])
        ranges = []
        plan_cache: dict = {}  # one live need lookup per round + type for the whole page
        for r in (token_row.get("date_ranges") or []):
            is_booked = r["key"] in booked
            existing = None
            existing_fyi = None
            round_blocked = not is_booked and _round_blocking(token_row, r)
            if round_blocked:
                # Shown as the meeting that fills it, when it's on one of the request's own dates.
                existing = _range_existing_meeting(db, token_row, r) or {"meeting_date": None, "start_time": None, "end_time": None}
                if not existing["meeting_date"] and not _round_has_meeting(rule, r):
                    existing["not_needed"] = True  # nothing was booked: the round doesn't ask for it any more
                if meeting_rounds.has_no_dates(r.get("segments"), "start_date"):
                    r = {**r, "segments": []}  # the page shows the dates it was sent with
            elif not is_booked and r.get("round_plan_request"):
                existing = _round_plan_block(db, token_row, r, plan_cache)
            elif not is_booked:
                found = _range_existing_meeting(db, token_row, r)
                # "בקש לקבוע פגישה נוספת" — a pre-existing meeting must not block offering a
                # NEW slot for this range; surfaced as a non-blocking FYI instead (the frontend
                # still shows "בחר מועד"). One already booked through this same task does block.
                if r.get("require_additional_meeting"):
                    existing = _same_task_booked_meeting(db, token_row, r)
                    if not existing:
                        existing_fyi = found
                else:
                    existing = found
            # Round 9 fix: show which specific advisor(s) THIS meeting is with — previously
            # only the token-wide union was shown once at the top of the page, so a school with
            # e.g. a "גפן" meeting with advisor A and a "שוטף" meeting with advisor B saw both
            # names lumped together with no indication of which meeting was with whom.
            range_advisor_ids = r.get("advisor_ids") or advisor_ids
            range_advisor_names = [advisor_names_by_id[aid] for aid in range_advisor_ids if aid in advisor_names_by_id]
            ranges.append({**r, "booked": is_booked, "existing_meeting": existing, "existing_meeting_fyi": existing_fyi, "advisor_names": range_advisor_names})
        return {
            "mode": "ranges",
            "school_name": school_name,
            "advisor_names": advisor_names,
            "ranges": ranges,
        }

    advisor_res = db.table("profiles").select("id, full_name").eq("id", token_row["advisor_id"]).execute()
    advisor_name = advisor_res.data[0]["full_name"] if advisor_res.data else ""

    return {
        "mode": "months",
        "school_name": school_name,
        "advisor_name": advisor_name,
        "open_months": _open_months(token_row),
        "scheduling_window": token_row["scheduling_window"],
    }


def _parse_hhmm_to_minutes(text: str | None) -> int | None:
    m = re.fullmatch(r"(\d{2}):(\d{2})", text or "")
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour * 60 + minute


def _policy_freebusy(db, token_row: dict, range_row: dict, segments: list[dict],
                     time_from: str | None, time_to: str | None) -> dict:
    """"יומן יעיל" ranges: "days" = each day's regular offer (earliest time the rule allows);
    "requested_days" = the times for the school's "אפשרויות נוספות" hours, each marked near=True
    when it's only the closest allowed time to them. requested_days is null when no hours were
    sent (or the range doesn't allow them) — the client then shows only the regular offer.
    The rule always looks at the whole working day, never only at the requested hours."""
    work_start, work_end, duration, min_window, start_grid = _policy_args(token_row, range_row)
    requested = None
    # Never trust the client: the hours are honored only when the org allowed this range to use
    # them, and only inside the org's own working day.
    if range_row.get("allow_time_range_search"):
        requested_from, requested_to = _parse_hhmm_to_minutes(time_from), _parse_hhmm_to_minutes(time_to)
        if requested_from is not None and requested_to is not None:
            requested = (max(work_start, requested_from), min(work_end, requested_to))
            if requested[0] >= requested[1]:
                return {"days": [], "requested_days": [], "ok": True}

    days_of_week = token_row["scheduling_window"]["days_of_week"]
    dates = _upcoming_dates(sorted({d for seg in segments for d in _range_dates_in_window(seg["start_date"], seg["end_date"], days_of_week)}))
    dates = _filter_blocked_dates(db, token_row["org_id"], token_row["school_id"], dates)
    if not dates:
        return {"days": [], "requested_days": [] if requested else None, "ok": True}

    advisor_ids = range_row.get("advisor_ids") or token_row.get("advisor_ids") or [token_row["advisor_id"]]
    busy = _busy_by_advisor(db, token_row["org_id"], advisor_ids, f"{dates[0]}T00:00:00Z", f"{dates[-1]}T23:59:59Z", _is_remote(range_row))
    if busy is None:
        return {"days": [], "requested_days": [] if requested else None, "ok": False}
    pending = _pending_demand(db, token_row, range_row, advisor_ids, dates[0], dates[-1]) if min_window == slot_policy.AUTO_MIN_FREE_WINDOW else None

    days, requested_days = [], []
    for d in dates:
        busy_today = _with_elapsed_time(d, {aid: slot_policy.day_intervals(d, blocks) for aid, blocks in busy.items()}, start_grid)
        day_start, day_end = _clip_to_day(range_row, d, work_start, work_end)
        if day_end - day_start < duration:
            continue
        day_requested = None
        if requested:
            day_requested = (max(requested[0], day_start), min(requested[1], day_end))
            if day_requested[0] >= day_requested[1]:
                day_requested = None
        offer = slot_policy.offer_for_day(busy_today, day_start, day_end, duration,
                                          _day_window(min_window, pending, d, advisor_ids, duration), start_grid, day_requested)
        if offer["regular"]:
            days.append({"date": d, "slots": [
                {"start_time": slot_policy.hhmm(s), "end_time": slot_policy.hhmm(e)} for s, e in offer["regular"]
            ]})
        if offer["requested"]:
            requested_days.append({"date": d, "slots": [
                {"start_time": slot_policy.hhmm(o["slot"][0]), "end_time": slot_policy.hhmm(o["slot"][1]), "near": o["near"]}
                for o in offer["requested"]
            ]})
    return {"days": days, "requested_days": requested_days if requested else None, "ok": True}


@router.get("/public/meeting-booking/{token}/freebusy")
def get_booking_freebusy(token: str, month: str | None = None, range_key: str | None = None,
                          time_from: str | None = None, time_to: str | None = None):
    db = get_admin_client()
    token_row = _get_valid_token(db, token)

    if range_key is not None:
        range_row = _range_by_key(token_row, range_key)
        if _range_is_booked(token_row, range_key):
            raise HTTPException(status_code=400, detail="הפגישה הזו כבר נקבעה")
        segments = _range_segments(range_row)
        if _range_blocking_meeting(db, token_row, range_row):
            raise HTTPException(status_code=400, detail="כבר קיימת פגישה מסוג זה בטווח התאריכים הזה")

        if _uses_slot_policy(range_row):
            return _policy_freebusy(db, token_row, range_row, segments, time_from, time_to)

        sched = token_row["scheduling_window"]
        start_minute, end_minute = sched["start_hour"] * 60, sched["end_hour"] * 60
        # "אפשרויות נוספות" — a school-side re-search with a narrower time window. Only ever
        # honored when the org explicitly opted this range into it (allow_time_range_search) —
        # never trust the client's own flag, since these params are on an unauthenticated public
        # endpoint and can be sent regardless of what the UI shows. The window can only be
        # narrowed (intersected), never widened past the org's own configured scheduling_window.
        if range_row.get("allow_time_range_search"):
            requested_from = _parse_hhmm_to_minutes(time_from)
            requested_to = _parse_hhmm_to_minutes(time_to)
            if requested_from is not None and requested_to is not None:
                start_minute = max(start_minute, requested_from)
                end_minute = min(end_minute, requested_to)
        if start_minute >= end_minute:
            return {"days": [], "ok": True}

        window = {"days_of_week": sched["days_of_week"], "start_minute": start_minute, "end_minute": end_minute, "duration_minutes": range_row["duration_minutes"]}
        # Union of dates across every OR'd segment (deduped + sorted) — a date is offerable if
        # it falls in ANY of the range's date segments.
        dates = _upcoming_dates(sorted({d for seg in segments for d in _range_dates_in_window(seg["start_date"], seg["end_date"], window["days_of_week"])}))
        dates = _filter_blocked_dates(db, token_row["org_id"], token_row["school_id"], dates)
        if not dates:
            return {"days": [], "ok": True}

        # Round-7: per-range advisor_ids (set at token-creation time for task-generated links)
        # takes priority over the token-level union — falls back to the union for older/
        # "תיאום ישיר" tokens that never had per-range advisor data.
        advisor_ids = range_row.get("advisor_ids") or token_row.get("advisor_ids") or [token_row["advisor_id"]]
        range_start = f"{dates[0]}T00:00:00Z"
        range_end = f"{dates[-1]}T23:59:59Z"
        busy: list[dict] = []
        for advisor_id in advisor_ids:
            advisor_busy = graph_client.get_freebusy(db, token_row["org_id"], advisor_id, range_start, range_end)
            if advisor_busy is None:
                return {"days": [], "ok": False}
            busy.extend(graph_client.reconcile_busy_blocks(db, advisor_busy))
        busy.extend(_local_meeting_busy_blocks(db, advisor_ids, range_start, range_end, _is_remote(range_row), token_row["org_id"]))

        days = []
        today = _now_il()
        for d in dates:
            lo, hi = _clip_to_day(range_row, d, window["start_minute"], window["end_minute"])
            day_window = {**window, "start_minute": lo, "end_minute": hi}
            if d == today.date().isoformat():
                # Today: start from the next half hour, never offering a time already gone.
                next_half_hour = -(-(today.hour * 60 + today.minute + 1) // 30) * 30
                day_window = {**day_window, "start_minute": max(day_window["start_minute"], next_half_hour)}
            slots = _slots_for_day(d, day_window, busy)
            if slots:
                days.append({"date": d, "slots": slots})
        return {"days": days, "ok": True}

    if month not in _open_months(token_row):
        raise HTTPException(status_code=400, detail="חודש זה כבר אינו פתוח לשריון")

    sched = token_row["scheduling_window"]
    window = {**sched, "start_minute": sched["start_hour"] * 60, "end_minute": sched["end_hour"] * 60}
    dates = _upcoming_dates(_month_dates_in_window(month, window["days_of_week"]))
    dates = _filter_blocked_dates(db, token_row["org_id"], token_row["school_id"], dates)
    if not dates:
        return {"days": [], "ok": True}

    range_start = f"{dates[0]}T00:00:00Z"
    range_end = f"{dates[-1]}T23:59:59Z"
    busy = graph_client.get_freebusy(db, token_row["org_id"], token_row["advisor_id"], range_start, range_end)
    if busy is None:
        return {"days": [], "ok": False}
    busy = graph_client.reconcile_busy_blocks(db, list(busy)) + _local_meeting_busy_blocks(db, [token_row["advisor_id"]], range_start, range_end, org_id=token_row["org_id"])

    days = []
    for d in dates:
        slots = _slots_for_day(d, window, busy)
        if slots:
            days.append({"date": d, "slots": slots})
    return {"days": days, "ok": True}


def _log_booking_activity(db, token_row: dict, meeting: dict) -> None:
    """Activity log entry for a meeting the school booked itself via a public link."""
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting["id"], school_id=token_row.get("school_id"), org_id=token_row.get("org_id"),
        actor_id=None, actor_type="school",
        source="task_booking_link" if token_row.get("task_id") else "booking_link",
        action="created", after=meeting,
        meta={"task_id": token_row.get("task_id"), "token_advisor_id": token_row.get("advisor_id")},
    )


@router.post("/public/meeting-booking/{token}/book")
def book_meeting_slot(token: str, body: dict):
    db = get_admin_client()
    token_row = _get_valid_token(db, token)

    range_key = body.get("range_key")
    if range_key is not None:
        return _book_range_slot(db, token_row, range_key, body)

    month = body.get("month")
    meeting_date = body.get("meeting_date")
    start_time = body.get("start_time")
    end_time = body.get("end_time")
    if not all([month, meeting_date, start_time, end_time]):
        raise HTTPException(status_code=400, detail="נתונים חסרים")
    if not _not_started_yet(str(meeting_date), str(start_time)):
        raise HTTPException(status_code=409, detail="המועד הזה כבר עבר. נא לבחור מועד אחר.")
    if month not in _open_months(token_row):
        raise HTTPException(status_code=400, detail="חודש זה כבר אינו פתוח לשריון")

    # Re-check the slot is genuinely free server-side — never trust the client's earlier read.
    day_start = f"{meeting_date}T00:00:00Z"
    day_end = f"{meeting_date}T23:59:59Z"
    # Outlook is read here; our own meetings are re-read inside the booking lock below.
    outlook_busy = graph_client.get_freebusy(db, token_row["org_id"], token_row["advisor_id"], day_start, day_end)
    if outlook_busy is None:
        raise HTTPException(status_code=503, detail="לא ניתן לאמת זמינות כרגע, נסה שוב")
    outlook_busy = graph_client.reconcile_busy_blocks(db, list(outlook_busy))

    from routers.schools_router import BLOCKED_DATE_SCOPE_FIELDS, _find_blocking_rule
    school_res = db.table("schools").select(
        "id, name, secretary_name, secretary_email, finance_contact_name, finance_contact_email, "
        + ",".join(BLOCKED_DATE_SCOPE_FIELDS)
    ).eq("id", token_row["school_id"]).execute()
    if not school_res.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    school = school_res.data[0]
    if _find_blocking_rule(db, token_row["org_id"], meeting_date, school):
        raise HTTPException(status_code=400, detail="תאריך זה חסום לקביעת פגישות")

    participants = []
    if school.get("secretary_email"):
        participants.append({"key": "secretary", "name": school.get("secretary_name") or "", "email": school["secretary_email"]})
    elif school.get("finance_contact_email"):
        participants.append({"key": "finance", "name": school.get("finance_contact_name") or "", "email": school["finance_contact_email"]})

    meeting_data = {
        "school_id": token_row["school_id"],
        "status": "scheduled",
        "meeting_date": meeting_date,
        "start_time": start_time,
        "end_time": end_time,
        "advisor_ids": [token_row["advisor_id"]],
        "participants": participants,
        "academic_year": DEFAULT_ACADEMIC_YEAR,
        "reminder_enabled": True,
        "notes": "נקבע ע\"י בית הספר דרך קישור שריון עצמאי",
        # Same default as every other meeting-creation path — editable afterward like any
        # other meeting_type value, but should never land unset.
        "meeting_type": "remote",
        "booking_token_id": token_row["id"],
    }
    # Same two layers as _book_range_slot — see booking_lock.py.
    advisor_ids = [token_row["advisor_id"]]
    lock_keys = [booking_lock.advisor_day_key(token_row["advisor_id"], meeting_date), booking_lock.range_key(token_row["id"], f"month:{month}")]
    with booking_lock.booking_locks(lock_keys):
        db = get_admin_client()
        fresh_token = db.table("meeting_booking_tokens").select("booked_months").eq("id", token_row["id"]).execute().data or [{}]
        booked_months = fresh_token[0].get("booked_months") or []
        if month in booked_months:
            raise HTTPException(status_code=400, detail="חודש זה כבר אינו פתוח לשריון")
        busy = outlook_busy + _local_meeting_busy_blocks(db, advisor_ids, day_start, day_end, org_id=token_row["org_id"])
        if any(_time_overlaps(start_time, end_time, b["start"][11:16], b["end"][11:16]) for b in busy):
            raise HTTPException(status_code=409, detail=booking_lock.TAKEN_DETAIL)
        try:
            res = db.table("meetings").insert(meeting_data).execute()
            meeting = res.data[0]
        except Exception as exc:
            logger.error("book_meeting_slot insert failed: %s", exc, exc_info=True)
            raise HTTPException(status_code=503, detail="שגיאה זמנית בשמירת הפגישה, נסה שוב")
        if not booking_lock.keep_or_discard_booking(db, meeting, advisor_ids):
            raise HTTPException(status_code=409, detail=booking_lock.TAKEN_DETAIL)

        # Same reasoning as _book_range_slot's booked_ranges update — written while still locked.
        booked_months = list(set(booked_months + [month]))
        for attempt in range(2):
            try:
                db2 = get_admin_client()
                db2.table("meeting_booking_tokens").update({"booked_months": booked_months}).eq("id", token_row["id"]).execute()
                break
            except Exception as exc:
                if attempt == 0:
                    logger.warning("failed to update booked_months for token %s (attempt 1, retrying): %s", token_row["id"], exc)
                    reset_admin_client()
                    time.sleep(0.1)
                else:
                    logger.error("failed to update booked_months for token %s after 2 attempts: %s", token_row["id"], exc, exc_info=True)
    _log_booking_activity(db, token_row, meeting)

    calendar_synced = False
    try:
        from routers.schools_router import _build_meeting_subject
        with graph_client.calendar_sync_lock(db, meeting["id"]) as acquired:
            if acquired:
                subject = _build_meeting_subject(db, token_row["school_id"], meeting.get("participants"), meeting.get("primary_contact_key"), meeting.get("meeting_service_type"))
                sync_map = graph_client.sync_meeting_create(db, token_row["org_id"], meeting, subject=subject)
                if sync_map:
                    graph_client.persist_calendar_sync(db, meeting["id"], sync_map)
                    calendar_synced = any(v.get("status") == "synced" for v in sync_map.values())
    except Exception as exc:
        logger.warning("calendar sync failed for booked meeting %s (non-fatal): %s", meeting.get("id"), exc)

    return {"ok": True, "calendar_synced": calendar_synced, "open_months": [m for m in _open_months(token_row) if m != month]}


def _book_range_slot(db, token_row: dict, range_key: str, body: dict) -> dict:
    """The 'תיאום ישיר' counterpart of book_meeting_slot: books one date-range/meeting-request
    from a direct-coordination token. Participants and service type are NOT taken from the
    request body — they were fixed by the manager when the request was sent, so the school's
    coordinator can only pick a time, never change who attends or what the meeting is about."""
    range_row = _range_by_key(token_row, range_key)
    if _range_is_booked(token_row, range_key):
        raise HTTPException(status_code=400, detail="הפגישה הזו כבר נקבעה")
    # Never trust the client's earlier read — same principle as the time-slot conflict check
    # below. Also the actual safety net behind round-7's booked_ranges write becoming best-
    # effort (see the retry block at the end of this function): even if that write silently
    # failed for a prior booking, this live check against `meetings` itself still catches it.
    if _range_blocking_meeting(db, token_row, range_row):
        raise HTTPException(status_code=400, detail="כבר קיימת פגישה מסוג זה בטווח התאריכים הזה")

    meeting_date = body.get("meeting_date")
    start_time = body.get("start_time")
    end_time = body.get("end_time")
    if not all([meeting_date, start_time, end_time]):
        raise HTTPException(status_code=400, detail="נתונים חסרים")
    if not _not_started_yet(str(meeting_date), str(start_time)):
        raise HTTPException(status_code=409, detail="המועד הזה כבר עבר. נא לבחור מועד אחר.")

    # Round-7: per-range advisor_ids takes priority over the token-level union — see
    # get_booking_freebusy's identical fallback comment.
    advisor_ids = range_row.get("advisor_ids") or token_row.get("advisor_ids") or [token_row["advisor_id"]]
    day_start = f"{meeting_date}T00:00:00Z"
    day_end = f"{meeting_date}T23:59:59Z"
    uses_policy = _uses_slot_policy(range_row)
    start_min, end_min = _parse_hhmm_to_minutes(start_time), _parse_hhmm_to_minutes(end_time)
    # Whatever kind of link: only a date of the request, the request's own length, inside the
    # org's working hours — the endpoint is public, so the page's own offer is never assumed.
    work_start, work_end = token_row["scheduling_window"]["start_hour"] * 60, token_row["scheduling_window"]["end_hour"] * 60
    if (
        start_min is None or end_min is None or meeting_date not in _policy_dates(token_row, range_row)
        or end_min - start_min != range_row["duration_minutes"] or start_min < work_start or end_min > work_end
        or (_day_hours(range_row, meeting_date) and not (
            _day_hours(range_row, meeting_date)[0] <= start_min and end_min <= _day_hours(range_row, meeting_date)[1]))
    ):
        raise HTTPException(status_code=409, detail="המועד הזה כבר לא זמין. נא לבחור מועד אחר.")
    # Outlook is read before the lock (slow, and unaffected by concurrent bookings, whose rows
    # are re-read from `meetings` inside it).
    outlook_busy = _outlook_busy_by_advisor(db, token_row["org_id"], advisor_ids, day_start, day_end)
    if outlook_busy is None:
        raise HTTPException(status_code=503, detail="לא ניתן לאמת זמינות כרגע, נסה שוב")
    if uses_policy:
        work_start_p, work_end_p, duration_p, min_window_p, start_grid_p = _policy_args(token_row, range_row)
        work_start_p, work_end_p = _clip_to_day(range_row, meeting_date, work_start_p, work_end_p)
        pending = _pending_demand(db, token_row, range_row, advisor_ids, meeting_date, meeting_date) if min_window_p == slot_policy.AUTO_MIN_FREE_WINDOW else None
        day_window = _day_window(min_window_p, pending, meeting_date, advisor_ids, duration_p)

    from routers.schools_router import BLOCKED_DATE_SCOPE_FIELDS, _find_blocking_rule
    school_res = db.table("schools").select("id, name, " + ",".join(BLOCKED_DATE_SCOPE_FIELDS)).eq("id", token_row["school_id"]).execute()
    if not school_res.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    school = school_res.data[0]
    if _find_blocking_rule(db, token_row["org_id"], meeting_date, school):
        raise HTTPException(status_code=400, detail="תאריך זה חסום לקביעת פגישות")

    meeting_data = {
        "school_id": token_row["school_id"],
        "status": "scheduled",
        "meeting_date": meeting_date,
        "start_time": start_time,
        "end_time": end_time,
        "advisor_ids": advisor_ids,
        "meeting_service_type": range_row["service_type"],
        "participants": range_row.get("participants") or [],
        "academic_year": DEFAULT_ACADEMIC_YEAR,
        "reminder_enabled": True,
        "notes": "נקבע ע\"י בית הספר דרך קישור תיאום עצמי",
        # Round 17 — tags which principal slot (or "both"/None) this booking is for, so
        # _find_existing_meeting and task_logic.py's success-check can tell a "separate"
        # condition's two sibling ranges apart instead of treating either one as satisfying both.
        "stage_scope": range_row.get("stage_scope"),
        # Chosen by the manager when building the meeting request (defaults to "remote"
        # for older tokens minted before this field existed).
        "meeting_type": range_row.get("meeting_type") or "remote",
        # Chosen by the manager in DirectCoordinationModal (null for older tokens / a
        # "current" range) — left null otherwise, resolved lazily from the actual meeting
        # date by academic_years.resolve_requested_upload_years.
        "requested_upload_years": range_row.get("requested_upload_years"),
        "booking_token_id": token_row["id"],
        # Which request of the link this meeting fills — booking_requests.reconcile_booked_ranges
        # reopens exactly that request if the meeting is later cancelled/postponed/deleted.
        "booking_range_key": range_key,
    }

    # No two bookings of the same advisor+day (or of the same request) run this section at once,
    # on any worker — see booking_lock.py. Everything that another booking could have changed
    # since this request started is re-read inside it.
    lock_keys = [booking_lock.advisor_day_key(aid, meeting_date) for aid in advisor_ids]
    lock_keys.append(booking_lock.range_key(token_row["id"], range_key))
    with booking_lock.booking_locks(lock_keys):
        db = get_admin_client()
        fresh_token = db.table("meeting_booking_tokens").select("booked_ranges").eq("id", token_row["id"]).execute().data or [{}]
        booked_ranges = fresh_token[0].get("booked_ranges") or []
        if range_key in booked_ranges:
            raise HTTPException(status_code=400, detail="הפגישה הזו כבר נקבעה")
        if _range_blocking_meeting(db, token_row, range_row, recheck_round=True):
            raise HTTPException(status_code=400, detail="כבר קיימת פגישה מסוג זה בטווח התאריכים הזה")

        local_busy = _local_meeting_busy_by_advisor(db, advisor_ids, day_start, day_end, _is_remote(range_row), token_row["org_id"])
        busy_by_advisor = {aid: outlook_busy[aid] + local_busy[aid] for aid in advisor_ids}
        if uses_policy:
            # "יומן יעיל": the submitted time must be one the rule allows on the advisors'
            # calendars right now — never taken on trust from the public page.
            if not slot_policy.is_allowed(
                _with_elapsed_time(meeting_date, {aid: slot_policy.day_intervals(meeting_date, blocks) for aid, blocks in busy_by_advisor.items()},
                                   start_grid_p),
                work_start_p, work_end_p, duration_p, day_window, start_grid_p, start_min, end_min,
            ):
                raise HTTPException(status_code=409, detail="המועד הזה כבר לא זמין. נא לבחור מועד אחר.")
        elif any(_time_overlaps(start_time, end_time, b["start"][11:16], b["end"][11:16])
                 for blocks in busy_by_advisor.values() for b in blocks):
            raise HTTPException(status_code=409, detail=booking_lock.TAKEN_DETAIL)

        try:
            res = db.table("meetings").insert(meeting_data).execute()
            meeting = res.data[0]
        except Exception as exc:
            logger.error("_book_range_slot insert failed: %s", exc, exc_info=True)
            raise HTTPException(status_code=503, detail="שגיאה זמנית בשמירת הפגישה, נסה שוב")
        if not booking_lock.keep_or_discard_booking(db, meeting, advisor_ids):
            raise HTTPException(status_code=409, detail=booking_lock.TAKEN_DETAIL)

        # Written while still locked, so the same request's next click sees it. The live checks
        # above remain the real safety net if this write fails.
        booked_ranges = list(set(booked_ranges + [range_key]))
        for attempt in range(2):
            try:
                db2 = get_admin_client()
                db2.table("meeting_booking_tokens").update({"booked_ranges": booked_ranges}).eq("id", token_row["id"]).execute()
                break
            except Exception as exc:
                if attempt == 0:
                    logger.warning("failed to update booked_ranges for token %s (attempt 1, retrying): %s", token_row["id"], exc)
                    reset_admin_client()
                    time.sleep(0.1)
                else:
                    logger.error("failed to update booked_ranges for token %s after 2 attempts: %s", token_row["id"], exc, exc_info=True)

    _log_booking_activity(db, token_row, meeting)

    calendar_synced = False
    try:
        from routers.schools_router import _build_meeting_subject
        with graph_client.calendar_sync_lock(db, meeting["id"]) as acquired:
            if acquired:
                subject = _build_meeting_subject(db, token_row["school_id"], meeting.get("participants"), meeting.get("primary_contact_key"), meeting.get("meeting_service_type"))
                sync_map = graph_client.sync_meeting_create(db, token_row["org_id"], meeting, subject=subject)
                if sync_map:
                    graph_client.persist_calendar_sync(db, meeting["id"], sync_map)
                    calendar_synced = any(v.get("status") == "synced" for v in sync_map.values())
    except Exception as exc:
        logger.warning("calendar sync failed for range-booked meeting %s (non-fatal): %s", meeting.get("id"), exc)

    return {"ok": True, "calendar_synced": calendar_synced}
