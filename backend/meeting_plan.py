"""תוכנית פגישות — how many meetings a school needs in each month of an academic year, per service
type. Stored in school_year_admin_data.meeting_plan as
    {"gefen": {"09": 1, "12": 1}, "current": {"09": 1, ...}, "district": {...},
     "physical": {"gefen": ["12"]}}
(month "MM" → count; months with no meeting are left out; a type with no meetings is left out;
an empty plan is NULL). Per year, like the allocation it is usually derived from — no inheritance.
"physical" marks the months in which one of that type's meetings has to be in person. It is
information only: a round uses it to pre-mark its in-person schools for the manager to confirm,
and nothing is ever booked from it (in-person meetings are offered only on the advisor's field days).

The plan is the "כרטיסייה": a round asks for everything the plan says should have happened by its
end, minus what the school already had that year — so a missed meeting is never lost, it is due
again in the next round (planned_before / planned_in below are what a round reads).

Mirrored by frontend/src/constants/meetingPlan.js — keep the two in sync.
"""
from __future__ import annotations

from datetime import date

import meeting_participants
import meeting_rules
from academic_years import get_academic_year_date_range

PLAN_TYPES = ("gefen", "current", "district")
# Academic-year order: September first.
ACADEMIC_MONTHS = ("09", "10", "11", "12", "01", "02", "03", "04", "05", "06", "07", "08")
MAX_PER_MONTH = 9
SEPARATE_KEY = "gefen_current_separate"


def normalize_plan(value) -> dict | None:
    """Cleans a plan from a client: known types and months only, whole counts 1..MAX_PER_MONTH,
    zero months and empty types dropped, physical marks kept only on months that have a meeting.
    None / {} → None (cleared). Raises ValueError on anything malformed (not a dict, a count that
    isn't a number, a negative count), so a bad value is rejected — never stored, never a silent wipe."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("plan must be an object")
    out: dict = {}
    for t in PLAN_TYPES:
        months = value.get(t)
        if months is None:
            continue
        if not isinstance(months, dict):
            raise ValueError("months must be an object")
        clean: dict[str, int] = {}
        for m in ACADEMIC_MONTHS:
            raw = months.get(m)
            if raw in (None, "", 0):
                continue
            n = int(raw)
            if n < 0:
                raise ValueError("negative count")
            if n:
                clean[m] = min(n, MAX_PER_MONTH)
        if clean:
            out[t] = clean
    physical_in = value.get("physical") or {}
    if not isinstance(physical_in, dict):
        raise ValueError("physical must be an object")
    physical = {}
    for t in PLAN_TYPES:
        marked = physical_in.get(t) or []
        if not isinstance(marked, list):
            raise ValueError("physical months must be a list")
        keep = [m for m in ACADEMIC_MONTHS if m in marked and m in out.get(t, {})]
        if keep:
            physical[t] = keep
    if physical:
        out["physical"] = physical
    # The school's own "what counts as a meeting" rule, when it differs from the org's.
    rule = meeting_rules.normalize_rule(value.get("rules"))
    if rule:
        out["rules"] = rule
    # "פגישות גפן ושוטף נקבעות בנפרד": a גפן+שוטף school asked for two meetings even when one
    # advisor does both (task_logic.expand_meeting_condition). Kept only when set.
    if value.get(SEPARATE_KEY) is True:
        out[SEPARATE_KEY] = True
    # "משתתפים קבועים" per type (meeting_participants). Kept even when {} — that is the year's own
    # answer; a missing key means the year inherits the previous year's.
    participants = meeting_participants.normalize(value.get(meeting_participants.KEY))
    if participants is not None:
        out[meeting_participants.KEY] = participants
    return out or None


def physical_months(plan: dict | None, plan_type: str) -> list[str]:
    """Months in which one of `plan_type`'s meetings has to be in person."""
    return list(((plan or {}).get("physical") or {}).get(plan_type) or [])


