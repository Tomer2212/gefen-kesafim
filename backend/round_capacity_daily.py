"""The daily "היצע מול ביקוש" check of active rounds (by the work plan), after their requests went
out: each advisor's free time vs the round's meetings still not booked, per month
(rounds_router.capacity_for — the same calculation as the setup step). Runs inside the 5-minute
`tasks-recompute-progress` cron, Sun–Thu 07:00–08:00 Israel time, at most MAX_PER_TICK rounds a
tick (each advisor is one Outlook read); a round is claimed with a conditional update of
capacity_checked_at, so overlapping runs never check it twice.

Stored on the round: capacity_snapshot (the result), capacity_checked_at, capacity_alerted
({"advisor|MM|kind": status} — what was last told). An alert (bell, `round_capacity_alert`) goes
only when a line gets worse into risk/short; "unknown" (a calendar not read) neither opens nor
closes anything; a line that got better is updated silently.
"""
from __future__ import annotations

import logging
import time

import round_capacity_why
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

IL_TZ = ZoneInfo("Asia/Jerusalem")
CHECK_HOUR = 7
WORK_WEEKDAYS = {6, 0, 1, 2, 3}  # Python weekday(): Sunday … Thursday
MAX_PER_TICK = 3
TIME_BUDGET_SECONDS = 60  # no new round is taken after this (the next tick goes on)
NOTIFICATION_TYPE = "round_capacity_alert"
PREF_KEY = "notify_round_capacity"
RANK = {"ok": 0, "risk": 1, "short": 2}
MONTH_NAMES = {"09": "ספטמבר", "10": "אוקטובר", "11": "נובמבר", "12": "דצמבר", "01": "ינואר", "02": "פברואר",
               "03": "מרץ", "04": "אפריל", "05": "מאי", "06": "יוני", "07": "יולי", "08": "אוגוסט"}


def due_now(now: datetime) -> bool:
    return now.weekday() in WORK_WEEKDAYS and now.hour == CHECK_HOUR


def lines(result: dict) -> dict[str, dict]:
    """{"advisor|MM|remote|physical": {status, demand, supply, name, month}} — remote and "self"
    share one calendar (one status, demand summed)."""
    out: dict[str, dict] = {}
    for a in result.get("advisors") or []:
        for r in a.get("rows") or []:
            kind = "physical" if r["kind"] == "physical" else "remote"
            key = f"{a['id']}|{r['month']}|{kind}"
            line = out.setdefault(key, {"status": r["status"], "demand": 0, "supply": r.get("supply_min"),
                                        "name": a.get("name") or "", "month": r["month"], "kind": kind})
            line["demand"] += (r.get("demand_min") or 0) + (r.get("other_demand_min") or 0)
    return out


def next_alert_state(previous: dict, now_lines: dict[str, dict]) -> tuple[dict, list[dict]]:
    """(the state to store, the lines to alert about). A line alerts when it gets worse into
    risk/short; "unknown" keeps what was there; lines that disappeared are dropped."""
    state, alerts = {}, []
    for key, line in now_lines.items():
        status, before = line["status"], (previous or {}).get(key, "ok")
        if status == "unknown":
            state[key] = before
            continue
        state[key] = status
        if status in ("risk", "short") and RANK[status] > RANK.get(before, 0):
            alerts.append(line)
    return state, alerts


def _alert_text(alerts: list[dict]) -> str:
    def one(a):
        when = MONTH_NAMES.get(a["month"], a["month"])
        kind = "פגישות פיזיות" if a["kind"] == "physical" else "פגישות מרחוק"
        if a["status"] == "short" and a["supply"] is not None:
            missing = round((a["demand"] - a["supply"]) / 60, 1)
            text = f"{a['name']} · {when} · {kind}: חסרות {missing:g} שעות"
        else:
            text = f"{a['name']} · {when} · {kind}: כמעט מלא"
        reason = round_capacity_why.main_reason(a.get("why"))
        return f"{text} ({reason})" if reason else text
    shown = [one(a) for a in alerts[:4]]
    return "; ".join(shown) + ("…" if len(alerts) > 4 else "")


def _recipients(db, rnd: dict) -> list[str]:
    """The round's creator while they're still one of its org's owners/managers; else all of them."""
    staff = db.table("profiles").select("id").eq("org_id", rnd["org_id"]).in_("role", ["owner", "manager"]).execute().data or []
    ids = [p["id"] for p in staff]
    return [rnd["created_by"]] if rnd.get("created_by") in ids else ids


def kept_overrides(overrides: dict, now_lines: dict[str, dict]) -> dict:
    """A manager's "לאפשר שליחה בכל זאת" allows one shortage: once its line is no longer short it
    is dropped, so a new shortage of that advisor and month holds requests again. "unknown" (the
    calendar wasn't read) keeps it."""
    return {k: v for k, v in (overrides or {}).items()
            if (now_lines.get(k) or {}).get("status") in ("short", "unknown")}


