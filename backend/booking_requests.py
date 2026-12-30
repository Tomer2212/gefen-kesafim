"""Booking requests (one range of a booking link — a task's or a direct-coordination one) and the
meetings that fill them, whichever way those meetings were made.

- open_requests_for_meeting: the requests a staff-made meeting may be replacing — the
  "מחליפה או נוספת?" question in MeetingRow (asked on every surface, answer kept in
  meeting_request_resolutions and in the meeting's activity log).
- record_resolution: saves that answer. "replaces" closes the request (booked_ranges) right away.
- requests_already_filled: which requests a meeting already fills ("replaces", or the automatic
  rule of the booking page minus meetings marked "additional") — used for "יומן יעיל" auto demand.
- reconcile_booked_ranges: run by the 5-minute task cron. booked_ranges of every live link =
  exactly the requests with a live (scheduled/completed) meeting booked through it or marked as
  replacing it, so a cancelled/postponed/deleted meeting reopens its request whichever of the
  ~30 meeting-writing paths changed it — until the request's own dates are over.
"""
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import booking_lock
import meeting_activity
from supabase_client import get_admin_client

logger = logging.getLogger(__name__)

LIVE_STATUSES = ("scheduled", "completed")
DECISIONS = ("replaces", "additional")
_IL_TZ = ZoneInfo("Asia/Jerusalem")


def _today_il() -> str:
    return datetime.now(_IL_TZ).date().isoformat()


def range_segments(range_row: dict) -> list[dict]:
    return range_row.get("segments") or [{"start_date": range_row["start_date"], "end_date": range_row["end_date"]}]


def range_contains(range_row: dict, day_iso: str) -> bool:
    return any(seg["start_date"] <= day_iso <= seg["end_date"] for seg in range_segments(range_row))


def range_is_self_scheduled(range_row: dict, exclusions: dict | None) -> bool:
    """A request whose every advisor books that part themselves under the task's CURRENT
    "יועצים שקובעים לעצמם" list (task_logic.apply_advisor_exclusions — same {advisor_id: ["all"] |
    [part, ...]} shape): it is no longer the task's to ask for. A גפן+שוטף request counts only when
    each of its advisors is excluded from both parts (the range doesn't say who holds which)."""
    service_type = range_row.get("service_type")
    parts = ["gefen", "current"] if service_type == "gefen_current" else [service_type]
    advisor_ids = range_row.get("advisor_ids") or []
    if not exclusions or not advisor_ids or not all(parts):
        return False
    return all(
        "all" in (exclusions.get(aid) or []) or all(p in (exclusions.get(aid) or []) for p in parts)
        for aid in advisor_ids
    )


