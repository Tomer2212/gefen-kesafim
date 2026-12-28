"""Read-only readiness check before restarting the Supabase project ("אתחול שרת המסד").

Run locally only (needs SUPABASE_PAT from the root .env):  python db_restart_check.py [--minutes 30]

Who is "active": every visible app tab polls the bell (backend → `notifications` filtered by
recipient_id), every minute while used and every 4-5 minutes when idle; a hidden tab asks nothing
(hooks/usePolling.js). So the recipient ids in edge_logs of the last N minutes = users with an open,
visible tab, and their number of distinct request minutes tells working from idle. Writes in
school_activity / meeting_activity by a user = really working. Also lists checks still running.
"""
import argparse
import datetime as dt
import re
import sys
import time
from pathlib import Path

import httpx
from dotenv import dotenv_values

ENV = dotenv_values(Path(__file__).parent.parent / ".env")
REF = re.search(r"https://([a-z0-9]+)\.supabase", ENV["SUPABASE_URL"]).group(1)
HEADERS = {"Authorization": "Bearer " + ENV["SUPABASE_PAT"].strip()}
API = f"https://api.supabase.com/v1/projects/{REF}"
IL = dt.timezone(dt.timedelta(hours=2))  # display only (winter); timestamps are compared in UTC


def sql(query: str) -> list:
    r = httpx.post(f"{API}/database/query", json={"query": query}, headers=HEADERS, timeout=60)
    r.raise_for_status()
    return r.json()


def logs(query: str, start: dt.datetime, end: dt.datetime) -> list:
    params = {"sql": query, "iso_timestamp_start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
              "iso_timestamp_end": end.strftime("%Y-%m-%dT%H:%M:%SZ")}
    for _ in range(4):
        r = httpx.get(f"{API}/analytics/endpoints/logs", params=params, headers=HEADERS, timeout=60)
        if r.status_code == 429:
            time.sleep(10)
            continue
        r.raise_for_status()
        body = r.json()
        if body.get("error"):  # the logs SQL is sandboxed ClickHouse; a bad query answers 200 + error
            raise RuntimeError(f"logs query failed: {body['error']}")
        return body.get("result") or []
    raise RuntimeError("logs endpoint rate-limited")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=int, default=30)
    minutes = ap.parse_args().minutes
    sys.stdout.reconfigure(encoding="utf-8")  # Windows console default would garble Hebrew
    now = dt.datetime.now(dt.timezone.utc)
    start = now - dt.timedelta(minutes=minutes)

    rows = logs(
        "select regexp_extract(log_attributes['request.search'], 'recipient_id=eq.([0-9a-f-]{36})', 1) as uid, "
        "count(distinct toStartOfMinute(timestamp)) as minutes, max(timestamp) as last "
        "from logs where source = 'edge_logs' and log_attributes['request.path'] = '/rest/v1/notifications' "
        "and log_attributes['request.search'] like '%recipient_id=eq.%' group by uid limit 500",
        start, now)
    tabs = {r["uid"]: r for r in rows if r.get("uid")}

    since = start.isoformat()
    writers: dict = {}
    for table in ("school_activity", "meeting_activity"):
        for r in sql(f"select actor_id, count(*) as n, max(created_at) as last from public.{table} "
                     f"where actor_type = 'user' and actor_id is not null and created_at >= '{since}' "
                     f"and coalesce(source, '') not in ('auto_complete', 'calls_sync', 'outlook') group by actor_id"):
            w = writers.setdefault(r["actor_id"], {"n": 0, "last": r["last"]})
            w["n"] += r["n"]
            w["last"] = max(w["last"], r["last"])

    running = sql("select count(*) as n from public.run_states where status in ('processing','saving') "
                  "and updated_at > now() - interval '3 minutes'")[0]["n"]

    ids = sorted(set(tabs) | set(writers))
    names = {}
    if ids:
        quoted = ",".join(f"'{i}'" for i in ids)
        names = {p["id"]: p for p in sql(
            f"select p.id, p.full_name, p.role, o.name as org from public.profiles p "
            f"left join public.organizations o on o.id = p.org_id where p.id in ({quoted})")}

    print(f"חלון: {minutes} הדקות האחרונות (עד {now.astimezone(IL):%H:%M} שעון ישראל)")
    print(f"בדיקות התאמה שרצות עכשיו: {running}")
    if not ids:
        print("אין אף משתמש עם מסך פתוח ופעיל, ואין שינויים של משתמשים — אפשר לאתחל.")
        return 0
    for uid in ids:
        p = names.get(uid, {})
        t, w = tabs.get(uid), writers.get(uid)
        bits = []
        if t:
            last = dt.datetime.fromisoformat(str(t["last"])[:19]).replace(tzinfo=dt.timezone.utc)
            kind = ("עובד עכשיו" if t["minutes"] >= minutes / 3 else
                    "מסך פתוח בהמתנה" if t["minutes"] >= 4 else "פנייה בודדת — כנראה פעולה אוטומטית")
            bits.append(f"מסך פתוח ({t['minutes']} דקות עם פניות, אחרונה {last.astimezone(IL):%H:%M}) — {kind}")
        if w:
            last = dt.datetime.fromisoformat(str(w["last"])[:19]).replace(tzinfo=dt.timezone.utc)
            bits.append(f"{w['n']} שינויים שמר במערכת (אחרון {last.astimezone(IL):%H:%M})")
        print(f"- {p.get('full_name') or uid} ({p.get('role') or '?'}, {p.get('org') or '?'}): " + "; ".join(bits))
    return 1


if __name__ == "__main__":
    sys.exit(main())
