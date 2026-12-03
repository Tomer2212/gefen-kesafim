"""What a round's tasks ask beyond the round ("בעיות" window of "סבבי פגישות").

Two checks:
- task_problems: a task (being created, activated or re-listed) that its round's settings don't allow.
- unresolved / new_conflicts: what the round's live tasks already asked that its settings — as they
  are, or as they're about to be saved — no longer include. The round always rules: the manager
  approves ("align" — the task follows the round, and requests it no longer asks are removed, see
  round_requests) or goes back to the round's settings. "keep" exceptions made before 2026-11-25 (when
  the choice was removed) still hold until cancelled from the round. Meetings already booked are only
  listed: nothing here changes or cancels a meeting.

org_tasks.round_exceptions: {school_id: {"school": true, "parts": [...], "dates": true,
"aligned": [conflict ids], "by", "at"}, "*": {"closed": true, "scheduled": true, "aligned": [...]}}
"""
from __future__ import annotations

import copy
import logging
from datetime import datetime, timezone

import meeting_rounds
import round_requests
import task_logic
from academic_years import get_academic_year_date_range

_log = logging.getLogger(__name__)

# The round's settings whose change can leave a task's requests outside it.
ROUND_FIELDS = ("start_date", "end_date", "requirement", "school_ids", "excluded_school_ids",
                "advisor_exclusions", "part_exclusions", "part_additions", "status", "school_plan", "meeting_rules", "physical_school_ids",
                "physical_visitors", "field_exempt_advisor_ids")


def _meeting_conditions(tree: dict | None) -> list[dict]:
    return [c for g in (tree or {}).get("groups") or [] for c in g.get("conditions") or [] if c.get("type") == "meeting"]


def missing_exclusions(rnd: dict, task_exclusions: dict | None) -> bool:
    """The task still asks for a part the round leaves to its advisor."""
    return any(
        not task_logic._excluded_from(task_exclusions or {}, aid, part)
        for aid, types in task_logic.clean_advisor_exclusions(rnd.get("advisor_exclusions")).items()
        for part in (task_logic.ADVISOR_EXCLUSION_TYPES if "all" in types else types)
    )


def task_problems(rnd: dict, success_criteria: dict | None, task_exclusions: dict | None) -> list[dict]:
    """[{kind, message}] — settings of a meeting task that go beyond its round. Asking for less
    (fewer dates, one of the parts, more advisors who book themselves) is always allowed."""
    out: list[dict] = []
    req = rnd.get("requirement") or {}
    round_type = req.get("meeting_service_type")
    conditions = _meeting_conditions(success_criteria)

    def add(kind: str, message: str):
        if not any(p["kind"] == kind for p in out):
            out.append({"kind": kind, "message": message})

    for c in conditions:
        for s in c.get("date_segments") or []:
            if (s.get("date_from") or rnd["start_date"]) < rnd["start_date"] or (s.get("date_to") or rnd["end_date"]) > rnd["end_date"]:
                add("dates", "תאריכי הפגישה במשימה חורגים מתאריכי הסבב")
        t = c.get("meeting_service_type")
        if round_type != task_logic.BY_SERVICE and (
            t == task_logic.BY_SERVICE or not set(task_logic.meeting_parts(t)) <= set(task_logic.meeting_parts(round_type))
        ):
            add("type", "סוג הפגישה במשימה אינו נכלל בסבב")
        if t != "current":
            round_by_school, own = req.get("stage_scope_by_school") or {}, c.get("stage_scope_by_school") or {}
            pairs = [(req.get("stage_scope"), c.get("stage_scope"))] + [
                (round_by_school.get(sid) or req.get("stage_scope"), own.get(sid) or c.get("stage_scope"))
                for sid in {*round_by_school, *own}]
            if any(r in ("tichon", "chativa") and mine not in (None, r) for r, mine in pairs):
                add("stage", "החטיבה שנבחרה במשימה אינה נכללת בסבב")
    if conditions and missing_exclusions(rnd, task_exclusions):
        add("exclusions", "המשימה מבקשת פגישות של יועצים שהסבב מגדיר כ\"קובעים לעצמם\"")
    return out


