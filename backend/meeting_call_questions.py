"""A call made by someone who doesn't perform any of the school's meetings that day enters a
meeting only after they say it belongs to it (decided 2026-12-31).

Before, `_attribute_calls_to_meetings` fell back to any live meeting of the day, so a colleague's
unrelated call to the school inflated another advisor's meeting (and could auto-complete it).
Now such a call gets a row in `meeting_call_questions` (service_role only, deny-all RLS) and the
person on the call is asked: "yes" = a manual link to the meeting they chose, "no" = it stays out.
Links that existed before are kept (`current`), and a meeting with no performing advisor at all
(legacy) keeps the old rule."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from meeting_labels import is_cancelled_like
import meeting_overlaps

logger = logging.getLogger(__name__)

TABLE = "meeting_call_questions"
NOTIFICATION_TYPE = "meeting_call_question"
# The popup is shown for calls of the last 48 h (like the "which school?" question); older open
# questions stay in the bell and in the meeting's "בפועל" panel.
POPUP_MAX_AGE = timedelta(hours=48)
# A question about an older call (a meeting logged for a past day) gets no bell notification —
# it is only offered in the meeting's "בפועל" panel.
NOTIFY_MAX_AGE = timedelta(days=7)

OPEN_STATUSES = ("pending", "moot")
QUESTION_SNAPSHOT_FIELDS = (
    "call_time", "duration_seconds", "contact_name", "contact_role", "counterpart_phone",
    "advisor_id", "counterpart_user_id", "own_key", "direction",
)


def call_people(call: dict) -> set:
    return {call.get("advisor_id"), call.get("counterpart_user_id"), *(call.get("handler_ids") or [])} - {None}


def asked_users(call: dict) -> list[str]:
    """Who is asked: the user of the line, else the handlers of the office phone it rings on."""
    if call.get("advisor_id"):
        return [call["advisor_id"]]
    return sorted({h for h in (call.get("handler_ids") or []) if h})


def _is_live(m: dict) -> bool:
    return m.get("status") != "postponed" and not is_cancelled_like(m.get("status"))


def split_calls(calls: list[dict], meetings_for_day: list[dict], current: dict | None = None):
    """Pure. Splits a school-day's attributable calls:
    - `regular`: a side of the call performs one of the day's meetings — attributed by
      `_attribute_calls_to_meetings` over all the day's meetings;
    - `kept`: {call_id: meeting_id} — a call nobody on it performs, linked before this rule to a
      meeting that is still live: it stays exactly there (never wanders by time to another one);
    - `legacy`: no such meeting, but a live meeting has no performing advisor at all — attributed
      among those meetings only (the old fallback, limited to them);
    - `questions`: {call_id: [live meeting ids]} — the person on the call is asked (also a call
      linked before this rule whose meeting was cancelled — it must not move to another advisor's).
    Returns (regular, legacy, legacy_meetings, questions, kept)."""
    current = current or {}
    live = [m for m in meetings_for_day if _is_live(m)]
    live_ids = {m["id"] for m in live}
    legacy_meetings = [m for m in live if not meeting_overlaps.advisor_ids(m)]
    regular, legacy, questions, kept = [], [], {}, {}
    for c in calls:
        people = call_people(c)
        if any(people.intersection(meeting_overlaps.advisor_ids(m)) for m in meetings_for_day):
            regular.append(c)
        elif current.get(c["call_id"]) in live_ids:
            kept[c["call_id"]] = current[c["call_id"]]
        elif legacy_meetings:
            legacy.append(c)
        elif live:
            questions[c["call_id"]] = [m["id"] for m in live]
    return regular, legacy, legacy_meetings, questions, kept


def existing_for_day(db, school_id: str, day: str) -> dict:
    rows = (db.table(TABLE).select("id, call_id, status, candidate_meeting_ids, linked_meeting_id, applies_to_day, asked_user_ids")
            .eq("school_id", school_id).eq("meeting_date", day).execute().data or [])
    return {r["call_id"]: r for r in rows}


def day_answer_users(existing: dict) -> set:
    """Users who answered a question of this school-day "not related — and my next calls today"
    (only the person asked can give it). Kept even if that one call was later attached by someone
    else: the answer was about the day."""
    return {u for r in existing.values() if r.get("applies_to_day") for u in (r.get("asked_user_ids") or [])}


def sync_questions(db, org_id: str, school_id: str, day: str, calls_by_id: dict,
                   questions: dict, owned_call_ids: set, existing: dict, meetings_for_day: list[dict]) -> None:
    """Writes the day's questions: new ones (+ a bell notification for a recent call), refreshed
    candidates of open ones, `moot` for ones whose call now belongs to a meeting by itself (the
    person joined it), and a "yes" whose meeting was deleted is asked again. A question whose
    meetings were all cancelled stays as is (the popup and panel show only live meetings).
    Non-fatal per step."""
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    moot_ids = []
    for cid, row in existing.items():
        # The status this write expects to find: an answer saved by someone else between this
        # sync's read and its write is never overwritten.
        expect = [row.get("status")]
        if row.get("status") == "linked":
            # Its manual link keeps a "yes" out of `questions`; back here = the link is gone (the
            # meeting was deleted, or the call was unlinked from the card and linked again): ask again.
            if cid not in questions:
                continue
            row = {**row, "status": "moot"}
        candidates = questions.get(cid)
        if cid in owned_call_ids:
            # The person now performs a meeting of the day: the call goes there by itself.
            if row.get("status") != "moot":
                moot_ids.append(row["id"])
        elif row.get("status") in OPEN_STATUSES and candidates is not None and (row.get("status") == "moot"
                                         or sorted(candidates) != sorted(row.get("candidate_meeting_ids") or [])):
            try:
                db.table(TABLE).update({"status": "pending", "candidate_meeting_ids": candidates,
                                         "linked_meeting_id": None}).eq("id", row["id"]).in_("status", expect).execute()
            except Exception as exc:
                logger.warning("meeting call question refresh failed (non-fatal) %s: %s", row["id"], exc)
    if moot_ids:
        try:
            db.table(TABLE).update({"status": "moot"}).in_("id", moot_ids).in_("status", ["pending", "not_related"]).execute()
            mark_notifications_read(db, [existing[cid]["call_id"] for cid in existing
                                         if existing[cid]["id"] in moot_ids], now_iso)
        except Exception as exc:
            logger.warning("meeting call questions moot failed (non-fatal): %s", exc)

    new = {cid: cands for cid, cands in questions.items() if cid not in existing}
    if not new:
        return
    # Who answered "not related — and my next calls with this school today" (applies_to_day):
    # their new calls of the day are recorded as answered, with no bell and no popup.
    day_no = day_answer_users(existing)
    rows = []
    for cid, cands in new.items():
        c = calls_by_id[cid]
        asked = asked_users(c)
        by = next((u for u in asked if u in day_no), None)
        rows.append({
            "org_id": org_id, "school_id": school_id, "meeting_date": day, "call_id": cid,
            "candidate_meeting_ids": cands, "asked_user_ids": asked,
            **({"status": "not_related", "answered_by": by, "answered_at": now_iso, "applies_to_day": True} if by else {"status": "pending"}),
            "call_time": c.get("start_time"), "duration_seconds": c.get("duration_seconds") or 0,
            **{k: c.get(k) for k in QUESTION_SNAPSHOT_FIELDS if k not in ("call_time", "duration_seconds")},
        })
    try:
        inserted = db.table(TABLE).upsert(rows, on_conflict="org_id,call_id,school_id",
                                          ignore_duplicates=True).execute().data or []
    except Exception as exc:
        logger.warning("meeting call questions insert failed (non-fatal) school=%s day=%s: %s", school_id, day, exc)
        return
    recent = [r for r in inserted if r.get("status") == "pending" and r.get("asked_user_ids") and _is_recent(r.get("call_time"), now, NOTIFY_MAX_AGE)]
    if recent:
        _notify(db, school_id, recent, meetings_for_day, now_iso)


def _is_recent(call_time, now: datetime, max_age: timedelta) -> bool:
    try:
        t = datetime.fromisoformat(str(call_time).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return now - t <= max_age
    except Exception:
        return False


def _names(db, ids) -> dict:
    ids = sorted({i for i in ids if i})
    if not ids:
        return {}
    rows = db.table("profiles").select("id, full_name").in_("id", ids).execute().data or []
    return {r["id"]: r.get("full_name") or "" for r in rows}


def meeting_label(m: dict, names: dict) -> str:
    who = ", ".join(n for n in (names.get(a) for a in meeting_overlaps.advisor_ids(m)) if n) or "יועץ אחר"
    hours = f" ({m['start_time']}–{m['end_time']})" if m.get("start_time") and m.get("end_time") else ""
    return f"{who}{hours}"


def _notify(db, school_id: str, rows: list[dict], meetings_for_day: list[dict], now_iso: str) -> None:
    from routers.schools_router import _call_time_to_israel_hm, _create_notifications
    try:
        school = (db.table("schools").select("name").eq("id", school_id).execute().data or [{}])[0]
        by_id = {m["id"]: m for m in meetings_for_day}
        names = _names(db, [a for m in meetings_for_day for a in meeting_overlaps.advisor_ids(m)])
        notifs = []
        for r in rows:
            cands = [by_id[i] for i in r.get("candidate_meeting_ids") or [] if i in by_id]
            who = " / ".join(meeting_label(m, names) for m in cands)
            contact = r.get("contact_name") or "איש קשר"
            if r.get("contact_role"):
                contact = f"{contact} ({r['contact_role']})"
            hm = _call_time_to_israel_hm(r.get("call_time")) or ""
            day = "/".join(reversed(str(r.get("meeting_date") or "").split("-")))
            title = f"שיחה עם {school.get('name') or 'המוסד'} ביום של פגישה של יועץ אחר"
            text = (f"זיהינו שדיברת עם {contact} מ{school.get('name') or 'המוסד'} ב-{day} {hm}. "
                    f"באותו יום יש פגישה עם המוסד של {who}. האם השיחה שלך קשורה לפגישה הזו?")
            for uid in r["asked_user_ids"]:
                notifs.append({"recipient_id": uid, "type": NOTIFICATION_TYPE, "data": {
                    "title": title, "text": text, "call_id": r["call_id"], "question_id": r["id"],
                    "school_id": school_id,
                }})
        _create_notifications(db, notifs)
        db.table(TABLE).update({"notified_at": now_iso}).in_("id", [r["id"] for r in rows]).execute()
    except Exception as exc:
        logger.warning("meeting call question notification failed (non-fatal): %s", exc)


def mark_notifications_read(db, call_ids: list[str], now_iso: str) -> None:
    for cid in call_ids:
        try:
            db.table("notifications").update({"read_at": now_iso}).eq("type", NOTIFICATION_TYPE) \
                .contains("data", {"call_id": cid}).is_("read_at", "null").execute()
        except Exception as exc:
            logger.warning("meeting call question notification read failed (non-fatal) %s: %s", cid, exc)


def describe(db, rows: list[dict]) -> list[dict]:
    """Rows → what the popup / panel shows: candidate meetings with their advisors and hours,
    the asked users' names, the school's name. Non-fatal enrichment."""
    if not rows:
        return []
    meeting_ids = sorted({i for r in rows for i in (r.get("candidate_meeting_ids") or [])} |
                         {r["linked_meeting_id"] for r in rows if r.get("linked_meeting_id")})
    meetings, names, schools = {}, {}, {}
    try:
        if meeting_ids:
            meetings = {m["id"]: m for m in db.table("meetings").select(
                "id, start_time, end_time, status, advisor_ids, advisor_id").in_("id", meeting_ids).execute().data or []}
        names = _names(db, [a for m in meetings.values() for a in meeting_overlaps.advisor_ids(m)]
                       + [u for r in rows for u in (r.get("asked_user_ids") or [])]
                       + [r.get("answered_by") for r in rows])
        school_ids = sorted({r["school_id"] for r in rows})
        schools = {s["id"]: s.get("name") for s in db.table("schools").select("id, name").in_("id", school_ids).execute().data or []}
    except Exception as exc:
        logger.warning("meeting call question enrichment failed (non-fatal): %s", exc)
    out = []
    for r in rows:
        cands = [meetings[i] for i in (r.get("candidate_meeting_ids") or []) if i in meetings and _is_live(meetings[i])]
        out.append({
            "id": r["id"], "call_id": r["call_id"], "school_id": r["school_id"],
            "school_name": schools.get(r["school_id"]), "meeting_date": r.get("meeting_date"),
            "status": r.get("status"), "applies_to_day": bool(r.get("applies_to_day")),
            "call_time": r.get("call_time"),
            "duration_seconds": r.get("duration_seconds") or 0,
            "contact_name": r.get("contact_name"), "contact_role": r.get("contact_role"),
            "asked_user_ids": r.get("asked_user_ids") or [],
            "asked_names": [names.get(u) for u in (r.get("asked_user_ids") or []) if names.get(u)],
            "answered_by_name": names.get(r.get("answered_by")),
            "linked_meeting_id": r.get("linked_meeting_id"),
            "candidates": [{
                "meeting_id": m["id"], "start_time": m.get("start_time"), "end_time": m.get("end_time"),
                "advisor_names": [names.get(a) for a in meeting_overlaps.advisor_ids(m) if names.get(a)],
            } for m in cands],
        })
    return out
