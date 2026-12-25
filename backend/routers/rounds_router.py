""""סבבי פגישות" — a folder with a goal for meeting tasks (see backend/meeting_rounds.py).
Owner/manager only, like the tasks area; every endpoint checks the round belongs to the caller's
org. Tasks join a round through org_tasks.round_id (set in tasks_router.create_task)."""
import copy
import re
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Literal, Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import booking_lock
import meeting_plan
import field_day_plan
import field_day_links
import meeting_rounds
import meeting_rules
import round_conflicts
import round_membership
import task_logic
import work_hours
from academic_years import DEFAULT_ACADEMIC_YEAR, get_academic_year_date_range, resolve_inherited_year_admin
from auth import get_current_user
from routers import tasks_router as _tasks_router
import admin_access
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

_STAGE_SCOPES = {"tichon", "chativa", "both", "separate"}
_TYPES = set(task_logic.MEETING_SERVICE_TYPE_OPTIONS) | {task_logic.BY_SERVICE}
MAX_COUNT_PER_SCHOOL = 10


def _require_tasks_view(user: dict) -> None:
    """ניהול → משימות (school tasks, rounds, advisors' tasks): owner/manager, or an advisor granted
    the tab in "הרשאות ניהול" (admin_access)."""
    admin_access.require_admin_access(get_admin_client(), user, "admin_tab_tasks")


def _require_tasks_manage(user: dict) -> None:
    """Creating / sending / editing / deleting there: also "יצירה ושליחה של משימות וסבבים"."""
    admin_access.require_admin_access(get_admin_client(), user, "admin_tasks_manage")


class RequirementIn(BaseModel):
    meeting_service_type: str
    gefen_current_split: str | None = None
    count_per_school: int = 1
    stage_scope: str | None = None
    # "התאמה אישית" — {school_id: scope}: six-year schools whose choice differs from stage_scope
    # (read through task_logic.effective_stage_scope, like a task condition's).
    stage_scope_by_school: dict[str, str] | None = None
    # גפן+שוטף whose גפן and שוטף advisors are the same people: combined (one meeting — also when
    # missing, as before) | separate; and {school_id: combined|separate} exceptions for any גפן+שוטף
    # school ("התאמה אישית") — task_logic.expand_meeting_condition.
    gefen_current_same_split: str | None = None
    gefen_current_split_by_school: dict[str, str] | None = None


class PlanPartIn(BaseModel):
    """The manager's answer for one school + part in the "מי צריך כמה" table. planned_in = the
    meetings asked inside the round (None = what the card's plan says; required when the card has
    no plan for the part); months = the same per month of the round ({"MM": n}; wins over
    planned_in, which is then their sum); offer = ask now the meetings missing from before the round."""
    planned_in: int | None = None
    months: dict[str, int] | None = None
    # The months ("MM") whose meetings are held in person (🏫); None = the round marks whole schools.
    physical: list[str] | None = None
    # How many of each 🏫 month's meetings are in person ({"MM": k}); a 🏫 month without one = all.
    physical_counts: dict[str, int] | None = None
    # The field days each in-person month's meeting may be booked on ({"MM": ["YYYY-MM-DD"]}).
    field_days: dict[str, list[str]] | None = None
    # The dates offered to the meeting on the "ימי שטח" board (its row's dates, by city etc.) — the
    # supply field_days is picked from. Board display only; booking reads field_days alone.
    field_day_offer: dict[str, list[str]] | None = None
    # Hours of those days ({"MM": {"YYYY-MM-DD": ["HH:MM", "HH:MM"]}}): the row's on the board, and
    # the school's own (inside the row's). A school books only inside them (meeting_rounds.assigned_field_day_hours).
    field_day_offer_hours: dict[str, dict[str, list[str]]] | None = None
    field_day_hours: dict[str, dict[str, list[str]]] | None = None
    # "להחיל" of "מה אם" (meeting_rounds.plan_advisors / plan_length) — this round only.
    advisor_swap: dict[str, str] | None = None
    lengths: dict[str, int] | None = None
    offer: bool = False


_CAPACITY_KEY = re.compile(r"[0-9a-f-]{36}\|\d{2}\|(remote|physical)")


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
    # Schools added by hand although they don't answer the filter (criteria).
    manual_add_ids: list[str] = []
    draft_id: str | None = None  # the draft it was prepared in — deleted once the round exists
    # {"rule": ..., "override": bool} — what counts as a meeting in this round (meeting_rules);
    # None = the org's rule as it is now.
    meeting_rules: dict | None = None
    # {meeting_id: bool} - the manager's answers about meetings whose length is unclear.
    counted_meetings: dict[str, bool] = {}
    # "היצע מול ביקוש" shortages the manager accepted ("ידוע לי") — "advisor|MM|remote|physical":
    # the daily check (round_capacity_daily) doesn't alert about them again the next morning.
    capacity_acked_short: list[str] = []
    # "הוסף בכל זאת" — {school_id: {part: {advisor_ids, length}}}: a meeting type the card doesn't
    # have, asked in this round only (task_logic.apply_part_additions).
    part_additions: dict | None = None
    # "יותר מיועץ מלווה אחד מאותו סוג" — {school_id: {choice key: [advisor ids]}}, asked in the
    # "יועצים" step (POST /rounds/advisor-choice-preview); the round's tasks read it (tasks_router).
    advisor_choices: dict | None = None


class PlanPreviewIn(BaseModel):
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    start_date: str
    end_date: str
    criteria: dict | None = None
    manual_school_ids: list[str] | None = None
    only_school_ids: list[str] | None = None  # just these rows (after an answer about one school)
    requirement: RequirementIn
    advisor_exclusions: dict | None = None
    round_id: str | None = None  # editing a round: its own answers are shown, and it isn't an overlap
    meeting_rules: dict | None = None
    counted_meetings: dict[str, bool] = {}
    part_additions: dict | None = None  # "הוסף בכל זאת"


class MeetingDecisionIn(BaseModel):
    meeting_id: str
    counts: bool | None = None  # None = back to what the rule says


class PlanRefreshIn(BaseModel):
    school_ids: list[str]
    conflict_resolutions: dict[str, str] | None = None


class PhysicalCheckIn(BaseModel):
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    school_ids: list[str]
    requirement: RequirementIn
    advisor_exclusions: dict = {}
    part_additions: dict | None = None  # "הוסף בכל זאת"
    # {school_id: {choice key: [advisor ids]}} — "which of the card's advisors" (meeting_rounds.
    # chosen_part_advisors): field days, capacity and in person/remote count only the chosen ones.
    advisor_choices: dict | None = None


class PhysicalPreviewIn(PhysicalCheckIn):
    start_date: str
    end_date: str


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
    manual_add_ids: list[str] = []
    physical_visitors: dict[str, list[str]] | None = None
    advisor_exclusions: dict | None = None
    # A round "לפי תוכנית": the manager's answers from the "מי צריך כמה" table (replaces them).
    school_plan: dict[str, dict[str, PlanPartIn]] | None = None
    # {conflict id: "align"} — the manager's approval in the "בעיות" window (_save_round).
    conflict_resolutions: dict[str, str] | None = None
    meeting_rules: dict | None = None
    part_additions: dict | None = None  # "הוסף בכל זאת" — replaces the round's map when sent
    # "יותר מיועץ מלווה אחד מאותו סוג" answers of the "יועצים" step — merged into the round's map.
    advisor_choices: dict | None = None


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
            round_conflicts.apply_decisions(db, saved, data["tasks"], conflicts, resolutions or {}, user["id"], current, data["schools"])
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


def _validate_requirement(req: RequirementIn, db=None, org_id: str | None = None) -> dict:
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
        out["gefen_current_same_split"] = None
        out["gefen_current_split_by_school"] = None
    else:
        if out.get("gefen_current_same_split") not in (None, *task_logic.GEFEN_CURRENT_SPLIT_VALUES):
            raise HTTPException(status_code=422, detail="בחירה לא תקינה לבתי ספר גפן+שוטף עם אותו יועץ")
        gc = {sid: v for sid, v in (out.get("gefen_current_split_by_school") or {}).items()
              if isinstance(sid, str) and v in task_logic.GEFEN_CURRENT_SPLIT_VALUES}
        if gc and db is not None and org_id:
            allowed = {r["id"] for r in db.table("schools").select("id").in_("id", list(gc)).eq("org_id", org_id).execute().data or []}
            gc = {sid: v for sid, v in gc.items() if sid in allowed}
        out["gefen_current_split_by_school"] = gc or None
    by_school = out.pop("stage_scope_by_school", None) if out["meeting_service_type"] != "current" else None
    out.pop("stage_scope_by_school", None)
    if by_school:
        if out["stage_scope"] is None or not set(by_school.values()) <= _STAGE_SCOPES:
            raise HTTPException(status_code=422, detail="בחירת חטיבה לא תקינה בהתאמה האישית")
        allowed = {r["id"] for r in db.table("schools").select("id").in_("id", list(by_school)).eq("org_id", org_id)
                   .eq("stage", "sheshshnati").eq("status", "active").execute().data or []}
        by_school = {sid: s for sid, s in by_school.items() if sid in allowed and s != out["stage_scope"]}
        if by_school:
            out["stage_scope_by_school"] = by_school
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


def _org_rule(db, org_id: str) -> dict | None:
    rows = db.table("organizations").select("meeting_plan_rules").eq("id", org_id).execute().data or []
    return meeting_rules.clean_or_none((rows[0].get("meeting_plan_rules") if rows else None) or None)


def _round_rules(db, org_id: str, raw: dict | None) -> dict | None:
    """A new round's rules: its own, or the org's as they are now (a later change of the org's rule
    never changes an existing round). None when the org has none yet."""
    try:
        own = meeting_rules.normalize_round_rules(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="כלל הפגישות לא תקין")
    if own:
        return own
    rule = _org_rule(db, org_id)
    return {"rule": rule, "override": False} if rule else None


def _audience(org_id: str, criteria: dict | None, academic_year: str, manual_school_ids: list[str] | None,
              manual_add_ids: list[str]) -> tuple[list[str], dict | None]:
    """(the round's schools, auto_removed entries of the ones added by hand to a filter)."""
    ids = [m["school_id"] for m in task_logic.find_matching_schools(
        org_id, criteria or {}, academic_year, manual_school_ids=manual_school_ids)]
    extra = [sid for sid in dict.fromkeys(manual_add_ids) if sid not in set(ids)] if manual_school_ids is None else []
    if not extra:
        return ids, None
    schools, _m, year_map, _g, _c = task_logic._fetch_schools_and_meetings(
        org_id, academic_year, only_school_ids=extra, details_only=True)
    entries = round_membership.manual_entries(criteria, schools, year_map)
    return ids + list(entries), entries or None


def _year_start(academic_year: str) -> str:
    return get_academic_year_date_range(academic_year)[0].isoformat()


def _today() -> str:
    return datetime.now(ZoneInfo("Asia/Jerusalem")).date().isoformat()


def _check_meetings(db, schools: list[dict], by_school: dict[str, list[dict]], year_map: dict, academic_year: str) -> dict[str, list[dict]]:
    """The schools' meetings for the check before creation: the live ones, plus this year's cancelled /
    postponed / other ones — what they mean is the org's decision (meeting_rules past_status)."""
    out = {sid: list(ms) for sid, ms in by_school.items()}
    ids = [s["id"] for s in schools]
    if ids:
        dead = (
            db.table("meetings")
            .select("id, school_id, meeting_date, meeting_service_type, status, booking_token_id, " + meeting_rules.MEETING_COLUMNS)
            .in_("school_id", ids).in_("status", list(meeting_rules.DEAD_STATUSES))
            .gte("meeting_date", get_academic_year_date_range(academic_year)[0].isoformat()).lt("meeting_date", _today())
            .execute().data or []
        )
        for m in dead:
            row = year_map.get(m["school_id"]) or {}
            m["plan_rule"] = meeting_rules.clean_or_none((row.get("meeting_plan") or {}).get("rules"))
            m["card_minutes"] = {p: row.get(f"meeting_duration_{'gefen' if p == 'takuma' else p}") for p in meeting_rules.PARTS}
            out.setdefault(m["school_id"], []).append(m)
    return out


def _fix_decisions(db, school_ids: list[str], rules: dict | None, start: str, end: str, academic_year: str, org_id: str,
                   answers: dict | None) -> dict | None:
    """The answers given before creation plus what the rule decides about the round's own past meetings
    nobody marked as held — fixed now, so nothing about them is asked later."""
    decisions = dict(answers or {})
    if rules:
        _s, meetings, _y, _g, _c = task_logic._fetch_schools_and_meetings(
            org_id, academic_year, only_school_ids=school_ids, meetings_from=start)
        decisions.update(meeting_rules.auto_decisions(
            [m for m in meetings if start <= (m.get("meeting_date") or "")[:10] <= end], rules, _today(), decisions))
    return decisions or None


def _clean_decisions(db, school_ids: list[str], raw: dict[str, bool]) -> dict | None:
    """Only meetings of the round's own schools. "No" about a meeting nobody marked as held lasts
    until it is marked completed."""
    if not raw:
        return None
    rows = db.table("meetings").select("id, school_id, status").in_("id", list(raw)).execute().data or []
    mine = set(school_ids)
    return {m["id"]: (True if raw[m["id"]] else False if m["status"] == "completed" else "not_held")
            for m in rows if m["school_id"] in mine} or None


def _plan_inputs(org_id: str, rnd: dict, school_ids: list[str]):
    """(schools, meetings by school, year rows, the round's condition) for the plan numbers."""
    schools, meetings, year_map, _goals, _cl = task_logic._fetch_schools_and_meetings(
        org_id, rnd["academic_year"], only_school_ids=school_ids, meetings_from=_year_start(rnd["academic_year"]),
    )
    by_school: dict[str, list[dict]] = {}
    for m in meetings:
        by_school.setdefault(m["school_id"], []).append(m)
    return schools, by_school, year_map, meeting_rounds.round_condition(rnd)


