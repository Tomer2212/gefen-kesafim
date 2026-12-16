"""
Backfill the "תקציב קבוע" drill-down (kvua_rows[].plans) into checks saved before it.

Every check stored its source files (summary.stored_file_paths). For each saved planning
result this re-runs the planning computation on those files IN MEMORY (as _process did:
the division's own doch, the finance files for identification), and copies only the
plans of each fixed-budget row onto the saved row — nothing else in the check changes.

Guards (a check is skipped, never half-written, when any fails):
- its planning file is among the stored files (by name);
- the recomputed fixed-budget rows equal the saved ones (budget, planned, difference);
- rows that originally needed manual classification are attributed by plan key only
  when the key belongs to one budget (reported as "approx").
The recomputed "טרם דווח" total is compared with the saved one, to report how many
checks reproduce exactly.

Usage (from backend/):
    python backfill_kvua_plans.py                 # dry run — downloads files, writes nothing
    python backfill_kvua_plans.py --limit 40      # dry run on the 40 newest checks
    python backfill_kvua_plans.py --apply         # writes check_logs.summary (+ run_states)
"""
import argparse
import copy
import json
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

import logging  # noqa: E402

logging.basicConfig(level=logging.ERROR)

from supabase_client import get_admin_client  # noqa: E402
from kvua_plans import plan_key  # noqa: E402
from logic.tikhnun_processor import STAGE_MAP, load_tikhnun, cross_reference_doch, build_tikhnun_result  # noqa: E402
from routers import analyze_router as ar  # noqa: E402
from zihuy_core import normalize_budget_name  # noqa: E402

RESULT_KEYS = ("tikhnun_result", "tikhnun_tikkon_result", "tikhnun_beinayim_result")
RUN_KEYS = {"tikhnun_result": "tikhnun", "tikhnun_tikkon_result": "tikhnun_tikkon",
            "tikhnun_beinayim_result": "tikhnun_beinayim"}


def _row_key(r):
    # Checks from June 2026 saved the raw stage ("יסודי בלבד"); today it is mapped.
    stage = str(r.get("stage") or "").strip()
    return (r.get("budget_type"), STAGE_MAP.get(stage, stage), r.get("sal"), r.get("tatsub"))


def _same_rows(saved, fresh):
    if len(saved) != len(fresh):
        return False
    fmap = {_row_key(r): r for r in fresh}
    for r in saved:
        f = fmap.get(_row_key(r))
        if f is None:
            return False
        for k in ("kvua", "tikhnun", "hefresh"):
            if abs(float(r.get(k) or 0) - float(f.get(k) or 0)) > 0.5:
                return False
    return True


def _doch_plan_key(orig):
    d = str(orig[3]).strip() if orig[3] else ""
    b = str(orig[1]).strip() if orig[1] else ""
    left = d.split("-")[0].strip()
    return left if left.isdigit() else f"{b}-{d}"


def _attribute_unidentified(results_clean, perut_rows):
    """Rows the user classified by hand back then (their choices weren't kept): give a row
    the plan's budget when its plan key belongs to exactly one budget. Returns how many
    rows stayed without a budget."""
    budgets_by_key: dict = {}
    for r in perut_rows[1:]:
        if r and len(r) > 17 and r[17] and r[0]:
            budgets_by_key.setdefault(plan_key(r), set()).add(str(r[0]).strip())
    left = 0
    for r in results_clean:
        if r.get("budget"):
            continue
        cands = budgets_by_key.get(_doch_plan_key(r["orig"]), set())
        if len(cands) == 1:
            r["budget"] = next(iter(cands))
        else:
            left += 1
    return left


def _recompute(plan_path, doch_paths, finance_paths, finance_type, academic_year):
    """Returns (fresh tikhnun result, rows left unattributed or None when exact)."""
    td = load_tikhnun(str(plan_path))
    if doch_paths:
        td = cross_reference_doch(td, str(doch_paths[0]))
    fresh = build_tikhnun_result(td)
    fresh, _ = ar._compute_multi_budget_tikhnun(
        fresh, str(plan_path), [str(p) for p in doch_paths],
        finance_paths=[str(p) for p in finance_paths], finance_type=finance_type,
        academic_year=academic_year,
    )
    left = None
    if fresh.get("pending_identification"):
        ctx = fresh.pop("_zihuy_ctx")
        results_clean = ctx["results_clean"]
        left = _attribute_unidentified(results_clean, ctx["perut_rows"])
        results_clean = [r for r in results_clean if r.get("budget")]
        ar._finalize_tikhnun_metrics(fresh, results_clean, ctx["budgets_raw"], ctx["perut_rows"])
    return fresh, left