def same_task_fillers(db, rows: list[dict], additional: dict | None = None,
                      exclude_meeting_id: str | None = None) -> dict[tuple[str, str], dict]:
    """(token_id, range_key) → the meeting filling a "בקש לקבוע פגישה נוספת" request: one the
    school booked through ANY link of the same task (its first request or a reminder) — same type,
    a date of the request, its division. A meeting from before the task never fills it, and only a
    link asking one meeting of that type and division is filled this way. additional = meetings
    marked "additional" per request (fetched when omitted). One rule for the booking page, the
    "מחליפה או נוספת?" question and "יומן יעיל" auto demand. Rows as in requests_already_filled
    plus task_id."""
    rows = [r for r in rows if r.get("task_id") and r["range_row"].get("require_additional_meeting")]
    if not rows:
        return {}
    tokens = (
        db.table("meeting_booking_tokens").select("id, task_id, date_ranges")
        .in_("task_id", list({str(r["task_id"]) for r in rows})).execute().data or []
    )
    task_of = {str(t["id"]): str(t["task_id"]) for t in tokens}
    ranges_of = {str(t["id"]): t.get("date_ranges") or [] for t in tokens}
    segments = [seg for r in rows for seg in range_segments(r["range_row"])]
    meetings = (
        db.table("meetings").select("id, school_id, meeting_service_type, meeting_date, start_time, end_time, stage_scope, booking_token_id")
        .in_("school_id", list({str(r["school_id"]) for r in rows})).in_("status", list(LIVE_STATUSES))
        .in_("booking_token_id", list(task_of))
        .gte("meeting_date", min(s["start_date"] for s in segments)).lte("meeting_date", max(s["end_date"] for s in segments))
        .execute().data or []
    ) if task_of else []
    if additional is None:
        additional = {}
        for res in (
            db.table("meeting_request_resolutions").select("meeting_id, token_id, range_key")
            .in_("token_id", list({str(r["token_id"]) for r in rows})).eq("decision", "additional").execute().data or []
        ):
            additional.setdefault((str(res["token_id"]), res["range_key"]), set()).add(res["meeting_id"])
    out: dict[tuple[str, str], dict] = {}
    for r in rows:
        rng = r["range_row"]
        key = (str(r["token_id"]), r["range_key"])
        same_kind = [x for x in ranges_of.get(str(r["token_id"]), [rng])
                     if x.get("service_type") == rng.get("service_type") and x.get("stage_scope") == rng.get("stage_scope")]
        if len(same_kind) > 1:
            continue
        found = [
            m for m in meetings
            if m["id"] != exclude_meeting_id and str(m["school_id"]) == str(r["school_id"])
            and task_of.get(str(m["booking_token_id"])) == str(r["task_id"])
            and m["meeting_service_type"] == rng.get("service_type")
            and m["id"] not in additional.get(key, set()) and range_contains(rng, m["meeting_date"])
        ]
        scope = rng.get("stage_scope")
        if scope in ("tichon", "chativa"):
            found = [m for m in found if m.get("stage_scope") in (scope, "both")]
        elif scope == "both":
            # Same rule as task_logic.stage_scope_is_covered: both divisions must be covered.
            scopes = {m.get("stage_scope") for m in found}
            if not (scopes & {"tichon", "both"} and scopes & {"chativa", "both"}):
                found = []
        if found:
            out[key] = min(found, key=lambda m: m["meeting_date"])
    return out


def _not_asked_by_round(db, rows: list[dict]) -> set[tuple[str, str]]:
    """Requests of a round's task whose school left the round, or whose round was closed (and not
    kept as an exception): blocked on the booking page, so nobody is waiting on them. Non-fatal."""
    import meeting_rounds  # local: meeting_rounds → task_logic, not needed by the rest of this module
    try:
        task_ids = list({str(r["task_id"]) for r in rows if r.get("task_id")})
        if not task_ids:
            # pending_booking_demand's rows carry no task — it's on the link.
            tokens = db.table("meeting_booking_tokens").select("id, task_id").in_("id", list({str(r["token_id"]) for r in rows})).execute().data or []
            task_of = {str(t["id"]): t.get("task_id") for t in tokens}
            rows = [{**r, "task_id": task_of.get(str(r["token_id"]))} for r in rows]
            task_ids = list({str(r["task_id"]) for r in rows if r.get("task_id")})
        tasks = {
            str(t["id"]): t for t in
            (db.table("org_tasks").select("id, round_id, round_exceptions").in_("id", task_ids).execute().data or [])
            if t.get("round_id")
        } if task_ids else {}
        if not tasks:
            return set()
        rounds = {
            r["id"]: {"round": r, "members": set(meeting_rounds.round_school_ids(r))} for r in
            (db.table("meeting_rounds").select("id, status, school_ids, excluded_school_ids")
             .in_("id", list({t["round_id"] for t in tasks.values()})).execute().data or [])
        }
        out = set()
        for r in rows:
            task = tasks.get(str(r.get("task_id")))
            ctx = rounds.get(task["round_id"]) if task else None
            if ctx and (meeting_rounds.is_round_closed(ctx, task) or meeting_rounds.is_out_of_round(ctx, task, r["school_id"])):
                out.add((str(r["token_id"]), r["range_key"]))
        return out
    except Exception as exc:
        logger.warning("round membership of requests failed (non-fatal): %s", exc)
        return set()


