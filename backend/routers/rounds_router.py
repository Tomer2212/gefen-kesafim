""""סבבי פגישות" — a folder with a goal for meeting tasks (see backend/meeting_rounds.py).
Owner/manager only, like the tasks area; every endpoint checks the round belongs to the caller's
org. Tasks join a round through org_tasks.round_id (set in tasks_router.create_task)."""
import copy
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import booking_lock
import meeting_plan
import meeting_rounds
import round_conflicts
import round_membership
import task_logic
from academic_years import DEFAULT_ACADEMIC_YEAR, resolve_inherited_year_admin
from auth import get_current_user
from routers import tasks_router as _tasks_router
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

_STAGE_SCOPES = {"tichon", "chativa", "both", "separate"}
_TYPES = set(task_logic.MEETING_SERVICE_TYPE_OPTIONS) | {task_logic.BY_SERVICE}
MAX_COUNT_PER_SCHOOL = 10


def _require_manager(user: dict):
    if user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")


class RequirementIn(BaseModel):
    meeting_service_type: str
    gefen_current_split: str | None = None
    count_per_school: int = 1
    stage_scope: str | None = None


class PlanPartIn(BaseModel):
    """The manager's answer for one school + part in the "מי צריך כמה" table. planned_in = the
    meetings asked inside the round (None = what the card's plan says; required when the card has
    no plan for the part); offer = ask now the meetings missing from before the round."""
    planned_in: int | None = None
    offer: bool = True


class RoundCreateIn(BaseModel):
    name: str
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    start_date: str
    end_date: str
    criteria: dict | None = None
    manual_school_ids: list[str] | None = None
    requirement: RequirementIn
    physical_school_ids: list[str] = []
    # Who goes to each physical גפן+שוטף school whose גפן and שוטף advisors differ —
    # {school_id: [advisor_id]} from the creation "בעיות" window (POST /rounds/physical-check).
    physical_visitors: dict[str, list[str]] = {}
    # "יועצים שקובעים לעצמם" — {advisor_id: ["all"] | [part, ...]} (task_logic.apply_advisor_exclusions);
    # every task of the round starts with it.
    advisor_exclusions: dict | None = None  # None = the org's default list
    # "לפי תוכנית הפגישות": each school's own number of meetings from its card plan
    # (meeting_plan.py); None = the old fixed count_per_school for everyone.
    plan_mode: str | None = None
    school_plan: dict[str, dict[str, PlanPartIn]] | None = None
    # Schools left out at creation (e.g. already covered by an overlapping round).
    excluded_school_ids: list[str] = []


class PlanPreviewIn(BaseModel):
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    start_date: str
    end_date: str
    criteria: dict | None = None
    manual_school_ids: list[str] | None = None
    requirement: RequirementIn
    advisor_exclusions: dict | None = None
    round_id: str | None = None  # editing a round: its own answers are shown, and it isn't an overlap


class PlanRefreshIn(BaseModel):
    school_ids: list[str]


class PhysicalCheckIn(BaseModel):
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    school_ids: list[str]
    requirement: RequirementIn
    advisor_exclusions: dict = {}


class RoundPatchIn(BaseModel):
    name: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    status: str | None = None
    requirement: RequirementIn | None = None
    physical_school_ids: list[str] | None = None
    excluded_school_ids: list[str] | None = None
    # Advisors of physical schools who don't go out to the field (e.g. the שוטף advisor of a
    # גפן+שוטף school when only the גפן advisor visits): no field days are asked of them.
    field_exempt_advisor_ids: list[str] | None = None
    # Editing the round's school list ("עריכת הסבב") — sent only when the filter or selection
    # changed: the list is rebuilt from it (manual_school_ids set = a hand-picked list).
    criteria: dict | None = None
    manual_school_ids: list[str] | None = None
    physical_visitors: dict[str, list[str]] | None = None
    advisor_exclusions: dict | None = None
    # A round "לפי תוכנית": the manager's answers from the "מי צריך כמה" table (replaces them).
    school_plan: dict[str, dict[str, PlanPartIn]] | None = None
    # {conflict id: "align" | "keep"} — the manager's decisions in the "בעיות" window (_save_round).
    conflict_resolutions: dict[str, str] | None = None


class AudienceApplyIn(BaseModel):
    add_ids: list[str] = []
    remove_ids: list[str] = []
    conflict_resolutions: dict[str, str] | None = None


class PartExclusionsIn(BaseModel):
    # "פגישה לא נדרשת בסבב" — the parts ("gefen" / "current" / "district" / "takuma") this round
    # doesn't need from the school; [] = everything its card asks.
    parts: list[str] = []
    conflict_resolutions: dict[str, str] | None = None


class ConflictResolveIn(BaseModel):
    resolutions: dict[str, str]


def _save_round(db, user: dict, rnd: dict, patch: dict, resolutions: dict | None) -> dict:
    """Saves a change of the round. When its live tasks asked for something the new settings don't
    include, nothing is saved until the manager decided on each such thing (409 round_task_conflicts
    → RoundConflictsModal sends the same change again with the decisions). Checked against the data
    of this moment, so a conflict that appeared meanwhile is asked about too."""
    with booking_lock.booking_locks([f"round-save:{rnd['id']}"]):
        db = get_admin_client()
        current = _get_round(db, user, rnd["id"])
        after = {**current, **patch}
        try:
            conflicts, data = round_conflicts.new_conflicts(db, current, after)
        except Exception as exc:
            logger.error("round conflict check failed for %s: %s", rnd["id"], exc, exc_info=True)
            raise HTTPException(status_code=503, detail="בדיקת המשימות של הסבב נכשלה — השינוי לא נשמר, נסו שוב")
        if round_conflicts.undecided(conflicts, resolutions):
            raise HTTPException(status_code=409, detail={
                "code": "round_task_conflicts",
                "message": "יש במשימות של הסבב דברים שההגדרות החדשות כבר לא כוללות — השינוי לא נשמר. רעננו את הדף כדי להחליט מה לעשות איתם.",
                "conflicts": round_conflicts.with_names(db, user["org_id"], conflicts),
            })
        saved = db.table("meeting_rounds").update(patch).eq("id", rnd["id"]).eq("org_id", user["org_id"]).execute().data[0]
        if data:
            round_conflicts.apply_decisions(db, saved, data["tasks"], conflicts, resolutions or {}, user["id"], current)
    if data:
        _refresh_round_tasks(db, user["org_id"], rnd["id"])
    return saved