def _school_parts(cond: dict, school: dict, year_row: dict | None) -> list[str]:
    return meeting_plan.parts_for_types(_school_types(cond, school, year_row))


def _school_types(cond: dict, school: dict, year_row: dict | None) -> list[str]:
    cond = {k: v for k, v in cond.items() if k != "school_part_exclusions"}
    expanded, _self = task_logic.expand_for_school_detail(cond, school, year_row)
    return [c["meeting_service_type"] for c in expanded]


def _separate_part_advisors(school: dict, card_parts: list[str], asked: set[str], exclusions: dict | None) -> dict[str, list[str]]:
    """{part: advisor ids} — the card's parts the round doesn't ask because their advisors book
    them on their own ("יועצים שקובעים לעצמם"), so the table can say "נקבע בנפרד מול ..."."""
    out: dict[str, list[str]] = {}
    lists = task_logic.school_advisor_lists(school)
    for part in card_parts:
        if part in asked:
            continue
        ids = [a for a in lists.get("gefen" if part == "takuma" else part) or []
               if task_logic._excluded_from(exclusions or {}, a, part)]
        if ids:
            out[part] = ids
    return out


def _build_school_plan(org_id: str, rnd: dict, school_ids: list[str], client: dict | None,
                       previous: dict | None, keep_previous_numbers: bool, keep_carried: bool = False,
                       default_physical: bool = False) -> tuple[dict, list[dict]]:
    """The round's school_plan for its schools (meeting_plan.py), and the schools still missing a
    number. Per school + part: the card's plan for the round's dates, then the manager's answer
    from the table (client) or — for a rebuild with no answers (e.g. new schools, a card refresh) —
    the earlier answer: its offer/defer always, its numbers only when keep_previous_numbers (same
    dates and parts). What's missing from before the round is fixed here (carried). A part the card has no plan for needs a number typed in by the manager."""
    start, end = date.fromisoformat(rnd["start_date"]), date.fromisoformat(rnd["end_date"])
    schools, by_school, year_map, cond = _plan_inputs(org_id, rnd, school_ids)
    checked = _check_meetings(get_admin_client(), schools, by_school, year_map, rnd["academic_year"])
    org_cache: list = []

    def org_advisors() -> set[str]:  # read once, only when a swap needs checking
        if not org_cache:
            org_cache.append({p["id"] for p in get_admin_client().table("profiles").select("id").eq("org_id", org_id).execute().data or []})
        return org_cache[0]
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
            keep_prev = bool(prev and (keep_previous_numbers or prev.get("manual")))
            if ans is not None:
                try:
                    months = meeting_plan.clean_round_months(ans.months, rnd["academic_year"], start, end)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=f"{school.get('name')}: {exc}")
            else:
                months = prev.get("months") if keep_prev and isinstance(prev.get("months"), dict) else None
            planned = sum(months.values()) if months is not None else (
                ans.planned_in if ans is not None else (prev.get("planned_in") if keep_prev else None))
            if snap is None:
                if planned is None:
                    missing_parts.append(part)
                    continue
                snap = {"planned_before": 0, "offer": False, "manual": True,
                        "source": meeting_plan.plan_source(card, part)}
            if planned is not None:
                snap["planned_in"] = max(0, min(int(planned), meeting_plan.MAX_PER_ROUND))
            if months is not None:
                snap["months"] = months
            # In person per month (🏫): the manager's marks, else the earlier ones — only months of
            # the round that still have a meeting of this part.
            physical = ans.physical if ans is not None and ans.physical is not None else (
                prev.get("physical") if prev and isinstance(prev.get("physical"), list) else None)
            from_card = physical is None and default_physical
            if from_card:
                # A school joining a round that marks each meeting: its card's 🏫 months — one
                # meeting of each in person (the card's 🏫 = "one of them"), as the setup table offers.
                physical = meeting_plan.physical_in(card, part, rnd["academic_year"], start, end)
            if physical is not None:
                allowed = set(meeting_plan.round_months(rnd["academic_year"], start, end))
                if isinstance(snap.get("months"), dict):
                    allowed &= {m for m, n in snap["months"].items() if n}
                snap["physical"] = [m for m in meeting_plan.ACADEMIC_MONTHS if m in allowed and m in set(physical)]
                # How many of a 🏫 month's meetings are in person (1..its meetings); a month without
                # a count = all of them (meeting_rounds.part_physical_count).
                given = ans.physical_counts if ans is not None and ans.physical_counts is not None else (
                    prev.get("physical_counts") if prev and isinstance(prev.get("physical_counts"), dict) else None)
                if given is None and from_card:
                    given = {m: 1 for m in snap["physical"]}
                if isinstance(given, dict):
                    counts = {}
                    for m in snap["physical"]:
                        k, n = given.get(m), (snap.get("months") or {}).get(m)
                        if isinstance(k, int) and not isinstance(k, bool) and k >= 1:
                            counts[m] = min(k, int(n)) if n else k
                    if counts:
                        snap["physical_counts"] = counts
                # The days a school may book each in-person month on (and the days offered to it on
                # the board): inside that month of the round.
                for field in ("field_days", "field_day_offer"):
                    given = getattr(ans, field) if ans is not None else None
                    assigned = given if given is not None else (
                        prev.get(field) if prev and isinstance(prev.get(field), dict) else None)
                    if assigned is None:
                        continue
                    clean = {}
                    for m in snap["physical"]:
                        lo = max(meeting_plan.month_date(rnd["academic_year"], m), start).isoformat()
                        hi = min(meeting_plan.month_end(rnd["academic_year"], m), end).isoformat()
                        days = sorted({d for d in (assigned.get(m) or []) if isinstance(d, str) and lo <= d[:10] <= hi})
                        if days:
                            clean[m] = days
                    snap[field] = clean
                # Hours of those days: the row's (offer), and the school's own — never outside the row's.
                for field, days_field in (("field_day_offer_hours", "field_day_offer"), ("field_day_hours", "field_days")):
                    given = getattr(ans, field) if ans is not None else None
                    hours = given if given is not None else (prev.get(field) if prev and isinstance(prev.get(field), dict) else None)
                    if hours is None:
                        continue
                    snap[field] = meeting_rounds.clean_field_day_hours(
                        hours, snap.get(days_field) or {}, snap.get("field_day_offer_hours") if field == "field_day_hours" else None)
            for field in ("advisor_swap", "lengths"):
                given = getattr(ans, field) if ans is not None else None
                kept = given if given is not None else (prev.get(field) if prev and isinstance(prev.get(field), dict) else None)
                cleaned = _clean_round_override(field, kept, org_advisors if field == "advisor_swap" and kept else None, rnd, start, end)
                if cleaned:
                    snap[field] = cleaned
            snap["offer"] = ans.offer if ans is not None else bool(prev and prev.get("offer"))
            if keep_carried and prev and "carried" in prev:
                snap["carried"] = prev["carried"]
            else:
                snap["carried"] = meeting_plan.held_before(
                    checked.get(sid, []), part, rnd["academic_year"], start, None if snap.get("manual") else snap["planned_before"],
                    rnd.get("meeting_rules"), year_map.get(sid), _today(), rnd.get("counted_meetings"))["gap"]
            entry[part] = snap
        if entry:
            out[sid] = entry
        if missing_parts:
            missing.append({"school_id": sid, "school_name": school.get("name"), "parts": missing_parts})
    return out, missing


def _clean_part_additions(db, org_id: str, raw, school_ids) -> dict | None:
    """"הוסף בכל זאת": the round's schools only, this org's advisors only (at least one), known
    parts, a length of 15–240 minutes or none."""
    if not isinstance(raw, dict) or not raw:
        return None
    members = set(school_ids or [])
    wanted = {a for parts in raw.values() if isinstance(parts, dict) for e in parts.values() if isinstance(e, dict)
              for a in e.get("advisor_ids") or [] if isinstance(a, str)}
    org = ({p["id"] for p in db.table("profiles").select("id").eq("org_id", org_id).in_("id", list(wanted)).execute().data or []}
           if wanted else set())
    out: dict = {}
    for sid, parts in raw.items():
        if sid not in members or not isinstance(parts, dict):
            continue
        for part, e in parts.items():
            if part not in task_logic.ADVISOR_EXCLUSION_TYPES or not isinstance(e, dict):
                continue
            ids = [a for a in dict.fromkeys(e.get("advisor_ids") or []) if a in org]
            if not ids:
                continue
            length = e.get("length")
            out.setdefault(sid, {})[part] = {"advisor_ids": ids,
                                             "length": int(length) if isinstance(length, int) and 15 <= length <= 240 else None}
    return out or None


def _clean_advisor_choices(db, org_id: str, raw, school_ids) -> dict:
    """{school_id: {choice key: [advisor ids]}} narrowed to the round's schools of this org, valid keys
    and advisors on the school's card list for the part (tasks_router._clean_override_advisor_choices)."""
    if not isinstance(raw, dict) or not raw:
        return {}
    members = set(school_ids or [])
    wrapped = {sid: {"advisor_choices": c} for sid, c in raw.items() if sid in members and isinstance(c, dict)}
    cleaned = _tasks_router._clean_override_advisor_choices(db, org_id, wrapped) or {}
    return {sid: o["advisor_choices"] for sid, o in cleaned.items() if (o or {}).get("advisor_choices")}


class AdvisorChoicePreviewIn(PhysicalPreviewIn):
    criteria: dict | None = None  # the round's filter — an advisor it names answers the question
    manual_school_ids: list[str] | None = None  # set = a hand-picked list (no filter)
    round_id: str | None = None  # editing a round: its stored answers are shown


@router.post("/advisor-choice-preview")
def advisor_choice_preview(body: AdvisorChoicePreviewIn, user: Annotated[dict, Depends(get_current_user)]):
    """The round setup's "יועצים" step: the schools with 2+ card advisors of a part the round asks —
    "which of them (or all) is the meeting for" (meeting_rounds.advisor_choice_questions, the same
    keys the round's tasks ask). Answered by, in order: this request's advisor_choices, the round's
    stored ones (round_id), the filter naming advisors (from_filter, task_logic.filter_advisor_choices)."""
    _require_tasks_manage(user)
    _validate_dates(body.start_date, body.end_date)
    db = get_admin_client()
    requirement = _validate_requirement(body.requirement, db, user["org_id"])
    ids = list(_org_school_ids(db, user["org_id"], list(dict.fromkeys(body.school_ids))))
    rnd_like = {"academic_year": body.academic_year, "start_date": body.start_date, "end_date": body.end_date,
                "requirement": requirement, "advisor_exclusions": _clean_exclusions(db, user["org_id"], body.advisor_exclusions) or None,
                "part_additions": _clean_part_additions(db, user["org_id"], body.part_additions, ids)}
    stored: dict = {}
    if body.round_id:
        rows = db.table("meeting_rounds").select("advisor_choices").eq("id", body.round_id).eq("org_id", user["org_id"]).execute().data or []
        stored = (rows[0].get("advisor_choices") if rows else None) or {}
    given = body.advisor_choices or {}
    filter_choices = task_logic.filter_advisor_choices(body.criteria) if body.manual_school_ids is None else {}
    schools, _m, year_map, _g, _c = task_logic._fetch_schools_and_meetings(
        user["org_id"], body.academic_year, only_school_ids=ids, details_only=True) if ids else ([], [], {}, {}, {})
    out = []
    for school in schools:
        sid = school["id"]
        own = {**(stored.get(sid) or {}), **(given.get(sid) or {})}
        questions = meeting_rounds.advisor_choice_questions(rnd_like, school, year_map.get(sid), {**filter_choices, **own})
        for q in questions:
            q["from_filter"] = bool(q["chosen"]) and q["key"] not in own
        if questions:
            out.append({"school_id": sid, "school_name": school.get("name") or "", "advisor_choice": questions})
    _tasks_router._attach_advisor_names(db, [q for s in out for q in s["advisor_choice"]])
    return {"schools": sorted(out, key=lambda s: s["school_name"])}


def _clean_round_override(field: str, value, org_advisors, rnd: dict, start: date, end: date) -> dict | None:
    """advisor_swap: this org's advisors only, never to oneself; lengths: months of the round, 15–240 minutes."""
    if not isinstance(value, dict):
        return None
    if field == "advisor_swap":
        ids = org_advisors() if org_advisors else set()
        return {a: b for a, b in value.items() if isinstance(a, str) and isinstance(b, str) and a != b
                and a in ids and b in ids} or None
    months = set(meeting_plan.round_months(rnd["academic_year"], start, end))
    return {m: int(n) for m, n in value.items() if m in months and isinstance(n, int) and 15 <= n <= 240} or None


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
    _require_tasks_view(user)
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
    return [_without_capacity_data(r) for r in rounds]


def _without_capacity_data(rnd: dict) -> dict:
    """The "שעות ליועצים" check (with "למה?" — calendar event titles) is read only through
    GET /rounds/{id}/capacity; round lists / details never carry it."""
    return {k: v for k, v in rnd.items() if k not in ("capacity_snapshot", "capacity_baseline")}


