""""סבב פגישות" — a folder with a goal: which schools need which meeting(s) in a period, and
where each of them stands. The tasks inside a round (org_tasks.round_id) are ordinary meeting
tasks; this module only reads them.

A school's need is one meeting condition built from the round's requirement (type — including
"לפי סוג שירות", see task_logic.expand_meeting_condition — count, and the round's dates), and
it is evaluated with exactly the code a task's progress uses, so a meeting booked in any way
(link, phone, Outlook, another task) counts. The rest of the status comes from the round's own
tasks: the latest request each school got and whether its link was opened.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

import advisor_pending
import meeting_plan
import meeting_rules
import task_logic

_log = logging.getLogger(__name__)

# The order is the funnel's; a school's status is the first that applies.
STATUSES = ("done", "booked", "partial", "opened", "requested", "problem", "advisor_pending", "untouched",
            "self_scheduled", "not_needed", "excluded")
_REQUEST_PROBLEM_SKIPS = {"missing_contact", "coordinator_conflict", "incomplete_meeting_config", "opted_out", "capacity_short"}
# Card advisor lists each meeting type's advisor comes from (takuma: the גפן list).
_ADVISOR_LISTS = {"gefen": ["gefen"], "current": ["current"], "district": ["district"],
                  "takuma": ["gefen"], "gefen_current": ["gefen", "current"]}


def round_condition(rnd: dict) -> dict:
    """The meeting condition every school of the round must satisfy."""
    req = rnd.get("requirement") or {}
    cond = {
        "type": "meeting",
        "meeting_service_type": req.get("meeting_service_type"),
        "gefen_current_split": req.get("gefen_current_split"),
        "gefen_current_same_split": req.get("gefen_current_same_split"),
        "gefen_current_split_by_school": req.get("gefen_current_split_by_school") or None,
        "date_segments": [{"date_from": rnd["start_date"], "date_to": rnd["end_date"]}],
        "stage_scope": req.get("stage_scope"),
        "stage_scope_by_school": req.get("stage_scope_by_school") or None,
        "explicit_stage_scope_only": True,
    }
    count = int(req.get("count_per_school") or 1)
    if count > 1 and rnd.get("plan_mode") != "plan":
        cond["required_count"] = count
    if rnd.get("advisor_exclusions"):
        cond["advisor_exclusions"] = rnd["advisor_exclusions"]
    if rnd.get("part_exclusions"):
        cond["school_part_exclusions"] = rnd["part_exclusions"]
    if rnd.get("part_additions"):
        cond["school_part_additions"] = rnd["part_additions"]
    counting = round_counting(rnd)
    if counting:
        cond["counting"] = counting
    return cond


def round_counting(rnd: dict) -> dict | None:
    """Which meetings fill the round's needs (meeting_rules); None = all of them (older rounds)."""
    if not (rnd.get("meeting_rules") or {}).get("rule"):
        return None
    return {"rules": rnd["meeting_rules"], "decisions": rnd.get("counted_meetings") or {}}


def round_school_ids(rnd: dict) -> list[str]:
    excluded = set(rnd.get("excluded_school_ids") or [])
    return [sid for sid in (rnd.get("school_ids") or []) if sid not in excluded]


def _fetch_round_requests(db, round_id: str) -> tuple[list[dict], dict[str, dict], dict[str, dict], dict[str, dict]]:
    """The round's tasks, each school's latest request message, the tokens of those messages,
    and each school's latest skip note — one query per table."""
    tasks = (
        db.table("org_tasks").select("id, name, status, created_at, success_criteria")
        .eq("round_id", round_id).execute().data or []
    )
    task_ids = [t["id"] for t in tasks]
    latest_msg: dict[str, dict] = {}
    tokens: dict[str, dict] = {}
    notes: dict[str, dict] = {}
    if not task_ids:
        return tasks, latest_msg, tokens, notes
    msgs = (
        db.table("org_task_messages")
        .select("task_id, school_id, status, sent_at, created_at, booking_token_id")
        .in_("task_id", task_ids).order("created_at", desc=True).execute().data or []
    )
    by_school: dict[str, list[dict]] = {}
    for m in msgs:
        by_school.setdefault(m["school_id"], []).append(m)
    for sid, rows in by_school.items():
        # Each task's own request too: what is still missing may have been asked by another task.
        per_task = [school_request_message([m for m in rows if m["task_id"] == tid]) for tid in {m["task_id"] for m in rows}]
        latest_msg[sid] = {**school_request_message(rows), "by_task": per_task}
    token_ids = list({m["booking_token_id"] for row in latest_msg.values() for m in [row, *row["by_task"]]
                      if m.get("booking_token_id")})
    if token_ids:
        rows = (
            db.table("meeting_booking_tokens").select("id, first_viewed_at, expires_at, closed_message, dropped_keys")
            .in_("id", token_ids).execute().data or []
        )
        tokens = {t["id"]: t for t in rows}
    note_rows = (
        db.table("org_task_school_notes").select("task_id, school_id, skip_reason, updated_at")
        .in_("task_id", task_ids).execute().data or []
    )
    for n in sorted(note_rows, key=lambda r: r.get("updated_at") or "", reverse=True):
        if n.get("skip_reason"):
            notes.setdefault(n["school_id"], n)
    return tasks, latest_msg, tokens, notes


# A message never sent (stopped by the last check before sending — e.g. its link asked only for
# what was booked meanwhile — or opted out) isn't the school's request; ranked below every other.
_NOT_A_REQUEST = {"skipped"}
_REQUEST_STATUS_RANK = {"sent": 0, "outlook_pending": 1, "sending": 2, "pending": 3, "failed": 4}


def school_request_message(rows: list[dict]) -> dict:
    """The message that stands for a school's request in the round. A send can create several
    messages for one school at the same instant (one per coordinator — e.g. the גפן request to the
    principal and the שוטף one to the secretary), so "the latest" alone is a coin toss: the newest
    message that was not skipped wins, and among messages of the same moment the one actually sent."""
    candidates = [m for m in rows if m.get("status") not in _NOT_A_REQUEST] or rows
    # max() keeps the first of equal timestamps, so rank the statuses first.
    ranked = sorted(candidates, key=lambda m: _REQUEST_STATUS_RANK.get(m.get("status"), 9))
    return max(ranked, key=lambda m: m.get("created_at") or "")


def _all_token_ids(db, task_ids: list[str]) -> set[str]:
    if not task_ids:
        return set()
    rows = db.table("meeting_booking_tokens").select("id").in_("task_id", task_ids).execute().data or []
    return {r["id"] for r in rows}


