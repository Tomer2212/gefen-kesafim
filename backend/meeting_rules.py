"""אילו פגישות המערכת סופרת מול תוכנית העבודה — as each org decides.

Three levels, the closest wins: the round (meeting_rounds.meeting_rules, when it overrides), the
school (school_year_admin_data.meeting_plan["rules"]), the org (organizations.meeting_plan_rules).
A rule:
    {"count_by": "all" | "min" | "time",          # every meeting / from min_minutes / total time
     "min_minutes": 0..600, "min_by_part": {part: minutes},        # count_by="min"
     "length_by": "planned" | "actual",           # which length ("min" and "time")
     "long_meeting": "cap" | "time",              # "time": is one long meeting one, or as many as fit
     "past_status": {scheduled|postponed|cancelled|cancelled_reviewed|other: "count"|"skip"|"ask"},
     "show_past": bool}                           # show what's missing / extra from before a round
A round stores {"rule": the org's rule when it was created (or its own), "override": bool} —
override = it applies to schools with a rule of their own too. NULL (rounds from before this
feature) = every scheduled/completed meeting counts, as it always did.

Questions are asked only BEFORE a round is created (check): a past meeting that isn't marked as
held (past_status), or planned long and measured short (half of the measurements are partial).
The answers are kept in meeting_rounds.counted_meetings {meeting_id: true | false | "not_held"}
("not_held" = until it is marked completed). Afterwards everything is automatic (counts_in_round):
a meeting long enough by its plan or its measurement counts, one booked through a link always does,
and nobody is asked anything. Mirrored by frontend/src/constants/meetingRules.js — keep in sync.
"""
from __future__ import annotations

PARTS = ("gefen", "current", "district", "takuma")
COUNT_BY = ("all", "min", "time")
LENGTH_BY = ("planned", "actual")
LONG_MEETING = ("cap", "time")
# Statuses a past meeting may have without being marked as held, and what to do with it.
PAST_STATUSES = ("scheduled", "postponed", "cancelled", "cancelled_reviewed", "other")
ACTIONS = ("count", "skip", "ask")
DEAD_STATUSES = PAST_STATUSES[1:]
MAX_MINUTES = 600
LEGACY_RULE = {"count_by": "all", "min_minutes": 0, "min_by_part": {}, "length_by": "actual", "long_meeting": "cap",
               "past_status": {"scheduled": "count", **{s: "skip" for s in DEAD_STATUSES}}, "show_past": True}
# A round "רק לפי תוכנית העבודה" (meeting_rules {"plan_only": true}, 2026-12-09): it asks exactly the
# work plan's meetings for its dates — nothing from before it is missing or extra, nothing is asked;
# a meeting held or booked inside its dates counts whatever its length; a cancelled / postponed one doesn't.
PLAN_ONLY_RULE = {**LEGACY_RULE, "show_past": False}
# The columns a fetched meeting needs to be judged.
MEETING_COLUMNS = "start_time, end_time, calls_duration_seconds, offline_work_entries"
_TYPE_PARTS = {"gefen": ("gefen",), "current": ("current",), "district": ("district",),
               "takuma": ("takuma",), "gefen_current": ("gefen", "current")}


def _minutes(value) -> int:
    if isinstance(value, bool):
        raise ValueError("minutes must be a number")
    n = int(value or 0)
    if not 0 <= n <= MAX_MINUTES:
        raise ValueError("minutes out of range")
    return n


def normalize_rule(value) -> dict | None:
    """A clean, complete rule, or None for none. Raises ValueError on anything malformed or on a
    question left unanswered — nothing is ever decided for the org by default."""
    if value in (None, {}):
        return None
    if not isinstance(value, dict):
        raise ValueError("rule must be an object")
    count_by = value.get("count_by")
    if count_by not in COUNT_BY:
        raise ValueError("bad count_by")
    by_part = value.get("min_by_part") or {}
    if not isinstance(by_part, dict) or set(by_part) - set(PARTS):
        raise ValueError("bad min_by_part")
    minutes = _minutes(value.get("min_minutes"))
    length_by = value.get("length_by") or ("actual" if count_by == "all" else None)
    long_meeting = value.get("long_meeting") or ("cap" if count_by != "time" else None)
    if length_by not in LENGTH_BY or long_meeting not in LONG_MEETING:
        raise ValueError("bad rule")
    past = value.get("past_status")
    if not isinstance(past, dict) or set(past) - set(PAST_STATUSES) or any(past.get(s) not in ACTIONS for s in PAST_STATUSES):
        raise ValueError("bad past_status")
    if not isinstance(value.get("show_past"), bool):
        raise ValueError("bad show_past")
    if count_by == "min" and minutes < 1:
        raise ValueError("min_minutes is required")
    return {
        "count_by": count_by, "min_minutes": minutes if count_by == "min" else 0,
        "min_by_part": {p: _minutes(by_part[p]) for p in PARTS if by_part.get(p) is not None} if count_by == "min" else {},
        "length_by": length_by, "long_meeting": long_meeting,
        "past_status": {s: past[s] for s in PAST_STATUSES}, "show_past": value["show_past"],
    }


