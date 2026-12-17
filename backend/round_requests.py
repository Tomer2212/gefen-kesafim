"""A round's settings always rule its tasks: when they change, what the tasks' links still ask that the
round no longer does is removed at once (asked about first — round_conflicts kind "requests").

Most of it is already enforced live (meeting_rounds.needed_keys: progress, reminders and the booking
page). Here is what isn't visible there, per request of a live link that isn't booked yet:
- not_needed: the round needed it before the change and doesn't after it (division, number of meetings,
  what counts as a meeting);
- division: the school is now asked another way (one joint meeting / two / one division only);
- location: in person became remote, or the other way round;
- count: a round "לפי תוכנית" now asks fewer meetings than the link offers.
Meetings already booked are never touched. A school that still needs something and lost its request is
shown by the round as "חסרה פגישה ולא נשלחה בקשה" (meeting_booking_tokens.dropped_keys).

Adding a setting to a round? Say in ROUND_SETTINGS how its change reaches the round's tasks —
tests/test_round_requests.py fails until you do.
"""
from __future__ import annotations

import copy
import logging
from collections import Counter
from datetime import date, datetime, timezone

import meeting_rounds
import task_logic

_log = logging.getLogger(__name__)

CLOSED_MESSAGE = "אין צורך לקבוע פגישה דרך קישור זה. תודה!"

# Every field a round can be changed by (RoundPatchIn) → how the change reaches its tasks.
ROUND_SETTINGS = {
    "name": "none",
    "start_date": "live window (school_rule) + conflict 'dates'", "end_date": "live window (school_rule) + conflict 'dates'",
    "status": "live (is_round_closed) + conflict 'closed'",
    "requirement": "needed_keys + conflicts 'parts' / 'requests', follow_stage_scopes",
    "criteria": "school_ids → conflict 'school'", "manual_school_ids": "school_ids → conflict 'school'",
    "manual_add_ids": "school_ids → conflict 'school'",
    "excluded_school_ids": "live (is_out_of_round) + conflict 'school'",
    "advisor_exclusions": "needed_keys + conflict 'parts'",
    "part_additions": "needed_keys (task_logic.apply_part_additions) + restamped on the tasks + conflict 'parts' when removed",
    "school_plan": "needed_keys + conflict 'requests' (incl. location / field days per meeting)",
    "meeting_rules": "needed_keys (counting) + conflict 'requests'",
    "physical_school_ids": "conflict 'requests' (location)", "physical_visitors": "conflict 'requests' (location)",
    "field_exempt_advisor_ids": "conflict 'requests' (location)",
    "advisor_choices": "read live by the round's tasks at send (tasks_router._effective_advisor_choices); links already sent keep their advisors",
    "conflict_resolutions": "none",
}

SCOPE_LABELS = {"tichon": "תיכון בלבד", "chativa": 'חט"ב בלבד', "both": "שתי החטיבות בפגישה אחת", "separate": "שתי פגישות נפרדות"}


def load_links(db, task_ids: list[str]) -> list[dict]:
    """The tasks' links that still work."""
    if not task_ids:
        return []
    rows = (
        db.table("meeting_booking_tokens").select("id, task_id, school_id, date_ranges, booked_ranges, dropped_keys")
        .in_("task_id", task_ids).is_("closed_message", "null")
        .gt("expires_at", datetime.now(timezone.utc).isoformat()).execute().data or []
    )
    return [r for r in rows if r.get("date_ranges")]


def range_keys(range_row: dict, school: dict) -> set:
    """The (part, division) keys a request asks of the school (as in meeting_rounds.needed_keys)."""
    scope = range_row.get("stage_scope") if school.get("stage") == "sheshshnati" else None
    divisions = [scope] if scope in ("tichon", "chativa") else ["tichon", "chativa"] if scope else [None]
    return {(p, d) for p in task_logic.meeting_parts(range_row.get("service_type")) for d in divisions}


def expected_location(rnd: dict, school_id: str, advisor_ids: list[str], range_row: dict | None = None) -> str:
    """Where the round holds this school's meeting with these advisors. In a round that marks each
    meeting, the request's own part and month (range_row service_type / round_month) decide."""
    if meeting_rounds.marks_per_meeting(rnd, school_id):
        parts = task_logic.meeting_parts((range_row or {}).get("service_type"))
        if not meeting_rounds.marked_physical(rnd, school_id, parts, (range_row or {}).get("round_month")):
            return "remote"
    elif school_id not in set(rnd.get("physical_school_ids") or []):
        return "remote"
    return "physical" if _can_visit(rnd, school_id, advisor_ids) else "remote"