def _advisor_ids_for(school: dict, types: list[str]) -> list[str]:
    out: list[str] = []
    for t in types:
        for lst in _ADVISOR_LISTS.get(t, []):
            for aid in school.get(f"advisor_{lst}") or []:
                if aid not in out:
                    out.append(aid)
    return out


def chosen_part_advisors(card_ids: list[str], part: str, choices: dict | None) -> list[str]:
    """One part's card advisors narrowed by the round's answer to "which of them" (advisor_choices
    of the school — any division key, or the combined גפן+שוטף key for a גפן/שוטף part). No answer
    (or one naming nobody still on the card) = all of them, as before."""
    if len(card_ids) < 2 or not choices:
        return card_ids
    keys = {part, "gefen_current"} if part in ("gefen", "current") else {part}
    picked = {a for k, ids in choices.items() if str(k).partition("@")[0] in keys for a in ids or []}
    return [a for a in card_ids if a in picked] or card_ids


def advisor_choice_questions(rnd: dict, school: dict, year_row: dict | None, choices: dict | None) -> list[dict]:
    """The round's "which of the card's advisors" questions for one school — exactly the keys its
    tasks ask (_check_meeting_problems / _build_meeting_ranges: the round's parts after exclusions,
    per division range), each with `chosen` from `choices` (None = still open). Asked in the round
    setup's "יועצים" step, before the round's field days and capacity are worked out."""
    cond = round_condition(rnd)
    expanded, _reason = task_logic.expand_for_school_reason(cond, school, year_row)
    lists = task_logic.school_advisor_lists(school)
    out: dict[str, dict] = {}
    for c in expanded:
        if c.get("added_by_round"):
            continue
        for scope in task_logic.range_split_scopes(school, task_logic.effective_stage_scope(c, school)):
            for part, ids in task_logic.advisor_choice_parts(lists, c["meeting_service_type"], c.get("exclude_advisor_ids")):
                key = task_logic.advisor_choice_key(part, scope)
                if len(ids) < 2 or key in out:
                    continue
                chosen = [a for a in (choices or {}).get(key) or [] if a in ids]
                out[key] = {"key": key, "part": part, "part_label": task_logic.ADVISOR_CHOICE_PART_LABELS[part],
                            "stage_scope": scope, "advisor_ids": ids, "chosen": chosen or None}
    return list(out.values())


def marks_per_meeting(rnd: dict, school_id: str) -> bool:
    """The round marks this school's meetings as physical / remote one by one (school_plan[sid][part]
    ["physical"], rounds set up by month). Older rounds mark whole schools (physical_school_ids)."""
    entry = (rnd.get("school_plan") or {}).get(school_id) or {}
    return any(isinstance(e, dict) and isinstance(e.get("physical"), list) for e in entry.values())


# --- "להחיל" of "מה אם" (3ב-3ב): an advisor / a meeting length for this round only -------------
# school_plan[sid][part].advisor_swap = {from: to} and .lengths = {"MM": minutes}. The card never
# changes. EVERY place that works out a round's advisors or meeting length goes through these two:
# the check (rounds_router.capacity_for), the dashboard (school_status → round_advisors_on_row), the
# field-day board, and sending (tasks_router._round_plan_requests).

def plan_advisors(plan: dict | None, school_id: str, parts, advisor_ids: list[str]) -> list[str]:
    """The advisors of a meeting of these parts in the round: the card's, with the round's swaps."""
    out = list(advisor_ids or [])
    for part in parts or []:
        swap = (((plan or {}).get(school_id) or {}).get(part) or {}).get("advisor_swap") or {}
        out = [swap.get(a, a) for a in out]
    return list(dict.fromkeys(out))


def plan_length(plan: dict | None, school_id: str, parts, month: str | None) -> int | None:
    """The round's own length of a meeting of these parts in that month (None = the card's)."""
    for part in parts or []:
        n = ((((plan or {}).get(school_id) or {}).get(part) or {}).get("lengths") or {}).get(month or "")
        if n:
            return int(n)
    return None


def round_advisors_on_row(rnd: dict, row: dict) -> dict:
    """A school's row in the round, its advisors per the round's swaps."""
    plan = rnd.get("school_plan") or {}
    if not any((e or {}).get("advisor_swap") for e in (plan.get(row["school_id"]) or {}).values() if isinstance(e, dict)):
        return row
    for p in row.get("parts") or []:
        p["advisor_ids"] = plan_advisors(plan, row["school_id"], task_logic.meeting_parts(p["type"]), p["advisor_ids"])
    row["advisor_ids"] = list(dict.fromkeys(a for p in row.get("parts") or [] for a in p["advisor_ids"])) or \
        plan_advisors(plan, row["school_id"], list(plan.get(row["school_id"]) or {}), row.get("advisor_ids") or [])
    return row


def physical_parts(rnd: dict, school_id: str) -> set[str] | None:
    """The parts with at least one in-person meeting in the round, or None for a round that marks
    whole schools."""
    if not marks_per_meeting(rnd, school_id):
        return None
    entry = (rnd.get("school_plan") or {}).get(school_id) or {}
    return {p for p, e in entry.items() if isinstance(e, dict) and e.get("physical")}


def marked_physical(rnd: dict, school_id: str, parts: list[str], month: str | None) -> bool:
    """Whether the round holds this meeting in person: the month marked 🏫 for one of its parts (a
    combined גפן+שוטף meeting — either part; a whole-round request, month None — never), or, in a
    round that marks whole schools, the school being physical. Who of its advisors actually goes
    is decided after (visiting_advisors)."""
    if not marks_per_meeting(rnd, school_id):
        return school_id in set(rnd.get("physical_school_ids") or [])
    if month is None:
        return False
    entry = (rnd.get("school_plan") or {}).get(school_id) or {}
    return any(month in ((entry.get(p) or {}).get("physical") or []) for p in parts)


def part_physical_count(e: dict | None, month: str | None) -> int | None:
    """How many of a part's meetings in a month are in person: 0 for a month not marked 🏫; the
    month's physical_counts[month] (capped at its meetings); None = all of them — a 🏫 month
    without a count (rounds before the count existed)."""
    e = e if isinstance(e, dict) else {}
    if month is None or month not in (e.get("physical") or []):
        return 0
    k = (e.get("physical_counts") or {}).get(month)
    if k is None:
        return None
    n = (e.get("months") or {}).get(month)
    return max(0, min(int(k), int(n))) if n is not None else max(0, int(k))