def fit_stage_scopes(rnd: dict, success_criteria: dict | None, force: bool = False) -> None:
    """A task follows the round's "התאמה אישית" (which divisions, per school) for schools it says
    nothing about, in place: wherever its own default is the round's, or goes beyond what the round
    asks of that school. force = also replaces the task's own choices that go beyond it."""
    req = rnd.get("requirement") or {}
    for c in _meeting_conditions(success_criteria):
        if c.get("meeting_service_type") == "current" or not c.get("stage_scope"):
            continue
        own = dict(c.get("stage_scope_by_school") or {})
        for sid, scope in (req.get("stage_scope_by_school") or {}).items():
            beyond = scope in ("tichon", "chativa") and (own.get(sid) or c["stage_scope"]) != scope
            if (force and beyond) or (sid not in own and (beyond or c["stage_scope"] == req.get("stage_scope"))):
                own[sid] = scope
        if own:
            c["stage_scope_by_school"] = own


def round_problems(rnd: dict, task: dict) -> list[dict]:
    """Why a scheduled task of this round can't be sent (decided in the round's "בעיות")."""
    star = (task.get("round_exceptions") or {}).get("*") or {}
    if rnd.get("status") == "closed" and not star.get("closed"):
        return [{"kind": "closed", "message": "הסבב של המשימה סגור"}]
    if not task.get("is_meeting_task") or star.get("scheduled"):
        return []
    return task_problems(rnd, task.get("success_criteria"), task.get("advisor_exclusions"))


def fit_scheduled_task(rnd: dict, task: dict) -> dict:
    """The patch that brings a not-yet-sent task inside its round: dates trimmed, the round's
    "קובעים לעצמם" added. What can't be trimmed (its type) stays and holds its activation."""
    criteria = copy.deepcopy(task.get("success_criteria") or {})
    exclusions = {k: list(v) for k, v in (task.get("advisor_exclusions") or {}).items()}
    for aid, types in task_logic.clean_advisor_exclusions(rnd.get("advisor_exclusions")).items():
        exclusions[aid] = ["all"] if "all" in types or "all" in exclusions.get(aid, []) else sorted(set(exclusions.get(aid, [])) | set(types))
    fit_stage_scopes(rnd, criteria, force=True)
    for c in _meeting_conditions(criteria):
        if c.get("date_segments"):
            trimmed = meeting_rounds.trim_segments(c["date_segments"], (rnd["start_date"], rnd["end_date"]), "date_from", "date_to")
            if not meeting_rounds.has_no_dates(trimmed, "date_from"):
                c["date_segments"] = trimmed
        if exclusions:
            c["advisor_exclusions"] = exclusions
    return {"success_criteria": criteria, "advisor_exclusions": exclusions or None}


def _asked_parts(cond: dict, school: dict, year_row: dict | None) -> set[str]:
    return {p for e in task_logic._expand_for_school(cond, school, year_row)
            for p in task_logic.meeting_parts(e.get("meeting_service_type"))}


def load_task_data(db, rnd: dict) -> dict:
    """Everything unresolved() reads, fetched once — the same data serves the round before and
    after a change."""
    tasks = (
        db.table("org_tasks").select("id, name, status, is_meeting_task, matched_school_ids, success_criteria, advisor_exclusions, round_exceptions")
        .eq("round_id", rnd["id"]).in_("status", ["active", "scheduled"]).execute().data or []
    )
    school_ids = list({sid for t in tasks for sid in t.get("matched_school_ids") or []})
    if school_ids:
        schools, meetings, year_map, _g, _c = task_logic._fetch_schools_and_meetings(rnd["org_id"], rnd["academic_year"], only_school_ids=school_ids,
            meetings_from=get_academic_year_date_range(rnd["academic_year"])[0].isoformat())
    else:
        schools, meetings, year_map = [], [], {}
    by_school: dict[str, list[dict]] = {}
    for m in meetings:
        by_school.setdefault(m["school_id"], []).append(m)
    _tasks, requests, tokens, _notes = meeting_rounds._fetch_round_requests(db, rnd["id"]) if tasks else ([], {}, {}, {})
    return {"round": rnd, "tasks": tasks, "schools": {s["id"]: s for s in schools}, "meetings": by_school, "year": year_map,
            "requests": requests, "tokens": tokens, "now": datetime.now(timezone.utc).isoformat(),
            "token_ids": meeting_rounds._all_token_ids(db, [t["id"] for t in _tasks])}