def _refresh_round_tasks(db, org_id: str, round_id: str) -> None:
    """The tasks' cached progress follows the round at once (else the next cron run, 5 minutes)."""
    try:
        tasks = db.table("org_tasks").select("*").eq("round_id", round_id).eq("org_id", org_id).neq("status", "scheduled").execute().data or []
        if tasks:
            task_logic.refresh_task_progress_for_org(db, org_id, tasks)
    except Exception as exc:
        logger.warning("round tasks refresh failed for %s (non-fatal, next cron run): %s", round_id, exc)


def _validate_dates(start: str, end: str) -> None:
    try:
        s, e = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise HTTPException(status_code=422, detail="תאריך לא תקין")
    if s > e:
        raise HTTPException(status_code=422, detail="תאריך הסיום של הסבב מוקדם מתאריך ההתחלה")


def _validate_requirement(req: RequirementIn) -> dict:
    if req.meeting_service_type not in _TYPES:
        raise HTTPException(status_code=422, detail="סוג פגישה לא תקין")
    if req.meeting_service_type == task_logic.BY_SERVICE and req.gefen_current_split not in task_logic.GEFEN_CURRENT_SPLIT_VALUES:
        raise HTTPException(status_code=422, detail="יש לבחור איך לקבוע לבתי ספר גפן+שוטף עם יועצים שונים")
    if not 1 <= req.count_per_school <= MAX_COUNT_PER_SCHOOL:
        raise HTTPException(status_code=422, detail="כמות פגישות לבית ספר לא תקינה")
    if req.stage_scope is not None and req.stage_scope not in _STAGE_SCOPES:
        raise HTTPException(status_code=422, detail="בחירת חטיבה לא תקינה")
    out = req.model_dump()
    if out["meeting_service_type"] != task_logic.BY_SERVICE:
        out["gefen_current_split"] = None
    return out


def _get_round(db, user: dict, round_id: str) -> dict:
    rows = db.table("meeting_rounds").select("*").eq("id", round_id).eq("org_id", user["org_id"]).execute().data
    if not rows:
        raise HTTPException(status_code=404, detail="הסבב לא נמצא")
    return rows[0]


def _clean_visitors(db, org_id: str, visitors: dict[str, list[str]], physical_ids: set[str]) -> dict[str, list[str]]:
    """Only the round's physical schools, only this org's advisors."""
    advisor_ids = list({aid for ids in visitors.values() for aid in ids or []})
    allowed = ({r["id"] for r in db.table("profiles").select("id").eq("org_id", org_id).in_("id", advisor_ids).execute().data or []}
               if advisor_ids else set())
    out = {}
    for sid, ids in visitors.items():
        kept = [aid for aid in dict.fromkeys(ids or []) if aid in allowed]
        if sid in physical_ids and kept:
            out[sid] = kept
    return out


def _clean_exclusions(db, org_id: str, raw: dict | None) -> dict:
    """Valid part types only, this org's advisors only. None = the org's default list."""
    if raw is None:
        rows = db.table("organizations").select("advisor_exclusions").eq("id", org_id).execute().data or []
        raw = (rows[0].get("advisor_exclusions") if rows else None) or {}
    ids = [aid for aid in (raw or {}) if isinstance(aid, str)]
    if not ids:
        return {}
    allowed = {r["id"] for r in db.table("profiles").select("id").eq("org_id", org_id).in_("id", ids).execute().data or []}
    return task_logic.clean_advisor_exclusions(raw, allowed)


def _plan_inputs(org_id: str, rnd: dict, school_ids: list[str]):
    """(schools, meetings by school, year rows, the round's condition) for the plan numbers."""
    schools, meetings, year_map, _goals, _cl = task_logic._fetch_schools_and_meetings(
        org_id, rnd["academic_year"], only_school_ids=school_ids,
    )
    by_school: dict[str, list[dict]] = {}
    for m in meetings:
        by_school.setdefault(m["school_id"], []).append(m)
    return schools, by_school, year_map, meeting_rounds.round_condition(rnd)


def _school_parts(cond: dict, school: dict, year_row: dict | None) -> list[str]:
    cond = {k: v for k, v in cond.items() if k != "school_part_exclusions"}
    expanded, _self = task_logic.expand_for_school_detail(cond, school, year_row)
    return meeting_plan.parts_for_types([c["meeting_service_type"] for c in expanded])


def _build_school_plan(org_id: str, rnd: dict, school_ids: list[str], client: dict | None,
                       previous: dict | None, keep_previous_numbers: bool) -> tuple[dict, list[dict]]:
    """The round's school_plan for its schools (meeting_plan.py), and the schools still missing a
    number. Per school + part: the card's plan for the round's dates, then the manager's answer
    from the table (client) or — for a rebuild with no answers (e.g. new schools, a card refresh) —
    the earlier answer: its offer/defer always, its numbers only when keep_previous_numbers (same
    dates and parts). A part the card has no plan for needs a number typed in by the manager."""
    start, end = date.fromisoformat(rnd["start_date"]), date.fromisoformat(rnd["end_date"])
    schools, _meetings, year_map, cond = _plan_inputs(org_id, rnd, school_ids)
    out: dict = {}
    missing: list[dict] = []
    for school in schools:
        sid = school["id"]
        card = (year_map.get(sid) or {}).get("meeting_plan")
        answers = (client or {}).get(sid) or {}
        before = (previous or {}).get(sid) or {}
        entry: dict = {}
        missing_parts: list[str] = []
        for part in _school_parts(cond, school, year_map.get(sid)):
            ans = answers.get(part)
            prev = before.get(part) if isinstance(before.get(part), dict) else None
            snap = meeting_plan.snapshot_part(card, part, rnd["academic_year"], start, end)
            planned = ans.planned_in if ans is not None else (
                prev.get("planned_in") if prev and (keep_previous_numbers or prev.get("manual")) else None)
            if snap is None:
                if planned is None:
                    missing_parts.append(part)
                    continue
                snap = {"planned_before": 0, "offer": True, "manual": True,
                        "source": meeting_plan.plan_source(card, part)}
            if planned is not None:
                snap["planned_in"] = max(0, min(int(planned), meeting_plan.MAX_PER_ROUND))
            snap["offer"] = ans.offer if ans is not None else (prev.get("offer", True) if prev else True)
            entry[part] = snap
        if entry:
            out[sid] = entry
        if missing_parts:
            missing.append({"school_id": sid, "school_name": school.get("name"), "parts": missing_parts})
    return out, missing