def physical_count(rnd: dict, school_id: str, parts: list[str], month: str | None) -> int | None:
    """How many meetings of these parts in that month the round holds in person (a combined
    גפן+שוטף meeting — the higher of its parts); None = every one of them. A round that marks
    whole schools: None for a physical school, else 0."""
    if not marks_per_meeting(rnd, school_id):
        return None if school_id in set(rnd.get("physical_school_ids") or []) else 0
    entry = (rnd.get("school_plan") or {}).get(school_id) or {}
    counts = [part_physical_count(entry.get(p), month) for p in parts]
    if None in counts:
        return None
    return max(counts, default=0)


def physical_split(rnd: dict, school_id: str, parts: list[str], month: str | None, total: int,
                   booked_physical: int = 0) -> int:
    """Of `total` requests still to send for one month, how many are in person: the month's count
    minus the in-person meetings already booked in it, never more than `total`."""
    k = physical_count(rnd, school_id, parts, month)
    if k is None:
        return total
    return max(0, min(total, k - booked_physical))


def assigned_field_days(rnd: dict, school_id: str, parts: list[str], month: str | None) -> list[str] | None:
    """The field days an in-person meeting may be booked on, as assigned in the round's "ימי שטח"
    board (school_plan[sid][part].field_days[month]; a combined meeting — any of its parts'), or
    None when the round doesn't assign days (any field day of its advisors, as before)."""
    entry = (rnd.get("school_plan") or {}).get(school_id) or {}
    lists = [((entry.get(p) or {}).get("field_days")) for p in parts]
    if not any(isinstance(x, dict) for x in lists) or month is None:
        return None
    return sorted({d for x in lists if isinstance(x, dict) for d in (x.get(month) or [])})


def _hhmm(value) -> int | None:
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":" or not (value[:2] + value[3:]).isdigit():
        return None
    h, m = int(value[:2]), int(value[3:])
    return h * 60 + m if h < 24 and m < 60 else None


def clean_field_day_hours(hours, days_by_month: dict[str, list[str]], limit: dict | None = None) -> dict:
    """{"MM": {"YYYY-MM-DD": ["HH:MM", "HH:MM"]}} kept only for the given days, with a valid
    start before its end; cut to `limit` (the row's hours, same shape) where it has that day."""
    out: dict = {}
    if not isinstance(hours, dict):
        return out
    for month, days in days_by_month.items():
        given = hours.get(month)
        if not isinstance(given, dict):
            continue
        for day in days:
            pair = given.get(day)
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                continue
            lo, hi = _hhmm(pair[0]), _hhmm(pair[1])
            bound = ((limit or {}).get(month) or {}).get(day)
            if bound and lo is not None and hi is not None:
                b_lo, b_hi = _hhmm(bound[0]), _hhmm(bound[1])
                if b_lo is not None and b_hi is not None:
                    lo, hi = max(lo, b_lo), min(hi, b_hi)
            if lo is None or hi is None or lo >= hi:
                continue
            out.setdefault(month, {})[day] = [f"{lo // 60:02d}:{lo % 60:02d}", f"{hi // 60:02d}:{hi % 60:02d}"]
    return out


def assigned_field_day_hours(rnd: dict, school_id: str, parts: list[str], month: str | None) -> dict[str, list[str]]:
    """The hours an in-person meeting may be booked in on each of its assigned field days
    ({"YYYY-MM-DD": ["HH:MM", "HH:MM"]}): the school's own hours (field_day_hours), else its row's
    on the "ימי שטח" board (field_day_offer_hours); a day with neither = the whole working day."""
    entry = (rnd.get("school_plan") or {}).get(school_id) or {}
    out: dict[str, list[str]] = {}
    if month is None:
        return out
    for field in ("field_day_offer_hours", "field_day_hours"):  # the school's own wins
        for p in parts:
            given = ((entry.get(p) or {}).get(field) or {})
            if isinstance(given, dict) and isinstance(given.get(month), dict):
                out.update(given[month])
    days = set(assigned_field_days(rnd, school_id, parts, month) or [])
    return {d: h for d, h in out.items() if d in days}


def derived_physical_school_ids(school_plan: dict | None) -> list[str] | None:
    """A round marking each meeting: its in-person schools (any marked meeting), kept in
    physical_school_ids so every reader of it works as before. None when nothing is marked per meeting."""
    plan = school_plan or {}
    if not any(isinstance(e, dict) and isinstance(e.get("physical"), list) for parts in plan.values() for e in parts.values()):
        return None
    return [sid for sid, parts in plan.items() if any(isinstance(e, dict) and e.get("physical") for e in parts.values())]


def visiting_advisors(advisor_ids: list[str], exempt: set[str] | None, visitors: list[str] | None) -> list[str]:
    """The advisors of a physical meeting who actually go to the school: not exempted from field
    days in the round, and — when the round recorded who visits this school (a גפן+שוטף school
    with two different advisors, meeting_rounds.physical_visitors) — one of them."""
    return [aid for aid in advisor_ids
            if aid not in (exempt or set()) and (visitors is None or aid in visitors)]


def part_options(cond: dict, school: dict, year_row: dict | None) -> list[dict]:
    """[{part, advisor_ids}] — the parts the round's requirement asks of this school by its card,
    whatever is excluded (the "התאמת פגישות" choices)."""
    plain = {k: v for k, v in cond.items() if k not in ("school_part_exclusions", "advisor_exclusions")}
    expanded = task_logic.expand_meeting_condition(
        plain, (year_row or {}).get("service_type"), bool(school.get("advisor_gefen_current_same")),
        task_logic.gefen_current_separate(year_row), school.get("id"),
    )
    if plain.get("school_part_additions"):  # "הוסף בכל זאת" parts are the round's choices too
        expanded = task_logic.apply_part_additions(expanded, plain, school.get("id"))
    out: list[dict] = []
    for c in expanded:
        for part in task_logic.meeting_parts(c.get("meeting_service_type")):
            if part not in [o["part"] for o in out]:
                out.append({"part": part, "advisor_ids": list(c.get("advisor_ids") or []) if c.get("added_by_round")
                            else _advisor_ids_for(school, [part])})
    return out


# ---------------------------------------------------------------------------
# One truth for "does the school still need a meeting": the round's. Its dashboard, its tasks'
# progress and sends (task_logic.round_covers) and the public booking page all read needed_keys; a
# task may ask with narrower dates or types, but never decides on its own that a meeting the round
# counts is missing, nor asks beyond the round — unless the staff kept it as an exception:
# org_tasks.round_exceptions {school_id: {"school": bool, "parts": [...], "dates": bool}},
# "*": {"closed": true}.
# ---------------------------------------------------------------------------

