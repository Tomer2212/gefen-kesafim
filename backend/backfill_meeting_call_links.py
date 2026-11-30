"""One-time backfill (2026-11-29): calls of meetings logged for a day that had already passed.

Until then nothing attributed calls to a meeting created for (or moved to) a day before
yesterday — only opening its row's "בפועל" panel did. This syncs, for the current academic
year up to yesterday:
  1. every scheduled/completed meeting that was never synced (calls_synced_at is null);
  2. every meeting holding an automatic call link of another day or school (it was moved) —
     those links are detached and their calls attributed to their own day again.
Same code as the live path (schools_router._sync_school_days_calls), so the opt-in
auto-completion runs too.

Usage (from backend/):
  python backfill_meeting_call_links.py --dry-run   # reads the provider, writes nothing, prints an estimate
  python backfill_meeting_call_links.py             # does it
"""
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

from supabase_client import get_admin_client  # noqa: E402
from academic_years import DEFAULT_ACADEMIC_YEAR, get_academic_year_date_range  # noqa: E402
from routers.calls_router import (  # noqa: E402
    _call_date_il, _get_integration_config, _pull_org_calls, _pull_school_calls,
)
from routers.schools_router import (  # noqa: E402
    _AUTO_COMPLETE_MIN_SECONDS, _attribute_calls_to_meetings, _calls_of_school, _detach_other_day_links,
    _recompute_meeting_aggregates, _sum_offline_seconds, _sync_school_days_calls,
)

MEETING_SELECT = (
    "id, school_id, meeting_date, status, start_time, end_time, advisor_ids, advisor_id, stage_scope, "
    "calls_synced_at, calls_duration_seconds, offline_work_entries, auto_complete_blocked, schools!inner(org_id)"
)


def _targets(db, year_start: str, yesterday: str):
    """(never-synced meetings, meetings holding another day's/school's automatic links)."""
    never = (
        db.table("meetings").select(MEETING_SELECT)
        .gte("meeting_date", year_start).lte("meeting_date", yesterday)
        .in_("status", ["scheduled", "completed"]).is_("calls_synced_at", "null").execute()
    ).data or []
    links = (
        db.table("meeting_call_links").select("meeting_id, school_id, call_time, source")
        .neq("source", "manual").gte("call_time", year_start).execute()
    ).data or []
    linked = defaultdict(list)
    for r in links:
        linked[r["meeting_id"]].append(r)
    moved = []
    ids = list(linked)
    if ids:
        for m in db.table("meetings").select(MEETING_SELECT).in_("id", ids).execute().data or []:
            if any(_call_date_il(r.get("call_time")) != str(m.get("meeting_date") or "")[:10]
                   or (r.get("school_id") or m["school_id"]) != m["school_id"] for r in linked[m["id"]]):
                moved.append(m)
    return never, moved


def _estimate(org_id: str, cfg: dict, days: dict, meetings_by_day: dict, auto_on: bool) -> tuple[int, int]:
    """Read-only: pulls the calls, attributes them in memory. (meetings that would get calls,
    scheduled meetings that would become completed). Mirrors/manual links are ignored — an estimate."""
    got, completes = 0, 0
    for day in sorted(days):
        org_calls = None
        if cfg.get("provider") != "exm":
            org_calls = _pull_org_calls(org_id, f"{day}T00:00:00", f"{day}T23:59:59")["calls"]
        for school_id in days[day]:
            if org_calls is not None:
                calls = _calls_of_school(org_calls, school_id)
            else:
                calls = None
                for attempt in range(3):  # a network blip must not end a run of thousands of pulls
                    try:
                        calls = _pull_school_calls(org_id, school_id, f"{day}T00:00:00", f"{day}T23:59:59")
                        break
                    except Exception as exc:
                        print(f"  pull failed ({school_id} {day}, attempt {attempt + 1}): {exc}")
                        time.sleep(5 * (attempt + 1))
                if calls is None:
                    continue
            calls = [c for c in calls if not c.get("pending_school_resolution")]
            meetings = meetings_by_day.get((school_id, day), [])
            seconds = defaultdict(int)
            for cid, mid in _attribute_calls_to_meetings(calls, meetings).items():
                seconds[mid] += next(c.get("duration_seconds") or 0 for c in calls if c["call_id"] == cid)
            for m in meetings:
                if not seconds.get(m["id"]):
                    continue
                got += 1
                total = seconds[m["id"]] + _sum_offline_seconds(m.get("offline_work_entries"))
                if (auto_on and m.get("status") == "scheduled" and m.get("start_time")
                        and not m.get("auto_complete_blocked") and total >= _AUTO_COMPLETE_MIN_SECONDS):
                    completes += 1
    return got, completes


def main(dry_run: bool) -> None:
    db = get_admin_client()
    today = datetime.now(ZoneInfo("Asia/Jerusalem")).date()
    yesterday = (today - timedelta(days=1)).isoformat()
    year_start = get_academic_year_date_range(DEFAULT_ACADEMIC_YEAR)[0].isoformat()
    never, moved = _targets(db, year_start, yesterday)
    print(f"{year_start} .. {yesterday}: {len(never)} never-synced meeting(s), {len(moved)} meeting(s) with another day's calls")

    by_org: dict = defaultdict(lambda: {"never": [], "moved": []})
    for m in never:
        by_org[m["schools"]["org_id"]]["never"].append(m)
    for m in moved:
        by_org[m["schools"]["org_id"]]["moved"].append(m)

    for org_id, group in by_org.items():
        cfg = _get_integration_config(org_id)
        if not cfg or not cfg.get("enabled"):
            print(f"org {org_id}: no calls integration — skipped")
            continue
        org = db.table("organizations").select("name, auto_complete_meetings_from_activity_enabled").eq("id", org_id).execute().data[0]
        days: dict = defaultdict(set)
        for m in group["never"]:
            days[str(m["meeting_date"])[:10]].add(m["school_id"])
        print(f"\norg {org.get('name')} ({cfg.get('provider')}): {len(group['never'])} never-synced, "
              f"{len(group['moved'])} moved, {sum(len(s) for s in days.values())} school-day(s), "
              f"auto-complete {'ON' if org.get('auto_complete_meetings_from_activity_enabled') else 'off'}")
        for m in group["moved"]:
            print(f"  moved meeting {m['id']} (school {m['school_id']}, now {m['meeting_date']}): its other-day calls will be detached")

        if dry_run:
            meetings_by_day: dict = defaultdict(list)
            for day, schools in days.items():
                for m in (db.table("meetings").select(MEETING_SELECT).eq("meeting_date", day)
                          .in_("school_id", list(schools)).execute().data or []):
                    meetings_by_day[(m["school_id"], day)].append(m)
            got, completes = _estimate(org_id, cfg, days, meetings_by_day,
                                       bool(org.get("auto_complete_meetings_from_activity_enabled")))
            print(f"  estimate: {got} meeting(s) would get calls, {completes} would move to 'בוצעה'")
            continue

        pairs = {(m["school_id"], str(m["meeting_date"])[:10]) for m in group["never"]}
        for m in group["moved"]:
            pairs |= set(_detach_other_day_links(db, m["id"], m["school_id"], m["meeting_date"]))
            _recompute_meeting_aggregates(db, m["id"])
            pairs.add((m["school_id"], str(m["meeting_date"])[:10]))
        done = _sync_school_days_calls(org_id, pairs)
        print(f"  done: {done} of {len(pairs)} school-day(s) synced")

    if dry_run:
        print("\ndry run — nothing written")


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