@router.post("/")
def create_round(body: RoundCreateIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="יש לתת שם לסבב")
    _validate_dates(body.start_date, body.end_date)
    requirement = _validate_requirement(body.requirement, get_admin_client(), user["org_id"])
    school_ids, manual_entries = _audience(
        user["org_id"], body.criteria, body.academic_year, body.manual_school_ids, body.manual_add_ids)
    if not school_ids:
        raise HTTPException(status_code=422, detail="אין בתי ספר שעונים על הסינון")
    if body.plan_mode not in (None, "plan"):
        raise HTTPException(status_code=422, detail="אופן קביעת הכמות לא תקין")
    db = get_admin_client()
    excluded = [sid for sid in dict.fromkeys(body.excluded_school_ids) if sid in set(school_ids)]
    exclusions = _clean_exclusions(db, user["org_id"], body.advisor_exclusions) or None
    additions = _clean_part_additions(db, user["org_id"], body.part_additions, school_ids)
    choices = _clean_advisor_choices(db, user["org_id"], body.advisor_choices, school_ids)
    rules = _round_rules(db, user["org_id"], body.meeting_rules)
    decisions = _fix_decisions(db, school_ids, rules, body.start_date, body.end_date, body.academic_year, user["org_id"],
                               _clean_decisions(db, school_ids, body.counted_meetings))
    school_plan = None
    if body.plan_mode == "plan":
        rnd_like = {"academic_year": body.academic_year, "start_date": body.start_date, "end_date": body.end_date,
                    "requirement": requirement, "advisor_exclusions": exclusions, "plan_mode": "plan",
                    "meeting_rules": rules, "counted_meetings": decisions, "part_additions": additions}
        # Excluded schools get their card numbers too (so returning one to the round just works),
        # but only the round's active schools must have a number before it is saved.
        school_plan, missing = _build_school_plan(user["org_id"], rnd_like, school_ids, body.school_plan, None, False)
        missing = [m for m in missing if m["school_id"] not in set(excluded)]
        if missing:
            raise HTTPException(status_code=422, detail={
                "code": "missing_plan",
                "message": "יש בתי ספר בלי תוכנית עבודה — יש למלא להם מספר פגישות בטבלה",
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
        "part_additions": additions,
        "advisor_choices": choices,
        "excluded_school_ids": excluded,
        "plan_mode": body.plan_mode, "school_plan": school_plan,
        "meeting_rules": rules, "counted_meetings": decisions,
        "cached_total_schools": len(school_ids), "created_by": user["id"],
    }
    derived = meeting_rounds.derived_physical_school_ids(school_plan)
    if derived is not None:
        row["physical_school_ids"] = [sid for sid in derived if sid in set(school_ids)]
        row["physical_visitors"] = {}  # each meeting's own mark already says who goes
    if manual_entries:
        row["auto_removed"] = manual_entries
    acked = {k: "short" for k in body.capacity_acked_short[:500]
             if isinstance(k, str) and _CAPACITY_KEY.fullmatch(k)}
    if acked:
        row["capacity_alerted"] = acked
    created = db.table("meeting_rounds").insert(row).execute().data[0]
    if body.draft_id:
        try:
            db.table("meeting_round_drafts").delete().eq("id", body.draft_id).eq("org_id", user["org_id"]).execute()
        except Exception as exc:
            logger.warning("create_round: deleting the draft failed (non-fatal): %s", exc)
    return created


@router.post("/physical-preview")
def physical_preview(body: PhysicalPreviewIn, user: Annotated[dict, Depends(get_current_user)]):
    """The round setup's "פיזי או מרחוק" step, before the round exists: per school, the meetings
    the round asks of it with their advisors (after "יועצים שקובעים לעצמם"; none = nothing is asked,
    so it can't be physical), the schools that must say who goes out to the school (physical-check),
    and each of those advisors' field days inside the round's dates."""
    _require_tasks_manage(user)
    _validate_dates(body.start_date, body.end_date)
    db = get_admin_client()
    requirement = _validate_requirement(body.requirement, db, user["org_id"])
    ids = list(_org_school_ids(db, user["org_id"], list(dict.fromkeys(body.school_ids))))
    exclusions = _clean_exclusions(db, user["org_id"], body.advisor_exclusions) or None
    rnd_like = {"academic_year": body.academic_year, "start_date": body.start_date, "end_date": body.end_date,
                "requirement": requirement, "advisor_exclusions": exclusions,
                "part_additions": _clean_part_additions(db, user["org_id"], body.part_additions, ids)}
    cond = meeting_rounds.round_condition(rnd_like)
    schools, _m, year_map, _g, _c = task_logic._fetch_schools_and_meetings(
        user["org_id"], body.academic_year, only_school_ids=ids, details_only=True) if ids else ([], [], {}, {}, {})
    out = []
    advisor_ids: set[str] = set()
    for school in schools:
        expanded, _nothing = task_logic.expand_for_school_detail(cond, school, year_map.get(school["id"]))
        parts: list[dict] = []
        for c in expanded:
            removed = set(c.get("exclude_advisor_ids") or [])
            for part in task_logic.meeting_parts(c.get("meeting_service_type")):
                if part in [p["part"] for p in parts]:
                    continue
                own = c.get("advisor_ids") if c.get("added_by_round") else meeting_rounds.chosen_part_advisors(
                    meeting_rounds._advisor_ids_for(school, [part]), part, (body.advisor_choices or {}).get(school["id"]))
                aids = [a for a in own or [] if a not in removed]
                # combined: one גפן+שוטף meeting — the board and the capacity check show it once
                # (_meeting_units).
                parts.append({"part": part, "advisor_ids": aids, "combined": c.get("meeting_service_type") == "gefen_current"})
                advisor_ids.update(aids)
        out.append({"school_id": school["id"], "parts": parts})
    conflicts = physical_check(PhysicalCheckIn(
        academic_year=body.academic_year, school_ids=ids, requirement=body.requirement,
        advisor_exclusions=body.advisor_exclusions), user)["schools"] if ids else []
    advisors: dict[str, dict] = {}
    if advisor_ids:
        try:
            for p in db.table("profiles").select("id, full_name, email").in_("id", list(advisor_ids)).execute().data or []:
                advisors[p["id"]] = {"name": p.get("full_name") or p.get("email") or "", "field_days": 0}
            days = (
                db.table("advisor_field_days").select("advisor_id, day").eq("org_id", user["org_id"])
                .in_("advisor_id", list(advisor_ids)).gte("day", body.start_date).lte("day", body.end_date)
                .execute().data or []
            )
            for d in days:
                advisors.setdefault(d["advisor_id"], {"name": "", "field_days": 0})["field_days"] += 1
        except Exception as exc:
            logger.warning("physical_preview advisor enrichment failed (non-fatal): %s", exc)
            advisors = {}
    return {"schools": out, "conflicts": conflicts, "advisors": advisors}


class FieldDaysPreviewIn(PhysicalPreviewIn):
    # The setup table's in-person meetings:
    # {school_id: {part: {"months": {"MM": n}, "physical": ["MM"], "field_days": {"MM": ["YYYY-MM-DD"]}}}}.
    meetings: dict[str, dict[str, dict]] = {}
    hours_per_day: float = field_day_plan.DEFAULT_HOURS_PER_DAY  # "יום שטח = X שעות" (a day without its own hours)


class SetupFieldDaysIn(BaseModel):
    advisor_id: str
    days: list[str]
    # "row" = added for one row of the board (a city etc.) — the board deletes it when no row
    # offers it any more; None = a general field day of the advisor. An existing day keeps its own.
    source: Literal["row"] | None = None


def _merge_part_entries(a: dict, b: dict) -> dict:
    """The setup table's two entries of one combined גפן+שוטף meeting as one, the way the send
    reads them (meeting_rounds.marked_physical / physical_count / assigned_field_days): in person
    if either is, the larger count (a 🏫 month without a count in either = all), the days of both."""
    out = {**a}
    phys = sorted(set(a.get("physical") or []) | set(b.get("physical") or []))
    out["physical"] = phys
    counts = {}
    for m in phys:
        ks = [((e.get("physical_counts") or {}).get(m) if m in (e.get("physical") or []) else 0) for e in (a, b)]
        if None not in ks:
            counts[m] = max(int(k) for k in ks)
    out["physical_counts"] = counts
    for field in ("field_days", "field_day_offer"):
        days: dict = {}
        for e in (a, b):
            for m, ds in (e.get(field) or {}).items():
                days[m] = sorted(set(days.get(m) or []) | set(ds or []))
        if days or a.get(field) is not None or b.get(field) is not None:
            out[field] = days
    for field in ("field_day_offer_hours", "field_day_hours"):
        hours: dict = {}
        for e in (a, b):
            for m, by_day in (e.get(field) or {}).items():
                hours.setdefault(m, {}).update(by_day or {})
        out[field] = hours
    return out


def _meeting_units(sid: str, parts: list[dict], meetings: dict) -> list[dict]:
    """The meetings the round asks of one school, as the "ימי שטח" board and the capacity check
    count them: one per part (physical_preview), except a combined גפן+שוטף meeting — ONE unit
    ("gefen_current", both parts' advisors, the parts' entries merged) for what both parts have in
    each month, and a unit of each part alone for what it has beyond the other
    (meeting_plan.split_months — the same split the send makes). `exact` = count only booked
    meetings of exactly its type."""
    entries = meetings.get(sid) or {}
    combined = {p["part"]: p for p in parts if p.get("combined")}
    units = []
    if set(combined) == {"gefen", "current"}:
        eg, ec = entries.get("gefen") or {}, entries.get("current") or {}
        shared, only_g, only_c = meeting_plan.split_months(eg.get("months") or {}, ec.get("months") or {})
        phys = meeting_plan.split_physical(eg, ec, {"gefen_current": shared, "gefen": only_g, "current": only_c})
        aids = list(dict.fromkeys([*combined["gefen"]["advisor_ids"], *combined["current"]["advisor_ids"]]))
        merged = _merge_part_entries(eg, ec)
        units.append({"part": "gefen_current", "parts": ["gefen", "current"], "advisor_ids": aids,
                      "entry": {**merged, "months": shared, **phys["gefen_current"]}, "exact": True})
        for part, e, extra in (("gefen", eg, only_g), ("current", ec, only_c)):
            if extra:
                units.append({"part": part, "parts": [part], "advisor_ids": combined[part]["advisor_ids"],
                              "entry": {**merged, "months": extra, **phys[part]}, "exact": True})
    for p in parts:
        if p["part"] not in combined or set(combined) != {"gefen", "current"}:
            units.append({"part": p["part"], "parts": [p["part"]], "advisor_ids": p["advisor_ids"],
                          "entry": entries.get(p["part"]) or {}, "exact": False})
    return units


def _field_day_board(body: "FieldDaysPreviewIn", user: dict) -> dict:
    """The "ימי שטח" board of a round being prepared: per month, its in-person meetings (school +
    part, with the advisors who go out, their length and the days assigned to them), the existing
    field days of those advisors, and what can't be booked yet (field_day_plan.validate)."""
    _validate_dates(body.start_date, body.end_date)
    start, end = date.fromisoformat(body.start_date), date.fromisoformat(body.end_date)
    db = get_admin_client()
    marked = {sid: parts for sid, parts in body.meetings.items()
              if any((p or {}).get("physical") for p in (parts or {}).values())}
    preview = physical_preview(PhysicalPreviewIn(
        academic_year=body.academic_year, start_date=body.start_date, end_date=body.end_date,
        school_ids=list(marked), requirement=body.requirement, advisor_exclusions=body.advisor_exclusions,
        part_additions=body.part_additions, advisor_choices=body.advisor_choices), user) if marked else {"schools": []}
    ids = [s["school_id"] for s in preview["schools"]]  # this org's only
    info: dict[str, dict] = {}
    durations: dict[str, dict] = {}
    if ids:
        info = {r["id"]: r for r in db.table("schools").select("id, name, city, symbol, authority, district").eq("org_id", user["org_id"]).in_("id", ids).execute().data or []}
        try:
            durations = {r["school_id"]: r for r in db.table("school_year_admin_data").select(
                "school_id, meeting_duration_gefen, meeting_duration_current, meeting_duration_district")
                .eq("academic_year", body.academic_year).in_("school_id", ids).execute().data or []}
        except Exception as exc:
            logger.warning("field day board: durations failed (non-fatal): %s", exc)
    # Meetings already booked in the round's dates, per (school, part, month) — a suggestion never
    # moves a month the school already booked (its meeting would then count twice / need another).
    booked: dict[tuple[str, str, str], int] = {}
    if ids:
        try:
            for mt in (db.table("meetings").select("school_id, meeting_date, meeting_service_type")
                       .in_("school_id", ids).in_("status", ["scheduled", "completed"])
                       .gte("meeting_date", body.start_date).lte("meeting_date", body.end_date).execute().data or []):
                month = (mt.get("meeting_date") or "")[5:7]
                for part, types in meeting_plan.PART_MEETING_TYPES.items():
                    if mt.get("meeting_service_type") in types:
                        k = (mt["school_id"], part, month)
                        booked[k] = booked.get(k, 0) + 1
                k = (mt["school_id"], "=" + (mt.get("meeting_service_type") or ""), month)  # its exact type (_meeting_units)
                booked[k] = booked.get(k, 0) + 1
        except Exception as exc:
            logger.warning("field day board: booked meetings failed (non-fatal, no suggestions): %s", exc)
            booked = None
    months = meeting_plan.round_months(body.academic_year, start, end)
    by_month: dict[str, list[dict]] = {m: [] for m in months}
    assignments: dict[str, list[str]] = {}
    for school in preview["schools"]:
        sid = school["school_id"]
        for p in _meeting_units(sid, school["parts"], marked):
            entry = p["entry"]
            counts = entry.get("months") or {}
            card_len = ((((body.part_additions or {}).get(sid) or {}).get(p["part"]) or {}).get("length")
                        or sum((durations.get(sid) or {}).get(f) or 0 for f in _DURATION_FIELDS.get(p["part"], [])) or 60)
            p = {**p, "advisor_ids": meeting_rounds.plan_advisors(marked, sid, p["parts"], p["advisor_ids"])}
            for m in entry.get("physical") or []:
                if m not in by_month or (p["exact"] and not counts.get(m)):  # a split unit: only its own months
                    continue
                length = meeting_rounds.plan_length(marked, sid, p["parts"], m) or card_len
                k = meeting_rounds.part_physical_count(entry, m)  # only the month's in-person ones
                n = max(1, int(k if k is not None else (counts.get(m) or 1)))
                key = field_day_plan.meeting_key(sid, p["part"], m)
                assignments[key] = list(((entry.get("field_days") or {}).get(m)) or [])
                by_month[m].append({
                    "key": key, "school_id": sid, "school_name": (info.get(sid) or {}).get("name") or "",
                    "city": (info.get(sid) or {}).get("city") or "", "part": p["part"], "month": m,
                    "symbol": (info.get(sid) or {}).get("symbol") or "", "authority": (info.get(sid) or {}).get("authority") or "",
                    "district": (info.get(sid) or {}).get("district") or "",
                    "advisor_ids": p["advisor_ids"], "length": length, "count": n, "minutes": length * n,
                    "days": assignments[key],
                    "offer": list(((entry.get("field_day_offer") or {}).get(m)) or []),
                    "booked": (booked or {}).get((sid, ("=" if p["exact"] else "") + p["part"], m), 0),
                    # The hours of each assigned day (the school's own, else its row's) — validate.
                    "day_hours": {d: h for d, h in {**(((entry.get("field_day_offer_hours") or {}).get(m)) or {}),
                                                    **(((entry.get("field_day_hours") or {}).get(m)) or {})}.items()
                                  if d in assignments[key]},
                })
    advisor_ids = sorted({aid for ms in by_month.values() for x in ms for aid in x["advisor_ids"]})
    advisors: dict[str, dict] = {}
    if advisor_ids:
        for p in db.table("profiles").select("id, full_name, email").eq("org_id", user["org_id"]).in_("id", advisor_ids).execute().data or []:
            advisors[p["id"]] = {"name": p.get("full_name") or p.get("email") or "", "days": []}
        for r in (db.table("advisor_field_days").select("id, advisor_id, day, source, travel_minutes").eq("org_id", user["org_id"])
                  .in_("advisor_id", advisor_ids).gte("day", max(start, date.today()).isoformat()).lte("day", body.end_date)
                  .order("day").execute().data or []):
            advisors.setdefault(r["advisor_id"], {"name": "", "days": []})["days"].append(
                {"id": r["id"], "day": r["day"], "source": r.get("source"), "travel_minutes": r.get("travel_minutes")})
    field_days = {aid: [d["day"] for d in a["days"]] for aid, a in advisors.items()}
    out = []
    for m in months:
        ms = sorted(by_month[m], key=lambda x: (x["city"], x["school_name"]))
        if not ms:
            continue
        out.append({
            "month": m, "start": max(meeting_plan.month_date(body.academic_year, m), start).isoformat(),
            "end": min(meeting_plan.month_end(body.academic_year, m), end).isoformat(),
            "meetings": ms, "summary": field_day_plan.summarize(ms),
            "problems": field_day_plan.validate(ms, assignments, field_days),
        })
    hours_per_day = getattr(body, "hours_per_day", None) or field_day_plan.DEFAULT_HOURS_PER_DAY
    return {"months": out, "advisors": advisors, "ok": all(not x["problems"] for x in out),
            "hours_per_day": hours_per_day,
            # "הצעות לחיסכון בנסיעות" — only suggested; the page moves a meeting when the manager asks.
            "suggestions": field_day_plan.smart_suggestions(out, advisors, hours_per_day) if booked is not None else []}


@router.post("/field-days-preview")
def field_days_preview(body: FieldDaysPreviewIn, user: Annotated[dict, Depends(get_current_user)]):
    """The round setup's "ימי שטח" board (see _field_day_board). Nothing is saved."""
    _require_tasks_manage(user)
    return _field_day_board(body, user)


class FieldDaysSuggestIn(FieldDaysPreviewIn):
    month: str
    hours_per_day: float = field_day_plan.DEFAULT_HOURS_PER_DAY


@router.post("/field-days-suggest")
def field_days_suggest(body: FieldDaysSuggestIn, user: Annotated[dict, Depends(get_current_user)]):
    """"הצעת ימים" for one month: days grouped by advisor and city (field_day_plan.suggest).
    A simulation — nothing is saved until the manager approves it (POST /rounds/field-days + the
    assignments in the table)."""
    _require_tasks_manage(user)
    board = _field_day_board(body, user)
    month = next((m for m in board["months"] if m["month"] == body.month), None)
    if not month:
        return {"days": []}
    existing = {aid: [d["day"] for d in a["days"]] for aid, a in board["advisors"].items()}
    return {"days": field_day_plan.suggest(month["meetings"], existing, date.fromisoformat(month["start"]),
                                           date.fromisoformat(month["end"]), body.hours_per_day)}


class BlockedDatesPreviewIn(BaseModel):
    start_date: str
    end_date: str
    school_ids: list[str] = []


@router.post("/blocked-dates-preview")
def blocked_dates_preview(body: BlockedDatesPreviewIn, user: Annotated[dict, Depends(get_current_user)]):
    """The round setup's "תאריכים חסומים ושעות עבודה" step: the org's blocked dates inside the
    round's dates, each with how many of the round's schools it blocks (a scoped rule — only the
    schools whose field matches, like schools_router._find_blocking_rule). Nothing is saved."""
    from routers.schools_router import BLOCKED_DATE_SCOPE_FIELDS

    _require_tasks_manage(user)
    _validate_dates(body.start_date, body.end_date)
    db = get_admin_client()
    ids = list(_org_school_ids(db, user["org_id"], list(dict.fromkeys(body.school_ids))))
    schools = (db.table("schools").select("id, " + ", ".join(BLOCKED_DATE_SCOPE_FIELDS)).eq("org_id", user["org_id"])
               .in_("id", ids).execute().data or []) if ids else []
    rules = (db.table("blocked_dates").select("id, start_date, end_date, reason, scope_field, scope_values")
             .eq("org_id", user["org_id"]).lte("start_date", body.end_date).gte("end_date", body.start_date)
             .order("start_date").execute().data or [])
    out = []
    for r in rules:
        field = r.get("scope_field")
        affected = len(schools) if not field else sum(1 for sc in schools if sc.get(field) in (r.get("scope_values") or []))
        out.append({**r, "affected": affected})
    # The round's schools' scope fields: the add form offers their values (BlockedDatesModal). Before
    # the schools are chosen (the setup's first step) — every active school of the org.
    fields_from = schools if ids else (db.table("schools").select(", ".join(BLOCKED_DATE_SCOPE_FIELDS)).eq("org_id", user["org_id"])
                                       .eq("status", "active").execute().data or [])
    return {"rules": out, "schools": len(schools),
            "school_fields": [{k: sc.get(k) for k in BLOCKED_DATE_SCOPE_FIELDS} for sc in fields_from]}


class CapacityPreviewIn(FieldDaysPreviewIn):
    # Here `meetings` holds every meeting of the round (remote too):
    # {school_id: {part: {"months": {"MM": n}, "physical": ["MM"], "field_day_offer_hours": {...}}}}.
    # Editing a round: its own open requests are its demand already, never "other" requests.
    round_id: str | None = None


@router.post("/capacity-preview")
def capacity_preview(body: CapacityPreviewIn, user: Annotated[dict, Depends(get_current_user)]):
    """"היצע מול ביקוש" of a round being prepared — see capacity_for. Nothing is saved."""
    _require_tasks_manage(user)
    return capacity_for(body, user)


def _our_meeting_schools(db, org_id: str, blocks: list[dict]) -> dict[str, str]:
    """{Outlook event id: school name} for the events that are our own meetings (calendar_event_index)
    — "למה?" names the school instead of the event's title. Non-fatal."""
    ids = [b["id"] for b in blocks if b.get("id")]
    if not ids:
        return {}
    try:
        idx = db.table("calendar_event_index").select("external_event_id, meeting_id").in_("external_event_id", ids).execute().data or []
        if not idx:
            return {}
        meetings = {m["id"]: m["school_id"] for m in db.table("meetings").select("id, school_id")
                    .in_("id", list({r["meeting_id"] for r in idx})).execute().data or []}
        names = {s["id"]: s.get("name") or "" for s in db.table("schools").select("id, name").eq("org_id", org_id)
                 .in_("id", list(set(meetings.values()))).execute().data or []} if meetings else {}
        return {r["external_event_id"]: names.get(meetings.get(r["meeting_id"]), "") for r in idx
                if meetings.get(r["meeting_id"]) in names}
    except Exception as exc:
        logger.warning("capacity details: our meetings lookup failed (non-fatal): %s", exc)
        return {}


def _event_span(b: dict) -> tuple[str, str, str]:
    """(day, from, to) of an Outlook block — an event running past its first day ends "23:59"."""
    day = str(b.get("start") or "")[:10]
    return day, str(b["start"])[11:16], str(b["end"])[11:16] if str(b["end"])[:10] == day else "23:59"


def _details_events(outlook: list[dict], local: list[dict], ours: dict[str, str], lo: date, hi: date) -> list[dict]:
    """The month's busy events for "למה?": Outlook's (a private one without its title; our own
    meetings by school) + our meetings missing from Outlook. Field days are their own reason."""
    out, seen = [], set()
    for b in outlook:
        day = str(b.get("start") or "")[:10]
        if not (lo.isoformat() <= day <= hi.isoformat()):
            continue
        _d, frm, to = _event_span(b)
        is_ours = b.get("id") in ours
        out.append({"id": b.get("id"), "day": day, "from": frm, "to": to, "ours": is_ours,
                    "private": bool(b.get("private")) and not is_ours,
                    "title": ours[b["id"]] if is_ours else (None if b.get("private") else b.get("subject"))})
        seen.add((day, frm, to))
    for b in local:
        day, frm, to = str(b["start"])[:10], str(b["start"])[11:16], str(b["end"])[11:16]
        if not (lo.isoformat() <= day <= hi.isoformat()) or (frm == "00:00" and to == "23:59") or (day, frm, to) in seen:
            continue
        seen.add((day, frm, to))
        out.append({"id": None, "day": day, "from": frm, "to": to, "ours": True, "private": False, "title": None})
    return sorted(out, key=lambda e: (e["day"], e["from"]))


def round_capacity_body(rnd: dict) -> "CapacityPreviewIn":
    """The capacity check's input for a stored round (by the work plan): its dates, requirement,
    exclusions and school_plan (months / physical / field-day hours); its own open requests are its
    demand, never "other" ones (round_id)."""
    return CapacityPreviewIn(
        academic_year=rnd["academic_year"], start_date=rnd["start_date"], end_date=rnd["end_date"],
        school_ids=meeting_rounds.round_school_ids(rnd), requirement=rnd.get("requirement") or {},
        advisor_exclusions=rnd.get("advisor_exclusions") or {}, meetings=rnd.get("school_plan") or {}, round_id=rnd["id"],
        part_additions=rnd.get("part_additions"), advisor_choices=rnd.get("advisor_choices"))


def capacity_for(body: "CapacityPreviewIn", user: dict, with_details: bool = False, sim: dict | None = None,
                 only_advisors: set[str] | None = None, outlook_cache: dict | None = None) -> dict:
    """Per advisor and month (round_capacity.py): the hours of remote / in-person meetings the round
    asks of them and still aren't booked (and the meetings of advisors who book their own, and
    other open requests of other tasks) against their free calendar time / field-day hours. One
    Outlook read per advisor for the round's dates. `user` = the caller, or the org's owner-like
    context for the daily check (round_capacity_daily).
    with_details (the daily check only — never returned to a page as is): each remote / physical row
    also gets `details` — what its numbers are made of (free minutes per day, the calendar's events,
    blocked dates, field days, working week, the round's booked meetings) — for "למה?"
    (round_capacity_why). A private event's title is never kept.
    sim / only_advisors / outlook_cache: "מה אם" (round_capacity_sim) — `sim` changes only the input
    in memory (advisor of a part, meeting length, "as if" field days, calendar events ignored; plan
    changes come in `body.meetings`), only_advisors limits the Outlook reads and the answer, and
    outlook_cache shares the Outlook reads between the "before" and "after" runs. With `sim`, each
    row also gets `contributions` (the round's meetings it is made of)."""
    import graph_client
    import round_capacity
    import booking_requests
    from routers.meeting_booking_router import _local_meeting_busy_by_advisor, _now_il

    _validate_dates(body.start_date, body.end_date)
    start, end = date.fromisoformat(body.start_date), date.fromisoformat(body.end_date)
    db = get_admin_client()
    org_id = user["org_id"]
    ids = sorted(_org_school_ids(db, org_id, list(dict.fromkeys([*body.school_ids, *body.meetings]))))
    preview = physical_preview(PhysicalPreviewIn(
        academic_year=body.academic_year, start_date=body.start_date, end_date=body.end_date,
        school_ids=ids, requirement=body.requirement, advisor_exclusions=body.advisor_exclusions,
        part_additions=body.part_additions, advisor_choices=body.advisor_choices), user) if ids else {"schools": []}
    exclusions = _clean_exclusions(db, org_id, body.advisor_exclusions) or {}
    schools, booked_meetings, year_map, _g, _c = task_logic._fetch_schools_and_meetings(
        org_id, body.academic_year, only_school_ids=ids, meetings_from=body.start_date) if ids else ([], [], {}, {}, {})

    # A month of the round that already ended is no longer checked: its time is gone (no supply), so
    # a meeting it still misses would read as a shortage no one can fix any more.
    today_il = _now_il().date()
    months = [m for m in meeting_plan.round_months(body.academic_year, start, end)
              if min(meeting_plan.month_end(body.academic_year, m), end) >= today_il]
    # A meeting already booked in the round is in the calendar (busy) and fills one of the month's
    # meetings — counting it as demand too would count it twice.
    booked: dict[tuple[str, str, str], int] = {}
    booked_in_person: dict[tuple[str, str, str], int] = {}
    booked_rows: dict[tuple[str, str, str], list[dict]] = {}
    for mt in booked_meetings:
        day = (mt.get("meeting_date") or "")[:10]
        if not day or day > body.end_date:
            continue
        # Per part, and per its exact type ("=gefen_current" — a combined meeting's units, _meeting_units).
        for part in [p for p, types in meeting_plan.PART_MEETING_TYPES.items() if mt.get("meeting_service_type") in types]                 + ["=" + (mt.get("meeting_service_type") or "")]:
            k = (mt["school_id"], part, day[5:7])
            booked[k] = booked.get(k, 0) + 1
            if mt.get("meeting_type") == "physical":
                booked_in_person[k] = booked_in_person.get(k, 0) + 1
            booked_rows.setdefault(k, []).append({"id": mt.get("id"), "date": day, "physical": mt.get("meeting_type") == "physical"})
    def still_needed(sid, part, month, n):
        return max(0, int(n) - booked.get((sid, part, month), 0))

    def still_needed_split(sid, part, month, n, entry):
        """(in person, remote) still needed: the month's 🏫 count (meeting_rounds.part_physical_count)
        minus the in-person meetings already booked, the rest remote — as the send splits them."""
        left = still_needed(sid, part, month, n)
        k = meeting_rounds.part_physical_count(entry, month)
        k = int(n) if k is None else k
        in_person = max(0, min(left, k - booked_in_person.get((sid, part, month), 0)))
        return in_person, left - in_person
    windows = {m: (max(meeting_plan.month_date(body.academic_year, m), start), min(meeting_plan.month_end(body.academic_year, m), end))
               for m in months}
    card_length = lambda sid, part: (((((body.part_additions or {}).get(sid) or {}).get(part) or {}).get("length"))
                                     or sum((year_map.get(sid) or {}).get(f) or 0 for f in _DURATION_FIELDS.get(part, [])) or 60)
    sim = sim or {}

    def length_of(sid, part, advisor_ids=(), month=None):
        return meeting_rounds.plan_length(body.meetings, sid, [part], month) or card_length(sid, part)
    contributions: dict[tuple[str, str, str], list[dict]] = {}
    physical_count: dict[tuple[str, str], int] = {}  # (advisor, month) → in-person meetings still needed

    demand: dict[tuple[str, str, str], int] = {}  # (advisor, month, remote|physical|self) → minutes
    min_len: dict[str, int] = {}
    school_names = {s["id"]: s.get("name") or "" for s in schools}
    # (advisor, month, remote|physical) → the round's meetings already booked there (for "למה?").
    line_booked: dict[tuple[str, str, str], list[dict]] = {}
    hours_by_advisor_day: dict[str, dict[str, list]] = {}
    def add(aid, month, kind, minutes):
        demand[(aid, month, kind)] = demand.get((aid, month, kind), 0) + minutes

    def add_part_demand(sid, p, entry, m, kind, n, length):
        for aid in p["advisor_ids"]:
            add(aid, m, kind, int(n) * length)
            if kind == "physical":
                physical_count[(aid, m)] = physical_count.get((aid, m), 0) + int(n)
            if sim:
                contributions.setdefault((aid, m, kind), []).append(
                    {"school_id": sid, "school": school_names.get(sid) or "", "part": p["part"], "count": int(n),
                     "length": length, "advisor_ids": p["advisor_ids"]})
            if kind == "remote":
                min_len[aid] = min(min_len.get(aid, length), length)
            else:
                for day, pair in (((entry.get("field_day_offer_hours") or {}).get(m)) or {}).items():
                    hours_by_advisor_day.setdefault(aid, {}).setdefault(day, []).append(pair)

    for school in preview["schools"]:
        sid = school["school_id"]
        for p in _meeting_units(sid, school["parts"], body.meetings):
            entry = p["entry"]
            bkey = ("=" if p["exact"] else "") + p["part"]
            p = {**p, "advisor_ids": meeting_rounds.plan_advisors(body.meetings, sid, p["parts"], p["advisor_ids"])}
            for m, n in (entry.get("months") or {}).items():
                if m not in windows:
                    continue
                length = meeting_rounds.plan_length(body.meetings, sid, p["parts"], m) or card_length(sid, p["part"])
                if with_details:
                    for b in booked_rows.get((sid, bkey, m), []):
                        for aid in p["advisor_ids"]:
                            line_booked.setdefault((aid, m, "physical" if b.get("physical") else "remote"), []).append(
                                {"id": b["id"], "date": b["date"], "school": school_names.get(sid) or school.get("school_name") or ""})
                in_person, remote = still_needed_split(sid, bkey, m, n or 0, entry)
                for kind, n in (("physical", in_person), ("remote", remote)):
                    if n:
                        add_part_demand(sid, p, entry, m, kind, n, length)
    # Advisors who book their own meetings: the card's plan for those parts still takes their time.
    for school in schools:
        sid = school["id"]
        year_row = year_map.get(sid) or {}
        for part in task_logic.meeting_parts(year_row.get("service_type")):
            own = [a for a in meeting_rounds._advisor_ids_for(school, [part]) if task_logic._excluded_from(exclusions, a, part)]
            if not own:
                continue
            per_month = meeting_plan.months_in(year_row.get("meeting_plan"), part, body.academic_year, start, end)
            for m, n in per_month.items():
                n = still_needed(sid, part, m, n or 0) if m in windows else 0
                if n:
                    for aid in own:
                        add(aid, m, "self", int(n) * length_of(sid, part))
                        min_len[aid] = min(min_len.get(aid, length_of(sid, part)), length_of(sid, part))

    advisor_ids = sorted({aid for aid, _m, _k in demand})
    names: dict[str, str] = {}
    if advisor_ids:
        names = {p["id"]: p.get("full_name") or p.get("email") or ""
                 for p in db.table("profiles").select("id, full_name, email").eq("org_id", org_id).in_("id", advisor_ids).execute().data or []}
    advisor_ids = [a for a in advisor_ids if a in names]  # this org's only
    if only_advisors is not None:
        advisor_ids = [a for a in advisor_ids if a in only_advisors]

    # Other open requests (other tasks / rounds / direct coordination), not yet filled.
    other: dict[tuple[str, str], int] = {}
    if advisor_ids:
        try:
            rows = db.rpc("pending_booking_demand", {"p_org_id": org_id, "p_advisor_ids": advisor_ids,
                                                     "p_from": body.start_date, "p_to": body.end_date}).execute().data or []
            filled = booking_requests.requests_already_filled(db, rows)
            for r in rows:
                rr = r.get("range_row") or {}
                if (str(r["token_id"]), r["range_key"]) in filled or (body.round_id and str(rr.get("round_id") or "") == body.round_id):
                    continue
                spread = round_capacity.spread_over_months(rr.get("start_date"), rr.get("end_date"), int(rr.get("duration_minutes") or 60), windows)
                for aid in r.get("advisor_ids") or []:
                    for m, minutes in spread.items():
                        other[(aid, m)] = other.get((aid, m), 0) + minutes
        except Exception as exc:
            logger.warning("capacity_preview: other open requests failed (non-fatal): %s", exc)

    # Supply.
    now = _now_il()
    today, now_min = now.date(), now.hour * 60 + now.minute
    blocked: set[str] = set()
    try:
        for r in (db.table("blocked_dates").select("start_date, end_date, scope_field").eq("org_id", org_id)
                  .lte("start_date", body.end_date).gte("end_date", body.start_date).execute().data or []):
            if r.get("scope_field"):
                continue  # a school-scoped rule doesn't take an advisor's day
            d, last = date.fromisoformat(r["start_date"][:10]), date.fromisoformat(r["end_date"][:10])
            while d <= last:
                blocked.add(d.isoformat())
                d += timedelta(days=1)
    except Exception as exc:
        logger.warning("capacity_preview: blocked dates failed (non-fatal): %s", exc)
    wh = work_hours.fetch(db, org_id)
    connection = graph_client.get_org_connection(db, org_id)
    connected = bool(connection and connection.get("status") == "connected")
    range_from, range_to = f"{max(start, today).isoformat()}T00:00:00", f"{body.end_date}T23:59:59"
    local = _local_meeting_busy_by_advisor(db, advisor_ids, range_from, range_to, True) if advisor_ids else {}
    for aid, extra in (sim.get("field_days") or {}).items():  # "as if" field days: no remote meeting that day
        if aid in local:
            local[aid] = local[aid] + [{"start": f"{d['day']}T00:00:00", "end": f"{d['day']}T23:59:00"} for d in extra]
    field_days: dict[str, list[str]] = {}
    travel: dict[tuple[str, str], int] = {}  # (advisor, day) → "זמן נסיעה בין פגישות"
    if advisor_ids:
        for r in (db.table("advisor_field_days").select("advisor_id, day, travel_minutes").eq("org_id", org_id).in_("advisor_id", advisor_ids)
                  .gte("day", max(start, today).isoformat()).lte("day", body.end_date).execute().data or []):
            field_days.setdefault(r["advisor_id"], []).append(r["day"][:10])
            if r.get("travel_minutes"):
                travel[(r["advisor_id"], r["day"][:10])] = int(r["travel_minutes"])
    for aid, extra in (sim.get("field_days") or {}).items():
        for d in extra:
            if d["day"] not in field_days.get(aid, []):
                field_days.setdefault(aid, []).append(d["day"])
            if d.get("from") and d.get("to"):
                hours_by_advisor_day.setdefault(aid, {}).setdefault(d["day"], []).append([d["from"], d["to"]])

    out = []
    for aid in advisor_ids:
        outlook = None
        if connected and any(demand.get((aid, m, k)) or other.get((aid, m)) for m in months for k in ("remote", "self")) \
                and graph_client._resolve_advisor_email(db, org_id, aid):
            if outlook_cache is not None and aid in outlook_cache:
                outlook = outlook_cache[aid]
            else:
                busy = graph_client.get_freebusy(db, org_id, aid, range_from, range_to)
                outlook = graph_client.reconcile_busy_blocks(db, busy) if busy is not None else None
                if outlook_cache is not None:
                    outlook_cache[aid] = outlook
            ignored = set((sim.get("ignore_events") or {}).get(aid) or [])
            if outlook is not None and ignored:
                outlook = [b for b in outlook if _event_span(b) not in ignored]
        ours = _our_meeting_schools(db, org_id, outlook) if with_details and outlook else {}
        week = work_hours.advisor_week(wh, aid)
        rows = []
        for m in months:
            lo, hi = windows[m]
            remote_demand = demand.get((aid, m, "remote"), 0) + demand.get((aid, m, "self"), 0)
            if remote_demand or other.get((aid, m)):
                supply, free_by_day = None, None
                if outlook is not None:
                    dates = round_capacity.working_dates(lo, hi, today, blocked, week)
                    free_by_day = round_capacity.free_by_day(dates, outlook + (local.get(aid) or []), min_len.get(aid, 60),
                                                             today.isoformat(), now_min, week)
                    supply = sum(free_by_day.values())
                for kind in ("remote", "self"):
                    if demand.get((aid, m, kind)) or (kind == "remote" and other.get((aid, m))):
                        row = {"month": m, "kind": kind, "demand_min": demand.get((aid, m, kind), 0),
                               "other_demand_min": other.get((aid, m), 0) if kind == "remote" else 0,
                               "supply_min": supply}
                        if sim:
                            row["contributions"] = contributions.get((aid, m, kind), [])
                            if kind == "remote" and outlook is not None:
                                ours_sim = _our_meeting_schools(db, org_id, outlook)
                                row["events"] = [{k: e[k] for k in ("day", "from", "to", "title", "private", "ours")}
                                                 for e in _details_events(outlook, [], ours_sim, lo, hi) if not e["ours"]]
                        if with_details and kind == "remote" and free_by_day is not None:
                            row["details"] = {
                                "today": today.isoformat(), "days": free_by_day,
                                "events": _details_events(outlook, local.get(aid) or [], ours, lo, hi),
                                "blocked": sorted(d for d in blocked if lo.isoformat() <= d <= hi.isoformat()),
                                "field_days": sorted(d for d in field_days.get(aid, []) if lo.isoformat() <= d <= hi.isoformat()),
                                "week": week,
                                "round_min": demand.get((aid, m, "remote"), 0), "self_min": demand.get((aid, m, "self"), 0),
                                "other_min": other.get((aid, m), 0),
                                "booked": line_booked.get((aid, m, "remote"), []),
                            }
                        rows.append(row)
            if demand.get((aid, m, "physical")):
                days = [d for d in field_days.get(aid, []) if lo.isoformat() <= d <= hi.isoformat()]
                # Travel between meetings: one gap per meeting beyond the first of each day (the
                # month's average travel time) — field_day_plan has no meeting order to do better.
                gaps = max(0, physical_count.get((aid, m), 0) - len(days))
                avg_travel = round(sum(travel.get((aid, d), 0) for d in days) / len(days)) if days else 0
                demand[(aid, m, "physical")] += gaps * avg_travel
                row = {"month": m, "kind": "physical", "demand_min": demand[(aid, m, "physical")], "other_demand_min": 0,
                       "travel_min": gaps * avg_travel,
                       "supply_min": round_capacity.physical_supply(days, hours_by_advisor_day.get(aid, {}), body.hours_per_day),
                       "field_days": len(days)}
                if sim:
                    row["contributions"] = contributions.get((aid, m, "physical"), [])
                    row["field_day_dates"] = sorted(days)
                if with_details:
                    row["details"] = {
                        "today": today.isoformat(),
                        "days": {d: round_capacity.physical_supply([d], hours_by_advisor_day.get(aid, {}), body.hours_per_day) for d in days},
                        # The travel between meetings apart, so "למה?" tells it from more meetings asked.
                        "round_min": demand[(aid, m, "physical")] - gaps * avg_travel, "travel_min": gaps * avg_travel,
                        "booked": line_booked.get((aid, m, "physical"), []),
                    }
                rows.append(row)
        # Remote and "self" share one calendar: judged together.
        for m in months:
            shared = [r for r in rows if r["month"] == m and r["kind"] in ("remote", "self")]
            total = sum(r["demand_min"] + r["other_demand_min"] for r in shared)
            for r in shared:
                r["status"] = round_capacity.status(total, r["supply_min"])
        for r in rows:
            if r["kind"] == "physical":
                r["status"] = round_capacity.status(r["demand_min"], r["supply_min"])
        if rows:
            out.append({"id": aid, "name": names.get(aid, ""), "rows": rows})
    return {"months": [{"month": m, "start": windows[m][0].isoformat(), "end": windows[m][1].isoformat()} for m in months],
            "advisors": out, "calendar_connected": connected,
            "work_hours": {"days": work_hours.org_week(wh), "advisor_overrides": len((wh or {}).get("advisors") or {})}}


@router.get("/{round_id}/capacity")
def get_round_capacity(round_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """The round's last "היצע מול ביקוש" check (round_capacity_daily) — no Outlook read here."""
    _require_tasks_view(user)
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    return {"snapshot": rnd.get("capacity_snapshot"), "checked_at": rnd.get("capacity_checked_at"),
            "plan_mode": rnd.get("plan_mode"), "overrides": rnd.get("capacity_overrides") or {}}


class CapacitySimulateIn(BaseModel):
    advisor_id: str
    month: str  # "MM"
    changes: list[dict] = []


def _sim_context(db, user: dict, round_id: str, advisor_id: str) -> tuple[dict, dict, list[str]]:
    """(round, {org person id: name}, the round's months still open) — or 404 / 422."""
    rnd = _get_round(db, user, round_id)
    if rnd.get("plan_mode") != "plan":
        raise HTTPException(status_code=422, detail="הבדיקה זמינה רק בסבב לפי תוכנית העבודה")
    people = {p["id"]: p.get("full_name") or p.get("email") or ""
              for p in db.table("profiles").select("id, full_name, email").eq("org_id", user["org_id"]).execute().data or []}
    if advisor_id not in people:
        raise HTTPException(status_code=404, detail="היועץ לא נמצא")
    from routers.meeting_booking_router import _now_il
    today, end = _now_il().date(), date.fromisoformat(rnd["end_date"])
    months = [m for m in meeting_plan.round_months(rnd["academic_year"], date.fromisoformat(rnd["start_date"]), end)
              if min(meeting_plan.month_end(rnd["academic_year"], m), end) >= today]  # as the check: ended months are out
    return rnd, people, months


def _simulate(user: dict, rnd: dict, body: CapacitySimulateIn, people: dict, months: list[str]) -> dict:
    """The check before / after body.changes (round_capacity_sim.clean) — one Outlook read per advisor."""
    import round_capacity_sim
    base = round_capacity_body(rnd)
    affected = {body.advisor_id} | {c.get("to_advisor_id") for c in body.changes
                                     if isinstance(c, dict) and c.get("kind") == "move_advisor" and c.get("to_advisor_id") in people}
    cache: dict = {}
    before = capacity_for(base, user, sim={"contrib": True}, only_advisors=affected, outlook_cache=cache)
    line_rows = [r for a in before["advisors"] if a["id"] == body.advisor_id for r in a["rows"] if r["month"] == body.month]
    line_parts = sorted({(c["school_id"], c["part"]) for r in line_rows for c in r.get("contributions") or []})
    sim, meetings, kept, more, rejected = round_capacity_sim.clean(
        body.changes, plan=rnd.get("school_plan") or {}, months=months, start=rnd["start_date"], end=rnd["end_date"],
        advisor_id=body.advisor_id, org_advisor_ids=set(people), line_month=body.month, line_parts=line_parts)
    after = capacity_for(base.model_copy(update={"meetings": meetings}), user, sim=sim, only_advisors=affected | more,
                         outlook_cache=cache) if kept else before
    return {"before": before, "after": after, "kept": kept, "rejected": rejected, "meetings": meetings,
            "line_rows": line_rows, "line_parts": line_parts}


def _school_access(db, org_id: str, school_ids: list[str], people: dict) -> dict[str, list[str]]:
    import round_capacity_sim
    if not school_ids:
        return {}
    try:
        school_rows = db.table("schools").select("id, restrict_access_to").eq("org_id", org_id).in_("id", school_ids).execute().data or []
        links = db.table("advisor_schools").select("advisor_id, school_id").in_("school_id", school_ids).execute().data or []
        return round_capacity_sim.advisors_with_access(school_rows, links, list(people))
    except Exception as exc:
        logger.warning("capacity simulate: access lookup failed (non-fatal): %s", exc)
        return {}


def _strip_sim(res: dict) -> dict:
    return {"months": res["months"], "calendar_connected": res["calendar_connected"],
            "advisors": [{**a, "rows": [{k: v for k, v in r.items() if k not in ("contributions", "events", "field_day_dates")}
                                         for r in a["rows"]]} for a in res["advisors"]]}


def _sim_statuses(res: dict) -> dict[str, str]:
    """{"advisor|MM|kind": status} — what the page saw ("seen"), compared again before applying."""
    import round_capacity_daily
    return {k: line["status"] for k, line in round_capacity_daily.lines(res).items()}


@router.post("/{round_id}/capacity/simulate")
def simulate_round_capacity(round_id: str, body: CapacitySimulateIn, user: Annotated[dict, Depends(get_current_user)]):
    """"מה אם" (round_capacity_sim): the check before and after the given changes, for the line's
    advisor and every advisor a change touches. Nothing is written anywhere."""
    _require_tasks_manage(user)
    db = get_admin_client()
    rnd, people, months = _sim_context(db, user, round_id, body.advisor_id)
    out = _simulate(user, rnd, body, people, months)
    rows = out["line_rows"]
    contributions = [{**c, "kind": r["kind"]} for r in rows for c in r.get("contributions") or []]
    access = _school_access(db, user["org_id"], sorted({c["school_id"] for c in contributions}), people)
    warnings = [{"kind": "no_access", "school_id": c["school_id"], "advisor_id": c["to_advisor_id"]}
                for c in out["kept"] if c.get("kind") == "move_advisor" and access
                and c["to_advisor_id"] not in access.get(c["school_id"], [])]
    return {
        "before": _strip_sim(out["before"]), "after": _strip_sim(out["after"]), "rejected": out["rejected"],
        "warnings": warnings, "seen": _sim_statuses(out["after"]),
        "options": {
            "contributions": contributions,
            "events": next((r.get("events") for r in rows if r.get("events") is not None), []),
            "field_day_dates": next((r.get("field_day_dates") for r in rows if r["kind"] == "physical"), []),
            "advisors": [{"id": pid, "name": name} for pid, name in sorted(people.items(), key=lambda x: x[1])],
            "access": access,
            "months": list(months),
        },
    }


class CapacityApplyIn(CapacitySimulateIn):
    confirm: bool = False            # False = what would happen (nothing written)
    seen: dict[str, str] = {}        # the "after" statuses the page showed (simulate → seen)
    seen_drops: list[str] = []       # the conflict ids the confirm window listed
    grant_access: list[str] = []     # schools to give the new advisor access to


@router.post("/{round_id}/capacity/apply")
def apply_round_capacity(round_id: str, body: CapacityApplyIn, user: Annotated[dict, Depends(get_current_user)]):
    """"להחיל" (3ב-3ב): saves in the round exactly what "מה אם" tried — its school_plan copy
    (advisor_swap / lengths / months / physical; the card never changes) through _save_round, a new
    field day as a real one, and the round's open links follow the new advisor / length in place
    (round_link_update). A request whose dates or in-person/remote changed is removed as any round
    edit does (listed first: confirm=False). Refused (409 simulation_changed) when the result is no
    longer what the page showed. An event "cancelled as if" is never applied (it's the advisor's calendar)."""
    import round_capacity_daily
    import round_capacity_sim
    import round_link_update
    from routers.schools_router import _create_notifications
    _require_tasks_manage(user)
    db = get_admin_client()
    rnd, people, months = _sim_context(db, user, round_id, body.advisor_id)
    out = _simulate(user, rnd, body, people, months)
    if out["rejected"]:
        raise HTTPException(status_code=422, detail={"code": "rejected_changes", "rejected": out["rejected"],
                                                     "message": "חלק מהשינויים לא מתאימים לסבב — הסירו אותם ונסו שוב."})
    kept = out["kept"]
    new_plan = copy.deepcopy(out["meetings"])
    old_plan = rnd.get("school_plan") or {}
    field_days = [c for c in kept if c["kind"] == "add_field_day"]
    hours_not_kept = []  # hours are kept only on meetings with chosen days; elsewhere it's a whole working day
    for c in field_days:  # the line's in-person meetings with chosen days that month get it too
        m = c["day"][5:7]
        kept_hours = False
        for sid, part in out["line_parts"]:
            e = (new_plan.get(sid) or {}).get(part)
            if isinstance(e, dict) and m in (e.get("physical") or []) and m in (e.get("field_days") or {}):
                for f in ("field_days", "field_day_offer"):
                    e.setdefault(f, {})[m] = sorted(set(e.get(f, {}).get(m) or []) | {c["day"]})
                if c.get("from") and c.get("to"):
                    e.setdefault("field_day_offer_hours", {}).setdefault(m, {})[c["day"]] = [c["from"], c["to"]]
                    kept_hours = True
        if c.get("from") and c.get("to") and not kept_hours:
            hours_not_kept.append(c["day"])
    moves = [c for c in kept if c["kind"] == "move_advisor"]
    access = _school_access(db, user["org_id"], sorted({c["school_id"] for c in moves}), people)
    needs_access = [{"school_id": c["school_id"], "advisor_id": c["to_advisor_id"]} for c in moves
                    if c["to_advisor_id"] not in access.get(c["school_id"], [])]
    conflicts, _data = round_conflicts.new_conflicts(db, rnd, {**rnd, "school_plan": new_plan})
    conflicts = round_conflicts.with_names(db, user["org_id"], conflicts) if conflicts else []
    links = round_link_update.round_links(db, rnd["id"])
    durations = {r["school_id"]: r for r in (db.table("school_year_admin_data").select(
        "school_id, meeting_duration_gefen, meeting_duration_current, meeting_duration_district")
        .eq("academic_year", rnd["academic_year"]).in_("school_id", list({lk["school_id"] for lk in links if lk.get("school_id")}))
        .execute().data or []) } if links else {}
    card_length = lambda sid, parts: sum((durations.get(sid) or {}).get(f) or 0 for p in parts for f in _DURATION_FIELDS.get(p, [])) or 60
    updates = round_link_update.planned_updates(links, old_plan, new_plan, card_length)
    summary = {
        "changed_parts": [{"school_id": sid, "part": part} for sid, part in round_capacity_sim.changed_parts(old_plan, new_plan)],
        "link_updates": len(updates), "drops": conflicts, "needs_access": needs_access,
        "field_days": [c["day"] for c in field_days], "hours_not_kept": hours_not_kept,
        "not_applied": [c for c in kept if c["kind"] == "ignore_event"],
    }
    if not body.confirm:
        return {"preview": summary, "seen": _sim_statuses(out["after"])}

    if _sim_statuses(out["after"]) != body.seen or sorted(c["id"] for c in conflicts) != sorted(body.seen_drops):
        raise HTTPException(status_code=409, detail={"code": "simulation_changed",
                                                     "message": "הנתונים השתנו מאז שבדקתם — התוצאה עודכנה. בדקו שוב ואשרו."})
    missing = [n for n in needs_access if n["school_id"] not in set(body.grant_access)]
    if missing:
        raise HTTPException(status_code=422, detail={"code": "needs_access", "needs_access": missing,
                                                     "message": "ליועץ החדש אין גישה לבית הספר — סמנו \"לתת גישה\" כדי להעביר אליו."})
    # The round first: if it can't be saved (changed meanwhile), nothing else is written either.
    if new_plan != old_plan:
        try:
            _save_round(db, user, rnd, {"school_plan": new_plan}, {c["id"]: "align" for c in conflicts})
        except HTTPException as exc:
            if exc.status_code == 409:
                raise HTTPException(status_code=409, detail={"code": "simulation_changed",
                                                             "message": "הסבב השתנה מאז שבדקתם — התוצאה עודכנה. בדקו שוב ואשרו."})
            raise
    for n in needs_access:
        db.table("advisor_schools").upsert({"advisor_id": n["advisor_id"], "school_id": n["school_id"]},
                                           on_conflict="advisor_id,school_id").execute()
    for c in field_days:
        db.table("advisor_field_days").upsert({"org_id": user["org_id"], "advisor_id": body.advisor_id, "day": c["day"],
                                               "round_id": rnd["id"]}, on_conflict="advisor_id,day", ignore_duplicates=True).execute()
    changed = round_link_update.apply(db, updates) if updates else 0
    # The advisors whose meetings moved hear it in the bell.
    names = {sid: n for sid, n in ((c["school_id"], c["school"]) for r in out["line_rows"] for c in r.get("contributions") or [])}
    notes = []
    for c in moves:
        part = meeting_plan.PART_LABELS.get(c["part"], c["part"])
        text = f"פגישת {part} של {names.get(c['school_id']) or 'בית ספר'}, לסבב הזה בלבד"
        notes += [{"recipient_id": c["to_advisor_id"], "type": "round_meeting_reassigned", "ref_id": rnd["id"],
                   "data": {"title": f"סבב \"{rnd['name']}\": הועברה אליך פגישה", "text": text, "round_id": rnd["id"]}},
                  {"recipient_id": body.advisor_id, "type": "round_meeting_reassigned", "ref_id": rnd["id"],
                   "data": {"title": f"סבב \"{rnd['name']}\": הועברה ממך פגישה ל{people.get(c['to_advisor_id']) or 'יועץ אחר'}",
                            "text": text, "round_id": rnd["id"]}}]
    _create_notifications(db, notes)
    try:
        check = round_capacity_daily.check_round(db, _get_round(db, user, rnd["id"]))
    except Exception as exc:
        logger.warning("apply_round_capacity: re-check failed (non-fatal): %s", exc)
        check = None
    return {"applied": True, "links_updated": changed, "dropped": len(conflicts),
            "snapshot": (check or {}).get("snapshot"), "checked_at": (check or {}).get("checked_at"),
            "overrides": (check or {}).get("overrides")}


class CapacityOverrideIn(BaseModel):
    key: str  # "advisor|MM|remote|physical" — a line of the round's check
    allow: bool


@router.post("/{round_id}/capacity/override")
def set_round_capacity_override(round_id: str, body: CapacityOverrideIn, user: Annotated[dict, Depends(get_current_user)]):
    """"לאפשר שליחה בכל זאת": requests of an advisor short of time that month go out anyway
    (round_capacity_daily.short_keys skips the line). allow=false cancels it."""
    _require_tasks_manage(user)
    if not _CAPACITY_KEY.fullmatch(body.key):
        raise HTTPException(status_code=422, detail="שורה לא תקינה")
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    overrides = dict(rnd.get("capacity_overrides") or {})
    if body.allow:
        overrides[body.key] = {"by": user["id"], "by_name": user.get("full_name") or user.get("email") or "",
                               "at": datetime.now(timezone.utc).isoformat()}
    else:
        overrides.pop(body.key, None)
    db.table("meeting_rounds").update({"capacity_overrides": overrides}).eq("id", round_id).eq("org_id", user["org_id"]).execute()
    return {"overrides": overrides}


@router.post("/{round_id}/capacity/refresh")
def refresh_round_capacity(round_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """"לבדוק עכשיו": the same check as the daily one, stored and alerted the same way."""
    import round_capacity_daily
    _require_tasks_manage(user)
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    if rnd.get("plan_mode") != "plan":
        raise HTTPException(status_code=422, detail="הבדיקה זמינה רק בסבב לפי תוכנית העבודה")
    out = round_capacity_daily.check_round(db, rnd)
    return {"snapshot": out["snapshot"], "checked_at": out["checked_at"], "plan_mode": "plan",
            "overrides": out["overrides"]}


@router.post("/field-days")
def add_setup_field_days(body: SetupFieldDaysIn, user: Annotated[dict, Depends(get_current_user)]):
    """Field days set while preparing a round (no round yet). They belong to the advisor, like
    every field day (advisor_field_days)."""
    _require_tasks_manage(user)
    db = get_admin_client()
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
    rows = [{"org_id": user["org_id"], "advisor_id": body.advisor_id, "day": d, "round_id": None, "created_by": user["id"], "source": body.source}
            for d in days]
    out = db.table("advisor_field_days").upsert(rows, on_conflict="advisor_id,day", ignore_duplicates=True).execute().data or []
    if body.source is None:
        # Added as a general day: one that already exists for a row becomes general too, so
        # removing it from that row never deletes it.
        db.table("advisor_field_days").update({"source": None}).eq("org_id", user["org_id"]).eq(
            "advisor_id", body.advisor_id).in_("day", days).execute()
    return out


@router.delete("/field-days/{field_day_id}")
def delete_setup_field_day(field_day_id: str, user: Annotated[dict, Depends(get_current_user)], confirm_links: bool = False):
    _require_tasks_manage(user)
    return _delete_field_day(get_admin_client(), user, field_day_id, confirm_links)


class FieldDayTravelIn(BaseModel):
    minutes: int = 0  # 0 = no travel time


@router.patch("/field-days/{field_day_id}/travel")
def set_field_day_travel(field_day_id: str, body: FieldDayTravelIn, user: Annotated[dict, Depends(get_current_user)]):
    """"זמן נסיעה בין פגישות" of one field day: the advisor's meetings that day keep it free around
    them when a school books in person (meeting_booking_router._travel_by_advisor_day) — live, so
    links already sent follow it at once."""
    _require_tasks_manage(user)
    if not 0 <= body.minutes <= 180:
        raise HTTPException(status_code=422, detail="זמן נסיעה בין 0 ל־180 דקות")
    db = get_admin_client()
    if not _field_day_row(db, user, field_day_id):
        raise HTTPException(status_code=404, detail="יום השטח לא נמצא")
    db.table("advisor_field_days").update({"travel_minutes": body.minutes or None}).eq("id", field_day_id).eq("org_id", user["org_id"]).execute()
    return {"id": field_day_id, "travel_minutes": body.minutes or None}


def _field_day_row(db, user: dict, field_day_id: str) -> dict | None:
    rows = db.table("advisor_field_days").select("id, advisor_id, day").eq("id", field_day_id).eq("org_id", user["org_id"]).execute().data or []
    return rows[0] if rows else None


def _delete_field_day(db, user: dict, field_day_id: str, confirm_links: bool) -> dict:
    """An advisor's field day goes — and with it, from every sent link that still offers it
    (field_day_links). Links are touched only once the manager saw them: without confirm_links,
    409 field_day_in_links with the list (FieldDayDeleteDialog)."""
    row = _field_day_row(db, user, field_day_id)
    if not row:
        return {"ok": True}
    day = str(row["day"])[:10]
    hits = field_day_links.affected(db, user["org_id"], row["advisor_id"], day)
    if hits and not confirm_links:
        raise HTTPException(status_code=409, detail={
            "code": "field_day_in_links", "links": hits,
            "message": "כבר נשלחו לבתי ספר קישורים שמציעים את היום הזה"})
    # The links first: if that fails, the day is still there and the delete can simply be retried
    # (the other way round, a failure would leave links offering a day the advisor no longer has).
    touched = field_day_links.remove(db, user["org_id"], row["advisor_id"], day) if hits else 0
    db.table("advisor_field_days").delete().eq("id", field_day_id).eq("org_id", user["org_id"]).execute()
    return {"ok": True, "links_updated": touched}


@router.get("/field-days/{field_day_id}/impact")
def field_day_impact(field_day_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """What deleting this field day would do to sent links (asked before the delete window)."""
    _require_tasks_view(user)
    db = get_admin_client()
    row = _field_day_row(db, user, field_day_id)
    if not row:
        raise HTTPException(status_code=404, detail="יום השטח לא נמצא")
    return {"day": str(row["day"])[:10], "advisor_id": row["advisor_id"],
            "links": field_day_links.affected(db, user["org_id"], row["advisor_id"], str(row["day"])[:10])}


@router.post("/physical-check")
def physical_check(body: PhysicalCheckIn, user: Annotated[dict, Depends(get_current_user)]):
    """The physical schools of a new round whose meeting is a combined גפן+שוטף one (by card
    service type, or the round's own type) with different גפן and שוטף advisors — the creation
    window asks, per school, which of them goes out to the school."""
    _require_tasks_manage(user)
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
    _require_tasks_manage(user)
    _validate_dates(body.start_date, body.end_date)
    requirement = _validate_requirement(body.requirement, get_admin_client(), user["org_id"])
    db = get_admin_client()
    existing = None
    if body.round_id:
        existing = _get_round(db, user, body.round_id)
    # The fetch below keeps only this org's active schools.
    school_ids = body.only_school_ids if body.only_school_ids is not None else body.manual_school_ids
    if school_ids is None:
        school_ids, _entries = _audience(user["org_id"], body.criteria, body.academic_year, None, [])
    exclusions = _clean_exclusions(db, user["org_id"], body.advisor_exclusions) or None
    rnd_like = {"academic_year": body.academic_year, "start_date": body.start_date, "end_date": body.end_date,
                "requirement": requirement, "advisor_exclusions": exclusions, "plan_mode": "plan",
                "part_additions": _clean_part_additions(db, user["org_id"], body.part_additions, school_ids)}
    start, end = date.fromisoformat(body.start_date), date.fromisoformat(body.end_date)
    same_dates = bool(existing) and existing["start_date"] == body.start_date and existing["end_date"] == body.end_date
    saved = (existing or {}).get("school_plan") or {}
    rules = _round_rules(db, user["org_id"], body.meeting_rules)
    decisions = {**((existing or {}).get("counted_meetings") or {}), **body.counted_meetings}
    schools, meetings_by_school, year_map, cond = _plan_inputs(user["org_id"], rnd_like, school_ids)
    checked = _check_meetings(db, schools, meetings_by_school, year_map, body.academic_year)
    if existing:
        rules = meeting_rules.normalize_round_rules(body.meeting_rules) or existing.get("meeting_rules")
    rows = []
    for school in schools:
        sid = school["id"]
        year_row = year_map.get(sid) or {}
        card = year_row.get("meeting_plan")
        parts = {}
        for part in _school_parts(cond, school, year_row):
            snap = meeting_plan.snapshot_part(card, part, body.academic_year, start, end)
            prev = (saved.get(sid) or {}).get(part)
            entry = dict(snap or {"planned_before": 0, "planned_in": None, "offer": False, "manual": True})
            card_months = meeting_plan.months_in(card, part, body.academic_year, start, end) if snap is not None else None
            entry["months"] = card_months
            if isinstance(prev, dict):
                entry["offer"] = bool(prev.get("offer"))
                if same_dates or prev.get("manual"):
                    entry["planned_in"] = prev.get("planned_in")
                    # A round from before the months has a number only: no months to show.
                    entry["months"] = prev.get("months") if isinstance(prev.get("months"), dict) else (
                        card_months if prev.get("planned_in") == (snap or {}).get("planned_in") else None)
            held = meeting_plan.held_before(
                checked.get(sid, []), part, body.academic_year, start, None if snap is None else entry["planned_before"],
                rules, year_row, _today(), decisions)
            # The round's own meetings whose date already passed and that nobody marked as held.
            rule = meeting_rules.rule_for(rules, meeting_rules.clean_or_none((card or {}).get("rules")))
            in_round_questions = []
            for m in meetings_by_school.get(sid, []):
                if (m.get("meeting_service_type") in meeting_plan.PART_MEETING_TYPES[part] and m.get("status") == "scheduled"
                        and body.start_date <= (m.get("meeting_date") or "")[:10] <= body.end_date
                        and meeting_rules.check(m, rule, _today(), decisions) == "ask_status"):
                    in_round_questions.append(meeting_rules.question(m, "ask_status"))
            parts[part] = {
                "has_card_plan": snap is not None,
                "card_planned_in": (snap or {}).get("planned_in"),
                "card_months": card_months, "months": entry.get("months"),
                "physical": prev.get("physical") if isinstance(prev, dict) and isinstance(prev.get("physical"), list) else None,
                "physical_counts": prev.get("physical_counts") if isinstance(prev, dict) and isinstance(prev.get("physical_counts"), dict) else None,
                "field_days": prev.get("field_days") if isinstance(prev, dict) and isinstance(prev.get("field_days"), dict) else None,
                "field_day_offer": prev.get("field_day_offer") if isinstance(prev, dict) and isinstance(prev.get("field_day_offer"), dict) else None,
                "field_day_offer_hours": prev.get("field_day_offer_hours") if isinstance(prev, dict) and isinstance(prev.get("field_day_offer_hours"), dict) else None,
                "field_day_hours": prev.get("field_day_hours") if isinstance(prev, dict) and isinstance(prev.get("field_day_hours"), dict) else None,
                # Booked for after the round (the "נשארו לשאר השנה" of the table counts them as used).
                "after_round": sum(1 for m in meetings_by_school.get(sid, [])
                                   if m.get("meeting_service_type") in meeting_plan.PART_MEETING_TYPES[part]
                                   and m.get("status") in ("scheduled", "completed") and (m.get("meeting_date") or "")[:10] > body.end_date),
                "planned_before": entry.get("planned_before") or 0, "planned_in": entry.get("planned_in"),
                "offer": bool(entry.get("offer")), "held": held,
                "carried": held["gap"], "ahead": held["surplus"], "questions": held["questions"] + in_round_questions,
                "allocation": year_row.get(f"meeting_allocation_{part}") if part in meeting_plan.PLAN_TYPES else None,
                "physical_months": meeting_plan.physical_in(card, part, body.academic_year, start, end),
            }
        card_parts = meeting_plan.MEETING_TYPE_PARTS.get(year_row.get("service_type") or "", [])
        rows.append({"school_id": sid, "school_name": school.get("name"), "city": school.get("city"),
                     "district": school.get("district"),  # the table's "מחוז" column (display only)
                     # One combined גפן+שוטף meeting: the table shows its two parts as one cell
                     # (both parts get the same settings; the send splits by meeting_plan.combined_split).
                     "combined": "gefen_current" in _school_types(cond, school, year_row),
                     "symbol": school.get("symbol"), "authority": school.get("authority"),
                     "card_service_type": year_row.get("service_type"), "parts": parts,
                     # Every part of the card's service type, also those the round doesn't ask (shown greyed).
                     "card_parts": card_parts,
                     # The card's work plan for the whole year ({part: {"MM": n}}), also for the parts its
                     # advisors book on their own — the table compares it with the allocation ("כדאי
                     # לבדוק") and tells a school with no meeting in the round why. Display only.
                     "card_year": {part: {m: n for m, n in ((card or {}).get(part) or {}).items() if n}
                                   for part in dict.fromkeys([*card_parts, *parts]) if part in meeting_plan.PLAN_TYPES},
                     "separate_parts": _separate_part_advisors(school, card_parts, set(parts), exclusions),
                     "allocations": {p: year_row.get(f"meeting_allocation_{p}") for p in meeting_plan.PLAN_TYPES},
                     # "הוסף בכל זאת": the parts added to this round only, and what the card has for any
                     # part (its advisors of that type, its length) as the add window's defaults.
                     "added_parts": sorted(((rnd_like.get("part_additions") or {}).get(sid) or {}).keys()),
                     "card_defaults": {part: {
                         "advisor_ids": task_logic.school_advisor_lists(school).get("gefen" if part == "takuma" else part) or [],
                         "length": sum(year_row.get(f) or 0 for f in _DURATION_FIELDS.get(part, [])) or None,
                     } for part in task_logic.ADVISOR_EXCLUSION_TYPES}})
    rows.sort(key=lambda r: r["school_name"] or "")
    advisor_ids = list({a for r in rows for ids in r["separate_parts"].values() for a in ids})
    names: dict[str, str] = {}
    if advisor_ids:
        try:
            names = {p["id"]: p.get("full_name") or p.get("email") or ""
                     for p in db.table("profiles").select("id, full_name, email").in_("id", advisor_ids).execute().data or []}
        except Exception as exc:
            logger.warning("plan_preview advisor names failed (non-fatal): %s", exc)
    for r in rows:
        r["separate_parts"] = {part: [names.get(a, "") for a in ids] for part, ids in r["separate_parts"].items()}
    overlaps = []
    months = [{"month": m, "start": max(meeting_plan.month_date(body.academic_year, m), start).isoformat(),
               "end": min(meeting_plan.month_end(body.academic_year, m), end).isoformat()}
              for m in meeting_plan.round_months(body.academic_year, start, end)]
    if body.only_school_ids is not None:
        return {"schools": rows, "overlaps": overlaps, "months": months}
    try:
        overlaps = _overlapping_rounds(db, user["org_id"], body.academic_year, body.start_date, body.end_date,
                                       school_ids, body.round_id, requirement["meeting_service_type"])
    except Exception as exc:
        logger.warning("plan_preview overlap check failed (non-fatal): %s", exc)
    return {"schools": rows, "overlaps": overlaps, "months": months}


@router.post("/{round_id}/plan-refresh")
def refresh_round_plan(round_id: str, body: PlanRefreshIn, user: Annotated[dict, Depends(get_current_user)]):
    """"התוכנית בכרטיס השתנתה" → take these schools' numbers from their cards again (each one's
    offer/defer answer is kept; a number typed in for a part with no plan stays until the card has one)."""
    _require_tasks_manage(user)
    db = get_admin_client()
    rnd = _get_round(db, user, round_id)
    if rnd.get("plan_mode") != "plan":
        raise HTTPException(status_code=422, detail="הסבב אינו לפי תוכנית העבודה")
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
    return _save_round(db, user, rnd, {
        "school_plan": school_plan, "updated_at": datetime.now(timezone.utc).isoformat(),
    }, body.conflict_resolutions)


@router.get("/meeting-rules")
def get_round_meeting_rules(user: Annotated[dict, Depends(get_current_user)]):
    """The org's rule a new round starts from (null = none yet), and whether the caller may save it."""
    _require_tasks_view(user)
    from routers.org_settings_router import _access
    db = get_admin_client()
    return {"rule": _org_rule(db, user["org_id"]), "can_edit": _access(db, user)[1]}


@router.post("/{round_id}/meeting-decision")
def decide_meeting(round_id: str, body: MeetingDecisionIn, user: Annotated[dict, Depends(get_current_user)]):
    """"להחשיב?" — whether one recorded meeting of a school of the round counts, whatever its length."""
    _require_tasks_manage(user)
    with booking_lock.booking_locks([f"round-save:{round_id}"]):
        db = get_admin_client()
        rnd = _get_round(db, user, round_id)
        rows = db.table("meetings").select("id, school_id").eq("id", body.meeting_id).execute().data or []
        if not rows or rows[0]["school_id"] not in set(rnd.get("school_ids") or []):
            raise HTTPException(status_code=404, detail="הפגישה לא נמצאה")
        decisions = dict(rnd.get("counted_meetings") or {})
        if body.counts is None:
            decisions.pop(body.meeting_id, None)
        else:
            decisions.update(_clean_decisions(db, rnd.get("school_ids") or [], {body.meeting_id: body.counts}) or {})
        saved = db.table("meeting_rounds").update({
            "counted_meetings": decisions, "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", round_id).eq("org_id", user["org_id"]).execute().data[0]
    _refresh_round_tasks(db, user["org_id"], round_id)
    return {"counted_meetings": saved.get("counted_meetings") or {}}


@router.get("/membership-alerts")
def get_membership_alerts(user: Annotated[dict, Depends(get_current_user)]):
    """The caller's open alerts on schools that left a round by themselves (polled by the Sidebar,
    which pops them up): [{notification_id, round_id, round_name, items}]. By what is still undecided,
    not by what was read — "mark all as read" never buries a decision. Never raises."""
    try:
        db = get_admin_client()
        # An advisor creates rounds only with "הרשאות ניהול" → משימות; the popup decides through
        # POST /{id}/membership-decision, which needs the manage action.
        if not admin_access.has_admin_access(db, user, "admin_tasks_manage"):
            return []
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
    _require_tasks_manage(user)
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
    _require_tasks_view(user)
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
    return {"round": _without_capacity_data(rnd), **result, "advisor_names": advisor_names}


@router.patch("/{round_id}")
def update_round(round_id: str, body: RoundPatchIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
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
    if body.meeting_rules is not None:
        try:
            patch["meeting_rules"] = meeting_rules.normalize_round_rules(body.meeting_rules)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="כלל הפגישות לא תקין")
    if body.requirement is not None:
        patch["requirement"] = _validate_requirement(body.requirement, get_admin_client(), user["org_id"])
    members = set(rnd.get("school_ids") or [])
    if body.criteria is not None or body.manual_school_ids is not None:
        school_ids, manual_entries = _audience(
            user["org_id"], body.criteria, rnd["academic_year"], body.manual_school_ids, body.manual_add_ids)
        if not school_ids:
            raise HTTPException(status_code=422, detail="אין בתי ספר שעונים על הסינון")
        members = set(school_ids)
        patch["school_ids"] = school_ids
        patch["auto_removed"] = round_membership.entries_after_manual_change(rnd, school_ids, rebuilt=True) or manual_entries
        patch["criteria"] = None if body.manual_school_ids is not None else (body.criteria or {})
        # Kept only for schools still in the round.
        patch["excluded_school_ids"] = [sid for sid in rnd.get("excluded_school_ids") or [] if sid in members]
        patch["physical_school_ids"] = [sid for sid in rnd.get("physical_school_ids") or [] if sid in members]
        patch["physical_visitors"] = {sid: v for sid, v in (rnd.get("physical_visitors") or {}).items() if sid in members}
        patch["part_exclusions"] = {sid: v for sid, v in (rnd.get("part_exclusions") or {}).items() if sid in members} or None
        patch["part_additions"] = {sid: v for sid, v in (rnd.get("part_additions") or {}).items() if sid in members} or None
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
    if body.part_additions is not None:
        patch["part_additions"] = _clean_part_additions(
            db, user["org_id"], body.part_additions, patch.get("school_ids") or meeting_rounds.round_school_ids(rnd))
    if body.advisor_choices is not None:
        # The setup screen sends every answer of the round's schools; answers given by its tasks
        # (_merge_round_advisor_choices) for schools it didn't send stay.
        patch["advisor_choices"] = {**(rnd.get("advisor_choices") or {}), **_clean_advisor_choices(
            db, user["org_id"], body.advisor_choices, patch.get("school_ids") or meeting_rounds.round_school_ids(rnd))}
    if body.field_exempt_advisor_ids is not None:
        ids = list(dict.fromkeys(body.field_exempt_advisor_ids))
        allowed = {r["id"] for r in db.table("profiles").select("id").eq("org_id", user["org_id"]).in_("id", ids).execute().data or []} if ids else set()
        patch["field_exempt_advisor_ids"] = [aid for aid in ids if aid in allowed]
    if rnd.get("plan_mode") == "plan":
        merged = {**rnd, **patch}
        dates_same = merged["start_date"] == rnd["start_date"] and merged["end_date"] == rnd["end_date"]
        reshaped = ("requirement" in patch or "advisor_exclusions" in patch or "school_ids" in patch
                    or "part_additions" in patch
                    or not dates_same)
        if body.school_plan is not None or reshaped:
            plan, _missing = _build_school_plan(
                user["org_id"], merged, merged.get("school_ids") or [], body.school_plan,
                rnd.get("school_plan") or {}, dates_same and "requirement" not in patch,
                # The manager just went through the check again; otherwise what was fixed stays.
                keep_carried=body.school_plan is None and dates_same,
            )
            # Schools still without numbers show as "חסרה תוכנית" on the dashboard.
            patch["school_plan"] = plan
            derived = meeting_rounds.derived_physical_school_ids(plan)
            if derived is not None:
                patch["physical_school_ids"] = derived
                patch["physical_visitors"] = {}
    if not patch:
        return rnd
    patch["updated_at"] = datetime.now(timezone.utc).isoformat()
    saved = _save_round(db, user, rnd, patch, body.conflict_resolutions)
    if "part_additions" in patch and (patch["part_additions"] or None) != (rnd.get("part_additions") or None):
        _restamp_part_additions(db, user["org_id"], round_id, saved.get("part_additions"))
    gc_keys = ("gefen_current_same_split", "gefen_current_split_by_school")
    if "requirement" in patch and any((patch["requirement"] or {}).get(k) != (rnd.get("requirement") or {}).get(k) for k in gc_keys):
        _restamp_gefen_current(db, user["org_id"], round_id, saved.get("requirement"))
    return saved


def _restamp_gefen_current(db, org_id: str, round_id: str, requirement: dict | None) -> None:
    """The round's גפן+שוטף choices changed: every task of the round follows them at once
    (tasks_router._stamp_gefen_current_choices on each meeting condition)."""
    tasks = db.table("org_tasks").select("*").eq("round_id", round_id).eq("org_id", org_id).execute().data or []
    for task in tasks:
        criteria = copy.deepcopy(task.get("success_criteria") or {})
        conds = [c for g in criteria.get("groups") or [] for c in g.get("conditions") or [] if c.get("type") == "meeting"]
        if not conds:
            continue
        for c in conds:
            _tasks_router._stamp_gefen_current_choices(c, requirement)
        db.table("org_tasks").update({"success_criteria": criteria}).eq("id", task["id"]).execute()
        try:
            task_logic.recompute_task_status_and_cache(db, org_id, {**task, "success_criteria": criteria})
        except Exception as exc:
            logger.warning("gefen+current restamp progress refresh failed (non-fatal, next cron run): %s", exc)


def _restamp_part_additions(db, org_id: str, round_id: str, additions: dict | None) -> None:
    """"הוסף בכל זאת" changed: every task of the round asks by it at once (school_part_additions on
    its meeting conditions — sends, reminders, progress and the pre-check follow). A part no longer
    added was already handled by _save_round's conflicts (its open requests removed)."""
    tasks = db.table("org_tasks").select("*").eq("round_id", round_id).eq("org_id", org_id).execute().data or []
    for task in tasks:
        criteria = copy.deepcopy(task.get("success_criteria") or {})
        changed = False
        for g in criteria.get("groups") or []:
            for c in g.get("conditions") or []:
                if c.get("type") != "meeting":
                    continue
                if additions:
                    c["school_part_additions"] = additions
                else:
                    c.pop("school_part_additions", None)
                changed = True
        if not changed:
            continue
        db.table("org_tasks").update({"success_criteria": criteria}).eq("id", task["id"]).execute()
        try:
            task_logic.recompute_task_status_and_cache(db, org_id, {**task, "success_criteria": criteria})
        except Exception as exc:
            logger.warning("part additions progress refresh failed (non-fatal, next cron run): %s", exc)


@router.patch("/{round_id}/part-exclusions/{school_id}")
def set_round_part_exclusions(
    round_id: str, school_id: str, body: PartExclusionsIn, user: Annotated[dict, Depends(get_current_user)],
):
    """"פגישה לא נדרשת בסבב" — which parts of its card's meetings the round doesn't need from one
    school (task_logic.apply_part_exclusions). Applies at once to every task of the round: their
    meeting conditions are restamped (school_part_exclusions — progress, sends, reminders and the
    pre-check follow it), and requests their links still offer the school for those parts, not
    booked yet, are removed (_tasks_router._drop_self_scheduled_ranges). Booked meetings stay."""
    _require_tasks_manage(user)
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
    _require_tasks_manage(user)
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
    _require_tasks_manage(user)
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
    _require_tasks_manage(user)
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
        per_meeting = meeting_rounds.derived_physical_school_ids(rnd.get("school_plan")) is not None
        fresh, _missing = _build_school_plan(user["org_id"], rnd, added, None, None, False,
                                             default_physical=per_meeting) if added else ({}, [])
        patch["school_plan"] = {**previous, **fresh}
        derived = meeting_rounds.derived_physical_school_ids(patch["school_plan"])
        if derived is not None:
            patch["physical_school_ids"] = derived
    return _save_round(db, user, rnd, patch, body.conflict_resolutions)


@router.get("/{round_id}/conflicts")
def get_round_conflicts(round_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """What the round's live tasks ask beyond the round and nobody decided on yet, and what was
    kept as an exception (the dashboard's "בעיות" bar). Non-critical: empty on failure."""
    _require_tasks_view(user)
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
    _require_tasks_manage(user)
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
    _require_tasks_manage(user)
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
    _require_tasks_view(user)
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
        # The in-person meetings this school still lacks (each school's own count in a round by plan).
        lacking = [p for p in s["parts"] if p["physical"] and p["booked"] < p["required"]]
        minutes_of = [(p["advisor_ids"], (p["required"] - p["booked"]) * (sum(row.get(f) or 60 for f in _DURATION_FIELDS.get(p["type"], [])) or 60))
                      for p in lacking]
        # Only the advisors who actually go to this school (when the round recorded who does).
        visiting = [aid for aid in s["advisor_ids"] if aid in visitors[s["school_id"]]] if s["school_id"] in visitors else s["advisor_ids"]
        for aid in visiting or ["__none__"]:
            a = advisors.setdefault(aid, {"advisor_id": aid, "schools": [], "minutes": 0, "days": []})
            a["schools"].append({"school_id": s["school_id"], "school_name": s["school_name"], "city": s.get("city"), "status": s["status"]})
            # Only the meetings this advisor takes part in (a meeting with no advisor yet: whoever visits).
            a["minutes"] += sum(n for ids, n in minutes_of if aid in ids or not ids or aid == "__none__")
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
    _require_tasks_manage(user)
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
def delete_round_field_day(round_id: str, field_day_id: str, user: Annotated[dict, Depends(get_current_user)],
                           confirm_links: bool = False):
    _require_tasks_manage(user)
    db = get_admin_client()
    _get_round(db, user, round_id)
    return _delete_field_day(db, user, field_day_id, confirm_links)