def requests_already_filled(db, rows: list[dict], exclude_meeting_id: str | None = None) -> set[tuple[str, str]]:
    """(token_id, range_key) of the request rows ({token_id, school_id, range_key, range_row})
    that a meeting already fills: one marked "replaces" for it, or — unless the request asks for
    an additional meeting — the booking page's automatic rule (same type, a date of the request,
    the right division), skipping meetings marked "additional" for it. Two queries in all."""
    if not rows:
        return set()
    token_ids = list({str(r["token_id"]) for r in rows})
    resolutions = (
        db.table("meeting_request_resolutions").select("meeting_id, token_id, range_key, decision")
        .in_("token_id", token_ids).execute().data or []
    )
    resolutions = [r for r in resolutions if r["meeting_id"] != exclude_meeting_id]
    filled = {(str(r["token_id"]), r["range_key"]) for r in resolutions if r["decision"] == "replaces"}
    additional: dict[tuple[str, str], set] = {}
    for r in resolutions:
        if r["decision"] == "additional":
            additional.setdefault((str(r["token_id"]), r["range_key"]), set()).add(r["meeting_id"])
    filled |= set(same_task_fillers(db, rows, additional, exclude_meeting_id))
    filled |= _not_asked_by_round(db, rows)
    segments = [seg for r in rows for seg in range_segments(r["range_row"])]
    meetings = (
        db.table("meetings").select("id, school_id, meeting_service_type, meeting_date, stage_scope")
        .in_("school_id", list({r["school_id"] for r in rows})).in_("status", list(LIVE_STATUSES))
        .gte("meeting_date", min(s["start_date"] for s in segments)).lte("meeting_date", max(s["end_date"] for s in segments))
        .execute().data or []
    ) if segments else []
    for r in rows:
        key = (str(r["token_id"]), r["range_key"])
        rng = r["range_row"]
        # A round-plan request (one of several of a type) is never filled by "a meeting of its type in
        # its dates" — only by its own booking or a "replaces" answer (meeting_booking_router._round_plan_block).
        if key in filled or rng.get("require_additional_meeting") or rng.get("round_plan_request"):
            continue
        scope = rng.get("stage_scope")
        counted_scopes = (scope, "both") if rng.get("explicit_stage_scope_only") else (scope, "both", None)
        for m in meetings:
            if (
                m["id"] != exclude_meeting_id and m["school_id"] == r["school_id"]
                and m["meeting_service_type"] == rng.get("service_type")
                and m["id"] not in additional.get(key, set())
                and range_contains(rng, m["meeting_date"])
                and (scope not in ("tichon", "chativa") or m.get("stage_scope") in counted_scopes)
            ):
                filled.add(key)
                break
    return filled


def _live_tokens(db, org_id: str, school_id: str | None = None, token_ids: list[str] | None = None) -> list[dict]:
    query = (
        db.table("meeting_booking_tokens").select("id, task_id, school_id, date_ranges, booked_ranges")
        .eq("org_id", org_id).gt("expires_at", datetime.now(timezone.utc).isoformat())
        .is_("closed_message", "null")  # closed by the staff (e.g. sent by mistake) — not a request
    )
    if school_id:
        query = query.eq("school_id", school_id)
    if token_ids is not None:
        query = query.in_("id", list(token_ids))
    tokens = [t for t in (query.execute().data or []) if t.get("date_ranges")]
    task_ids = list({t["task_id"] for t in tokens if t.get("task_id")})
    tasks = {}
    if task_ids:
        tasks = {t["id"]: t for t in db.table("org_tasks").select("id, name, status, advisor_exclusions").in_("id", task_ids).execute().data or []}
    for t in tokens:
        task = tasks.get(t.get("task_id"))
        t["_task_name"] = (task or {}).get("name")
        t["_exclusions"] = (task or {}).get("advisor_exclusions") or {}
        t["_active"] = not t.get("task_id") or (task or {}).get("status") == "active"
    return tokens