def process_log(log, tmp: Path):
    """Returns (status, {result_key: {row_key: plans fields}}, notes)."""
    summary = log.get("summary") or {}
    stored = [sp for sp in (summary.get("stored_file_paths") or []) if isinstance(sp, dict)]
    if not stored:
        return "no_files", None, ""
    saved_results = {k: summary[k] for k in RESULT_KEYS if isinstance(summary.get(k), dict)}
    if not any(r.get("kvua_rows") for r in saved_results.values()):
        return "no_kvua", None, ""
    if all(all(row.get("plans_v") == 3 for row in r.get("kvua_rows") or []) for r in saved_results.values()):
        return "already", None, ""

    db = get_admin_client()
    paths = []
    for i, sp in enumerate(stored):
        dest = tmp / str(i) / sp["name"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(db.storage.from_("check-files").download(sp["path"]))
        paths.append(dest)
    try:
        gefen_paths, finance_paths, finance_type, tikhnun_paths = ar._classify_files(paths)
    except ValueError as exc:
        return "bad_files", None, str(exc)[:80]
    ay = log.get("academic_year")
    stats = []
    if gefen_paths:
        _dfs, _flags, stats = ar._load_gefen_files_unmerged(gefen_paths, ay)
    split = len(gefen_paths) == 2 and {s["division"] for s in stats} == {"tikkon", "beinayim"}

    out, notes, approx = {}, [], False
    exact_partial = True
    for key, saved in saved_results.items():
        rows = saved.get("kvua_rows") or []
        if not rows:
            continue
        fname = saved.get("filename")
        plan = next((p for p in tikhnun_paths if p.name == fname), None)
        if plan is None and len(tikhnun_paths) == 1:
            plan = tikhnun_paths[0]
        if plan is None:
            return "plan_missing", None, f"{key}: {fname}"
        doch = gefen_paths
        if gefen_paths and (split or len(tikhnun_paths) == 2):
            division = "tikkon" if saved.get("school_stage") == "תיכון" else "beinayim"
            own = ar._find_gefen_path_for_division(gefen_paths, stats, division)
            doch = [own] if own else gefen_paths
        fresh, left = _recompute(plan, doch, finance_paths, finance_type, ay)
        if not _same_rows(rows, fresh.get("kvua_rows") or []):
            return "rows_differ", None, key
        if left:
            approx = True
            notes.append(f"{key}: {left} rows unattributed")
        if saved.get("has_doch") and abs(float(saved.get("sum_hefresh_partial") or 0)
                                         - float(fresh.get("sum_hefresh_partial") or 0)) > 1:
            exact_partial = False
        fmap = {_row_key(r): r for r in fresh["kvua_rows"]}
        out[key] = {k: {f: fmap[k].get(f) for f in ("plans", "plans_total", "plans_office_total", "office_plans", "plans_v")}
                    for k in (_row_key(r) for r in rows)}
    status = "ok_exact" if exact_partial and not approx else ("ok_approx" if approx else "ok_partial_differs")
    return status, out, "; ".join(notes)


def _apply_to(result: dict, fields: dict):
    for row in result.get("kvua_rows") or []:
        f = fields.get(_row_key(row))
        if f:
            row.update(f)


BACKUP_DIR = Path(__file__).parent.parent / "backups"


def write(log, out, backup):
    db = get_admin_client()
    fresh_log = db.table("check_logs").select("summary").eq("id", log["id"]).execute().data[0]
    summary = fresh_log["summary"]
    backup.write(json.dumps({"table": "check_logs", "id": log["id"], "summary": summary}, ensure_ascii=False) + "\n")
    for key, fields in out.items():
        _apply_to(summary[key], fields)
    db.table("check_logs").update({"summary": summary}).eq("id", log["id"]).execute()
    run_id = summary.get("run_id")
    if run_id:
        rows = db.table("run_states").select("result").eq("id", run_id).execute().data
        if rows and rows[0].get("result"):
            result = rows[0]["result"]
            backup.write(json.dumps({"table": "run_states", "id": run_id, "result": result}, ensure_ascii=False) + "\n")
            # A six-year run's "tikhnun" is a copy of one division's result, so every
            # result gets every division's rows (the row key includes the stage).
            for k in RUN_KEYS.values():
                if isinstance(result.get(k), dict):
                    for fields in out.values():
                        _apply_to(result[k], fields)
            db.table("run_states").update({"result": result}).eq("id", run_id).execute()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--log-id")
    args = ap.parse_args()

    db = get_admin_client()
    q = db.table("check_logs").select("id, run_at, academic_year, summary").order("run_at", desc=True)
    if args.log_id:
        q = q.eq("id", args.log_id)
    logs = q.execute().data or []
    if args.limit:
        logs = logs[:args.limit]

    counts = Counter()
    backup = None
    if args.apply:
        BACKUP_DIR.mkdir(exist_ok=True)
        from datetime import datetime
        bpath = BACKUP_DIR / f"kvua_plans_backfill_{datetime.now():%Y%m%d_%H%M%S}.jsonl"
        backup = open(bpath, "w", encoding="utf-8")
        print("backup:", bpath, flush=True)
    for i, log in enumerate(logs, 1):
        tmp = Path(tempfile.mkdtemp(prefix="kvua_backfill_"))
        try:
            try:
                status, out, note = process_log(copy.deepcopy(log), tmp)
            except Exception as exc:
                status, out, note = "error", None, f"{type(exc).__name__}: {exc}"[:120]
            counts[status] += 1
            if status not in ("ok_exact", "already", "no_kvua"):
                print(f"[{i}/{len(logs)}] {log['id']} {str(log['run_at'])[:10]} {status} {note}", flush=True)
            # Approximate checks (hand-classified rows whose choice was lost) are left for
            # "עדכן בדיקה" — their reported amounts could be too low.
            if args.apply and out and status != "ok_approx":
                write(log, out, backup)
                backup.flush()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    if backup:
        backup.close()
    print("\nSUMMARY:", dict(counts), "(applied)" if args.apply else "(dry run — nothing written)")


if __name__ == "__main__":
    sys.exit(main())