def needed_keys(rnd: dict, school: dict, school_meetings: list[dict], year_row: dict | None, token_ids: set[str]) -> set | None:
    """{(part, division | None)} the school still needs in the round. None = unknown yet (no
    service type on its card / no plan numbers) — the task's own rule then decides."""
    cond = round_condition(rnd)
    if rnd.get("plan_mode") == "plan":
        detail = plan_detail(rnd, cond, school, school_meetings, year_row)
        if detail["missing"]:
            return None
        cond = detail["cond"]
    expanded, reason = task_logic.expand_for_school_reason(cond, school, year_row)
    if not expanded:
        return set() if reason else None
    needed: set = set()
    for c in expanded:
        required = task_logic._required_count_for_condition(c, school)
        if task_logic._fulfilled_count_for_meeting_condition(c, school_meetings, token_ids, school) >= required:
            continue
        divisions: list = [None]
        scope = task_logic.effective_stage_scope(c, school) if school.get("stage") == "sheshshnati" else None
        if scope in ("tichon", "chativa"):
            divisions = [scope]
        elif scope in ("both", "separate"):
            divisions = ["tichon", "chativa"]
            if scope == "separate" or required == 1:
                scopes = [m.get("stage_scope") for m in task_logic._matching_meetings(c, school_meetings, token_ids)]
                divisions = [d for d in divisions if not task_logic.stage_scope_is_covered(d, scopes)] or divisions
        needed |= {(p, d) for p in task_logic.meeting_parts(c["meeting_service_type"]) for d in divisions}
    return needed


def load_context(db, round_id: str, org_id: str, school_id: str | None = None) -> dict | None:
    """The round and its links' ids, for school_rule (school_id: only that school's links). None
    when the round no longer exists. Raises on failure — the caller decides what that means."""
    rows = db.table("meeting_rounds").select("*").eq("id", round_id).eq("org_id", org_id).execute().data or []
    if not rows:
        return None
    task_ids = [t["id"] for t in db.table("org_tasks").select("id").eq("round_id", round_id).execute().data or []]
    if school_id and task_ids:
        token_rows = (db.table("meeting_booking_tokens").select("id").in_("task_id", task_ids)
                      .eq("school_id", school_id).execute().data or [])
        token_ids = {r["id"] for r in token_rows}
    else:
        token_ids = _all_token_ids(db, task_ids)
    return {"round": rows[0], "token_ids": token_ids, "members": set(round_school_ids(rows[0]))}


def is_out_of_round(ctx: dict | None, task: dict, school_id: str) -> bool:
    """The school left the task's round, and the staff didn't keep it in the task as an exception."""
    if not ctx:
        return False
    return school_id not in ctx["members"] and not ((task.get("round_exceptions") or {}).get(school_id) or {}).get("school")


def is_round_closed(ctx: dict | None, task: dict) -> bool:
    """The task's round was closed (and the task wasn't kept going): it sends nothing and its links
    book nothing until the round is reopened. Its progress stays as it is."""
    return bool(ctx) and ctx["round"].get("status") == "closed" and not ((task.get("round_exceptions") or {}).get("*") or {}).get("closed")


def asked_parts(rnd: dict, school: dict, year_row: dict | None) -> set[str] | None:
    """The parts the round asks of the school; None = not known yet (no service type on its card)."""
    expanded, reason = task_logic.expand_for_school_reason(round_condition(rnd), school, year_row)
    if not expanded and not reason:
        return None
    return {p for c in expanded for p in task_logic.meeting_parts(c["meeting_service_type"])}


def school_rule(ctx: dict | None, task: dict, school: dict, school_meetings: list[dict], year_row: dict | None) -> dict | None:
    """What the round says about one school of one of its tasks. None = not a round's task."""
    if not ctx:
        return None
    ex = (task.get("round_exceptions") or {}).get(school["id"]) or {}
    rnd = ctx["round"]
    # A school kept although it left the round: the task's own rule decides everything.
    kept_school = bool(ex.get("school")) and school["id"] not in ctx["members"]
    # A part kept as an exception counts as one only while the round doesn't ask it.
    keep_parts = [p for p in ex.get("parts") or [] if p not in (asked_parts(rnd, school, year_row) or ())]
    return {
        "out": is_out_of_round(ctx, task, school["id"]),
        "closed": is_round_closed(ctx, task),
        "exception": kept_school or bool(keep_parts) or bool(ex.get("dates")),
        "needed": None if kept_school else needed_keys(rnd, school, school_meetings, year_row, ctx["token_ids"]),
        "keep_parts": keep_parts,
        "counting": None if kept_school else round_counting(rnd),
        "window": None if kept_school or ex.get("dates") else (rnd["start_date"], rnd["end_date"]),
    }


# Dates that match nothing: a request whose every date is outside its round.
_NO_DATES = ("9999-12-31", "9999-12-30")


def trim_segments(segments: list[dict], window: tuple[str, str] | None, start_key: str, end_key: str) -> list[dict]:
    """The segments inside the round's dates."""
    if not window:
        return segments
    out = []
    for s in segments:
        a, b = max(s.get(start_key) or window[0], window[0]), min(s.get(end_key) or window[1], window[1])
        if a <= b:
            out.append({**s, start_key: a, end_key: b})
    return out or [{start_key: _NO_DATES[0], end_key: _NO_DATES[1]}]


def has_no_dates(segments: list[dict] | None, start_key: str) -> bool:
    return bool(segments) and all(s.get(start_key) == _NO_DATES[0] for s in segments)


def apply_round_rule(rule: dict | None, cond: dict) -> dict:
    """A task's meeting condition as the round limits it for one school (never stored)."""
    if not rule or cond.get("type") != "meeting":
        return cond
    out = {**cond, "_round": {"needed": rule["needed"], "keep_parts": rule["keep_parts"]}}
    if rule.get("counting"):
        out["counting"] = rule["counting"]
    if cond.get("date_segments"):
        out["date_segments"] = trim_segments(cond["date_segments"], rule["window"], "date_from", "date_to")
    return out


def groups_with_round_rule(rule: dict | None, groups: list[dict]) -> list[dict]:
    if not rule:
        return groups
    return [{**g, "conditions": [apply_round_rule(rule, c) for c in g.get("conditions") or []]} for g in groups]


def task_asks_needed(task: dict, needed: set | None, school: dict, year_row: dict | None) -> set:
    """The needed keys this task's own conditions ask of the school."""
    asked: set = set()
    for g in (task.get("success_criteria") or {}).get("groups") or []:
        for c in g.get("conditions") or []:
            if c.get("type") != "meeting":
                continue
            for e in task_logic._expand_for_school(c, school, year_row):
                scope = task_logic.effective_stage_scope(e, school) if school.get("stage") == "sheshshnati" else None
                divisions = {scope} if scope in ("tichon", "chativa") else {"tichon", "chativa"}
                parts = task_logic.meeting_parts(e.get("meeting_service_type"))
                asked |= {(p, d) for p, d in needed or () if p in parts and (d is None or d in divisions)}
    return asked