def apply_why(previous: dict, result: dict, at: str) -> tuple[dict, dict[str, dict]]:
    """"למה?" (3ב-2ב): moves each row's `details` out of the result (they are never stored in the
    snapshot) and returns (the new baseline, {key: why}). Per line: fine → its baseline becomes
    today's details; at risk / short → why = what changed since its baseline; "unknown" (no
    details) → the baseline stays. Lines gone from the check leave the baseline. The rows of a
    line (remote and "self") get its `why`."""
    statuses = {k: line["status"] for k, line in lines(result).items()}
    details: dict[str, tuple[str, dict]] = {}
    for a in result.get("advisors") or []:
        for r in a.get("rows") or []:
            d = r.pop("details", None)
            if d is not None:
                details[f"{a['id']}|{r['month']}|{'physical' if r['kind'] == 'physical' else 'remote'}"] = (
                    "physical" if r["kind"] == "physical" else "remote", d)
    baseline, whys = {}, {}
    for key, status in statuses.items():
        before = (previous or {}).get(key)
        kind, d = details.get(key, (None, None))
        if d is None:
            if before:
                baseline[key] = before
            continue
        if status == "ok" or (status == "risk" and not before):
            # The last check with enough time ("risk" = nearly full, still enough — kept only when
            # the line was never fine, so a later shortage is explained from it, not "from the start").
            whys_base = before
            baseline[key] = {"at": at, "details": d}
            if status == "risk":
                whys[key] = round_capacity_why.explain(whys_base, d, kind)
            continue
        if before:
            baseline[key] = before
        whys[key] = round_capacity_why.explain(before, d, kind)
    for key, why in whys.items():
        if why:
            why["status"] = statuses[key]
    for a in result.get("advisors") or []:
        for r in a.get("rows") or []:
            why = whys.get(f"{a['id']}|{r['month']}|{'physical' if r['kind'] == 'physical' else 'remote'}")
            if why:
                r["why"] = why
    return baseline, whys


def purge_ended(db, today: str) -> int:
    """A round that ended or was closed keeps no calendar details ("למה?" names events)."""
    done = 0
    for q in (db.table("meeting_rounds").select("id, capacity_snapshot, capacity_baseline").lt("end_date", today),
              db.table("meeting_rounds").select("id, capacity_snapshot, capacity_baseline").eq("status", "closed")):
        for r in q.execute().data or []:
            snap = r.get("capacity_snapshot")
            has_why = any(row.get("why") for a in (snap or {}).get("advisors") or [] for row in a.get("rows") or [])
            if not r.get("capacity_baseline") and not has_why:
                continue
            for a in (snap or {}).get("advisors") or []:
                for row in a.get("rows") or []:
                    row.pop("why", None)
            db.table("meeting_rounds").update({"capacity_baseline": None, "capacity_snapshot": snap}).eq("id", r["id"]).execute()
            done += 1
    return done


def check_round(db, rnd: dict, now: datetime | None = None, notify: bool = True) -> dict:
    """Runs the check for one round, stores it and alerts as above. Returns the stored snapshot."""
    from routers import rounds_router
    from routers.schools_router import _create_notifications

    now = now or datetime.now(IL_TZ)
    owner_like = {"id": rnd.get("created_by"), "org_id": rnd["org_id"], "role": "owner"}
    result = rounds_router.capacity_for(rounds_router.round_capacity_body(rnd), owner_like, with_details=True)
    at = now.astimezone(timezone.utc).isoformat()
    baseline, whys = apply_why(rnd.get("capacity_baseline") or {}, result, at)
    now_lines = lines(result)
    for key, why in whys.items():
        if key in now_lines:
            now_lines[key]["why"] = why
    state, alerts = next_alert_state(rnd.get("capacity_alerted") or {}, now_lines)
    update = {"capacity_snapshot": result, "capacity_checked_at": at,
              "capacity_alerted": state, "capacity_baseline": baseline}
    overrides = kept_overrides(rnd.get("capacity_overrides") or {}, now_lines)
    if overrides != (rnd.get("capacity_overrides") or {}):
        update["capacity_overrides"] = overrides
    db.table("meeting_rounds").update(update).eq("id", rnd["id"]).execute()
    if alerts and notify:
        title = f"סבב \"{rnd['name']}\": ליועצים חסר זמן לפגישות" if any(a["status"] == "short" for a in alerts) \
            else f"סבב \"{rnd['name']}\": היומן של יועצים כמעט מלא"
        _create_notifications(db, [
            {"recipient_id": rid, "type": NOTIFICATION_TYPE, "ref_id": rnd["id"],
             "data": {"title": title, "text": _alert_text(alerts), "round_id": rnd["id"], "round_name": rnd["name"],
                      "deeplink": f"/admin?tab=tasks&subtab=schools&view=rounds&round={rnd['id']}"}}
            for rid in _recipients(db, rnd)], pref_key=PREF_KEY)
    return {"snapshot": result, "checked_at": now.astimezone(timezone.utc).isoformat(), "alerts": len(alerts),
            "overrides": overrides}


