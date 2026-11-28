"""A school whose details changed so that it no longer answers its round's filter leaves the round by
itself, and the round's and its tasks' creators are told at once — with the choice to put it back
exactly as it was ("החזר לסבב") or confirm.

meeting_rounds.auto_removed: {school_id: {"state": removed|confirmed|kept, "name", "symbol", "at", "by",
"reasons": [{"field", "label", "value"}], "saved": {...what the round held for it}}}.
- removed: out, waiting for a decision. confirmed: out, decided. kept: put back although it doesn't
  answer the filter — stays until a detail it wasn't kept for changes too.
- A school that answers the filter again (e.g. a wrong edit undone) returns by itself.

Only school details count (field conditions): a meeting booked, a goal met or a letter received is
the round's own progress, never a reason to leave it. A hand-picked round has no filter; there a
school leaves when it stops being an active client after the round was made.

Checked right after a school's details are saved (school_activity.change_listeners → schedule_check)
and by the 5-minute cron (meeting_rounds.refresh_round_caches), which covers every other path.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timezone

import booking_lock
import meeting_rounds
import task_logic
from supabase_client import get_admin_client

logger = logging.getLogger(__name__)

NOTIFICATION_TYPE = "round_school_removed"
# Computed from meetings, not a detail of the school.
_COMPUTED_FIELDS = {"meetings_completed", "meetings_hours"}
# A save can be several writes (e.g. the advisors list is cleared and rewritten): let it finish.
SETTLE_SECONDS = 3
_VALUE_LABELS = {
    "client_status": task_logic.CLIENT_STATUS_LABELS, "service_type": task_logic.SERVICE_TYPE_LABELS,
    "stage": task_logic.STAGE_LABELS, "finance_software": task_logic.FINANCE_SOFTWARE_LABELS,
    "order_method": task_logic.ORDER_METHOD_LABELS, "meeting_coordinator": task_logic.MEETING_COORDINATOR_LABELS,
}


def _is_detail(cond: dict) -> bool:
    return cond.get("type") == "field" and cond.get("field") not in _COMPUTED_FIELDS


def mismatch_reasons(criteria: dict | None, school: dict, year_row: dict | None) -> list[dict] | None:
    """None = its details answer the filter. Otherwise the details that don't (of the filter's
    closest "או" group). Conditions that aren't details are taken as answered."""
    closest: list[dict] | None = None
    for group in (criteria or {}).get("groups") or []:
        conditions = group.get("conditions") or []
        if not conditions:
            continue
        failed = [c for c in conditions if _is_detail(c) and not task_logic._eval_field_condition(c, school, year_row)]
        if not failed:
            return None
        if closest is None or len(failed) < len(closest):
            closest = failed
    if closest is None:
        return None  # no filter
    return [_reason(c["field"], school, year_row) for c in closest]


def _reason(field: str, school: dict, year_row: dict | None) -> dict:
    value = school.get(field) if field in school else (year_row or {}).get(field)
    if isinstance(value, (list, dict)) or field.startswith("advisor_"):
        text = None  # ids — the label alone says what changed
    else:
        text = _VALUE_LABELS.get(field, {}).get(value, value)
        text = "לא הוגדר" if text in (None, "") else str(text)
    return {"field": field, "label": task_logic.FIELD_LABELS.get(field, field), "value": text}


def _manual_reasons(db, rnd: dict, schools: list[dict], year_map: dict) -> dict[str, list[dict]]:
    """Hand-picked round: schools that stopped being active clients since it was made."""
    ids = [s["id"] for s in schools if (year_map.get(s["id"]) or {}).get("client_status") != "active"]
    if not ids:
        return {}
    rows = (
        db.table("school_activity").select("school_id, academic_year, changes").in_("school_id", ids)
        .gte("created_at", rnd["created_at"]).execute().data or []
    )
    changed = {r["school_id"] for r in rows
               if ((r.get("changes") or {}).get("client_status") or {}).get("from") == "active"}
    return {s["id"]: [_reason("client_status", s, year_map.get(s["id"]))] for s in schools if s["id"] in changed}


def evaluate(db, rnd: dict, schools: list[dict], year_map: dict) -> dict[str, list[dict]]:
    """{school_id: reasons} of the given schools that no longer belong in the round."""
    if rnd.get("criteria") is None:
        return _manual_reasons(db, rnd, schools, year_map)
    out = {}
    for s in schools:
        reasons = mismatch_reasons(rnd["criteria"], s, year_map.get(s["id"]))
        if reasons:
            out[s["id"]] = reasons
    return out