def _is_open_request(msg: dict | None, token: dict | None, now_iso: str) -> bool:
    if not msg or msg.get("status") not in ("sent", "pending", "sending", "outlook_pending"):
        return False
    if (token or {}).get("closed_message"):
        return False  # closed by the staff (e.g. sent by mistake)
    return not token or not token.get("expires_at") or token["expires_at"] > now_iso


def plan_detail(rnd: dict, cond: dict, school: dict, school_meetings: list[dict], year_row: dict | None) -> dict:
    """A round "לפי תוכנית": this school's numbers per part (meeting_plan) and the condition with
    its own required counts. {cond, parts: {part: {...}}, missing, changed}. missing = a part the
    school is asked has no numbers yet (added to the round later, or no plan) — nothing is counted
    for it until the manager fills it in."""
    expanded, _self = task_logic.expand_for_school_detail(cond, school, year_row)
    parts = meeting_plan.parts_for_types([c["meeting_service_type"] for c in expanded])
    entry = (rnd.get("school_plan") or {}).get(school["id"]) or {}
    card_plan = (year_row or {}).get("meeting_plan")
    out_parts: dict[str, dict] = {}
    missing = False
    changed = False
    for p in parts:
        e = entry.get(p)
        if not isinstance(e, dict):
            missing = True
            out_parts[p] = {"missing": True, "has_card_plan": bool(meeting_plan.type_total(card_plan, p))}
            continue
        need = meeting_plan.part_need(e)
        has_card = p in meeting_plan.PLAN_TYPES and bool(meeting_plan.type_total(card_plan, p))
        if e.get("manual"):
            part_changed = has_card  # a plan was added to the card since the number was typed in
        else:
            part_changed = meeting_plan.plan_source(card_plan, p) != e.get("source")
        changed = changed or part_changed
        out_parts[p] = {
            "planned_before": e.get("planned_before") or 0, "planned_in": e.get("planned_in") or 0,
            "offer": bool(e.get("offer")), "manual": bool(e.get("manual")),
            **need, "changed": part_changed,
        }
    split = None if missing else combined_split_of(rnd, school["id"], expanded, card_plan)
    by_type = None if missing else meeting_plan.required_by_meeting_type({p: entry[p] for p in parts}, split)
    out_cond = {**cond, "required_count_by_type": by_type} if by_type is not None else cond
    if split:
        out_cond["combined_split"] = split  # task_logic.apply_combined_split, after the expansion
    return {"cond": out_cond, "parts": out_parts, "missing": missing, "changed": changed}


def combined_split_of(rnd: dict, school_id: str, expanded: list[dict], card_plan: dict | None) -> dict | None:
    """meeting_plan.combined_split of the school's combined גפן+שוטף meeting in the round, when it
    is asked one (after "התאמה אישית", exclusions etc.); None otherwise."""
    if not any(c.get("meeting_service_type") == "gefen_current" for c in expanded):
        return None
    entry = (rnd.get("school_plan") or {}).get(school_id) or {}
    if not isinstance(entry.get("gefen"), dict) or not isinstance(entry.get("current"), dict):
        return None
    return meeting_plan.combined_split(card_plan, entry["gefen"], entry["current"], rnd["academic_year"],
                                       date.fromisoformat(rnd["start_date"]), date.fromisoformat(rnd["end_date"]))