def clean_or_none(value) -> dict | None:
    """normalize_rule for a STORED value: an unreadable one is treated as none."""
    try:
        return normalize_rule(value)
    except (TypeError, ValueError):
        return None


def normalize_round_rules(value) -> dict | None:
    if value in (None, {}):
        return None
    if not isinstance(value, dict):
        raise ValueError("round rules must be an object")
    if value.get("plan_only") is True:
        return {"plan_only": True, "rule": None, "override": True}
    rule = normalize_rule(value.get("rule"))
    return {"rule": rule, "override": bool(value.get("override"))} if rule else None


def rule_for(round_rules: dict | None, school_rule: dict | None) -> dict:
    """The rule one school follows in a round."""
    if (round_rules or {}).get("plan_only"):
        return PLAN_ONLY_RULE  # the round's own choice, whatever the school's rule
    if not round_rules or not round_rules.get("rule"):
        return LEGACY_RULE
    if school_rule and not round_rules.get("override"):
        return school_rule
    return round_rules["rule"]


def _span(start, end) -> int | None:
    try:
        sh, sm = (int(x) for x in str(start).split(":")[:2])
        eh, em = (int(x) for x in str(end).split(":")[:2])
    except (TypeError, ValueError):
        return None
    n = (eh * 60 + em) - (sh * 60 + sm)
    return n if n > 0 else None


def planned_minutes(meeting: dict) -> int | None:
    return _span(meeting.get("start_time"), meeting.get("end_time"))


def actual_minutes(meeting: dict) -> float:
    total = (meeting.get("calls_duration_seconds") or 0) / 60
    for e in meeting.get("offline_work_entries") or []:
        if isinstance(e, dict):
            total += _span(e.get("start_time"), e.get("end_time")) or 0
    return total


def meeting_minutes(meeting: dict, rule: dict) -> float:
    planned = planned_minutes(meeting) or 0
    if rule["length_by"] == "planned":
        return planned
    return actual_minutes(meeting) or planned


def minimum(rule: dict, meeting: dict) -> int:
    """The length a meeting needs on its own. "min": its part's (a combined meeting: the lower of
    its parts). "time": a full meeting by the school's card. "all": none."""
    parts = _TYPE_PARTS.get(meeting.get("meeting_service_type"), ())
    if rule["count_by"] == "min":
        by_part = rule.get("min_by_part") or {}
        return min((by_part.get(p, rule["min_minutes"]) for p in parts), default=rule["min_minutes"])
    if rule["count_by"] == "time":
        durations = meeting.get("card_minutes") or {}
        return min((durations[p] for p in parts if durations.get(p)), default=0)
    return 0


def length_verdict(meeting: dict, rule: dict) -> str:
    """"counted" | "short" | "ask" (planned long, measured short). Unknown length counts."""
    need = minimum(rule, meeting)
    planned = planned_minutes(meeting)
    actual = actual_minutes(meeting) if rule["length_by"] == "actual" and meeting.get("status") == "completed" else 0
    if need <= 0:
        return "counted"
    if actual > 0:
        if actual >= need:
            return "counted"
        return "ask" if planned is not None and planned >= need else "short"
    return "counted" if planned is None or planned >= need else "short"


def _decision(meeting: dict, decisions: dict | None):
    d = (decisions or {}).get(str(meeting.get("id")))
    if d == "not_held":
        return None if meeting.get("status") == "completed" else False
    return d


def counts_in_round(meeting: dict, counting: dict | None) -> bool:
    """Whether a meeting inside the round's dates fills the school's need (no questions here).
    counting = {"rules": meeting_rounds.meeting_rules, "decisions": counted_meetings}."""
    if not counting or not (counting.get("rules") or {}).get("rule"):
        return True
    d = _decision(meeting, counting.get("decisions"))
    if d is not None:
        return bool(d)
    if meeting.get("booking_token_id"):
        return True
    rule = rule_for(counting["rules"], meeting.get("plan_rule"))
    return length_verdict(meeting, rule) != "short"