def _can_visit(rnd: dict, school_id: str, advisor_ids: list[str] | None) -> bool:
    visiting = meeting_rounds.visiting_advisors(
        advisor_ids or [], set(rnd.get("field_exempt_advisor_ids") or []), (rnd.get("physical_visitors") or {}).get(school_id))
    return bool(visiting) or not advisor_ids


def _booked_in_person(rnd: dict, meetings: list[dict], parts: list[str], month: str) -> int:
    """In-person meetings of these parts already booked in that month of the round."""
    return sum(1 for m in meetings
               if m.get("meeting_type") == "physical" and m.get("status") in ("scheduled", "completed")
               and set(task_logic.meeting_parts(m.get("meeting_service_type"))) & set(parts)
               and rnd["start_date"] <= (m.get("meeting_date") or "")[:10] <= rnd["end_date"]
               and (m.get("meeting_date") or "")[5:7] == month)


def _location_by_count(before: dict, after: dict, sid: str, rows: list[dict], meetings: list[dict]) -> list[dict]:
    """A month's open requests of one type in a round marking each meeting: how many go in person
    is the month's 🏫 count (meeting_rounds.physical_split). When it changed, the requests beyond
    it — of either kind — go (latest first); a month whose count didn't change is left alone."""
    parts = task_logic.meeting_parts(rows[0].get("service_type"))
    month = rows[0]["round_month"]
    booked = _booked_in_person(after, meetings, parts, month)

    def plan(rnd):
        can = [r for r in rows if _can_visit(rnd, sid, r.get("advisor_ids"))]
        return {r["key"] for r in can}, meeting_rounds.physical_split(rnd, sid, parts, month, len(can), booked)

    (can_before, k_before), (can_after, k_after) = plan(before), plan(after)
    if (can_before, k_before) == (can_after, k_after):
        return []
    latest_first = sorted(rows, key=lambda r: r.get("start_date") or "", reverse=True)
    physical = [r for r in latest_first if (r.get("meeting_type") or "remote") == "physical"]
    remote = [r for r in latest_first if (r.get("meeting_type") or "remote") != "physical"]
    out = [r for r in physical if r["key"] not in can_after]
    physical = [r for r in physical if r["key"] in can_after]
    out += physical[:max(0, len(physical) - k_after)]
    remote_eligible = [r for r in remote if r["key"] in can_after]
    out += remote_eligible[:max(0, len(remote_eligible) - (len(can_after) - k_after))]
    return out


def round_scope(rnd: dict, school: dict) -> str | None:
    return task_logic.effective_stage_scope(rnd.get("requirement") or {}, school) if school.get("stage") == "sheshshnati" else None


def _open(link: dict) -> list[dict]:
    booked = set(link.get("booked_ranges") or [])
    return [r for r in link.get("date_ranges") or [] if r.get("key") not in booked]


def _plan_windows(rnd: dict, school: dict, meetings: list[dict], year_row: dict | None, service_type: str) -> list | None:
    """The dates of each meeting of this type the school still has to book in a round "לפי תוכנית"."""
    if rnd.get("plan_mode") != "plan":
        return None
    detail = meeting_rounds.plan_detail(rnd, meeting_rounds.round_condition(rnd), school, meetings, year_row)
    if detail["missing"]:
        return None
    for c in task_logic._expand_for_school(detail["cond"], school, year_row):
        if c.get("meeting_service_type") == service_type:
            return meeting_rounds.plan_request_windows(rnd, c, school, meetings, year_row, date.today())
    return []


def _too_many(open_ranges: list[dict], before: list | None, after: list | None) -> list[dict]:
    """The requests beyond what the plan now asks: first the ones whose dates it no longer has."""
    if before is None or after is None or len(after) >= len(before):
        return []
    left = Counter(b.isoformat() for _a, b in after)
    extra = []
    for r in sorted(open_ranges, key=lambda r: r.get("start_date") or ""):
        end = (r.get("end_date") or "")[:10]
        if left[end] > 0:
            left[end] -= 1
        else:
            extra.append(r)
    count = len(open_ranges) - len(after)
    if len(extra) < count:
        extra += [r for r in reversed(open_ranges) if r not in extra]
    return extra[:max(count, 0)]


