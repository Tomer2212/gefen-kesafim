"""Deleting an advisor's field day that sent links already offer ("ימי שטח").

A physical request's days are stored inside its link when it's sent (date_ranges[].segments, one
segment per field day — tasks_router._build_meeting_ranges), so deleting the field day alone would
leave every such link offering it. affected() lists the not-yet-booked physical requests of the
org's live links that offer this advisor that day; remove() takes the day out of them — a request
left with no day is removed like round_requests.drop (its keys in dropped_keys, so its round shows
"חסרה פגישה ולא נשלחה בקשה"; a link left empty is closed). Old rounds' links too: it reads the
links themselves, not the round. Runs under the advisor+day booking lock.
"""
from __future__ import annotations

from datetime import datetime, timezone

import booking_lock
import round_requests


def _single_day(seg: dict, day: str) -> bool:
    return seg.get("start_date") == day and seg.get("end_date") == day


def _segments(range_row: dict) -> list[dict]:
    return range_row.get("segments") or [{"start_date": range_row.get("start_date"), "end_date": range_row.get("end_date")}]


def _live_links(db, org_id: str) -> list[dict]:
    rows = (
        db.table("meeting_booking_tokens")
        .select("id, task_id, school_id, advisor_ids, date_ranges, booked_ranges, dropped_keys")
        .eq("org_id", org_id).is_("closed_message", "null")
        .gt("expires_at", datetime.now(timezone.utc).isoformat()).execute().data or []
    )
    return [r for r in rows if r.get("date_ranges")]


def _hits(link: dict, advisor_id: str, day: str) -> list[dict]:
    booked = set(link.get("booked_ranges") or [])
    out = []
    for r in link.get("date_ranges") or []:
        if r.get("key") in booked or (r.get("meeting_type") or "remote") != "physical":
            continue
        if advisor_id not in (r.get("advisor_ids") or link.get("advisor_ids") or []):
            continue
        if any(_single_day(s, day) for s in _segments(r)):
            out.append(r)
    return out


def affected(db, org_id: str, advisor_id: str, day: str) -> list[dict]:
    """[{token_id, school_id, school_name, task_id, task_name, key, label, last_day}]."""
    out = []
    for link in _live_links(db, org_id):
        for r in _hits(link, advisor_id, day):
            out.append({"token_id": link["id"], "school_id": link.get("school_id"), "task_id": link.get("task_id"),
                        "key": r.get("key"), "label": r.get("label") or "",
                        "last_day": not [s for s in _segments(r) if not _single_day(s, day)]})
    if out:
        school_ids = list({x["school_id"] for x in out if x["school_id"]})
        task_ids = list({x["task_id"] for x in out if x["task_id"]})
        names = {s["id"]: s.get("name") or "" for s in db.table("schools").select("id, name").in_("id", school_ids).execute().data or []} if school_ids else {}
        tasks = {t["id"]: t.get("name") or "" for t in db.table("org_tasks").select("id, name").in_("id", task_ids).execute().data or []} if task_ids else {}
        for x in out:
            x["school_name"] = names.get(x["school_id"], "")
            x["task_name"] = tasks.get(x["task_id"], "")
    return sorted(out, key=lambda x: (x["school_name"], x["label"]))


def remove(db, org_id: str, advisor_id: str, day: str) -> int:
    """Takes the day out of every affected request; returns how many requests were touched."""
    touched = 0
    changed: dict[str, list[dict]] = {}  # link id → its ranges before
    with booking_lock.booking_locks([booking_lock.advisor_day_key(advisor_id, day)]):
        links = [x for x in _live_links(db, org_id) if _hits(x, advisor_id, day)]
        stages = {}
        sids = list({x["school_id"] for x in links if x.get("school_id")})
        if sids:
            stages = {s["id"]: s for s in db.table("schools").select("id, stage").in_("id", sids).execute().data or []}
        for link in links:
            hit_keys = {r.get("key") for r in _hits(link, advisor_id, day)}
            school = stages.get(link.get("school_id")) or {}
            booked = set(link.get("booked_ranges") or [])
            kept, gone = [], []
            for r in link["date_ranges"]:
                if r.get("key") not in hit_keys:
                    kept.append(r)
                    continue
                touched += 1
                segs = [s for s in _segments(r) if not _single_day(s, day)]
                if not segs:
                    gone.append(r)
                    continue
                kept.append({**r, "segments": segs, "start_date": min(s["start_date"] for s in segs),
                             "end_date": max(s["end_date"] for s in segs)})
            patch: dict = {"date_ranges": kept}
            if gone:
                still = set().union(*(round_requests.range_keys(r, school) for r in kept if r.get("key") not in booked), set())
                dropped = {tuple(k) for k in link.get("dropped_keys") or []} | (set().union(*(round_requests.range_keys(r, school) for r in gone)) - still)
                patch["dropped_keys"] = [list(k) for k in sorted(dropped, key=str)]
                if not kept:
                    patch["closed_message"] = round_requests.CLOSED_MESSAGE
            db.table("meeting_booking_tokens").update(patch).eq("id", link["id"]).execute()
            changed[link["id"]] = link["date_ranges"]
    # A request booked (on another day) at this very moment stays as it was.
    if changed:
        for now in db.table("meeting_booking_tokens").select("id, date_ranges, booked_ranges").in_("id", list(changed)).execute().data or []:
            booked_now = set(now.get("booked_ranges") or [])
            before = {r.get("key"): r for r in changed[now["id"]]}
            ranges = now.get("date_ranges") or []
            have = {r.get("key") for r in ranges}
            restore = [before[k] for k in booked_now if k in before and k not in have]
            fixed = [before[r.get("key")] if r.get("key") in booked_now and r.get("key") in before else r for r in ranges]
            if restore or fixed != ranges:
                db.table("meeting_booking_tokens").update({"date_ranges": [*fixed, *restore], "closed_message": None}).eq("id", now["id"]).execute()
    return touched