def school_status(
    cond: dict, school: dict, school_meetings: list[dict], year_row: dict | None, token_ids: set[str],
    msg: dict | None, token: dict | None, note: dict | None, now_iso: str, advisor_choices: dict | None = None,
    plan: dict | None = None, physical: bool = False, visitors: list[str] | None = None,
    exempt: set[str] | None = None, needed: set | None = None, asked: set | None = None,
    marked_parts: set[str] | None = None,
) -> dict:
    """One school's row in the round: what it needs, what it has, and where its request stands.
    advisor_choices = the round's remembered "which of several card advisors" answers for this
    school (meeting_rounds.advisor_choices[sid]): its advisors are the chosen ones; the advisors
    of a part still to be chosen are also listed in advisor_choice_open_ids.
    plan = plan_detail(...) for a round "לפי תוכנית" (its cond already carries the school's counts).
    physical / visitors / exempt = the round's in-person marking, who visits this school and who is
    exempt from field days — they decide where each still-missing part is held (location_need):
    a physical school's part with no visiting advisor is held remotely (tasks_router._build_meeting_ranges)."""
    if plan is not None:
        cond = plan["cond"]
    # An open link is a request only while it asks for something the school still needs.
    # needed / asked = what the school needs, and what of it tasks with an open request ask
    # (_needed_and_asked); without them, any open link counts.
    link_open = _is_open_request(msg, token, now_iso)
    if asked is not None and needed:
        request_open, all_asked = bool(asked), asked >= needed
    else:
        request_open = all_asked = link_open
    res = task_logic._meeting_condition_result(cond, school, school_meetings, year_row, token_ids)
    expanded, nothing_asked = task_logic.expand_for_school_reason(cond, school, year_row)
    self_scheduled = nothing_asked == "self_scheduled"
    not_needed = nothing_asked == "not_needed"
    types = [c["meeting_service_type"] for c in expanded]
    # Advisors who book their own part (round's advisor_exclusions) aren't this school's advisors here.
    removed = {a for c in expanded for a in c.get("exclude_advisor_ids") or []}
    lists = task_logic.school_advisor_lists(school)
    advisor_ids: list[str] = []
    open_ids: set[str] = set()
    # Each meeting asked of the school, with its own advisors and counts — the "by advisor" table
    # credits an advisor only with the meetings they're in.
    parts: list[dict] = []
    for c in expanded:
        part_ids: list[str] = []
        for scope in task_logic.range_split_scopes(school, task_logic.effective_stage_scope(c, school)):
            if c.get("added_by_round"):  # "הוסף בכל זאת": its own advisors, the card has none for it
                ids, questions = list(c.get("advisor_ids") or []), []
            else:
                ids, questions = task_logic.chosen_default_advisors(
                    lists, c["meeting_service_type"], c.get("exclude_advisor_ids"), scope, advisor_choices,
                )
            advisor_ids += [a for a in ids if a not in advisor_ids]
            part_ids += [a for a in ids if a not in part_ids]
            open_ids |= {a for q in questions for a in q["advisor_ids"]}
        part_required = task_logic._required_count_for_condition(c, school)
        part_booked = min(task_logic._fulfilled_count_for_meeting_condition(c, school_meetings, token_ids, school),
                          part_required)
        parts.append({
            "type": c["meeting_service_type"], "advisor_ids": part_ids,
            "required": part_required, "booked": part_booked, "added": bool(c.get("added_by_round")),
            # Held in person only when one of its advisors visits (no advisor yet → as marked).
            # marked_parts (a round marking each meeting): only a part with an in-person month.
            "physical": physical and (marked_parts is None or bool(set(task_logic.meeting_parts(c["meeting_service_type"])) & marked_parts))
                        and (not part_ids or bool(visiting_advisors(part_ids, exempt, visitors))),
        })
    if not expanded:
        # No service type yet (or self-scheduled) → every advisor on its card, so it still shows
        # under its advisor.
        advisor_ids = [a for a in _advisor_ids_for(school, ["gefen", "current", "district"]) if a not in removed]
    matched: dict[str, dict] = {}
    for c in expanded:
        for m in task_logic._matching_meetings(c, school_meetings, token_ids):
            matched[m["id"]] = m
    meetings = sorted(matched.values(), key=lambda m: m.get("meeting_date") or "")
    # A school still missing its plan numbers has no known need yet — it adds nothing to the totals.
    counted = bool(expanded) and not (plan is not None and plan["missing"])
    required = res["required_count"] if counted else 0
    have = min(res["actual_count"] or 0, required) if counted else 0
    if not counted:
        for p in parts:
            p["required"] = p["booked"] = 0
    missing_parts = [p for p in parts if p["booked"] < p["required"]]
    # יועץ מלווה "טרם הוגדר" (advisor_pending.py): no link can be sent for these parts until the
    # card has an advisor — the school waits here instead of reading as "no request was sent".
    pending_parts = advisor_pending.blocked_parts([p["type"] for p in missing_parts if not p["added"]], lists,
                                                  school.get("advisor_pending_types"))
    only_pending_missing = bool(missing_parts) and all(p["type"] in pending_parts for p in missing_parts)
    # Meetings in the round's dates that don't count under its rule (short ones, or decided so).
    counting = cond.get("counting")
    uncounted = []
    if counting and types:
        types_asked = set().union(*(set(task_logic.meeting_parts(t)) for t in types))
        uncounted = [
            {"id": m["id"], "date": m["meeting_date"], "service_type": m.get("meeting_service_type"),
             "planned": meeting_rules.planned_minutes(m), "actual": round(meeting_rules.actual_minutes(m)),
             "decided": str(m["id"]) in counting["decisions"]}
            for m in school_meetings
            if m.get("meeting_date") and task_logic._date_in_cond_window(m["meeting_date"], cond)
            and types_asked & set(task_logic.meeting_parts(m.get("meeting_service_type")))
            and not meeting_rules.counts_in_round(m, counting)
        ]

    if not_needed:
        status = "not_needed"  # the round needs none of its meetings ("פגישה לא נדרשת בסבב")
    elif self_scheduled:
        status = "self_scheduled"  # every meeting is booked by its advisors themselves
    elif not expanded:
        status = "problem"
    elif plan is not None and plan["missing"]:
        status = "problem"  # the manager still has to say how many meetings it needs
    elif plan is not None and required == 0:
        status = "not_needed"  # its plan asks nothing in this round
    elif res["ok"]:
        status = "done" if meetings and all(m.get("status") == "completed" for m in meetings) else "booked"
    elif have > 0:
        status = "partial"
    elif only_pending_missing and not link_open:
        status = "advisor_pending"
    elif msg and msg.get("status") == "failed":
        status = "problem"
    elif msg and msg.get("status") in ("sent", "pending", "sending", "outlook_pending"):
        status = "opened" if (token or {}).get("first_viewed_at") else "requested"
    elif note and note.get("skip_reason") in _REQUEST_PROBLEM_SKIPS:
        status = "problem"
    else:
        status = "untouched"

    return {
        "school_id": school["id"], "school_name": school.get("name"), "symbol": school.get("symbol"),
        "authority": school.get("authority"), "district": school.get("district"), "city": school.get("city"),
        "stage": school.get("stage"),
        "status": status,
        "problem": "missing_service_type" if not expanded and not nothing_asked else "missing_plan" if (
            plan is not None and plan["missing"] and not nothing_asked) else (
            "send_failed" if (msg or {}).get("status") == "failed" else (note or {}).get("skip_reason") if status == "problem" else None),
        # Held because its advisor is short of time ("שעות ליועצים", round_capacity_daily): no
        # message was sent, so the task to send again with is only on the skip note.
        "held_task_id": (note or {}).get("task_id") if status == "problem" and (note or {}).get("skip_reason") == "capacity_short" else None,
        "required_types": types,
        # For the dashboard's "by type" breakdown: the card's service type and whether its גפן and
        # שוטף advisors are the same people (one combined meeting) or not.
        "card_service_type": (year_row or {}).get("service_type"),
        "gefen_current_same": bool(school.get("advisor_gefen_current_same")),
        # The work plan books its גפן and שוטף meetings separately (always two meetings).
        "gefen_current_separate": task_logic.gefen_current_separate(year_row),
        "required_count": required, "booked_count": have,
        "uncounted_meetings": uncounted,
        # A round "לפי תוכנית": per part — planned before/in the round, held before it, missing from
        # before (carried, asked now only when offer), and whether the card's plan changed since.
        "plan": None if plan is None else {"parts": plan["parts"], "missing": plan["missing"], "changed": plan["changed"]},
        "advisor_ids": advisor_ids,
        "parts": parts,
        # "התאמת פגישות": every part the round could ask of the school (its card, before any
        # exclusion) with its card advisors, and the parts marked "not needed in this round".
        "part_options": part_options(cond, school, year_row),
        "excluded_parts": list(((cond.get("school_part_exclusions") or {}).get(school["id"])) or []),
        # Where the meetings it still lacks are held: "physical" when one of them has a visiting
        # advisor (a physical task asks for all of them, the others as remote ranges), "remote"
        # when none has — even at a school marked physical whose in-person part is already booked.
        "location_need": None if not missing_parts else (
            "physical" if any(p["physical"] for p in missing_parts) else "remote"),
        # Still missing a meeting and no live request asks for it — nothing will happen unless a
        # task is created for it (the dashboard's warning).
        "needs_request": not only_pending_missing and (
            (status in ("partial", "untouched") and not all_asked)
            or (status in ("opened", "requested") and link_open and not all_asked)),
        # Missing meetings that wait for an accompanying advisor ("טרם הוגדר") — no link for them.
        "advisor_pending_parts": pending_parts,
        # Advisors of a part with several card advisors not chosen yet (the task's pre-check asks):
        # whether they're needed (e.g. their field days) isn't known until then.
        "advisor_choice_open_ids": sorted(open_ids),
        "meetings": [{"id": m["id"], "date": m.get("meeting_date"), "service_type": m.get("meeting_service_type"),
                      "status": m.get("status"), "via_link": bool(m.get("booking_token_id"))} for m in meetings],
        "request": None if not msg else {
            "task_id": msg.get("task_id"), "status": msg.get("status"),
            "sent_at": msg.get("sent_at") or msg.get("created_at"),
            "link_viewed_at": (token or {}).get("first_viewed_at"),
            "open": request_open,
        },
    }


