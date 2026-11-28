"""One-off (2026-11-26): the "historical" schools the past-meetings import created in the recycle
bin (status 'pending_deletion', created_via 'import_historical') become ordinary national-directory
schools, so the directory never locks them again.

1. Duplicates — a stub whose symbol was mistyped in the import file, of a school the org already
   has (PAIRS, approved one by one by the owner): every school-scoped row of the stub moves to the
   real school (meetings with their notes, calls, activity…), each meeting logs
   "reassigned_school", and the empty stub is deleted.
2. Every remaining stub linked to the directory: school_directory.return_to_directory, its
   placeholder secretary ("מתאם פגישות (רשומה היסטורית)") cleared and empty public fields filled
   from the directory.

    python migrate_historical_stubs.py          # dry run: prints what would happen
    python migrate_historical_stubs.py --apply
"""
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

import meeting_activity  # noqa: E402
import school_directory  # noqa: E402
from supabase_client import get_admin_client  # noqa: E402

ORG_ID = "4e0221ff-3596-452f-a6f7-462520d69ee6"  # גפני שלו

# stub symbol (mistyped in the import file) -> the real school's symbol. 384334 first: its target
# (348334) is itself a stub that step 2 then returns to the directory.
PAIRS = [
    ("384334", "348334"),
    ("11902", "113902"), ("144199", "114199"), ("72395", "172395"), ("21971", "210971"),
    ("211361", "211631"), ("213759", "213579"), ("321660", "312660"), ("411084", "410084"),
    ("413829", "413823"), ("41419", "414953"), ("17220", "417220"), ("510399", "510339"),
    ("513882", "513382"), ("610435", "610345"), ("61046", "611046"), ("6161276", "616276"),
    ("67564", "675694"), ("130488", "430488"), ("571768", "572768"), ("65002", "650002"),
]

# Every public table with a school_id column (information_schema, 2026-11-26).
SCHOOL_TABLES = [
    "advisor_schools", "calls_call_school_links", "check_logs", "check_metrics", "control_letters",
    "gefen_accounts", "gefen_year_closures", "goals", "meeting_activity", "meeting_booking_email_queue",
    "meeting_booking_tokens", "meeting_calendar_sync_queue", "meeting_call_links",
    "meeting_cancel_review_alerts", "meeting_notes", "meeting_reminders", "meeting_status_reminders",
    "meeting_upload_followups", "meetings", "mention_notifications", "notifications",
    "org_person_task_targets", "org_task_messages", "org_task_school_notes", "partial_row_updates",
    "school_activity", "school_advisors_current", "school_advisors_district", "school_advisors_gefen",
    "school_directory_links", "school_directory_update_requests", "school_files", "school_goals",
    "school_notes", "school_update_requests", "school_year_admin_data", "temp_advisor_access",
    "voicenter_call_school_links", "year_closure_notes", "yozma_incentive_selections",
]

PLACEHOLDER_SECRETARY = "מתאם פגישות (רשומה היסטורית)"


def _stubs(db) -> list[dict]:
    return (
        db.table("schools").select("*").eq("org_id", ORG_ID)
        .eq("created_via", "import_historical").eq("status", "pending_deletion").execute().data or []
    )


def _counts(db, school_id: str) -> dict[str, int]:
    out = {}
    for t in SCHOOL_TABLES:
        n = len(db.table(t).select("school_id").eq("school_id", school_id).execute().data or [])
        if n:
            out[t] = n
    return out


def merge_pairs(db, apply: bool) -> None:
    by_symbol: dict[str, list[dict]] = {}
    for s in db.table("schools").select("id, name, symbol, status, created_via").eq("org_id", ORG_ID).execute().data or []:
        by_symbol.setdefault((s.get("symbol") or "").strip(), []).append(s)
    for stub_sym, target_sym in PAIRS:
        stubs = [s for s in by_symbol.get(stub_sym, []) if s["created_via"] == "import_historical"]
        targets = sorted(
            [s for s in by_symbol.get(target_sym, []) if s["status"] != "deleted"],
            key=lambda s: s["status"] == "pending_deletion",
        )
        if len(stubs) != 1 or not targets:
            print(f"  ! {stub_sym} -> {target_sym}: stub {len(stubs)}, target {len(targets)} — skipped")
            continue
        stub, target = stubs[0], targets[0]
        counts = _counts(db, stub["id"])
        print(f"  {stub_sym} -> {target_sym} ({target['name']}, {target['status']}): {counts}")
        if not apply:
            continue
        meetings = db.table("meetings").select("*").eq("school_id", stub["id"]).execute().data or []
        for t in counts:
            try:
                db.table(t).update({"school_id": target["id"]}).eq("school_id", stub["id"]).execute()
            except Exception as exc:  # e.g. a unique key the target already holds — reported below
                print(f"    ! {t}: {exc}")
        left = _counts(db, stub["id"])
        if left:
            print(f"    ! rows left on the stub {left} — not deleted")
            continue
        meeting_activity.log_meeting_activity_bulk(db, [{
            "meeting_id": m["id"], "school_id": target["id"], "org_id": ORG_ID, "actor_id": None,
            "actor_type": "system", "source": None, "action": "reassigned_school",
            "before": m, "after": {**m, "school_id": target["id"]},
            "meta": {"from_school_name": f"{stub['name']} (סמל שגוי בייבוא: {stub_sym})", "to_school_name": target["name"]},
        } for m in meetings])
        db.table("schools").delete().eq("id", stub["id"]).execute()


def return_stubs(db, apply: bool) -> None:
    stubs = _stubs(db)
    links = {
        r["school_id"]: r["directory_id"]
        for r in db.table("school_directory_links").select("school_id, directory_id").eq("org_id", ORG_ID).execute().data or []
    }
    directory = {}
    ids = [links[s["id"]] for s in stubs if s["id"] in links]
    if ids:
        directory = {r["id"]: r for r in db.table("school_directory").select(school_directory.DIRECTORY_SELECT).in_("id", ids).execute().data or []}
    unlinked = [s for s in stubs if s["id"] not in links]
    print(f"  {len(stubs) - len(unlinked)} linked stubs -> directory; {len(unlinked)} unlinked left as they are: "
          f"{[s['symbol'] for s in unlinked]}")
    if not apply:
        return
    for s in stubs:
        if s["id"] not in links:
            continue
        school_directory.return_to_directory(db, s["id"], ORG_ID, None, "directory")
        patch = {"created_via": None}
        if s.get("secretary_name") == PLACEHOLDER_SECRETARY:
            patch["secretary_name"] = None
        entry = directory.get(links[s["id"]]) or {}
        for col, value in school_directory.copy_fields(entry).items():
            if col not in ("name", "symbol") and value not in (None, "", []) and s.get(col) in (None, "", []):
                patch[col] = value
        db.table("schools").update(patch).eq("id", s["id"]).execute()


def main() -> None:
    apply = "--apply" in sys.argv
    db = get_admin_client()
    print(f"{'APPLY' if apply else 'DRY RUN'} — {len(_stubs(db))} historical stubs in the recycle bin")
    print("1. duplicates:")
    merge_pairs(db, apply)
    print("2. back to the directory:")
    return_stubs(db, apply)
    if apply:
        print(f"done — {len(_stubs(db))} historical stubs left in the recycle bin")


if __name__ == "__main__":
    main()