def _round_parts(meeting_service_type: str | None) -> set[str]:
    """The parts a round's meetings can be (by_service: any of them)."""
    if meeting_service_type == task_logic.BY_SERVICE:
        return set(meeting_plan.PART_MEETING_TYPES)
    return set(meeting_plan.MEETING_TYPE_PARTS.get(meeting_service_type or "", []))


def _overlapping_rounds(db, org_id: str, academic_year: str, start: str, end: str,
                        school_ids: list[str], exclude_round_id: str | None,
                        meeting_service_type: str | None = None) -> list[dict]:
    """Active rounds of the year whose dates overlap, that share schools with this one and whose
    meetings can be the same kind (a שוטף round never counts a גפן meeting) — the same meeting
    could then count in both."""
    rows = (
        db.table("meeting_rounds").select("id, name, start_date, end_date, school_ids, excluded_school_ids, requirement")
        .eq("org_id", org_id).eq("academic_year", academic_year).eq("status", "active")
        .lte("start_date", end).gte("end_date", start).execute().data or []
    )
    mine = set(school_ids)
    out = []
    for r in rows:
        if r["id"] == exclude_round_id:
            continue
        if meeting_service_type and not (_round_parts(meeting_service_type)
                                         & _round_parts((r.get("requirement") or {}).get("meeting_service_type"))):
            continue
        shared = sorted(mine & set(meeting_rounds.round_school_ids(r)))
        if shared:
            out.append({"round_id": r["id"], "name": r["name"], "start_date": r["start_date"], "end_date": r["end_date"],
                        "meeting_service_type": (r.get("requirement") or {}).get("meeting_service_type"),
                        "shared_school_ids": shared})
    return out


def _org_school_ids(db, org_id: str, ids: list[str]) -> set[str]:
    if not ids:
        return set()
    rows = db.table("schools").select("id").eq("org_id", org_id).in_("id", ids).execute().data or []
    return {r["id"] for r in rows}


