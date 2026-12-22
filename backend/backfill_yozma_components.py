"""
Re-count "בתכנון" of the "יוזמות וצרכים" table in checks saved before responses with
several components were counted per component (analyze_router._planned_by_code —
school 681379, 20.12.26: כיבוד showed 25,225 instead of 5,000).

Only the planning file is needed: "בתכנון" comes from it alone. For every saved planning
result the old computation (tikhnun_processor) is re-run IN MEMORY on the stored file:
- root yozma_03/04: re-counted only when the old computation reproduces the saved table
  exactly (codes, caps, planned, difference) — otherwise the check is skipped and listed;
- budgets[i].yozma_03/04: re-counted with the same rule (budget-filtered).
Only betikhnun / hefresh / is_negative change; meshuyakh and caps are kept.

Usage (from backend/):
    python backfill_yozma_components.py                  # dry run — writes nothing
    python backfill_yozma_components.py --log-id <id>    # one check
    python backfill_yozma_components.py --apply          # writes check_logs.summary (+ run_states)
"""
import argparse
import copy
import json
import shutil
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

import logging  # noqa: E402

logging.basicConfig(level=logging.ERROR)

from openpyxl import load_workbook  # noqa: E402

from supabase_client import get_admin_client  # noqa: E402
from logic.tikhnun_processor import load_tikhnun, build_tikhnun_result  # noqa: E402
from routers.analyze_router import _fix_root_yozma, _planned_by_code  # noqa: E402

RESULT_KEYS = ("tikhnun_result", "tikhnun_tikkon_result", "tikhnun_beinayim_result")
RUN_KEYS = ("tikhnun", "tikhnun_tikkon", "tikhnun_beinayim")
MULTS = ("yozma_03", "yozma_04")
BACKUP_DIR = Path(__file__).parent.parent / "backups"


def _perut_rows(plan_path):
    wb = load_workbook(str(plan_path), read_only=True)
    try:
        for sh in wb.sheetnames:
            rows = [list(r) for r in wb[sh].iter_rows(values_only=True)]
            if rows and len(rows[0]) > 15 and rows[0][14] == "עלות מענה כוללת":
                return rows
    finally:
        wb.close()
    return None


def _table(y):
    return ([(d.get("code"), d.get("cap"), d.get("betikhnun"), d.get("hefresh")) for d in y.get("detail") or []],
            y.get("max"), y.get("betikhnun"), y.get("hefresh"))


def _fields(y):
    return {"betikhnun": y.get("betikhnun"), "hefresh": y.get("hefresh"), "is_negative": y.get("is_negative"),
            "detail": {d["code"]: {"betikhnun": d.get("betikhnun"), "hefresh": d.get("hefresh")}
                       for d in y.get("detail") or []}}


def _recount_budget(bdict, perut):
    """Per-budget table with _planned_by_code (as _compute_per_budget_yozma now does)."""
    flexible = float((bdict.get("overview") or {}).get("flexible_remaining") or 0)
    changed = {}
    for m in MULTS:
        y = bdict.get(m)
        if not isinstance(y, dict) or not y.get("detail"):
            continue
        by_code = _planned_by_code(perut, [d["code"] for d in y["detail"]], bdict.get("name", ""))
        if all(int(by_code.get(d["code"], 0.0)) == d.get("betikhnun") for d in y["detail"]):
            continue
        ny = copy.deepcopy(y)
        for d in ny["detail"]:
            bt = by_code.get(d["code"], 0.0)
            diff = (d.get("cap") or 0) - bt
            d["betikhnun"] = int(bt)
            d["hefresh"] = int(min(diff, flexible) if diff >= 0 else diff)
        total = sum(by_code.values())
        ny["betikhnun"] = int(total)
        ny["hefresh"] = int((y.get("max") or 0) - total)
        ny["is_negative"] = ny["hefresh"] < 0
        changed[m] = _fields(ny)
    return changed