def stale_requests(before: dict, after: dict, data: dict) -> list[dict]:
    """[{task_id, school_id, ranges: [{token_id, key, label, why}], meetings}] — what saving `after` leaves outside."""
    members = set(meeting_rounds.round_school_ids(before)) & set(meeting_rounds.round_school_ids(after))
    active = {t["id"]: t for t in data["tasks"] if t.get("status") == "active"}
    found: dict[tuple, dict] = {}
    cache: dict[str, tuple] = {}
    for link in data.get("links") or []:
        sid = str(link.get("school_id"))
        school = data["schools"].get(sid)
        task = active.get(link.get("task_id"))
        if not school or not task or sid not in members:
            continue
        ex = (task.get("round_exceptions") or {}).get(sid) or {}
        meetings, year_row = data["meetings"].get(sid, []), data["year"].get(sid)
        if sid not in cache:
            cache[sid] = tuple(meeting_rounds.needed_keys(r, school, meetings, year_row, data["token_ids"]) for r in (before, after))
        needed_before, needed_after = cache[sid]
        scope_before, scope_after = round_scope(before, school), round_scope(after, school)
        out: list[dict] = []

        def add(range_row: dict, why: str):
            if not any(x["key"] == range_row["key"] for x in out):
                out.append({"token_id": link["id"], "key": range_row["key"], "label": range_row.get("label") or "", "why": why})

        open_ranges = _open(link)
        by_count = meeting_rounds.marks_per_meeting(before, sid) or meeting_rounds.marks_per_meeting(after, sid)
        for r in open_ranges:
            keys = range_keys(r, school)
            if set(ex.get("parts") or []) & {p for p, _d in keys}:
                continue  # an earlier exception
            if needed_before is not None and needed_after is not None:
                if not keys & needed_before:
                    continue  # already closed by the round as it was
                if not keys & needed_after:
                    add(r, "not_needed")
                    continue
            if scope_after and scope_before != scope_after and r.get("stage_scope") \
                    and r["stage_scope"] not in task_logic.range_split_scopes(school, scope_after):
                add(r, "division")
            kind = r.get("meeting_type") or "remote"
            # In a round marking each meeting, in person or remote goes by the month's count —
            # below (_location_by_count).
            counted = by_count and r.get("round_month") and r.get("round_plan_request")
            if not counted and kind == expected_location(before, sid, r.get("advisor_ids"), r) != expected_location(after, sid, r.get("advisor_ids"), r):
                add(r, "location")
            elif kind == "physical" and r.get("round_month"):
                # The "ימי שטח" board changed the days (or their hours) this meeting may be booked
                # on: the link offers the old ones, so it goes (a new request offers the new ones).
                parts = task_logic.meeting_parts(r.get("service_type"))
                days_after = meeting_rounds.assigned_field_days(after, sid, parts, r["round_month"])
                hours_after = meeting_rounds.assigned_field_day_hours(after, sid, parts, r["round_month"])
                if days_after is not None and (
                    days_after != meeting_rounds.assigned_field_days(before, sid, parts, r["round_month"])
                    or hours_after != meeting_rounds.assigned_field_day_hours(before, sid, parts, r["round_month"])
                ) and not _offers_exactly(r, days_after, hours_after, str(data.get("now") or "")[:10]):
                    add(r, "days")
        if by_count:
            groups: dict[tuple, list] = {}
            for r in open_ranges:
                keys = range_keys(r, school)
                if r.get("round_month") and r.get("round_plan_request") and not any(x["key"] == r["key"] for x in out) \
                        and not set(ex.get("parts") or []) & {p for p, _d in keys} \
                        and (needed_after is None or keys & needed_after):
                    groups.setdefault((r.get("service_type"), r.get("stage_scope"), r["round_month"]), []).append(r)
            for rows in groups.values():
                for r in _location_by_count(before, after, sid, rows, meetings):
                    add(r, "location")
        for service_type in {r.get("service_type") for r in open_ranges if r.get("round_plan_request")}:
            same = [r for r in open_ranges if r.get("service_type") == service_type and r.get("round_plan_request")
                    and not any(x["key"] == r["key"] for x in out)]
            for r in _too_many(same, _plan_windows(before, school, meetings, year_row, service_type),
                               _plan_windows(after, school, meetings, year_row, service_type)):
                add(r, "count")
        if out:
            entry = found.setdefault((task["id"], sid), {"task_id": task["id"], "school_id": sid, "ranges": [], "meetings": []})
            entry["ranges"] += out
    # Booked meetings of a division the round no longer asks for — only shown.
    for t in active.values():
        for sid in t.get("matched_school_ids") or []:
            school = data["schools"].get(sid)
            if not school or sid not in members:
                continue
            a, b = round_scope(after, school), round_scope(before, school)
            other = {"tichon": "chativa", "chativa": "tichon"}.get(a)
            if a == b or not other:
                continue
            held = [m for m in data["meetings"].get(sid, []) if m.get("stage_scope") == other and m.get("status") == "scheduled"
                    and after["start_date"] <= (m.get("meeting_date") or "")[:10] <= after["end_date"]
                    and m.get("booking_token_id") in data["token_ids"]]
            if held:
                entry = found.setdefault((t["id"], sid), {"task_id": t["id"], "school_id": sid, "ranges": [], "meetings": []})
                entry["meetings"] = held
    return list(found.values())