def spread(total) -> dict[str, int]:
    """`total` meetings spread evenly over the academic year, starting in September:
    12 → every month, 6 → every second month, 4 → the first month of every quarter,
    3 → every four months. Used for "לפי ההקצאה" and the fixed-rhythm buttons."""
    try:
        n = int(round(float(total or 0)))
    except (TypeError, ValueError):
        return {}
    out: dict[str, int] = {}
    for i in range(max(0, n)):
        m = ACADEMIC_MONTHS[(i * 12) // n]
        out[m] = min(out.get(m, 0) + 1, MAX_PER_MONTH)
    return out


def type_total(plan: dict | None, plan_type: str) -> int:
    return sum((plan or {}).get(plan_type, {}).values())


def month_date(academic_year: str, month: str) -> date:
    """The first day of `month` ("MM") inside `academic_year`."""
    start, _end = get_academic_year_date_range(academic_year)
    m = int(month)
    return date(start.year if m >= 9 else start.year + 1, m, 1)


def month_end(academic_year: str, month: str) -> date:
    first = month_date(academic_year, month)
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return date.fromordinal(nxt.toordinal() - 1)


def planned_before(plan: dict | None, plan_type: str, academic_year: str, start: date) -> int:
    """Meetings of `plan_type` in months that ended before `start` — what should already have
    happened when a round starting on `start` opens."""
    return sum(n for m, n in (plan or {}).get(plan_type, {}).items() if month_end(academic_year, m) < start)


def planned_in(plan: dict | None, plan_type: str, academic_year: str, start: date, end: date) -> int:
    """Meetings of `plan_type` in months that overlap [start, end] and hadn't ended before it —
    a round from Dec 15 still includes December's meeting (the month isn't over yet)."""
    return sum(
        n for m, n in (plan or {}).get(plan_type, {}).items()
        if month_end(academic_year, m) >= start and month_date(academic_year, m) <= end
    )


def round_months(academic_year: str, start: date, end: date) -> list[str]:
    """The months ("MM") a round [start, end] touches, in academic-year order — the round's
    columns. A month counts while it isn't over on `start`, like planned_in."""
    return [m for m in ACADEMIC_MONTHS if month_end(academic_year, m) >= start and month_date(academic_year, m) <= end]


def months_in(plan: dict | None, plan_type: str, academic_year: str, start: date, end: date) -> dict[str, int]:
    """The card's meetings of `plan_type` per month of the round (months with none left out)."""
    months = (plan or {}).get(plan_type) or {}
    return {m: months[m] for m in round_months(academic_year, start, end) if months.get(m)}


def clean_round_months(value, academic_year: str, start: date, end: date) -> dict[str, int] | None:
    """A client's per-month numbers of one part for a round: the round's months only, whole
    counts 0..MAX_PER_MONTH, zeros dropped. None when nothing was sent."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("months must be an object")
    allowed = set(round_months(academic_year, start, end))
    out = {}
    for m, n in value.items():
        if m not in allowed:
            raise ValueError(f"month {m} is outside the round")
        try:
            n = int(n)
        except (TypeError, ValueError):
            raise ValueError("month counts must be whole numbers")
        if n > 0:
            out[m] = min(n, MAX_PER_MONTH)
    return {m: out[m] for m in ACADEMIC_MONTHS if m in out}


def physical_in(plan: dict | None, plan_type: str, academic_year: str, start: date, end: date) -> list[str]:
    """The physically-marked months of `plan_type` that belong to a round [start, end]."""
    return [m for m in physical_months(plan, plan_type)
            if month_end(academic_year, m) >= start and month_date(academic_year, m) <= end]


# ---------------------------------------------------------------------------
# A round "לפי תוכנית" (meeting_rounds.plan_mode = "plan") — what each school needs in it.
# A "part" is one service type a school is asked meetings of: gefen / current / district (they
# have a plan), takuma (no plan — always entered by hand). The round stores per school and part
# meeting_rounds.school_plan[sid][part] = {planned_before, planned_in, offer, manual, source}:
#   planned_before = the plan's meetings in months that ended before the round (snapshot),
#   planned_in     = the plan's meetings inside the round (snapshot; the manager may change it),
#   offer          = the manager chose to ask now for the meetings missing from before the round
#                    (default: no — they are only shown, and stay missing for the next round),
#   carried        = how many are missing, fixed when the round is saved (nothing is asked or changed later),
#   manual         = the school had no plan for the part; planned_in was typed in by the manager,
#   source         = plan_source(...) of the card when the snapshot was taken ("card changed").
# What the school already has is read live (meetings_before), so a cancelled meeting is missing
# again at once.
# ---------------------------------------------------------------------------

# Which parts a round meeting type is made of, and which meeting types count for a part
# (a combined גפן+שוטף meeting covers both).
MEETING_TYPE_PARTS = {"gefen": ["gefen"], "current": ["current"], "district": ["district"],
                      "takuma": ["takuma"], "gefen_current": ["gefen", "current"]}
PART_MEETING_TYPES = {"gefen": {"gefen", "gefen_current"}, "current": {"current", "gefen_current"},
                      "district": {"district"}, "takuma": {"takuma"}}
PART_LABELS = {"gefen": "גפן", "current": "שוטף", "district": "מחוז", "takuma": "תקומה"}
MAX_PER_ROUND = 30


def parts_for_types(meeting_types: list[str]) -> list[str]:
    out: list[str] = []
    for t in meeting_types:
        for p in MEETING_TYPE_PARTS.get(t, []):
            if p not in out:
                out.append(p)
    return out


def plan_source(plan: dict | None, part: str) -> str:
    """A fingerprint of the card's plan for one part — compared later to tell the manager the
    card changed after the round took its snapshot."""
    months = (plan or {}).get(part) or {}
    marks = physical_months(plan, part)
    return ",".join(f"{m}:{months[m]}" for m in ACADEMIC_MONTHS if m in months) + "|" + ",".join(marks)


def meetings_before(school_meetings: list[dict], part: str, academic_year: str, start: date) -> list[dict]:
    """Meetings of the part this academic year, dated before the round (whatever their status)."""
    year_start, _ = get_academic_year_date_range(academic_year)
    types = PART_MEETING_TYPES.get(part, set())
    return [m for m in school_meetings
            if m.get("meeting_date") and m.get("meeting_service_type") in types
            and year_start.isoformat() <= m["meeting_date"][:10] < start.isoformat()]


def held_before(school_meetings: list[dict], part: str, academic_year: str, start: date, planned: int | None,
                round_rules: dict | None, year_row: dict | None, today: str, decisions: dict | None = None) -> dict:
    """meeting_rules.held_stats of one school and part before a round, by the rule it follows."""
    rule = meeting_rules.rule_for(
        round_rules, meeting_rules.clean_or_none(((year_row or {}).get("meeting_plan") or {}).get("rules")))
    duration = (year_row or {}).get(f"meeting_duration_{'gefen' if part == 'takuma' else part}")
    return meeting_rules.held_stats(meetings_before(school_meetings, part, academic_year, start), rule,
                                    planned, duration, today, decisions)


def snapshot_part(plan: dict | None, part: str, academic_year: str, start: date, end: date) -> dict | None:
    """The round's entry for one part from the card's plan, or None when the card has no plan
    for it (takuma never has one) — the manager must then enter the number."""
    if part not in PLAN_TYPES or not type_total(plan, part):
        return None
    return {
        "planned_before": planned_before(plan, part, academic_year, start),
        "planned_in": planned_in(plan, part, academic_year, start, end),
        "offer": False, "manual": False, "source": plan_source(plan, part),
    }


def part_need(entry: dict) -> dict:
    """{carried, required}: meetings missing from before the round (asked only when the manager chose
    to — offer) and what the round asks. A round never adds or drops a meeting by itself."""
    carried = int(entry.get("carried") or 0)
    return {"carried": carried, "required": int(entry.get("planned_in") or 0) + (carried if entry.get("offer") else 0)}


def required_by_meeting_type(school_entry: dict | None, split: dict | None = None) -> dict[str, int] | None:
    """{meeting type: required count} for a school's expanded round conditions, from its
    school_plan entry — a combined גפן+שוטף meeting needs as many as the larger of its parts, or,
    with its split (combined_split), the shared ones and each part's extra ones on their own.
    None when a part has no entry (the school still needs numbers — "missing_plan")."""
    if school_entry is None:
        return None
    req = {}
    for part, entry in school_entry.items():
        if part in PART_MEETING_TYPES and isinstance(entry, dict):
            req[part] = part_need(entry)["required"]
    out = dict(req)
    if "gefen" in req and "current" in req:
        out["gefen_current"] = max(req["gefen"], req["current"])
    if split:
        out.update({t: part_need(e)["required"] for t, e in split.items()})
    return out


def round_part_months(card_plan: dict | None, entry: dict, part: str, academic_year: str,
                      start: date, end: date) -> dict[str, int] | None:
    """{"MM": n} of one part's meetings inside the round, as its requests take them
    (_in_round_tagged); None when the round splits them evenly (no months known)."""
    tagged = _in_round_tagged(card_plan, entry, part, academic_year, start, end)
    if any(m is None for _a, _b, m in tagged):
        return None
    out: dict[str, int] = {}
    for _a, _b, m in tagged:
        out[m] = out.get(m, 0) + 1
    return out


def split_months(gefen: dict, current: dict) -> tuple[dict, dict, dict]:
    """(shared, גפן only, שוטף only) per month: as many combined meetings as both parts have,
    the rest of each on its own."""
    shared, only_g, only_c = {}, {}, {}
    for m in sorted(set(gefen) | set(current)):
        g, c = int(gefen.get(m) or 0), int(current.get(m) or 0)
        if min(g, c):
            shared[m] = min(g, c)
        if g - min(g, c):
            only_g[m] = g - min(g, c)
        if c - min(g, c):
            only_c[m] = c - min(g, c)
    return shared, only_g, only_c


def split_physical(entry_gefen: dict, entry_current: dict, units: dict[str, dict]) -> dict[str, dict]:
    """The month's in-person meetings of a combined גפן+שוטף meeting (🏫 + its count, set once for
    both parts) shared out over its units ({"gefen_current" | "gefen" | "current": {"MM": n}}):
    the combined meetings first, the rest to the part's own one — so "1 of 2 in person" is one,
    not one of each. A 🏫 month without a count = all of them. {unit: {physical, physical_counts}}."""
    marks: dict[str, int | None] = {}
    for e in (entry_gefen, entry_current):
        for m in e.get("physical") or []:
            k = (e.get("physical_counts") or {}).get(m)
            if m in marks and (marks[m] is None or k is None):
                marks[m] = None
            else:
                marks[m] = None if k is None else max(int(k), marks.get(m) or 0)
    out = {t: {"physical": [], "physical_counts": {}} for t in units}
    for m, k in marks.items():
        left = None if k is None else k
        for t in ("gefen_current", "gefen", "current"):
            n = int((units.get(t) or {}).get(m) or 0)
            if not n or t not in out:
                continue
            here = n if left is None else min(n, left)
            if left is not None:
                left -= here
            if here:
                out[t]["physical"].append(m)
                out[t]["physical_counts"][m] = here
    return out


def combined_split(card_plan: dict | None, entry_gefen: dict, entry_current: dict, academic_year: str,
                   start: date, end: date) -> dict | None:
    """A combined גפן+שוטף meeting of a round "לפי תוכנית" (decided 2026-12-09): in each month
    the meetings both parts have are combined, and what one part has beyond the other is a meeting
    of that part alone (גפן 1 + שוטף 2 = one combined + one שוטף; גפן 1 + שוטף 0 = one גפן).
    {"gefen_current" | "gefen" | "current": a part-like entry with its own months / carried}, read
    by required_by_meeting_type and by the requests (meeting_rounds.plan_request_windows). None
    when a part's months aren't known (the round splits it evenly) — then as before: as many
    combined meetings as the larger part."""
    mg = round_part_months(card_plan, entry_gefen, "gefen", academic_year, start, end)
    mc = round_part_months(card_plan, entry_current, "current", academic_year, start, end)
    if mg is None or mc is None:
        return None
    cg = part_need(entry_gefen)["carried"] if entry_gefen.get("offer") else 0
    cc = part_need(entry_current)["carried"] if entry_current.get("offer") else 0
    shared, only_g, only_c = split_months(mg, mc)

    phys = split_physical(entry_gefen, entry_current, {"gefen_current": shared, "gefen": only_g, "current": only_c})

    def entry(t: str, months: dict, carried: int) -> dict:
        return {"months": months, "planned_in": sum(months.values()), "carried": carried, "offer": True, **phys[t]}
    return {"gefen_current": entry("gefen_current", shared, min(cg, cc)), "gefen": entry("gefen", only_g, cg - min(cg, cc)),
            "current": entry("current", only_c, cc - min(cg, cc))}


# ---------------------------------------------------------------------------
# Requests of a task created from a round "לפי תוכנית": the school gets one request per meeting
# it still needs, each with its own dates — the plan's month (clipped to the round) for a
# meeting planned inside the round, the whole round for one missing from before it.
# ---------------------------------------------------------------------------

def split_evenly(start: date, end: date, n: int) -> list[tuple[date, date]]:
    """[start, end] cut into n consecutive windows of (almost) equal length."""
    if n <= 0:
        return []
    days = (end - start).days + 1
    out = []
    for i in range(n):
        a = start.toordinal() + (days * i) // n
        b = start.toordinal() + (days * (i + 1)) // n - 1
        out.append((date.fromordinal(a), date.fromordinal(max(a, b))))
    return out


def in_round_windows(card_plan: dict | None, entry: dict, part: str, academic_year: str,
                     start: date, end: date) -> list[tuple[date, date]]:
    return [(a, b) for a, b, _m in _in_round_tagged(card_plan, entry, part, academic_year, start, end)]


def _in_round_tagged(card_plan: dict | None, entry: dict, part: str, academic_year: str,
                     start: date, end: date) -> list[tuple[date, date, str | None]]:
    """One window per meeting planned inside the round, with its month ("MM"; None when the round
    is split evenly): the round's own months when the manager set them per month (entry["months"]),
    else the plan's months (clipped to the round) while the card still matches the round's
    snapshot, else the round split evenly (a round from before the months, with a number typed in)."""
    n = int(entry.get("planned_in") or 0)
    windows: list[tuple[date, date, str | None]] = []
    if isinstance(entry.get("months"), dict):
        source = entry["months"]
    elif not entry.get("manual") and plan_source(card_plan, part) == entry.get("source"):
        source = (card_plan or {}).get(part) or {}
    else:
        source = {}
    for m in ACADEMIC_MONTHS:
        count = int(source.get(m) or 0)
        a, b = max(month_date(academic_year, m), start), min(month_end(academic_year, m), end)
        if count and a <= b:
            windows.extend([(a, b, m)] * count)
    if len(windows) == n:
        return windows
    return [(a, b, None) for a, b in split_evenly(start, end, n)]


def request_windows(card_plan: dict | None, entry: dict, part: str, academic_year: str, start: date,
                    end: date, in_round_dates: list[str], today: date) -> list[tuple[date, date]]:
    return [(a, b) for a, b, _m in request_windows_tagged(card_plan, entry, part, academic_year, start, end, in_round_dates, today)]


def request_windows_tagged(card_plan: dict | None, entry: dict, part: str, academic_year: str, start: date,
                           end: date, in_round_dates: list[str], today: date) -> list[tuple[date, date, str | None]]:
    """The windows of the requests still to send for one part, each with the month it was planned
    in (None = a whole-round one): the round's meetings (in-round windows, plus whole-round windows
    for the missed meetings the manager chose to ask), minus one window per meeting already in the
    round (the window holding its date, else a whole-round one, else the earliest). Windows already
    over move to the rest of the round, keeping their month (it decides physical / remote);
    nothing is sent once the round is over."""
    if today > end:
        return []
    need = part_need(entry)
    windows = _in_round_tagged(card_plan, entry, part, academic_year, start, end)
    windows += [(start, end, None)] * (need["carried"] if entry.get("offer") else 0)
    for d in sorted(in_round_dates):
        dd = date.fromisoformat(d[:10])
        idx = next((i for i, (a, b, _m) in enumerate(windows) if a <= dd <= b and (a, b) != (start, end)), None)
        if idx is None:
            idx = next((i for i, (a, b, _m) in enumerate(windows) if (a, b) == (start, end)), None)
        if idx is None and windows:
            idx = 0
        if idx is not None:
            windows.pop(idx)
    out = []
    for a, b, m in windows:
        if b < today:
            a, b = today, end  # its month is over — any day left in the round
        out.append((max(a, today), b, m))
    return sorted(out, key=lambda w: (w[0], w[1]))
