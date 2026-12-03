"""'להחיל' of "מה אם" (stage 3ב-3ב): the round's links already sent follow a new advisor / meeting
length of the round (school_plan[sid][part].advisor_swap / .lengths — meeting_rounds.plan_advisors /
plan_length) in place: the same link, its not-yet-booked requests only. A booked request is never
touched. Runs under the requests' booking locks, re-reading each link inside them, like
field_day_links.remove. A school with the link open and old data is refused when it books (the
booking re-checks the request's length and its advisors' calendars).
"""
from __future__ import annotations

import booking_lock
import meeting_rounds
import round_requests
import task_logic


def swap_delta(before: dict | None, after: dict | None) -> dict[str, str]:
    """{from: to} to apply to a link's advisors: swaps added, and cancelled ones undone."""
    before, after = before or {}, after or {}
    delta = {a: b for a, b in after.items() if before.get(a) != b}
    delta.update({b: a for a, b in before.items() if a not in after})
    return delta


def planned_updates(links: list[dict], old_plan: dict, new_plan: dict, card_length) -> list[dict]:
    """[{token_id, school_id, key, advisor_ids?, duration_minutes?}] for the round's requests whose
    advisor or length the new plan changes. card_length(school_id, parts) = the card's length."""
    out = []
    for link in links:
        sid = link.get("school_id")
        booked = set(link.get("booked_ranges") or [])
        for r in link.get("date_ranges") or []:
            if r.get("key") in booked or not r.get("round_plan_request"):
                continue
            parts = task_logic.meeting_parts(r.get("service_type"))
            change: dict = {}
            delta: dict[str, str] = {}
            for part in parts:
                delta.update(swap_delta((((old_plan or {}).get(sid) or {}).get(part) or {}).get("advisor_swap"),
                                        (((new_plan or {}).get(sid) or {}).get(part) or {}).get("advisor_swap")))
            ids = r.get("advisor_ids") or []
            new_ids = list(dict.fromkeys(delta.get(a, a) for a in ids))
            if new_ids != ids:
                change["advisor_ids"] = new_ids
            month = r.get("round_month")
            old_len = meeting_rounds.plan_length(old_plan, sid, parts, month)
            new_len = meeting_rounds.plan_length(new_plan, sid, parts, month)
            if old_len != new_len:
                length = new_len or card_length(sid, parts)
                if length and length != r.get("duration_minutes"):
                    change["duration_minutes"] = length
            if change:
                out.append({"token_id": link["id"], "school_id": sid, "key": r.get("key"), **change})
    return out


def apply(db, updates: list[dict]) -> int:
    """Writes them; returns how many requests changed. A request booked meanwhile stays as it is."""
    by_link: dict[str, list[dict]] = {}
    for u in updates:
        by_link.setdefault(u["token_id"], []).append(u)
    done = 0
    for token_id, ups in by_link.items():
        with booking_lock.booking_locks(sorted(f"range:{token_id}:{u['key']}" for u in ups)):
            rows = db.table("meeting_booking_tokens").select("id, date_ranges, booked_ranges, advisor_ids").eq("id", token_id).execute().data or []
            if not rows:
                continue
            link = rows[0]
            booked = set(link.get("booked_ranges") or [])
            want = {u["key"]: u for u in ups}
            ranges = []
            for r in link.get("date_ranges") or []:
                u = want.get(r.get("key"))
                if u and r.get("key") not in booked:
                    r = {**r, **{k: u[k] for k in ("advisor_ids", "duration_minutes") if k in u}}
                    done += 1
                ranges.append(r)
            patch = {"date_ranges": ranges}
            if link.get("advisor_ids") is not None:
                patch["advisor_ids"] = list(dict.fromkeys(a for r in ranges for a in r.get("advisor_ids") or []))
            db.table("meeting_booking_tokens").update(patch).eq("id", token_id).execute()
    return done


def round_links(db, round_id: str) -> list[dict]:
    """The live links of the round's active tasks."""
    tasks = db.table("org_tasks").select("id").eq("round_id", round_id).eq("status", "active").execute().data or []
    return round_requests.load_links(db, [t["id"] for t in tasks])