def unresolved(rnd: dict, data: dict) -> list[dict]:
    """The round's conflicts nobody decided on: [{id, kind, task_id, task_name, school_id, ...}]."""
    out: list[dict] = []
    members = set(meeting_rounds.round_school_ids(rnd))
    start, end = rnd["start_date"], rnd["end_date"]
    for t in data["tasks"]:
        exceptions = t.get("round_exceptions") or {}
        star = exceptions.get("*") or {}

        def add(kind: str, school: dict | None, suffix: str = "", **extra):
            cid = f"{t['id']}|{kind}|{school['id'] if school else '*'}" + (f"|{suffix}" if suffix else "")
            decided = exceptions.get(school["id"] if school else "*") or {}
            if cid in (decided.get("aligned") or []):
                return
            out.append({
                "id": cid, "kind": kind, "task_id": t["id"], "task_name": t.get("name"),
                "school_id": school["id"] if school else None,
                "school_name": school.get("name") if school else None, "symbol": school.get("symbol") if school else None,
                "open_request": False, "meetings": [], **extra,
            })

        if rnd.get("status") == "closed" and not star.get("closed"):
            waiting = sum(1 for sid in t.get("matched_school_ids") or [] if _open_request(data, t, sid))
            add("closed", None, messages=[f"{waiting} בתי ספר עם בקשה פתוחה במשימה"] if waiting else [])
            continue
        if t.get("status") == "scheduled":
            problems = task_problems(rnd, t.get("success_criteria"), t.get("advisor_exclusions")) if t.get("is_meeting_task") else []
            if problems and not star.get("scheduled"):
                add("scheduled", None, ",".join(sorted(p["kind"] for p in problems)) + f",{start}..{end}",
                    messages=[p["message"] for p in problems])
            continue
        conditions = _meeting_conditions(t.get("success_criteria"))
        for sid in t.get("matched_school_ids") or []:
            school = data["schools"].get(sid)
            if not school:
                continue
            ex = exceptions.get(sid) or {}
            if ex.get("school") and sid not in members:
                continue
            year_row = data["year"].get(sid)
            meetings = data["meetings"].get(sid, [])
            open_request = _open_request(data, t, sid)
            own = {m["id"]: m for c in conditions for e in task_logic._expand_for_school(c, school, year_row)
                   for m in task_logic._matching_meetings({**e, "count_any_meeting_type": True, "require_additional_meeting": None}, meetings, data["token_ids"])}
            if sid not in members:
                add("school", school, open_request=open_request, meetings=_meeting_rows(own.values()))
                continue
            round_parts = meeting_rounds.asked_parts(rnd, school, year_row)
            if round_parts is not None:
                asked = {p for c in conditions for p in _asked_parts(c, school, year_row)}
                beyond = sorted(asked - round_parts - set(ex.get("parts") or []))
                held = [m for m in own.values() if set(task_logic.meeting_parts(m.get("meeting_service_type"))) & set(beyond)
                        and not set(task_logic.meeting_parts(m.get("meeting_service_type"))) & round_parts]
                # A part already held by a live meeting isn't a request any more.
                open_parts = [p for p in beyond if not any(p in task_logic.meeting_parts(m.get("meeting_service_type")) for m in own.values())]
                if beyond and (held or (open_request and open_parts)):
                    add("parts", school, "+".join(beyond), parts=beyond, open_request=bool(open_request and open_parts),
                        meetings=_meeting_rows(held))
            if not ex.get("dates"):
                beyond_dates = any((s.get("date_from") or start) < start or (s.get("date_to") or end) > end
                                   for c in conditions for s in c.get("date_segments") or [])
                held = [m for m in own.values() if not start <= (m.get("meeting_date") or "")[:10] <= end]
                if beyond_dates and (held or open_request):
                    add("dates", school, f"{start}..{end}", open_request=open_request, meetings=_meeting_rows(held))
    return out