def open_requests_for_meeting(db, org_id: str, meeting: dict) -> list[dict]:
    """Open requests of the meeting's school whose dates include the meeting's date and that this
    meeting hasn't been asked about yet. Only for a staff-made, dated, live meeting (one booked
    through a link already belongs to its own request). Never raises."""
    try:
        if (
            not meeting.get("meeting_date") or meeting.get("status") not in LIVE_STATUSES
            or meeting.get("booking_token_id")
        ):
            return []
        day = str(meeting["meeting_date"])[:10]
        tokens = [t for t in _live_tokens(db, org_id, meeting["school_id"]) if t["_active"]]
        answered = {
            (str(r["token_id"]), r["range_key"])
            for r in db.table("meeting_request_resolutions").select("token_id, range_key")
            .eq("meeting_id", meeting["id"]).execute().data or []
        }
        rows = []
        for t in tokens:
            booked = set(t.get("booked_ranges") or [])
            for rng in t["date_ranges"]:
                key = (str(t["id"]), rng["key"])
                if rng["key"] in booked or key in answered or not range_contains(rng, day):
                    continue
                rows.append({"token_id": t["id"], "school_id": t["school_id"], "range_key": rng["key"],
                             "range_row": rng, "task_id": t.get("task_id"), "task_name": t["_task_name"]})
        filled = requests_already_filled(db, rows, exclude_meeting_id=meeting["id"])
        return [
            {
                "token_id": r["token_id"], "range_key": r["range_key"], "task_id": r["task_id"],
                "task_name": r["task_name"], "label": r["range_row"].get("label"),
                "service_type": r["range_row"].get("service_type"),
                "start_date": r["range_row"].get("start_date"), "end_date": r["range_row"].get("end_date"),
            }
            for r in rows if (str(r["token_id"]), r["range_key"]) not in filled
        ]
    except Exception as exc:
        logger.warning("open_requests_for_meeting failed for %s (non-fatal): %s", meeting.get("id"), exc)
        return []


def open_link_count(db, org_id: str, school_id: str) -> int:
    """Live booking links of the school that still offer a not-yet-filled request whose dates
    haven't passed — the school can still book through them. Raises on a failed read."""
    today = _today_il()
    rows = []
    for t in _live_tokens(db, org_id, school_id):
        if not t["_active"]:
            continue
        booked = set(t.get("booked_ranges") or [])
        rows += [{"token_id": t["id"], "school_id": t["school_id"], "range_key": rng["key"], "range_row": rng,
                  "task_id": t.get("task_id")}
                 for rng in t["date_ranges"]
                 if rng["key"] not in booked and str(rng.get("end_date") or today) >= today]
    filled = requests_already_filled(db, rows) if rows else set()
    return len({r["token_id"] for r in rows if (str(r["token_id"]), r["range_key"]) not in filled})


def record_resolution(db, *, org_id: str, user_id: str, meeting: dict, token: dict, range_row: dict,
                      decision: str, source: str | None) -> None:
    """Saves the staff's answer for one (meeting, request). "replaces" closes the request at once
    (under the same lock as a link booking of it); either answer is logged on the meeting."""
    previous = db.table("meeting_request_resolutions").select("decision").eq("meeting_id", meeting["id"])         .eq("token_id", token["id"]).eq("range_key", range_row["key"]).execute().data or []
    db.table("meeting_request_resolutions").upsert({
        "org_id": org_id, "meeting_id": meeting["id"], "token_id": token["id"], "range_key": range_row["key"],
        "task_id": token.get("task_id"), "service_type": range_row.get("service_type"),
        "stage_scope": range_row.get("stage_scope"), "decision": decision, "decided_by": user_id,
    }, on_conflict="meeting_id,token_id,range_key").execute()
    if previous and previous[0]["decision"] == "replaces" and decision == "additional":
        # Changed its mind: this meeting no longer fills the request, so reopen it (closed again
        # right away if another live meeting still fills it).
        reopen_for_deleted_meeting(db, org_id, [(token["id"], range_row["key"])])
    else:
        with booking_lock.booking_locks([booking_lock.range_key(token["id"], range_row["key"])]):
            reconcile_booked_ranges(get_admin_client(), org_id, token_ids=[token["id"]])
    task_name = None
    if token.get("task_id"):
        rows = db.table("org_tasks").select("name").eq("id", token["task_id"]).execute().data or []
        task_name = rows[0]["name"] if rows else None
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting["id"], school_id=meeting["school_id"], org_id=org_id,
        actor_id=user_id, actor_type="user", source=source, action="request_resolved",
        meta={"decision": decision, "task_id": token.get("task_id"), "task_name": task_name,
              "request_label": range_row.get("label"), "start_date": range_row.get("start_date"),
              "end_date": range_row.get("end_date")},
    )