def run(db, now: datetime | None = None) -> dict:
    """The cron step. Non-fatal per round."""
    now = now or datetime.now(IL_TZ)
    if not due_now(now):
        return {"checked": 0}
    today = now.date().isoformat()
    try:
        purge_ended(db, today)
    except Exception as exc:
        logger.warning("round capacity: purge of ended rounds failed (non-fatal): %s", exc)
    start_local = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_start = start_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # no "+" in the filter
    rows = (db.table("meeting_rounds").select("*").eq("status", "active").eq("plan_mode", "plan")
            .gte("end_date", today).execute().data or [])

    def checked_today(r):
        at = r.get("capacity_checked_at")
        try:
            return bool(at) and datetime.fromisoformat(str(at).replace("Z", "+00:00")) >= start_local
        except ValueError:
            return False
    due = [r for r in rows if not checked_today(r)]
    checked = 0
    started = time.monotonic()
    for rnd in due[:MAX_PER_TICK]:
        if time.monotonic() - started > TIME_BUDGET_SECONDS:
            break
        # Claim: only the run that moves capacity_checked_at past today's start checks it.
        claimed = (db.table("meeting_rounds").update({"capacity_checked_at": now.astimezone(timezone.utc).isoformat()}).eq("id", rnd["id"])
                   .or_(f"capacity_checked_at.is.null,capacity_checked_at.lt.{day_start}").execute().data or [])
        if not claimed:
            continue
        try:
            check_round(db, rnd, now)
            checked += 1
        except Exception as exc:
            logger.warning("round capacity check failed for round %s (non-fatal): %s", rnd["id"], exc)
    return {"checked": checked, "due": len(due)}


# --- 3ב-2א: no new request emails for an advisor short of time ---------------------------------

def short_keys(rnd: dict | None) -> set[str]:
    """The round's lines short of time in its last check ("advisor|MM|remote|physical"), minus the
    ones a manager allowed anyway (capacity_overrides). "unknown" never blocks."""
    if not rnd or not rnd.get("capacity_snapshot"):
        return set()
    allowed = set((rnd.get("capacity_overrides") or {}).keys())
    return {k for k, line in lines(rnd["capacity_snapshot"]).items() if line["status"] == "short" and k not in allowed}


def range_line_key(range_row: dict, advisor_id: str) -> str:
    kind = "physical" if range_row.get("meeting_type") == "physical" else "remote"
    return f"{advisor_id}|{range_row.get('round_month')}|{kind}"


def blocked_range(range_row: dict, short: set[str]) -> list[str]:
    """The advisors that hold this request back (empty = it may go out). Only a round-plan request
    has a month; others are never held."""
    if not short or not range_row.get("round_month"):
        return []
    return [aid for aid in range_row.get("advisor_ids") or [] if range_line_key(range_row, aid) in short]


# A round part's card advisor types (takuma meetings are held by the גפן advisors).
_PART_ADVISOR_TYPES = {"gefen": ("gefen",), "current": ("current",), "district": ("district",), "takuma": ("gefen",)}


def school_short_lines(rnd: dict | None, school_id: str, advisors_by_type: dict, short: set[str]) -> list[dict]:
    """For the task wizard's pre-check (informational): the school's planned meetings in the round
    whose advisor is short of time that month — [{advisor_id, month, kind}]."""
    if not short or not rnd:
        return []
    out, seen = [], set()
    for part, info in ((rnd.get("school_plan") or {}).get(school_id) or {}).items():
        if not isinstance(info, dict):
            continue
        physical = set(info.get("physical") or [])
        # Advisors who book this meeting themselves get no request from the round — nothing waits.
        excluded = {a for a, types in (rnd.get("advisor_exclusions") or {}).items() if "all" in (types or []) or part in (types or [])}
        aids = {a for t in _PART_ADVISOR_TYPES.get(part, ()) for a in advisors_by_type.get(t) or []} - excluded
        for month, count in (info.get("months") or {}).items():
            if not count:
                continue
            kind = "physical" if month in physical else "remote"
            for aid in sorted(aids):
                key = f"{aid}|{month}|{kind}"
                if key in short and key not in seen:
                    seen.add(key)
                    out.append({"advisor_id": aid, "month": month, "kind": kind})
    return out