def check(meeting: dict, rule: dict, today: str, decisions: dict | None = None) -> str:
    """One meeting in the check before a round is created: "counted" | "short" | "skip" |
    "ask_status" | "ask_length". A future meeting counts when it's live."""
    d = _decision(meeting, decisions)
    if d is not None:
        return "counted" if d else "skip"
    status = meeting.get("status")
    if status != "completed":
        if (meeting.get("meeting_date") or "")[:10] >= today:
            if status != "scheduled":
                return "skip"
        else:
            action = rule["past_status"].get(status, "skip")
            if action != "count":
                return "skip" if action == "skip" else "ask_status"
    if meeting.get("booking_token_id"):
        return "counted"
    v = length_verdict(meeting, rule)
    return "ask_length" if v == "ask" else v


def question(meeting: dict, verdict: str) -> dict:
    return {"id": meeting["id"], "date": (meeting.get("meeting_date") or "")[:10], "reason": verdict[4:],
            "status": meeting.get("status"), "service_type": meeting.get("meeting_service_type"),
            "planned": planned_minutes(meeting), "actual": round(actual_minutes(meeting))}


def not_counted_reason(meeting: dict, rule: dict, verdict: str, decisions: dict | None = None) -> dict:
    """Why a meeting before a round wasn't counted ("פגישות השנה" in the round setup):
    {"kind": "decided"} (the manager answered "no"), {"kind": "short", need, minutes, length_by},
    or {"kind": "status", status, future}."""
    if _decision(meeting, decisions) is False:
        return {"kind": "decided"}
    if verdict == "short":
        return {"kind": "short", "need": minimum(rule, meeting), "minutes": round(meeting_minutes(meeting, rule)),
                "length_by": rule["length_by"]}
    return {"kind": "status", "status": meeting.get("status")}


def held_stats(meetings: list[dict], rule: dict, planned: int | None, duration: int | None, today: str,
               decisions: dict | None = None) -> dict:
    """A part's meetings before a round (already filtered to the part and the dates) against the
    number the plan put there (None = the card has no plan). gap / surplus are only shown to the
    manager: a round never adds or drops a meeting because of them by itself."""
    counted, questions, not_counted, reasons = [], [], {"short": 0, "status": 0}, {}
    for m in meetings:
        v = check(m, rule, today, decisions)
        if v == "counted":
            counted.append(m)
        elif v.startswith("ask"):
            # Total time: a partly measured meeting still adds its minutes — nothing to ask.
            if rule["count_by"] == "time" and v == "ask_length":
                counted.append(m)
            else:
                questions.append(question(m, v))
        elif v == "short" and rule["count_by"] == "time":
            counted.append(m)
        else:
            not_counted["short" if v == "short" else "status"] += 1
            if m.get("id"):
                reasons[str(m["id"])] = not_counted_reason(m, rule, v, decisions)
    minutes = round(sum(meeting_minutes(m, rule) for m in counted))
    number = len(counted)
    if rule["count_by"] == "time" and duration:
        number = int(minutes // duration)
        if rule["long_meeting"] == "cap":
            number = min(number, len(counted))
    show = rule["show_past"] and planned is not None
    return {
        "recorded": len(meetings), "counted": number, "minutes": minutes, "by_time": rule["count_by"] == "time",
        "counted_ids": [str(m["id"]) for m in counted if m.get("id")],
        "no_duration": rule["count_by"] == "time" and not duration,
        "partial": sum(1 for m in counted if length_verdict(m, rule) == "ask"),
        "not_counted_short": not_counted["short"], "not_counted_status": not_counted["status"],
        "not_counted_reasons": reasons,
        "show": rule["show_past"], "questions": questions if rule["show_past"] else [],
        "gap": max(0, planned - number) if show else 0,
        "surplus": max(0, number - planned) if show else 0,
    }


def auto_decisions(meetings: list[dict], round_rules: dict | None, today: str, decisions: dict | None = None) -> dict:
    """What creation fixes for the round's own past meetings that nobody marked as held: "skip" ones
    stop counting until they are marked completed. Asked ones left unanswered keep counting (no
    request is sent because of them)."""
    out = {}
    if not (round_rules or {}).get("rule"):
        return out
    for m in meetings:
        if m.get("status") != "scheduled" or (m.get("meeting_date") or "")[:10] >= today or _decision(m, decisions) is not None:
            continue
        if rule_for(round_rules, m.get("plan_rule"))["past_status"]["scheduled"] == "skip":
            out[str(m["id"])] = "not_held"
    return out