def reconcile_booked_ranges(db, org_id: str, token_ids: list[str] | None = None) -> int:
    """booked_ranges of every live link of the org (or of token_ids) = the requests that have a
    live meeting booked through them or marked as replacing them. A request whose meeting is no
    longer live reopens — only while its own dates aren't over, and logged on that meeting.
    Returns how many links changed."""
    tokens = _live_tokens(db, org_id, token_ids=token_ids)
    if not tokens:
        return 0
    ids = [t["id"] for t in tokens]
    link_meetings = (
        db.table("meetings").select("id, school_id, booking_token_id, booking_range_key, status, meeting_service_type, meeting_date")
        .in_("booking_token_id", ids).execute().data or []
    )
    replaces = (
        db.table("meeting_request_resolutions").select("meeting_id, token_id, range_key")
        .in_("token_id", ids).eq("decision", "replaces").execute().data or []
    )
    replacing_meetings = {}
    if replaces:
        replacing_meetings = {
            m["id"]: m for m in db.table("meetings").select("id, school_id, status")
            .in_("id", list({r["meeting_id"] for r in replaces})).execute().data or []
        }
    today = _today_il()
    changed = 0
    for t in tokens:
        ranges = {r["key"]: r for r in t["date_ranges"]}
        fillers: dict[str, list[dict]] = {}
        for m in link_meetings:
            if m["booking_token_id"] != t["id"]:
                continue
            key = m.get("booking_range_key")
            if key is None:  # booked before booking_range_key existed: same type, a date of the request
                key = next((k for k, r in ranges.items() if r.get("service_type") == m.get("meeting_service_type")
                            and m.get("meeting_date") and range_contains(r, str(m["meeting_date"])[:10])), None)
            if key in ranges:
                fillers.setdefault(key, []).append(m)
        for r in replaces:
            if str(r["token_id"]) == str(t["id"]) and r["range_key"] in ranges and r["meeting_id"] in replacing_meetings:
                fillers.setdefault(r["range_key"], []).append(replacing_meetings[r["meeting_id"]])
        live = {k for k, ms in fillers.items() if any(m["status"] in LIVE_STATUSES for m in ms)}
        current = set(t.get("booked_ranges") or [])
        # Reopen only what is KNOWN to have lost its meeting: a request with a known filler
        # (booked through the link / marked "replaces") none of which is live any more. A booked
        # request with no known filler (links from before bookings recorded their link) is left
        # alone; a deleted meeting reopens its request in the delete endpoint (reopen_for_deleted_meeting).
        # Nor is a request reopened whose advisors now book it themselves (the task's list changed
        # after the link was sent): that advisor cancelling their own meeting asks nothing of the school.
        reopen = {k for k in current - live if k in fillers and k in ranges
                  and max(s["end_date"] for s in range_segments(ranges[k])) >= today
                  and not range_is_self_scheduled(ranges[k], t.get("_exclusions"))}
        close = live - current
        if not reopen and not close:
            continue
        new_booked = sorted((current - reopen) | close)
        db.table("meeting_booking_tokens").update({"booked_ranges": new_booked}).eq("id", t["id"]).execute()
        changed += 1
        for k in reopen:
            for m in fillers.get(k, []):
                meeting_activity.log_meeting_activity(
                    db, meeting_id=m["id"], school_id=m.get("school_id"), org_id=org_id, actor_id=None,
                    actor_type="system", source=None, action="request_reopened",
                    meta={"task_id": t.get("task_id"), "task_name": t["_task_name"],
                          "request_label": ranges[k].get("label"), "status": m["status"]},
                )
    return changed