def plan_changes(rnd: dict, schools: list[dict], mismatched: dict[str, list[dict]]) -> tuple[list[str], list[str], list[str]]:
    """(schools leaving, schools returning, kept ones that answer the filter again)."""
    entries = rnd.get("auto_removed") or {}
    members = set(rnd.get("school_ids") or [])
    excluded = set(rnd.get("excluded_school_ids") or [])
    seen = {s["id"] for s in schools}
    leaving, returning, settled = [], [], []
    for sid, reasons in mismatched.items():
        if sid not in members or sid in excluded:
            continue
        entry = entries.get(sid)
        if entry and entry.get("state") == "kept" and {r["field"] for r in reasons} <= {r["field"] for r in entry.get("reasons") or []}:
            continue
        leaving.append(sid)
    for sid, entry in entries.items():
        if sid not in seen or sid in mismatched:
            continue
        if entry.get("state") == "kept":
            settled.append(sid)
        elif sid not in members:
            returning.append(sid)
    return leaving, returning, settled


# What the round holds per school, put back when the school returns.
_MAPS = ("physical_visitors", "part_exclusions", "school_plan", "advisor_choices")
_LISTS = ("physical_school_ids", "excluded_school_ids")


def _take_out(patch: dict, sid: str) -> dict:
    """Removes the school from the round's columns in patch; returns what they held for it."""
    saved: dict = {}
    patch["school_ids"] = [x for x in patch.get("school_ids") or [] if x != sid]
    for col in _LISTS:
        if sid in (patch.get(col) or []):
            saved[col] = True
            patch[col] = [x for x in patch[col] if x != sid]
    for col in _MAPS:
        held = patch.get(col) or {}
        if sid in held:
            saved[col] = held[sid]
            patch[col] = {k: v for k, v in held.items() if k != sid}
    return saved


def _put_back(patch: dict, sid: str, saved: dict | None) -> None:
    if sid not in (patch.get("school_ids") or []):
        patch["school_ids"] = [*(patch.get("school_ids") or []), sid]
    for col in _LISTS:
        if (saved or {}).get(col) and sid not in (patch.get(col) or []):
            patch[col] = [*(patch.get(col) or []), sid]
    for col in _MAPS:
        if col in (saved or {}):
            patch[col] = {**(patch.get(col) or {}), sid: saved[col]}


_COLUMNS = ("school_ids", "auto_removed", *_LISTS, *_MAPS)


def _columns(rnd: dict) -> dict:
    return {c: rnd.get(c) for c in _COLUMNS}


def _changed(rnd: dict, patch: dict) -> dict:
    return {c: v for c, v in patch.items() if v != rnd.get(c)}


def is_live(rnd: dict) -> bool:
    return rnd.get("status") == "active" and rnd["end_date"] >= date.today().isoformat()


def _relevant_ids(rnd: dict) -> list[str]:
    return list(dict.fromkeys([*(rnd.get("school_ids") or []), *(rnd.get("auto_removed") or {})]))


def check_round(db, rnd: dict, prefetched: tuple | None = None) -> bool:
    """Moves schools out of / back into one round as their details say, and tells its creators.
    True when the round changed. Found changes are confirmed on a second read before acting, so a
    save caught half-way never moves a school."""
    if not is_live(rnd):
        return False
    ids = _relevant_ids(rnd)
    if not ids:
        return False
    schools, _m, year_map, _g, _c = prefetched or task_logic._fetch_schools_and_meetings(
        rnd["org_id"], rnd["academic_year"], only_school_ids=ids)
    leaving, returning, settled = plan_changes(rnd, schools, evaluate(db, rnd, schools, year_map))
    if not (leaving or returning or settled):
        return False
    if prefetched is not None:
        time.sleep(SETTLE_SECONDS)
    suspects = [*leaving, *returning, *settled]
    with booking_lock.booking_locks([f"round-save:{rnd['id']}"]):
        db = get_admin_client()
        rows = db.table("meeting_rounds").select("*").eq("id", rnd["id"]).execute().data or []
        if not rows or not is_live(rows[0]):
            return False
        rnd = rows[0]
        schools, _m, year_map, _g, _c = task_logic._fetch_schools_and_meetings(
            rnd["org_id"], rnd["academic_year"], only_school_ids=suspects)
        mismatched = evaluate(db, rnd, schools, year_map)
        leaving, returning, settled = plan_changes(rnd, schools, mismatched)
        patch = _columns(rnd)
        entries = dict(patch["auto_removed"] or {})
        names = {s["id"]: s for s in schools}
        now = datetime.now(timezone.utc).isoformat()
        for sid in leaving:
            saved = _take_out(patch, sid)
            entries[sid] = {"state": "removed", "name": names[sid].get("name"), "symbol": names[sid].get("symbol"),
                            "at": now, "by": None, "reasons": mismatched[sid], "saved": saved}
        back = {}
        for sid in returning:
            back[sid] = entries.pop(sid)
            _put_back(patch, sid, back[sid].get("saved"))
        for sid in settled:
            entries.pop(sid)
        patch["auto_removed"] = entries or None
        patch = _changed(rnd, patch)
        if not patch:
            return False
        db.table("meeting_rounds").update({**patch, "updated_at": now}).eq("id", rnd["id"]).execute()
        tasks = _round_tasks(db, rnd["id"])
        _mark_decided(db, tasks, set(leaving))
        after = {**rnd, **patch}
    _notify(db, after, tasks, {sid: entries[sid] for sid in leaving}, back)
    close_decided_alerts(db, after)
    return True