def process_log(log, tmp: Path):
    """Returns (status, {result_key: {"root": {mult: fields}, "budgets": {name: {mult: fields}}}}, note)."""
    summary = log.get("summary") or {}
    saved = {k: summary[k] for k in RESULT_KEYS
             if isinstance(summary.get(k), dict) and isinstance(summary[k].get("yozma_03"), dict)}
    if not saved:
        return "no_yozma", None, ""
    stored = [sp for sp in (summary.get("stored_file_paths") or []) if isinstance(sp, dict)]
    if not stored:
        return "no_files", None, ""

    db = get_admin_client()
    out, notes = {}, []
    for key, res in saved.items():
        fname = res.get("filename")
        cands = [sp for sp in stored if fname and sp.get("name") == fname]
        if not cands:
            cands = [sp for sp in stored if "תקציב" in (sp.get("name") or "")]
        if len(cands) != 1:
            return "plan_missing", None, f"{key}: {fname}"
        dest = tmp / key / cands[0]["name"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(db.storage.from_("check-files").download(cands[0]["path"]))

        old = build_tikhnun_result(load_tikhnun(str(dest)))
        perut = _perut_rows(dest)
        if perut is None:
            return "no_perut", None, key
        entry = {}
        if all(_table(old[m]) == _table(res.get(m) or {}) for m in MULTS):
            new = copy.deepcopy(old)
            _fix_root_yozma(new, perut)
            root = {m: _fields(new[m]) for m in MULTS if _table(new[m]) != _table(old[m])}
            if root:
                entry["root"] = root
        else:
            notes.append(f"{key}: saved root differs from the old computation — root skipped")
        budgets = {}
        for b in res.get("budgets") or []:
            ch = _recount_budget(b, perut)
            if ch:
                budgets[b.get("name")] = ch
        if budgets:
            entry["budgets"] = budgets
        if entry:
            out[key] = entry
    if not out:
        return ("root_differs" if notes else "no_change"), None, "; ".join(notes)
    return ("changed_partial" if notes else "changed"), out, "; ".join(notes)


def _apply_fields(y, f):
    y["betikhnun"], y["hefresh"], y["is_negative"] = f["betikhnun"], f["hefresh"], f["is_negative"]
    for d in y.get("detail") or []:
        fd = f["detail"].get(d.get("code"))
        if fd:
            d["betikhnun"], d["hefresh"] = fd["betikhnun"], fd["hefresh"]


def _apply_to(result, entry):
    for m, f in (entry.get("root") or {}).items():
        if isinstance(result.get(m), dict):
            _apply_fields(result[m], f)
    for b in result.get("budgets") or []:
        for m, f in (entry.get("budgets") or {}).get(b.get("name"), {}).items():
            if isinstance(b.get(m), dict):
                _apply_fields(b[m], f)


def _describe(out):
    parts = []
    for key, entry in out.items():
        for m, f in (entry.get("root") or {}).items():
            parts.append(f"{key}.{m} " + ", ".join(f"{c}={v['betikhnun']}" for c, v in f["detail"].items()))
        for name, ms in (entry.get("budgets") or {}).items():
            for m, f in ms.items():
                parts.append(f"{key}.budgets[{name}].{m} " + ", ".join(f"{c}={v['betikhnun']}" for c, v in f["detail"].items()))
    return " | ".join(parts)


def write(log, out, backup):
    db = get_admin_client()
    summary = db.table("check_logs").select("summary").eq("id", log["id"]).execute().data[0]["summary"]
    backup.write(json.dumps({"table": "check_logs", "id": log["id"], "summary": summary}, ensure_ascii=False) + "\n")
    for key, entry in out.items():
        _apply_to(summary[key], entry)
    db.table("check_logs").update({"summary": summary}).eq("id", log["id"]).execute()
    run_id = summary.get("run_id")
    if not run_id:
        return
    rows = db.table("run_states").select("result").eq("id", run_id).execute().data
    if not rows or not rows[0].get("result"):
        return
    result = rows[0]["result"]
    backup.write(json.dumps({"table": "run_states", "id": run_id, "result": result}, ensure_ascii=False) + "\n")
    # A run's "tikhnun" may be a copy of one division's result — match by planning file.
    by_file = {summary[k].get("filename"): out[k] for k in out}
    for rk in RUN_KEYS:
        r = result.get(rk)
        if isinstance(r, dict) and r.get("filename") in by_file:
            _apply_to(r, by_file[r.get("filename")])
    db.table("run_states").update({"result": result}).eq("id", run_id).execute()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--log-id")
    args = ap.parse_args()

    db = get_admin_client()
    q = db.table("check_logs").select("id, run_at, school_id, summary").order("run_at", desc=True)
    if args.log_id:
        q = q.eq("id", args.log_id)
    logs = q.execute().data or []
    if args.limit:
        logs = logs[:args.limit]

    counts = Counter()
    backup = None
    if args.apply:
        BACKUP_DIR.mkdir(exist_ok=True)
        bpath = BACKUP_DIR / f"yozma_components_backfill_{datetime.now():%Y%m%d_%H%M%S}.jsonl"
        backup = open(bpath, "w", encoding="utf-8")
        print("backup:", bpath, flush=True)
    for i, log in enumerate(logs, 1):
        tmp = Path(tempfile.mkdtemp(prefix="yozma_backfill_"))
        try:
            try:
                status, out, note = process_log(copy.deepcopy(log), tmp)
            except Exception as exc:
                status, out, note = "error", None, f"{type(exc).__name__}: {exc}"[:120]
            counts[status] += 1
            if status not in ("no_change", "no_yozma"):
                print(f"[{i}/{len(logs)}] {log['id']} {str(log['run_at'])[:10]} {status} {note} "
                      f"{_describe(out) if out else ''}", flush=True)
            if args.apply and out:
                write(log, out, backup)
                backup.flush()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    if backup:
        backup.close()
    print("\nSUMMARY:", dict(counts), "(applied)" if args.apply else "(dry run — nothing written)")


if __name__ == "__main__":
    sys.exit(main())