def _needed_and_asked(rnd: dict, school: dict, school_meetings: list[dict], year_row: dict | None, token_ids: set[str],
                      msg: dict | None, tokens: dict, tasks_by_id: dict, now_iso: str) -> tuple[set | None, set | None]:
    """(what the school still needs, which of it a task with an open request to it asks for)."""
    needed = needed_keys(rnd, school, school_meetings, year_row, token_ids)
    if needed is None:
        return None, None
    asked: set = set()
    for m in (msg or {}).get("by_task") or ([msg] if msg else []):
        task = tasks_by_id.get(m.get("task_id"))
        if task and _is_open_request(m, tokens.get(m.get("booking_token_id")), now_iso):
            # Requests removed from this link because the round changed (round_requests.drop).
            gone = {tuple(k) for k in (tokens.get(m.get("booking_token_id")) or {}).get("dropped_keys") or []}
            asked |= task_asks_needed(task, needed, school, year_row) - gone
    return needed, asked


def compute_round(db, rnd: dict, prefetched: tuple | None = None) -> dict:
    """Every school's status in the round, plus the totals the dashboard and the cache show.
    prefetched = _fetch_schools_and_meetings of at least the round's schools."""
    school_ids = round_school_ids(rnd)
    if prefetched is not None:
        wanted = set(school_ids)
        schools, meetings = [s for s in prefetched[0] if s["id"] in wanted], [m for m in prefetched[1] if m["school_id"] in wanted]
        year_map = prefetched[2]
    else:
        schools, meetings, year_map, _goals, _cl = task_logic._fetch_schools_and_meetings(
            rnd["org_id"], rnd["academic_year"], only_school_ids=school_ids,
        )
    tasks, latest_msg, tokens, notes = _fetch_round_requests(db, rnd["id"])
    token_ids = _all_token_ids(db, [t["id"] for t in tasks])
    cond = round_condition(rnd)
    now_iso = datetime.now(timezone.utc).isoformat()
    meetings_by_school: dict[str, list[dict]] = {}
    for m in meetings:
        meetings_by_school.setdefault(m["school_id"], []).append(m)
    physical = set(rnd.get("physical_school_ids") or [])
    visitors = rnd.get("physical_visitors") or {}
    exempt = set(rnd.get("field_exempt_advisor_ids") or [])

    plan_mode = rnd.get("plan_mode") == "plan"
    tasks_by_id = {t["id"]: t for t in tasks}
    rows = []
    for s in schools:
        msg = latest_msg.get(s["id"])
        school_meetings = meetings_by_school.get(s["id"], [])
        plan = plan_detail(rnd, cond, s, school_meetings, year_map.get(s["id"])) if plan_mode else None
        row = school_status(
            cond, s, school_meetings, year_map.get(s["id"]), token_ids,
            msg, tokens.get((msg or {}).get("booking_token_id")), notes.get(s["id"]), now_iso,
            (rnd.get("advisor_choices") or {}).get(s["id"]), plan,
            s["id"] in physical, visitors.get(s["id"]), exempt, *_needed_and_asked(
                rnd, s, school_meetings, year_map.get(s["id"]), token_ids, msg, tokens, tasks_by_id, now_iso),
            marked_parts=physical_parts(rnd, s["id"]),
        )
        row["physical"] = s["id"] in physical
        rows.append(round_advisors_on_row(rnd, row))
    # Schools of the round that are no longer active don't come back from the fetch above.
    known = {r["school_id"] for r in rows}
    inactive = [sid for sid in school_ids if sid not in known]

    excluded = [sid for sid in (rnd.get("excluded_school_ids") or []) if sid in set(rnd.get("school_ids") or [])]
    counts = {s: 0 for s in STATUSES}
    for r in rows:
        counts[r["status"]] += 1
    counts["excluded"] = len(excluded)
    totals = {
        "schools": len(rows),
        "required": sum(r["required_count"] for r in rows),
        "booked": sum(r["booked_count"] for r in rows),
        "done_meetings": sum(min(r["required_count"], sum(1 for m in r["meetings"] if m["status"] == "completed")) for r in rows),
        "counts": counts,
    }
    return {"schools": rows, "totals": totals,
            "tasks": [{k: t.get(k) for k in ("id", "name", "status", "created_at")} for t in tasks], "inactive_school_ids": inactive,
            "excluded_school_ids": excluded}


def cache_patch(rnd: dict, result: dict) -> dict | None:
    """The round's cached columns, or None when nothing changed."""
    t = result["totals"]
    patch = {
        "cached_total_schools": t["schools"], "cached_required": t["required"],
        "cached_booked": t["booked"], "cached_untouched": t["counts"]["untouched"],
    }
    if all(rnd.get(k) == v for k, v in patch.items()):
        return None
    return {**patch, "cache_updated_at": datetime.now(timezone.utc).isoformat()}


def refresh_round_caches(db, org_id: str | None = None) -> int:
    """Recomputes the cached totals of every active round (the tasks-recompute-progress cron).
    One failing round never stops the others. Returns how many rounds changed."""
    q = db.table("meeting_rounds").select("*").eq("status", "active")
    if org_id:
        q = q.eq("org_id", org_id)
    import round_membership  # local: round_membership imports this module
    changed = 0
    for rnd in q.execute().data or []:
        if rnd.get("cache_updated_at") and rnd["end_date"] < (date.today() - timedelta(days=30)).isoformat():
            continue  # over for a month — its numbers no longer move
        try:
            prefetched = None
            if round_membership.is_live(rnd):
                # Schools whose details no longer answer the round's filter leave it (and return).
                prefetched = task_logic._fetch_schools_and_meetings(
                    rnd["org_id"], rnd["academic_year"], only_school_ids=round_membership._relevant_ids(rnd))
                try:
                    if round_membership.check_round(db, rnd, prefetched):
                        rnd = db.table("meeting_rounds").select("*").eq("id", rnd["id"]).execute().data[0]
                except Exception as exc:
                    _log.warning("round membership check failed for %s (non-fatal): %s", rnd.get("id"), exc)
            patch = cache_patch(rnd, compute_round(db, rnd, prefetched))
            if patch:
                db.table("meeting_rounds").update(patch).eq("id", rnd["id"]).execute()
                changed += 1
        except Exception as exc:
            _log.warning("round cache refresh failed for %s (non-fatal): %s", rnd.get("id"), exc)
    return changed