def _round_tasks(db, round_id: str) -> list[dict]:
    return (db.table("org_tasks").select("id, name, status, created_by, matched_school_ids, round_exceptions")
            .eq("round_id", round_id).execute().data or [])


def _mark_decided(db, tasks: list[dict], school_ids: set[str]) -> None:
    """The round's "בעיות" doesn't ask again about a school that left by itself (it has its own list),
    and an earlier "keep in the task" of it no longer holds."""
    for t in tasks:
        exceptions = dict(t.get("round_exceptions") or {})
        touched = False
        for sid in school_ids & set(t.get("matched_school_ids") or []):
            ex = exceptions.get(sid) or {}
            exceptions[sid] = {**ex, "school": False, "aligned": sorted(set(ex.get("aligned") or []) | {f"{t['id']}|school|{sid}"})}
            touched = True
        if touched:
            t["round_exceptions"] = exceptions
            db.table("org_tasks").update({"round_exceptions": exceptions}).eq("id", t["id"]).execute()


def _recipients(db, rnd: dict, tasks: list[dict], school_ids: set[str]) -> list[str]:
    """The creators of the round and of its live tasks that include these schools, who are still
    the org's owners/managers; nobody left → all its owners and managers."""
    staff = (db.table("profiles").select("id, role").eq("org_id", rnd["org_id"]).in_("role", ["owner", "manager"]).execute().data or [])
    staff_ids = [p["id"] for p in staff]
    wanted = {rnd.get("created_by")} | {t.get("created_by") for t in tasks if t.get("status") in ("active", "scheduled")
                                        and (school_ids & set(t.get("matched_school_ids") or []) or t.get("status") == "scheduled")}
    return [sid for sid in staff_ids if sid in wanted] or staff_ids


def reasons_text(entry: dict) -> str:
    return ", ".join(f"{r['label']}: {r['value']}" if r.get("value") else r["label"] for r in entry.get("reasons") or [])


def _notify(db, rnd: dict, tasks: list[dict], left: dict[str, dict], back: dict[str, dict]) -> None:
    """One notification per recipient per check, whatever the number of schools. Non-fatal."""
    try:
        rows = []
        if left:
            shown = [f"{e.get('name')} ({reasons_text(e)})" for e in list(left.values())[:3]]
            title = (f"{next(iter(left.values())).get('name')} יצא מהסבב \"{rnd['name']}\" כי פרטיו השתנו" if len(left) == 1
                     else f"{len(left)} בתי ספר יצאו מהסבב \"{rnd['name']}\" כי פרטיהם השתנו")
            rows += [{"recipient_id": rid, "type": NOTIFICATION_TYPE, "ref_id": rnd["id"],
                      "data": {"title": title, "round_id": rnd["id"], "round_name": rnd["name"], "school_ids": list(left),
                               "text": "; ".join(shown) + ("…" if len(left) > 3 else "")}}
                     for rid in _recipients(db, rnd, tasks, set(left))]
        if back:
            names = ", ".join(e.get("name") or "" for e in list(back.values())[:3]) + ("…" if len(back) > 3 else "")
            rows += [{"recipient_id": rid, "type": "round_school_returned", "ref_id": rnd["id"],
                      "data": {"title": f"חזרו לסבב \"{rnd['name']}\" כי פרטיהם שוב מתאימים: {names}", "round_id": rnd["id"]}}
                     for rid in _recipients(db, rnd, tasks, set(back))]
        if rows:
            db.table("notifications").insert(rows).execute()
    except Exception as exc:
        logger.error("round membership notification failed for round %s: %s", rnd.get("id"), exc, exc_info=True)