def _offers_exactly(range_row: dict, days: list[str], hours: dict, today: str) -> bool:
    """The link already offers exactly the new days and hours from today on (e.g. a field day
    deleted with field_day_links.remove took it out of the link before the round was saved) —
    then the request still fits and stays."""
    offered = {}
    for seg in range_row.get("segments") or []:
        if seg.get("start_date") and seg.get("start_date") == seg.get("end_date") and seg["start_date"] >= today:
            pair = [seg["start_time"], seg["end_time"]] if seg.get("start_time") and seg.get("end_time") else None
            offered[seg["start_date"]] = pair
    wanted = {d: (list(hours[d]) if d in hours else None) for d in days if d >= today}
    return offered == wanted


def drop(db, conflicts: list[dict], schools: dict[str, dict]) -> None:
    """Removes the decided requests from their links (after the round was saved)."""
    by_link: dict[str, tuple[str, set]] = {}
    for c in conflicts:
        for r in c.get("ranges") or []:
            by_link.setdefault(r["token_id"], (c["school_id"], set()))[1].add(r["key"])
    if not by_link:
        return
    links = {x["id"]: x for x in db.table("meeting_booking_tokens").select("id, date_ranges, booked_ranges, dropped_keys")
             .in_("id", list(by_link)).execute().data or []}
    for link_id, (sid, keys) in by_link.items():
        link = links.get(link_id)
        if not link:
            continue
        school = schools.get(sid) or {}
        booked = set(link.get("booked_ranges") or [])
        gone = [r for r in link.get("date_ranges") or [] if r.get("key") in keys and r.get("key") not in booked]
        if not gone:
            continue
        kept = [r for r in link["date_ranges"] if r not in gone]
        still = set().union(*(range_keys(r, school) for r in kept if r.get("key") not in booked), set())
        dropped = {tuple(k) for k in link.get("dropped_keys") or []} | (set().union(*(range_keys(r, school) for r in gone)) - still)
        patch: dict = {"date_ranges": kept, "dropped_keys": [list(k) for k in sorted(dropped, key=str)]}
        if not kept:
            patch["closed_message"] = CLOSED_MESSAGE
        db.table("meeting_booking_tokens").update(patch).eq("id", link_id).execute()
    # One booked at the very same moment stays.
    for now in db.table("meeting_booking_tokens").select("id, date_ranges, booked_ranges").in_("id", list(by_link)).execute().data or []:
        have = {r.get("key") for r in now.get("date_ranges") or []}
        lost = [r for r in (links.get(now["id"]) or {}).get("date_ranges") or []
                if r.get("key") in set(now.get("booked_ranges") or []) - have]
        if lost:
            db.table("meeting_booking_tokens").update({"date_ranges": [*(now.get("date_ranges") or []), *lost], "closed_message": None}) \
                .eq("id", now["id"]).execute()


def follow_stage_scopes(before: dict, after: dict, success_criteria: dict | None) -> dict | None:
    """The task's conditions after the round's division choice changed, or None when nothing changes:
    where the task asked as the round did it keeps following it, and it never asks beyond it. A task
    that deliberately asks less (one division) stays."""
    old, new = before.get("requirement") or {}, after.get("requirement") or {}
    if (old.get("stage_scope"), old.get("stage_scope_by_school") or {}) == (new.get("stage_scope"), new.get("stage_scope_by_school") or {}):
        return None
    criteria = copy.deepcopy(success_criteria or {})

    def next_scope(mine, was, now):
        if not now or was == now:
            return mine
        return now if mine == was or (mine in ("both", "separate") and now in ("tichon", "chativa")) else mine

    for g in criteria.get("groups") or []:
        for c in g.get("conditions") or []:
            if c.get("type") != "meeting" or c.get("meeting_service_type") == "current" or not c.get("stage_scope"):
                continue
            own = c.get("stage_scope_by_school") or {}
            default = next_scope(c["stage_scope"], old.get("stage_scope"), new.get("stage_scope"))
            by_school = {}
            for sid in {*own, *(old.get("stage_scope_by_school") or {}), *(new.get("stage_scope_by_school") or {})}:
                school = {"id": sid}
                scope = next_scope(task_logic.effective_stage_scope(c, school), task_logic.effective_stage_scope(old, school),
                                   task_logic.effective_stage_scope(new, school))
                if scope != default:
                    by_school[sid] = scope
            c["stage_scope"], c["stage_scope_by_school"] = default, by_school or None
    return criteria if criteria != (success_criteria or {}) else None
