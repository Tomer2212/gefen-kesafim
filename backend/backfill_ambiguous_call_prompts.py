"""One-off (2026-12-17): open "which school was this call with?" prompts that only ever listed one
school — the same number saved on two contacts of that school (107 of 223 prompts so far; e.g.
"גוונים 675694" had the secretary and the finance contact on one number). The scan now groups
the matches into people (calls_router._contact_options), so new calls are no longer asked about;
this script settles the prompts already open, using the school cards as they are today:

- one person left → the prompt is closed for that school (resolved_by NULL = the system) and its
  bell notifications are marked read;
- several people / schools → candidate_contacts is stored, so the prompt shows the new wording
  ("which contact did you talk to?"), with each school once.
Answered and dismissed prompts are never touched. Run after the deploy that added _contact_options.

    python backfill_ambiguous_call_prompts.py          # dry run: prints what would happen
    python backfill_ambiguous_call_prompts.py --apply
"""
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

from routers.calls_router import (  # noqa: E402
    _ambiguous_prompt_wording, _build_contact_map, _contact_options, _mark_call_notifications_read,
    _unique_schools,
)
from supabase_client import get_admin_client  # noqa: E402


def main(apply: bool) -> None:
    db = get_admin_client()
    rows = (
        db.table("calls_call_contact_resolutions").select("*")
        .eq("kind", "ambiguous").is_("resolved_school_id", "null").is_("dismissed_at", "null")
        .execute()
    ).data or []
    print(f"open ambiguous prompts: {len(rows)}")
    maps: dict = {}
    closed = updated = untouched = 0
    now_iso = datetime.now(timezone.utc).isoformat()
    for r in rows:
        org_id = r["org_id"]
        if org_id not in maps:
            maps[org_id] = _build_contact_map(org_id)
        options = _contact_options(maps[org_id].get(r.get("contact_phone_suffix") or "") or [])
        if len(options) == 1:
            o = options[0]
            print(f"  close  {r['call_id']}  {o['school_name']} — {o['name']} ({o['role']})")
            closed += 1
            if apply:
                done = (
                    db.table("calls_call_contact_resolutions")
                    .update({"resolved_school_id": o["school_id"], "resolved_at": now_iso,
                             "resolved_contact_name": o["name"], "resolved_contact_role": o["role"],
                             "candidate_schools": _unique_schools(options), "candidate_contacts": options})
                    .eq("id", r["id"]).is_("resolved_school_id", "null").execute()
                ).data
                if done and r.get("notified_recipient_ids"):
                    _mark_call_notifications_read(db, r["call_id"], r.get("notified_recipient_ids") or [], now_iso)
        elif len(options) > 1:
            print(f"  update {r['call_id']}  {len(options)} options: "
                  + "; ".join(f"{o['school_name']} — {o['name']}" for o in options))
            updated += 1
            if apply:
                schools = _unique_schools(options)
                db.table("calls_call_contact_resolutions").update({
                    "candidate_schools": schools, "candidate_contacts": options,
                }).eq("id", r["id"]).is_("resolved_school_id", "null").execute()
                # The bell shows the notification's own copy of the question — refresh it too.
                title, text = _ambiguous_prompt_wording({
                    "contact_name": r.get("contact_name"), "counterpart_phone": r.get("counterpart_phone"),
                    "candidate_schools": schools, "candidate_contacts": options,
                })
                notifs = (
                    db.table("notifications").select("id, data")
                    .eq("type", "call_contact_ambiguous").contains("data", {"call_id": r["call_id"]})
                    .execute()
                ).data or []
                for n in notifs:
                    data = {**(n.get("data") or {}), "title": title, "text": text,
                            "candidate_schools": schools, "candidate_contacts": options}
                    db.table("notifications").update({"data": data}).eq("id", n["id"]).execute()
        else:
            # The number is no longer on any card — leave the prompt as it is.
            print(f"  keep   {r['call_id']}  (number no longer on any card)")
            untouched += 1
    print(f"close: {closed}, update: {updated}, untouched: {untouched}" + ("" if apply else "  (dry run)"))


if __name__ == "__main__":
    main("--apply" in sys.argv)