def _open_request(data: dict, task: dict, school_id: str) -> bool:
    """The school has a live link of this task and still has something to book through it."""
    msg = next((m for m in (data["requests"].get(school_id) or {}).get("by_task") or [] if m["task_id"] == task["id"]), None)
    if not meeting_rounds._is_open_request(msg, data["tokens"].get((msg or {}).get("booking_token_id")), data["now"]):
        return False
    school = data["schools"].get(school_id)
    if not school:
        return False
    meetings, year_row = data["meetings"].get(school_id, []), data["year"].get(school_id)
    # As the round is now (before the change being checked): a meeting it already counts isn't open.
    needed = meeting_rounds.needed_keys(data["round"], school, meetings, year_row, data["token_ids"])
    rule = {"needed": needed, "keep_parts": [], "window": None}
    return not all(
        task_logic._resolve_condition(meeting_rounds.apply_round_rule(rule, c), school, meetings, year_row, None, None, data["token_ids"])
        for c in _meeting_conditions(task.get("success_criteria"))
    )


def _meeting_rows(meetings) -> list[dict]:
    return [{"id": m["id"], "date": m.get("meeting_date"), "service_type": m.get("meeting_service_type"), "status": m.get("status")}
            for m in sorted(meetings, key=lambda m: m.get("meeting_date") or "")]


def new_conflicts(db, before: dict, after: dict) -> tuple[list[dict], dict]:
    """(the conflicts saving `after` would create, the data they were read from)."""
    if all(before.get(f) == after.get(f) for f in ROUND_FIELDS):
        return [], {}
    data = load_task_data(db, before)
    if "links" not in data:
        data["links"] = round_requests.load_links(db, [t["id"] for t in data["tasks"] if t.get("status") == "active"])
    # What was decided about a school that left counts only until it is back in the round.
    known = {c["id"] for c in unresolved(before, data)}
    back = set(meeting_rounds.round_school_ids(before)) | set(meeting_rounds.round_school_ids(after))
    stays_closed = before.get("status") == after.get("status") == "closed"
    view = {**data, "tasks": [{**t, "round_exceptions": _without_stale(t.get("round_exceptions"), back, stays_closed)} for t in data["tasks"]]}
    found = [c for c in unresolved(after, view) if c["id"] not in known]
    return found + _stale_requests(before, after, view, found), data


def _stale_requests(before: dict, after: dict, data: dict, found: list[dict]) -> list[dict]:
    """Requests of live links the new settings no longer ask for, beyond what `found` already says."""
    names = {t["id"]: t.get("name") for t in data["tasks"]}
    if after.get("status") == "closed":
        return []
    told = {(c["task_id"], c["school_id"]) for c in found if c["kind"] == "parts"}
    out = []
    for s in round_requests.stale_requests(before, after, data):
        if (s["task_id"], s["school_id"]) in told:
            s["ranges"] = [r for r in s["ranges"] if r["why"] != "not_needed"]
        if not s["ranges"] and not s["meetings"]:
            continue
        school = data["schools"][s["school_id"]]
        out.append({
            "id": f"{s['task_id']}|requests|{s['school_id']}|" + ",".join(sorted({r["why"] for r in s["ranges"]})),
            "kind": "requests", "task_id": s["task_id"], "task_name": names.get(s["task_id"]),
            "school_id": s["school_id"], "school_name": school.get("name"), "symbol": school.get("symbol"),
            "open_request": bool(s["ranges"]), "meetings": _meeting_rows(s["meetings"]), "ranges": s["ranges"],
            "messages": list(dict.fromkeys(r["label"] for r in s["ranges"] if r["label"])),
        })
    return out


def _without_stale(exceptions: dict | None, members: set[str], stays_closed: bool) -> dict:
    """Without what was decided about schools that are in the round, or about a past closing of it."""
    out = {}
    for sid, ex in (exceptions or {}).items():
        if sid == "*" and not stays_closed:
            ex = {**ex, "closed": False, "aligned": [a for a in ex.get("aligned") or [] if "|closed|" not in a]}
        if sid in members:
            ex = {**ex, "school": False, "aligned": [a for a in ex.get("aligned") or [] if "|school|" not in a]}
        out[sid] = ex
    return out