def open_request_school_ids(db, round_id: str) -> set[str]:
    """Schools whose latest request in one of the round's tasks is still live (sent or about to
    be, link not expired). A new task of the round leaves them out unless asked to include them,
    so a school never gets the same request twice — whatever filter the new task uses. A live link
    asking for nothing the school still needs (its שוטף meeting is booked and the missing גפן one
    was never asked) is not a request: that school may get the new one."""
    tasks, latest_msg, tokens, _notes = _fetch_round_requests(db, round_id)
    now_iso = datetime.now(timezone.utc).isoformat()
    live = {sid for sid, m in latest_msg.items()
            if any(_is_open_request(x, tokens.get(x.get("booking_token_id")), now_iso) for x in m["by_task"])}
    rounds = db.table("meeting_rounds").select("*").eq("id", round_id).execute().data if live else []
    if not rounds:
        return live
    rnd = rounds[0]
    schools, meetings, year_map, _g, _c = task_logic._fetch_schools_and_meetings(
        rnd["org_id"], rnd["academic_year"], only_school_ids=list(live))
    token_ids = _all_token_ids(db, [t["id"] for t in tasks])
    tasks_by_id = {t["id"]: t for t in tasks}
    by_school: dict[str, list[dict]] = {}
    for m in meetings:
        by_school.setdefault(m["school_id"], []).append(m)
    for s in schools:
        needed, asked = _needed_and_asked(rnd, s, by_school.get(s["id"], []), year_map.get(s["id"]), token_ids,
                                          latest_msg[s["id"]], tokens, tasks_by_id, now_iso)
        if needed and not asked:
            live.discard(s["id"])
    return live


# ---------------------------------------------------------------------------
# Tasks of a round "לפי תוכנית" (their meeting conditions carry round_plan): each school gets one
# request per meeting it still needs (plan_request_windows), its progress uses its own counts
# (with_round_plan), and a request stays open until the school's need in the round is met, however
# the meetings were booked (remaining_need — the booking page's rule for such a request).
# ---------------------------------------------------------------------------

def with_round_plan(rnd: dict | None, cond: dict, school: dict, school_meetings: list[dict], year_row: dict | None) -> dict:
    """The task condition with this school's own counts from the round (required_count_by_type).
    Unchanged when it isn't a round-plan condition, or the school has no numbers yet."""
    if not rnd or not cond.get("round_plan") or rnd.get("plan_mode") != "plan":
        return cond
    detail = plan_detail(rnd, round_condition(rnd), school, school_meetings, year_row)
    by_type = detail["cond"].get("required_count_by_type")
    counting = round_counting(rnd)
    if counting:
        cond = {**cond, "counting": counting}
    if detail["cond"].get("combined_split"):
        cond = {**cond, "combined_split": detail["cond"]["combined_split"]}  # task_logic.apply_combined_split
    return {**cond, "required_count_by_type": by_type} if by_type is not None else cond


def plan_request_windows(rnd: dict, cond: dict, school: dict, school_meetings: list[dict],
                         year_row: dict | None, today: date, tagged: bool = False) -> list[tuple]:
    """The dates of each request still to send to the school for one plain meeting condition
    (tagged: with each one's month too, None = whole round). A combined גפן+שוטף meeting split by
    task_logic.apply_combined_split carries its own months (plan_entry); one that isn't follows
    whichever part needs more."""
    entry = (rnd.get("school_plan") or {}).get(school["id"]) or {}
    start, end = date.fromisoformat(rnd["start_date"]), date.fromisoformat(rnd["end_date"])
    in_round = [m["meeting_date"] for m in task_logic._matching_meetings(cond, school_meetings, None)
                if rnd["start_date"] <= (m.get("meeting_date") or "")[:10] <= rnd["end_date"]]
    if isinstance(cond.get("plan_entry"), dict):
        best = meeting_plan.request_windows_tagged(
            (year_row or {}).get("meeting_plan"), cond["plan_entry"], cond.get("meeting_service_type"),
            rnd["academic_year"], start, end, in_round, today,
        )
        return best if tagged else [(a, b) for a, b, _m in best]
    best: list[tuple] = []
    for part in meeting_plan.MEETING_TYPE_PARTS.get(cond.get("meeting_service_type"), []):
        e = entry.get(part)
        if not isinstance(e, dict):
            continue
        windows = meeting_plan.request_windows_tagged(
            (year_row or {}).get("meeting_plan"), e, part, rnd["academic_year"], start, end, in_round, today,
        )
        if len(windows) > len(best):
            best = windows
    return best if tagged else [(a, b) for a, b, _m in best]


def remaining_need(db, rnd: dict, school_id: str, service_type: str) -> tuple[int, dict | None]:
    """(meetings of this type the school still needs in the round, its latest meeting there) —
    read live. A request of a round-plan task stays open only while this is above 0."""
    schools, meetings, year_map, _g, _c = task_logic._fetch_schools_and_meetings(
        rnd["org_id"], rnd["academic_year"], only_school_ids=[school_id],
    )
    if not schools:
        return 0, None
    school = schools[0]
    school_meetings = [m for m in meetings if m["school_id"] == school_id]
    detail = plan_detail(rnd, round_condition(rnd), school, school_meetings, year_map.get(school_id))
    if detail["missing"]:
        return 1, None  # no numbers yet — never block the school's own request
    expanded, _self = task_logic.expand_for_school_detail(detail["cond"], school, year_map.get(school_id))
    for c in expanded:
        if c["meeting_service_type"] != service_type:
            continue
        matched = task_logic._matching_meetings(c, school_meetings, None)
        left = (task_logic._required_count_for_condition(c, school)
                - task_logic._fulfilled_count_for_meeting_condition(c, school_meetings, None, school))
        latest = max(matched, key=lambda m: m.get("meeting_date") or "", default=None)
        return max(0, left), latest
    return 1, None  # the type isn't asked of the school anymore — leave the request as it is