def requests_filled_by_meeting(db, meeting_id: str) -> list[tuple[str, str]]:
    """(token_id, range_key) this meeting fills — read BEFORE deleting it (afterwards neither the
    row nor its cascaded resolutions exist)."""
    rows = db.table("meetings").select("booking_token_id, booking_range_key").eq("id", meeting_id).execute().data or []
    out = [(rows[0]["booking_token_id"], rows[0]["booking_range_key"])] if rows and rows[0].get("booking_token_id") and rows[0].get("booking_range_key") else []
    out += [
        (r["token_id"], r["range_key"]) for r in db.table("meeting_request_resolutions").select("token_id, range_key")
        .eq("meeting_id", meeting_id).eq("decision", "replaces").execute().data or []
    ]
    return out


def _type_covers(meeting_type: str | None, request_type: str | None) -> bool:
    """A meeting of meeting_type still holds what a request of request_type asked for: the same
    type, or a combined גפן+שוטף meeting for a גפן or a שוטף request."""
    return meeting_type == request_type or (meeting_type == "gefen_current" and request_type in ("gefen", "current"))


def drop_replaces_after_type_change(db, org_id: str, meeting_id: str, new_type: str | None) -> int:
    """The meeting's type changed after the staff answered "מחליפה" for some requests: an answer
    the new type no longer holds (e.g. a גפן request, after a גפן+שוטף meeting became שוטף only)
    is removed and its request reopens, so the meeting no longer counts as that request and the
    staff are asked again (open_requests_for_meeting). Returns how many answers were removed.
    Never raises."""
    try:
        rows = (
            db.table("meeting_request_resolutions").select("id, token_id, range_key, service_type")
            .eq("meeting_id", meeting_id).eq("decision", "replaces").execute().data or []
        )
        stale = [r for r in rows if not _type_covers(new_type, r.get("service_type"))]
        if not stale:
            return 0
        db.table("meeting_request_resolutions").delete().in_("id", [r["id"] for r in stale]).execute()
        reopen_for_deleted_meeting(db, org_id, [(r["token_id"], r["range_key"]) for r in stale])
        return len(stale)
    except Exception as exc:
        logger.warning("drop_replaces_after_type_change failed for meeting %s (non-fatal): %s", meeting_id, exc)
        return 0


def reopen_for_deleted_meeting(db, org_id: str, filled: list[tuple[str, str]]) -> None:
    """After a meeting is deleted (or stops replacing a request): its requests reopen unless another live meeting still fills
    them (reconcile decides) or their dates are over. Never raises."""
    try:
        today = _today_il()
        for token_id, key in filled:
            with booking_lock.booking_locks([booking_lock.range_key(token_id, key)]):
                db = get_admin_client()
                tokens = db.table("meeting_booking_tokens").select("booked_ranges, date_ranges").eq("id", token_id).eq("org_id", org_id).execute().data or []
                if not tokens:
                    continue
                rng = next((r for r in tokens[0].get("date_ranges") or [] if r.get("key") == key), None)
                booked = list(tokens[0].get("booked_ranges") or [])
                if rng and key in booked and max(seg["end_date"] for seg in range_segments(rng)) >= today:
                    db.table("meeting_booking_tokens").update({"booked_ranges": [k for k in booked if k != key]}).eq("id", token_id).execute()
                reconcile_booked_ranges(db, org_id, token_ids=[token_id])  # still filled by another meeting → closed again
    except Exception as exc:
        logger.warning("reopen_for_deleted_meeting failed (non-fatal): %s", exc)