def with_names(db, org_id: str, conflicts: list[dict]) -> list[dict]:
    """Adds who performs each listed meeting. Non-fatal."""
    ids = list({m["id"] for c in conflicts for m in c["meetings"]})
    if not ids:
        return conflicts
    try:
        advisors = {m["id"]: m.get("advisor_ids") or [] for m in db.table("meetings").select("id, advisor_ids").in_("id", ids).execute().data or []}
        people = list({a for v in advisors.values() for a in v})
        names = {p["id"]: p.get("full_name") or "" for p in
                 (db.table("profiles").select("id, full_name").eq("org_id", org_id).in_("id", people).execute().data or [])} if people else {}
        for c in conflicts:
            for m in c["meetings"]:
                m["advisors"] = [names[a] for a in advisors.get(m["id"], []) if names.get(a)]
    except Exception as exc:
        _log.warning("round conflict meeting names failed (non-fatal): %s", exc)
    return conflicts


DECISIONS = ("align",)


def undecided(conflicts: list[dict], resolutions: dict | None) -> bool:
    return any((resolutions or {}).get(c["id"]) not in DECISIONS for c in conflicts)


def exceptions_after(task: dict, conflicts: list[dict], resolutions: dict, user_id: str, members: set[str],
                     stays_closed: bool = False) -> dict:
    """The task's round_exceptions with these decisions (and without those of schools that are
    back in the round)."""
    out = copy.deepcopy(_without_stale(task.get("round_exceptions"), members, stays_closed))
    now = datetime.now(timezone.utc).isoformat()
    for c in conflicts:
        if c["task_id"] != task["id"]:
            continue
        if c["kind"] == "requests":
            # Reminders of this task follow the round's location for the school from now on.
            if any(r["why"] == "location" for r in c.get("ranges") or []):
                out.setdefault(c["school_id"], {})["follow_location"] = True
            continue
        ex = out.setdefault(c["school_id"] or "*", {})
        if resolutions[c["id"]] == "align":
            ex["aligned"] = sorted(set(ex.get("aligned") or []) | {c["id"]})
        elif c["kind"] == "parts":
            ex["parts"] = sorted(set(ex.get("parts") or []) | set(c["parts"]))
        else:
            ex[c["kind"]] = True
        ex["by"], ex["at"] = user_id, now
    return out


def apply_decisions(db, rnd: dict, data_tasks: list[dict], conflicts: list[dict], resolutions: dict, user_id: str,
                    before: dict | None = None, schools: dict | None = None) -> None:
    """Writes the decisions on the round's tasks (call after the round itself is saved; rnd = as
    saved, before = as it was)."""
    members = set(meeting_rounds.round_school_ids(rnd)) | set(meeting_rounds.round_school_ids(before or {}))
    stays_closed = rnd.get("status") == "closed" and (before or rnd).get("status") == "closed"
    for t in data_tasks:
        exceptions = exceptions_after(t, conflicts, resolutions, user_id, members, stays_closed)
        patch: dict = {}
        if exceptions != (t.get("round_exceptions") or {}):
            patch["round_exceptions"] = exceptions or None
        if any(c["task_id"] == t["id"] and c["kind"] == "scheduled" and resolutions[c["id"]] == "align" for c in conflicts):
            patch.update(fit_scheduled_task(rnd, t))
        if before and t.get("is_meeting_task"):
            followed = round_requests.follow_stage_scopes(before, rnd, patch.get("success_criteria") or t.get("success_criteria"))
            if followed:
                patch["success_criteria"] = followed
        if patch:
            db.table("org_tasks").update(patch).eq("id", t["id"]).eq("round_id", rnd["id"]).execute()
    if schools:
        round_requests.drop(db, [c for c in conflicts if c["kind"] == "requests"], schools)


def exception_list(tasks: list[dict], members: set[str]) -> list[dict]:
    """[{task_id, task_name, school_id, kinds}] — what the staff kept beyond the round."""
    out = []
    for t in tasks:
        for sid, ex in (t.get("round_exceptions") or {}).items():
            kinds = [k for k in ("school", "dates", "closed", "scheduled") if ex.get(k)] + (["parts"] if ex.get("parts") else [])
            if "school" in kinds and sid in members:
                kinds.remove("school")
            if kinds:
                out.append({"task_id": t["id"], "task_name": t.get("name"), "school_id": None if sid == "*" else sid,
                            "kinds": kinds, "parts": ex.get("parts") or []})
    return out