@router.get("/")
def list_rounds(user: Annotated[dict, Depends(get_current_user)], academic_year: str = DEFAULT_ACADEMIC_YEAR):
    _require_manager(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            rounds = (
                db.table("meeting_rounds").select("*").eq("org_id", user["org_id"]).eq("academic_year", academic_year)
                .order("start_date", desc=True).execute().data or []
            )
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_rounds attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("list_rounds failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    try:
        ids = [r["id"] for r in rounds]
        task_rows = (db.table("org_tasks").select("round_id").in_("round_id", ids).execute().data or []) if ids else []
        counts: dict[str, int] = {}
        for t in task_rows:
            counts[t["round_id"]] = counts.get(t["round_id"], 0) + 1
        for r in rounds:
            r["task_count"] = counts.get(r["id"], 0)
    except Exception as exc:
        logger.warning("list_rounds task-count enrichment failed (non-fatal): %s", exc)
    return rounds


@router.post("/")
def create_round(body: RoundCreateIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_manager(user)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="יש לתת שם לסבב")
    _validate_dates(body.start_date, body.end_date)
    requirement = _validate_requirement(body.requirement)
    matched = task_logic.find_matching_schools(
        user["org_id"], body.criteria or {}, body.academic_year, manual_school_ids=body.manual_school_ids,
    )
    school_ids = [m["school_id"] for m in matched]
    if not school_ids:
        raise HTTPException(status_code=422, detail="אין בתי ספר שעונים על הסינון")
    if body.plan_mode not in (None, "plan"):
        raise HTTPException(status_code=422, detail="אופן קביעת הכמות לא תקין")
    db = get_admin_client()
    excluded = [sid for sid in dict.fromkeys(body.excluded_school_ids) if sid in set(school_ids)]
    exclusions = _clean_exclusions(db, user["org_id"], body.advisor_exclusions) or None
    school_plan = None
    if body.plan_mode == "plan":
        rnd_like = {"academic_year": body.academic_year, "start_date": body.start_date, "end_date": body.end_date,
                    "requirement": requirement, "advisor_exclusions": exclusions, "plan_mode": "plan"}
        # Excluded schools get their card numbers too (so returning one to the round just works),
        # but only the round's active schools must have a number before it is saved.
        school_plan, missing = _build_school_plan(user["org_id"], rnd_like, school_ids, body.school_plan, None, False)
        missing = [m for m in missing if m["school_id"] not in set(excluded)]
        if missing:
            raise HTTPException(status_code=422, detail={
                "code": "missing_plan",
                "message": "יש בתי ספר בלי תוכנית פגישות — יש למלא להם מספר פגישות בטבלה",
                "schools": missing,
            })
    row = {
        "org_id": user["org_id"], "academic_year": body.academic_year, "name": name,
        "start_date": body.start_date, "end_date": body.end_date,
        "criteria": None if body.manual_school_ids is not None else (body.criteria or {}),
        "school_ids": school_ids, "requirement": requirement,
        "physical_school_ids": [sid for sid in body.physical_school_ids if sid in set(school_ids)],
        "physical_visitors": _clean_visitors(db, user["org_id"], body.physical_visitors, set(body.physical_school_ids) & set(school_ids)),
        "advisor_exclusions": exclusions,
        "excluded_school_ids": excluded,
        "plan_mode": body.plan_mode, "school_plan": school_plan,
        "cached_total_schools": len(school_ids), "created_by": user["id"],
    }
    return db.table("meeting_rounds").insert(row).execute().data[0]


@router.post("/physical-check")
def physical_check(body: PhysicalCheckIn, user: Annotated[dict, Depends(get_current_user)]):
    """The physical schools of a new round whose meeting is a combined גפן+שוטף one (by card
    service type, or the round's own type) with different גפן and שוטף advisors — the creation
    window asks, per school, which of them goes out to the school."""
    _require_manager(user)
    if body.requirement.meeting_service_type not in (task_logic.BY_SERVICE, "gefen_current"):
        return {"schools": []}
    db = get_admin_client()
    ids = list(_org_school_ids(db, user["org_id"], list(dict.fromkeys(body.school_ids))))
    if not ids:
        return {"schools": []}
    if body.requirement.meeting_service_type == task_logic.BY_SERVICE:
        service = {sid: f.get("service_type") for sid, f in resolve_inherited_year_admin(db, ids, body.academic_year).items()}
        ids = [sid for sid in ids if service.get(sid) == "gefen_current"]
    lists: dict[str, dict[str, list[str]]] = {sid: {"gefen": [], "current": []} for sid in ids}
    for t, table in (("gefen", "school_advisors_gefen"), ("current", "school_advisors_current")):
        for r in (db.table(table).select("school_id, advisor_id").in_("school_id", ids).execute().data or []) if ids else []:
            lists[r["school_id"]][t].append(r["advisor_id"])
    # Advisors who book their own part leave the meeting: a school whose combined meeting is then
    # one-sided (or gone) has nobody to choose between.
    exclusions = _clean_exclusions(db, user["org_id"], body.advisor_exclusions)
    if exclusions:
        for sid, l in lists.items():
            reduced = task_logic.apply_advisor_exclusions(
                {"meeting_service_type": "gefen_current", "advisor_exclusions": exclusions}, l)
            if not reduced or reduced[0]["meeting_service_type"] != "gefen_current":
                l["gefen"], l["current"] = [], []
            else:
                removed = set(reduced[0].get("exclude_advisor_ids") or [])
                l["gefen"] = [a for a in l["gefen"] if a not in removed]
                l["current"] = [a for a in l["current"] if a not in removed]
    conflicts = [sid for sid, l in lists.items() if l["gefen"] and l["current"] and set(l["gefen"]) != set(l["current"])]
    if not conflicts:
        return {"schools": []}
    advisor_ids = list({a for sid in conflicts for t in ("gefen", "current") for a in lists[sid][t]})
    names = {p["id"]: p.get("full_name") or p.get("email") or ""
             for p in db.table("profiles").select("id, full_name, email").in_("id", advisor_ids).execute().data or []}
    schools = {r["id"]: r for r in db.table("schools").select("id, name, symbol, authority, city").in_("id", conflicts).execute().data or []}
    return {"schools": sorted(
        ({"school_id": sid, "school_name": schools.get(sid, {}).get("name"), "city": schools.get(sid, {}).get("city"),
          "symbol": schools.get(sid, {}).get("symbol"), "authority": schools.get(sid, {}).get("authority"),
          "gefen": [{"id": a, "name": names.get(a, "")} for a in lists[sid]["gefen"]],
          "current": [{"id": a, "name": names.get(a, "")} for a in lists[sid]["current"]]}
         for sid in conflicts),
        key=lambda x: x["school_name"] or "",
    )}


@router.post("/plan-preview")
def plan_preview(body: PlanPreviewIn, user: Annotated[dict, Depends(get_current_user)]):
    """The "מי צריך כמה" table of a round "לפי תוכנית": per school and part, what its card plan
    puts before and inside the round, what it already had before it, what's missing from before,
    its allocation and in-person months — plus active rounds that overlap. Nothing is saved."""
    _require_manager(user)
    _validate_dates(body.start_date, body.end_date)
    requirement = _validate_requirement(body.requirement)
    db = get_admin_client()
    existing = None
    if body.round_id:
        existing = _get_round(db, user, body.round_id)
    matched = task_logic.find_matching_schools(
        user["org_id"], body.criteria or {}, body.academic_year, manual_school_ids=body.manual_school_ids,
    )
    school_ids = [m["school_id"] for m in matched]
    exclusions = _clean_exclusions(db, user["org_id"], body.advisor_exclusions) or None
    rnd_like = {"academic_year": body.academic_year, "start_date": body.start_date, "end_date": body.end_date,
                "requirement": requirement, "advisor_exclusions": exclusions, "plan_mode": "plan"}
    start, end = date.fromisoformat(body.start_date), date.fromisoformat(body.end_date)
    same_dates = bool(existing) and existing["start_date"] == body.start_date and existing["end_date"] == body.end_date
    saved = (existing or {}).get("school_plan") or {}
    schools, meetings_by_school, year_map, cond = _plan_inputs(user["org_id"], rnd_like, school_ids)
    rows = []
    for school in schools:
        sid = school["id"]
        year_row = year_map.get(sid) or {}
        card = year_row.get("meeting_plan")
        parts = {}
        for part in _school_parts(cond, school, year_row):
            held = meeting_plan.meetings_before(meetings_by_school.get(sid, []), part, body.academic_year, start)
            snap = meeting_plan.snapshot_part(card, part, body.academic_year, start, end)
            prev = (saved.get(sid) or {}).get(part)
            entry = dict(snap or {"planned_before": 0, "planned_in": None, "offer": True, "manual": True})
            if isinstance(prev, dict):
                entry["offer"] = prev.get("offer", True)
                if same_dates or prev.get("manual"):
                    entry["planned_in"] = prev.get("planned_in")
            need = meeting_plan.part_need({**entry, "planned_in": entry.get("planned_in") or 0}, held)
            parts[part] = {
                "has_card_plan": snap is not None,
                "card_planned_in": (snap or {}).get("planned_in"),
                "planned_before": entry.get("planned_before") or 0, "planned_in": entry.get("planned_in"),
                "offer": entry.get("offer", True), "held_before": held,
                "carried": need["carried"], "ahead": need["ahead"],
                "allocation": year_row.get(f"meeting_allocation_{part}") if part in meeting_plan.PLAN_TYPES else None,
                "physical_months": meeting_plan.physical_in(card, part, body.academic_year, start, end),
            }
        rows.append({"school_id": sid, "school_name": school.get("name"), "city": school.get("city"),
                     "symbol": school.get("symbol"), "authority": school.get("authority"),
                     "card_service_type": year_row.get("service_type"), "parts": parts})
    rows.sort(key=lambda r: r["school_name"] or "")
    overlaps = []
    try:
        overlaps = _overlapping_rounds(db, user["org_id"], body.academic_year, body.start_date, body.end_date,
                                       school_ids, body.round_id, requirement["meeting_service_type"])
    except Exception as exc:
        logger.warning("plan_preview overlap check failed (non-fatal): %s", exc)
    return {"schools": rows, "overlaps": overlaps}


@router.post("/{round_id}/plan-refresh")
def refresh_round_plan(round_id: str, body: PlanRefreshIn, user: Annotated[dict, Depends(get_current_user)]):
    """"התוכנית בכרטיס השתנתה" → take these schools' numbers from their cards again (each one's
    offer/defer answer is kept; a number typed in for a part with no plan stays until the card has one)."""
    _require_manager(user)
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    if rnd.get("plan_mode") != "plan":
        raise HTTPException(status_code=422, detail="הסבב אינו לפי תוכנית פגישות")
    ids = [sid for sid in dict.fromkeys(body.school_ids) if sid in set(rnd.get("school_ids") or [])]
    if not ids:
        return rnd
    previous = rnd.get("school_plan") or {}
    # Manual numbers are dropped for parts whose card now has a plan (that's the change being taken).
    fresh, _missing = _build_school_plan(user["org_id"], rnd, ids, None, previous, False)
    school_plan = {**previous}
    for sid in ids:
        if sid in fresh:
            school_plan[sid] = fresh[sid]
        else:
            school_plan.pop(sid, None)
    return db.table("meeting_rounds").update({
        "school_plan": school_plan, "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", round_id).execute().data[0]


@router.get("/membership-alerts")
def get_membership_alerts(user: Annotated[dict, Depends(get_current_user)]):
    """The caller's open alerts on schools that left a round by themselves (polled by the Sidebar,
    which pops them up): [{notification_id, round_id, round_name, items}]. By what is still undecided,
    not by what was read — "mark all as read" never buries a decision. Never raises."""
    if user["role"] not in ("owner", "manager"):
        return []
    try:
        db = get_admin_client()
        rows = (
            db.table("notifications").select("id, ref_id, data").eq("recipient_id", user["id"])
            .eq("type", round_membership.NOTIFICATION_TYPE)
            .gte("created_at", (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()).execute().data or []
        )
        if not rows:
            return []
        rounds = {r["id"]: r for r in db.table("meeting_rounds").select("id, name, auto_removed").eq("org_id", user["org_id"]).eq("status", "active")
                  .in_("id", list({r["ref_id"] for r in rows if r.get("ref_id")})).execute().data or []}
        out = []
        for r in rows:
            rnd = rounds.get(r["ref_id"])
            ids = set((r.get("data") or {}).get("school_ids") or [])
            items = [u for u in round_membership.undecided(rnd or {}) if u["school_id"] in ids]
            if items:
                out.append({"notification_id": r["id"], "round_id": rnd["id"], "round_name": rnd["name"], "items": items})
        return out
    except Exception as exc:
        logger.warning("get_membership_alerts failed (non-fatal): %s", exc)
        return []


class MembershipDecisionIn(BaseModel):
    school_ids: list[str]
    keep: bool  # True = back in the round as they were; False = they stay out


@router.post("/{round_id}/membership-decision")
def decide_membership(round_id: str, body: MembershipDecisionIn, user: Annotated[dict, Depends(get_current_user)]):
    """The manager's answer about schools that left the round because their details changed."""
    _require_manager(user)
    db = get_admin_client()
    _get_round(db, user, round_id)
    with booking_lock.booking_locks([f"round-save:{round_id}"]):
        db = get_admin_client()
        saved = round_membership.decide(db, _get_round(db, user, round_id), body.school_ids, body.keep, user["id"])
    if body.keep:
        _refresh_round_tasks(db, user["org_id"], round_id)
    return {"auto_removed": saved.get("auto_removed") or {}}


@router.get("/{round_id}")
def get_round(round_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """The round's dashboard: every school's status, the totals, and the round's tasks."""
    _require_manager(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            rnd = _get_round(db, user, round_id)
            result = meeting_rounds.compute_round(db, rnd)
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_round attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_round failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    try:
        patch = meeting_rounds.cache_patch(rnd, result)
        if patch:
            db.table("meeting_rounds").update(patch).eq("id", round_id).execute()
            rnd.update(patch)
    except Exception as exc:
        logger.warning("get_round cache write failed (non-fatal): %s", exc)
    advisor_names: dict[str, str] = {}
    try:
        ids = list({aid for s in result["schools"] for aid in s["advisor_ids"]}
                   | {aid for s in result["schools"] for o in s.get("part_options") or [] for aid in o["advisor_ids"]}
                   | set(rnd.get("advisor_exclusions") or {}))
        if ids:
            rows = db.table("profiles").select("id, full_name, email").in_("id", ids).execute().data or []
            advisor_names = {p["id"]: p.get("full_name") or p.get("email") or "" for p in rows}
    except Exception as exc:
        logger.warning("get_round advisor-name enrichment failed (non-fatal): %s", exc)
    try:
        if result["tasks"]:
            full = (
                db.table("org_tasks").select("id, name, status, created_at, cached_progress_pct, cached_total_schools, cached_actions_completed, cached_actions_needed, advisor_exclusions")
                .in_("id", [t["id"] for t in result["tasks"]]).execute().data or []
            )
            # A live task that still asks for a part the round leaves to its advisor (made before the
            # list existed, or the round's list grew since) — the dashboard offers "עדכן לפי הסבב",
            # which adds the round's list to the task's. A task excluding MORE than the round is a
            # deliberate choice in the wizard and is not flagged.
            for t in full:
                t["missing_round_exclusions"] = (t.get("status") in ("active", "scheduled")
                                                 and round_conflicts.missing_exclusions(rnd, t.get("advisor_exclusions")))
            result["tasks"] = sorted(full, key=lambda t: t.get("created_at") or "", reverse=True)
    except Exception as exc:
        logger.warning("get_round task enrichment failed (non-fatal): %s", exc)
    return {"round": rnd, **result, "advisor_names": advisor_names}


@router.patch("/{round_id}")
def update_round(round_id: str, body: RoundPatchIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_manager(user)
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    patch: dict = {}
    if body.name is not None:
        if not body.name.strip():
            raise HTTPException(status_code=422, detail="יש לתת שם לסבב")
        patch["name"] = body.name.strip()
    start, end = body.start_date or rnd["start_date"], body.end_date or rnd["end_date"]
    if body.start_date is not None or body.end_date is not None:
        _validate_dates(start, end)
        patch["start_date"], patch["end_date"] = start, end
    if body.status is not None:
        if body.status not in ("active", "closed"):
            raise HTTPException(status_code=422, detail="סטטוס לא תקין")
        patch["status"] = body.status
    if body.requirement is not None:
        patch["requirement"] = _validate_requirement(body.requirement)
    members = set(rnd.get("school_ids") or [])
    if body.criteria is not None or body.manual_school_ids is not None:
        matched = task_logic.find_matching_schools(
            user["org_id"], body.criteria or {}, rnd["academic_year"], manual_school_ids=body.manual_school_ids,
        )
        if not matched:
            raise HTTPException(status_code=422, detail="אין בתי ספר שעונים על הסינון")
        school_ids = [m["school_id"] for m in matched]
        members = set(school_ids)
        patch["school_ids"] = school_ids
        patch["auto_removed"] = round_membership.entries_after_manual_change(rnd, school_ids, rebuilt=True)
        patch["criteria"] = None if body.manual_school_ids is not None else (body.criteria or {})
        # Kept only for schools still in the round.
        patch["excluded_school_ids"] = [sid for sid in rnd.get("excluded_school_ids") or [] if sid in members]
        patch["physical_school_ids"] = [sid for sid in rnd.get("physical_school_ids") or [] if sid in members]
        patch["physical_visitors"] = {sid: v for sid, v in (rnd.get("physical_visitors") or {}).items() if sid in members}
        patch["part_exclusions"] = {sid: v for sid, v in (rnd.get("part_exclusions") or {}).items() if sid in members} or None
    if body.physical_school_ids is not None:
        patch["physical_school_ids"] = [sid for sid in dict.fromkeys(body.physical_school_ids) if sid in members]
    if body.excluded_school_ids is not None:
        patch["excluded_school_ids"] = [sid for sid in dict.fromkeys(body.excluded_school_ids) if sid in members]
    if body.physical_visitors is not None:
        physical = set(patch.get("physical_school_ids", rnd.get("physical_school_ids") or []))
        patch["physical_visitors"] = _clean_visitors(db, user["org_id"], body.physical_visitors, physical)
    elif body.physical_school_ids is not None:
        physical = set(patch["physical_school_ids"])
        patch["physical_visitors"] = {sid: v for sid, v in (rnd.get("physical_visitors") or {}).items() if sid in physical}
    if body.advisor_exclusions is not None:
        patch["advisor_exclusions"] = _clean_exclusions(db, user["org_id"], body.advisor_exclusions) or None
    if body.field_exempt_advisor_ids is not None:
        ids = list(dict.fromkeys(body.field_exempt_advisor_ids))
        allowed = {r["id"] for r in db.table("profiles").select("id").eq("org_id", user["org_id"]).in_("id", ids).execute().data or []} if ids else set()
        patch["field_exempt_advisor_ids"] = [aid for aid in ids if aid in allowed]
    if rnd.get("plan_mode") == "plan":
        merged = {**rnd, **patch}
        dates_same = merged["start_date"] == rnd["start_date"] and merged["end_date"] == rnd["end_date"]
        reshaped = ("requirement" in patch or "advisor_exclusions" in patch or "school_ids" in patch
                    or not dates_same)
        if body.school_plan is not None or reshaped:
            plan, _missing = _build_school_plan(
                user["org_id"], merged, merged.get("school_ids") or [], body.school_plan,
                rnd.get("school_plan") or {}, dates_same and "requirement" not in patch,
            )
            # Schools still without numbers show as "חסרה תוכנית" on the dashboard.
            patch["school_plan"] = plan
    if not patch:
        return rnd
    patch["updated_at"] = datetime.now(timezone.utc).isoformat()
    return _save_round(db, user, rnd, patch, body.conflict_resolutions)


@router.patch("/{round_id}/part-exclusions/{school_id}")
def set_round_part_exclusions(
    round_id: str, school_id: str, body: PartExclusionsIn, user: Annotated[dict, Depends(get_current_user)],
):
    """"פגישה לא נדרשת בסבב" — which parts of its card's meetings the round doesn't need from one
    school (task_logic.apply_part_exclusions). Applies at once to every task of the round: their
    meeting conditions are restamped (school_part_exclusions — progress, sends, reminders and the
    pre-check follow it), and requests their links still offer the school for those parts, not
    booked yet, are removed (_tasks_router._drop_self_scheduled_ranges). Booked meetings stay."""
    _require_manager(user)
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    if school_id not in set(rnd.get("school_ids") or []):
        raise HTTPException(status_code=404, detail="בית הספר אינו בסבב")
    parts = task_logic.clean_part_exclusions(body.parts)
    exclusions = dict(rnd.get("part_exclusions") or {})
    if parts:
        exclusions[school_id] = parts
    else:
        exclusions.pop(school_id, None)
    saved = _save_round(db, user, rnd, {
        "part_exclusions": exclusions or None, "updated_at": datetime.now(timezone.utc).isoformat(),
    }, body.conflict_resolutions)

    removed = 0
    tasks = db.table("org_tasks").select("*").eq("round_id", round_id).eq("org_id", user["org_id"]).execute().data or []
    for task in tasks:
        criteria = copy.deepcopy(task.get("success_criteria") or {})
        changed = False
        for g in criteria.get("groups") or []:
            for c in g.get("conditions") or []:
                if c.get("type") != "meeting":
                    continue
                # A part kept in this task as an exception is still asked by it.
                kept = {sid: set(ex.get("parts") or []) for sid, ex in (task.get("round_exceptions") or {}).items()}
                stamped = {sid: left for sid, ps in exclusions.items() if (left := [p for p in ps if p not in kept.get(sid, ())])}
                if stamped:
                    c["school_part_exclusions"] = stamped
                else:
                    c.pop("school_part_exclusions", None)
                changed = True
        if not changed:
            continue
        db.table("org_tasks").update({"success_criteria": criteria}).eq("id", task["id"]).execute()
        dropped_parts = [p for p in parts if p not in ((task.get("round_exceptions") or {}).get(school_id) or {}).get("parts", [])]
        if dropped_parts:
            removed += _tasks_router._drop_self_scheduled_ranges(db, task["id"], {}, {school_id: dropped_parts}, school_id)
        try:
            task_logic.recompute_task_status_and_cache(db, user["org_id"], {**task, "success_criteria": criteria})
        except Exception as exc:
            logger.warning("set_round_part_exclusions progress refresh failed (non-fatal, next cron run): %s", exc)
    return {"part_exclusions": saved.get("part_exclusions") or {}, "removed_requests": removed}


@router.delete("/{round_id}")
def delete_round(round_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Deletes the folder only: its tasks stay, just no longer in a round (FK ON DELETE SET NULL)."""
    _require_manager(user)
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    # Schools that left the round must not come back to its tasks (reminders, open links) with it gone.
    tasks = (db.table("org_tasks").select("id, matched_school_ids, round_exceptions").eq("round_id", round_id)
             .eq("org_id", user["org_id"]).execute().data or [])
    ctx = {"round": rnd, "members": set(meeting_rounds.round_school_ids(rnd))}
    for t in tasks:
        gone = [sid for sid in t.get("matched_school_ids") or [] if meeting_rounds.is_out_of_round(ctx, t, sid)]
        if not gone:
            continue
        db.table("org_tasks").update({"matched_school_ids": [sid for sid in t["matched_school_ids"] if sid not in set(gone)]}).eq("id", t["id"]).execute()
        db.table("meeting_booking_tokens").update({"closed_message": _tasks_router.NOT_NEEDED_LINK_CLOSED_MESSAGE}) \
            .eq("task_id", t["id"]).in_("school_id", gone).is_("closed_message", "null").execute()
    db.table("notifications").update({"read_at": datetime.now(timezone.utc).isoformat()}) \
        .eq("type", round_membership.NOTIFICATION_TYPE).eq("ref_id", round_id).is_("read_at", "null").execute()
    db.table("meeting_rounds").delete().eq("id", round_id).eq("org_id", user["org_id"]).execute()
    return {"ok": True}


@router.post("/{round_id}/audience-preview")
def preview_round_audience(round_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Who the round's filter matches today vs the round's list — nothing changes until applied."""
    _require_manager(user)
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    if rnd.get("criteria") is None:
        return {"added": [], "removed": [], "manual": True}
    matched = task_logic.find_matching_schools(user["org_id"], rnd["criteria"], rnd["academic_year"])
    current = set(rnd.get("school_ids") or [])
    now_ids = {m["school_id"] for m in matched}
    names = {m["school_id"]: m["school_name"] for m in matched}
    # A school put back although it doesn't answer the filter was already decided.
    removed_ids = [sid for sid in current - round_membership.kept_ids(rnd) if sid not in now_ids]
    if removed_ids:
        for s in db.table("schools").select("id, name").in_("id", removed_ids).execute().data or []:
            names[s["id"]] = s["name"]
    return {
        "added": [{"school_id": sid, "school_name": names.get(sid)} for sid in now_ids - current],
        "removed": [{"school_id": sid, "school_name": names.get(sid)} for sid in removed_ids],
        "manual": False,
    }


@router.post("/{round_id}/audience-apply")
def apply_round_audience(round_id: str, body: AudienceApplyIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_manager(user)
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    allowed = _org_school_ids(db, user["org_id"], body.add_ids)
    remove = set(body.remove_ids)
    school_ids = [sid for sid in (rnd.get("school_ids") or []) if sid not in remove]
    school_ids += [sid for sid in body.add_ids if sid in allowed and sid not in school_ids]
    patch = {
        "school_ids": school_ids,
        "auto_removed": round_membership.entries_after_manual_change(rnd, school_ids, rebuilt=False),
        "physical_school_ids": [sid for sid in (rnd.get("physical_school_ids") or []) if sid in set(school_ids)],
        "excluded_school_ids": [sid for sid in (rnd.get("excluded_school_ids") or []) if sid in set(school_ids)],
        "physical_visitors": {sid: v for sid, v in (rnd.get("physical_visitors") or {}).items() if sid in set(school_ids)},
        "part_exclusions": {sid: v for sid, v in (rnd.get("part_exclusions") or {}).items() if sid in set(school_ids)} or None,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if rnd.get("plan_mode") == "plan":
        # Added schools get their card's numbers (a school with no plan shows "חסרה תוכנית");
        # removed ones lose theirs.
        previous = {sid: v for sid, v in (rnd.get("school_plan") or {}).items() if sid in set(school_ids)}
        added = [sid for sid in school_ids if sid not in previous]
        fresh, _missing = _build_school_plan(user["org_id"], rnd, added, None, None, False) if added else ({}, [])
        patch["school_plan"] = {**previous, **fresh}
    return _save_round(db, user, rnd, patch, body.conflict_resolutions)


@router.get("/{round_id}/conflicts")
def get_round_conflicts(round_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """What the round's live tasks ask beyond the round and nobody decided on yet, and what was
    kept as an exception (the dashboard's "בעיות" bar). Non-critical: empty on failure."""
    _require_manager(user)
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    try:
        data = round_conflicts.load_task_data(db, rnd)
        conflicts = round_conflicts.with_names(db, user["org_id"], round_conflicts.unresolved(rnd, data))
        exceptions = round_conflicts.exception_list(data["tasks"], set(meeting_rounds.round_school_ids(rnd)))
        for e in exceptions:
            school = data["schools"].get(e["school_id"]) or {}
            e["school_name"], e["symbol"] = school.get("name"), school.get("symbol")
        return {"conflicts": conflicts, "exceptions": exceptions}
    except Exception as exc:
        logger.warning("get_round_conflicts failed for %s (non-fatal): %s", round_id, exc)
        return {"conflicts": [], "exceptions": []}


@router.post("/{round_id}/conflicts/resolve")
def resolve_round_conflicts(round_id: str, body: ConflictResolveIn, user: Annotated[dict, Depends(get_current_user)]):
    """Records the manager's decisions on existing conflicts; ones no longer there are ignored."""
    _require_manager(user)
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    if set(body.resolutions.values()) - set(round_conflicts.DECISIONS):
        raise HTTPException(status_code=422, detail="החלטה לא תקינה")
    with booking_lock.booking_locks([f"round-save:{round_id}"]):
        db = get_admin_client()
        data = round_conflicts.load_task_data(db, rnd)
        decided = [c for c in round_conflicts.unresolved(rnd, data) if c["id"] in body.resolutions]
        round_conflicts.apply_decisions(db, rnd, data["tasks"], decided, body.resolutions, user["id"])
    _refresh_round_tasks(db, user["org_id"], round_id)
    return {"resolved": len(decided)}


class ExceptionRemoveIn(BaseModel):
    task_id: str
    school_id: str | None = None  # None = an exception of the whole task


@router.post("/{round_id}/exceptions/remove")
def remove_round_exception(round_id: str, body: ExceptionRemoveIn, user: Annotated[dict, Depends(get_current_user)]):
    """Ends an exception: the task follows the round again for that school (or altogether)."""
    _require_manager(user)
    db = get_admin_client()
    _get_round(db, user, round_id)
    with booking_lock.booking_locks([f"round-save:{round_id}"]):
        db = get_admin_client()
        rows = db.table("org_tasks").select("id, round_exceptions").eq("id", body.task_id).eq("round_id", round_id).eq("org_id", user["org_id"]).execute().data or []
        if not rows:
            raise HTTPException(status_code=404, detail="המשימה לא נמצאה בסבב")
        exceptions = dict(rows[0].get("round_exceptions") or {})
        exceptions.pop(body.school_id or "*", None)
        db.table("org_tasks").update({"round_exceptions": exceptions or None}).eq("id", body.task_id).execute()
    _refresh_round_tasks(db, user["org_id"], round_id)
    return {"ok": True}


# ---------------------------------------------------------------------------
# ימי שטח — the days an advisor is out visiting schools. A physical meeting of a round's task is
# offered only on its advisor's field days, and on those days the advisor is never offered for a
# remote meeting on any link (meeting_booking_router._field_day_blocks). Stored per advisor, not
# per round, so they hold everywhere; round_id only records where a day was set.
# ---------------------------------------------------------------------------

# Rough planning numbers for the capacity hint (not a rule): an in-person day fits about this
# much meeting time once travel between schools is counted.
FIELD_DAY_MEETING_MINUTES = 360
_DURATION_FIELDS = {"gefen": ["meeting_duration_gefen"], "takuma": ["meeting_duration_gefen"],
                    "current": ["meeting_duration_current"], "district": ["meeting_duration_district"],
                    "gefen_current": ["meeting_duration_gefen", "meeting_duration_current"]}


class FieldDaysIn(BaseModel):
    advisor_id: str
    days: list[str]


@router.get("/{round_id}/field-days")
def get_round_field_days(round_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Per advisor with physical schools in the round: those schools, the meeting time they need,
    a suggested number of field days, and the field days already set (inside the round's dates)."""
    _require_manager(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            rnd = _get_round(db, user, round_id)
            result = meeting_rounds.compute_round(db, rnd)
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_round_field_days attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_round_field_days failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    # A school whose advisors book every meeting themselves needs no field day from the round.
    physical = [s for s in result["schools"] if s["physical"] and s["status"] != "self_scheduled"]
    durations: dict[str, dict] = {}
    try:
        ids = [s["school_id"] for s in physical]
        if ids:
            rows = (
                db.table("school_year_admin_data").select("school_id, meeting_duration_gefen, meeting_duration_current, meeting_duration_district")
                .eq("academic_year", rnd["academic_year"]).in_("school_id", ids).execute().data or []
            )
            durations = {r["school_id"]: r for r in rows}
    except Exception as exc:
        logger.warning("get_round_field_days duration enrichment failed (non-fatal): %s", exc)

    visitors = rnd.get("physical_visitors") or {}
    advisors: dict[str, dict] = {}
    for s in physical:
        row = durations.get(s["school_id"], {})
        minutes = sum(row.get(f) or 60 for t in s["required_types"] for f in _DURATION_FIELDS.get(t, [])) or 60
        minutes *= max(1, (rnd.get("requirement") or {}).get("count_per_school") or 1)
        # Only the advisors who actually go to this school (when the round recorded who does).
        visiting = [aid for aid in s["advisor_ids"] if aid in visitors[s["school_id"]]] if s["school_id"] in visitors else s["advisor_ids"]
        for aid in visiting or ["__none__"]:
            a = advisors.setdefault(aid, {"advisor_id": aid, "schools": [], "minutes": 0, "days": []})
            a["schools"].append({"school_id": s["school_id"], "school_name": s["school_name"], "city": s.get("city"), "status": s["status"]})
            if s["status"] not in ("done", "booked"):
                a["minutes"] += minutes
    real_ids = [aid for aid in advisors if aid != "__none__"]
    if real_ids:
        days = (
            db.table("advisor_field_days").select("id, advisor_id, day, round_id").eq("org_id", user["org_id"])
            .in_("advisor_id", real_ids).gte("day", rnd["start_date"]).lte("day", rnd["end_date"])
            .order("day").execute().data or []
        )
        for d in days:
            advisors[d["advisor_id"]]["days"].append({"id": d["id"], "day": d["day"]})
        names = {p["id"]: p.get("full_name") or p.get("email") or ""
                 for p in db.table("profiles").select("id, full_name, email").in_("id", real_ids).execute().data or []}
    else:
        names = {}
    exempt = set(rnd.get("field_exempt_advisor_ids") or [])
    out = []
    for a in advisors.values():
        a["name"] = names.get(a["advisor_id"], "")
        a["exempt"] = a["advisor_id"] in exempt
        a["suggested_days"] = -(-a["minutes"] // FIELD_DAY_MEETING_MINUTES) if a["minutes"] else 0
        out.append(a)
    out.sort(key=lambda a: (a["advisor_id"] == "__none__", a["exempt"], -(a["suggested_days"] - len(a["days"]))))
    return {"advisors": out, "start_date": rnd["start_date"], "end_date": rnd["end_date"],
            "field_day_meeting_minutes": FIELD_DAY_MEETING_MINUTES}


@router.post("/{round_id}/field-days")
def add_round_field_days(round_id: str, body: FieldDaysIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_manager(user)
    db = get_admin_client()
    _get_round(db, user, round_id)
    if not db.table("profiles").select("id").eq("id", body.advisor_id).eq("org_id", user["org_id"]).execute().data:
        raise HTTPException(status_code=404, detail="היועץ לא נמצא")
    days = []
    for d in dict.fromkeys(body.days):
        try:
            days.append(date.fromisoformat(d).isoformat())
        except ValueError:
            raise HTTPException(status_code=422, detail="תאריך לא תקין")
    if not days:
        return []
    rows = [{"org_id": user["org_id"], "advisor_id": body.advisor_id, "day": d, "round_id": round_id, "created_by": user["id"]} for d in days]
    # An existing day of the same advisor stays as it is (the meaning is the same).
    return db.table("advisor_field_days").upsert(rows, on_conflict="advisor_id,day", ignore_duplicates=True).execute().data or []


@router.delete("/{round_id}/field-days/{field_day_id}")
def delete_round_field_day(round_id: str, field_day_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_manager(user)
    db = get_admin_client()
    _get_round(db, user, round_id)
    db.table("advisor_field_days").delete().eq("id", field_day_id).eq("org_id", user["org_id"]).execute()
    return {"ok": True}