def undecided(rnd: dict) -> list[dict]:
    """[{school_id, name, symbol, at, reasons}] waiting for a decision."""
    return [{"school_id": sid, **{k: e.get(k) for k in ("name", "symbol", "at", "reasons")}}
            for sid, e in (rnd.get("auto_removed") or {}).items() if e.get("state") == "removed"]


def close_decided_alerts(db, rnd: dict) -> None:
    """Marks the round's alerts read for everyone once each of their schools is decided. Non-fatal."""
    try:
        waiting = {u["school_id"] for u in undecided(rnd)}
        rows = (db.table("notifications").select("id, data").eq("type", NOTIFICATION_TYPE).eq("ref_id", rnd["id"])
                .is_("read_at", "null").execute().data or [])
        done = [r["id"] for r in rows if not waiting & set((r.get("data") or {}).get("school_ids") or [])]
        if done:
            db.table("notifications").update({"read_at": datetime.now(timezone.utc).isoformat()}).in_("id", done).execute()
    except Exception as exc:
        logger.warning("closing round membership alerts failed for round %s (non-fatal): %s", rnd.get("id"), exc)


def decide(db, rnd: dict, school_ids: list[str], keep: bool, user_id: str) -> dict:
    """The manager's answer about schools that left by themselves: keep = back in the round exactly
    as they were; otherwise they stay out. Call under the round's save lock. Returns the round."""
    patch = _columns(rnd)
    entries = dict(patch["auto_removed"] or {})
    now = datetime.now(timezone.utc).isoformat()
    for sid in school_ids:
        entry = entries.get(sid)
        if not entry or entry.get("state") == "kept":
            continue
        entries[sid] = {**entry, "state": "kept" if keep else "confirmed", "by": user_id, "at": now}
        if keep:
            _put_back(patch, sid, entry.get("saved"))
    patch["auto_removed"] = entries or None
    patch = _changed(rnd, patch)
    if patch:
        db.table("meeting_rounds").update({**patch, "updated_at": now}).eq("id", rnd["id"]).execute()
    after = {**rnd, **patch}
    close_decided_alerts(db, after)
    return after


def entries_after_manual_change(rnd: dict, school_ids: list[str], rebuilt: bool) -> dict | None:
    """auto_removed after a manager changed the round's list themselves: a rebuilt filter starts
    over; otherwise only what is still true stays (out → still out, kept → still in)."""
    if rebuilt:
        return None
    members = set(school_ids)
    out = {sid: e for sid, e in (rnd.get("auto_removed") or {}).items() if (e.get("state") == "kept") == (sid in members)}
    return out or None


def manual_entries(criteria: dict | None, schools: list[dict], year_map: dict) -> dict:
    """auto_removed entries of schools a manager added although they don't answer the filter: they
    stay in the round until another detail of theirs stops answering it (e.g. no longer a client)."""
    return {s["id"]: {"state": "kept", "reasons": mismatch_reasons(criteria, s, year_map.get(s["id"])) or []} for s in schools}


def kept_ids(rnd: dict) -> set[str]:
    return {sid for sid, e in (rnd.get("auto_removed") or {}).items() if e.get("state") == "kept"}


# --- right after a school's details are saved ---

_scheduled: set[str] = set()
_guard = threading.Lock()


def schedule_check(org_id: str | None) -> None:
    """Checks the org's rounds in a few seconds, once however many saves come meanwhile. Best-effort:
    a process stopped in between leaves it to the 5-minute cron."""
    if not org_id:
        return
    with _guard:
        if org_id in _scheduled:
            return
        _scheduled.add(org_id)
    timer = threading.Timer(SETTLE_SECONDS, _run, args=(org_id,))
    timer.daemon = True
    timer.start()


def _run(org_id: str) -> None:
    with _guard:
        _scheduled.discard(org_id)
    try:
        db = get_admin_client()
        rounds = (db.table("meeting_rounds").select("*").eq("org_id", org_id).eq("status", "active")
                  .gte("end_date", date.today().isoformat()).execute().data or [])
    except Exception as exc:
        logger.warning("round membership check failed for org %s (non-fatal, next cron run): %s", org_id, exc)
        return
    for rnd in rounds:
        try:
            check_round(db, rnd)
        except Exception as exc:
            logger.warning("round membership check failed for round %s (non-fatal, next cron run): %s", rnd.get("id"), exc)


def on_school_changed(events: list[dict]) -> None:
    """school_activity listener — only edits of details (a created / deleted school changes no round)."""
    for org_id in {e.get("org_id") for e in events if e.get("action") == "updated" and e.get("changes")}:
        schedule_check(org_id)
