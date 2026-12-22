"""
Re-count "טרם דווח", "סכום חייב בדיווח" (+ אחוז דיווח למודל תמרוץ) and "ניהול ותפעול" in
checks saved before identical-looking components of one response were each counted
(analyze_router._ComponentDedup — school 212274: 743492 = 2 × "מרחבי למידה 40,000" was
counted as 40,000).

Each saved planning result is re-computed IN MEMORY from its stored files twice — with the
old row rule and with the new one (the very same code otherwise). Only the fields that the
two differ in are touched, and only when the old computation reproduces the saved values of
those fields exactly; otherwise the check is skipped and listed. Writes check_logs.summary,
run_states.result, and the dashboard row in check_metrics when it still holds this check's
old values.

Usage (from backend/):
    python backfill_component_dedup.py                  # dry run — writes nothing
    python backfill_component_dedup.py --log-id <id>    # one check
    python backfill_component_dedup.py --apply          # writes (backup to backups/)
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

import routers.analyze_router as ar  # noqa: E402
from logic.file_identifier import identify_file  # noqa: E402
from logic.tikhnun_processor import build_tikhnun_result, cross_reference_doch, load_tikhnun  # noqa: E402
from supabase_client import get_admin_client  # noqa: E402

RESULT_KEYS = ("tikhnun_result", "tikhnun_tikkon_result", "tikhnun_beinayim_result")
RUN_KEYS = ("tikhnun", "tikhnun_tikkon", "tikhnun_beinayim")
BACKUP_DIR = Path(__file__).parent.parent / "backups"
NEW_DEDUP = ar._ComponentDedup


class OldDedup:
    """The rule before 2026-12-22: one global key per component (J,K,L,M,N,code)."""

    def __init__(self):
        self._seen = set()

    def counts(self, row, code):
        n = row[13] if len(row) > 13 else None
        if n is not None:
            key = tuple(str(row[i] or "").strip() if len(row) > i else "" for i in (9, 10, 11, 12)) + (n, code)
        else:
            key = (tuple(str(x).strip() if x else "" for x in row[:10]), code)
        if key in self._seen:
            return False
        self._seen.add(key)
        return True


def _perut(plan):
    wb = load_workbook(str(plan), read_only=True)
    try:
        for sh in wb.sheetnames:
            rows = [list(r) for r in wb[sh].iter_rows(values_only=True)]
            if rows and len(rows[0]) > 15 and rows[0][14] == "עלות מענה כוללת":
                return rows
    finally:
        wb.close()
    return None


def _rule_differs(perut):
    old, new = OldDedup(), NEW_DEDUP()
    for r in perut[1:]:
        if not r or len(r) < 18 or not r[17] or not str(r[17]).strip():
            continue
        code = str(r[17] or "").strip()
        if old.counts(r, code) != new.counts(r, code):
            return True
    return False


def _norm(v):
    if isinstance(v, float):
        return round(v, 6)
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items() if not k.startswith("_")}
    if isinstance(v, list):
        return [_norm(x) for x in v]
    return v


def _leaves(t):
    """{path: value} of every field the row rule can change."""
    out = {}
    ov = t.get("overview") or {}
    for k in ("sum_chayav", "pct_tanuz"):
        out[("overview", k)] = ov.get(k)
    for k in ("partial_rows", "sum_hefresh_partial", "partial_has_issues"):
        out[(k,)] = t.get(k)
    for b in t.get("budgets") or []:
        bo = b.get("overview") or {}
        for k in ("sum_chayav", "pct_tanuz", "balance_warning"):
            out[("budget", b.get("name"), "overview", k)] = bo.get(k)
        out[("budget", b.get("name"), "nihul_summary")] = b.get("nihul_summary")
    for i, r in enumerate(t.get("kvua_rows") or []):
        for k in ("plans", "plans_total", "plans_office_total", "office_plans"):
            out[("kvua", i, k)] = r.get(k)
    return {p: _norm(v) for p, v in out.items()}


def _set(t, path, value):
    if path[0] == "overview":
        t.setdefault("overview", {})[path[1]] = value
    elif path[0] == "budget":
        b = next(x for x in t.get("budgets") or [] if x.get("name") == path[1])
        if path[2] == "overview":
            b.setdefault("overview", {})[path[3]] = value
        else:
            b[path[2]] = value
    elif path[0] == "kvua":
        t["kvua_rows"][path[1]][path[2]] = value
    else:
        t[path[0]] = value


def _get(t, path):
    return _leaves(t).get(path)


def _raw(t, path):
    """The un-normalized value at `path` (what gets written)."""
    if path[0] == "overview":
        return (t.get("overview") or {}).get(path[1])
    if path[0] == "budget":
        b = next(x for x in t.get("budgets") or [] if x.get("name") == path[1])
        return (b.get("overview") or {}).get(path[3]) if path[2] == "overview" else b.get(path[2])
    if path[0] == "kvua":
        return (t.get("kvua_rows") or [])[path[1]].get(path[2])
    return t.get(path[0])


def _replay(plan, doch, fin, fin_type, year, dedup):
    ar._ComponentDedup = dedup
    try:
        td = load_tikhnun(str(plan))
        td["filename"] = plan.name
        if doch:
            td = cross_reference_doch(td, str(doch[0]))
        tr = build_tikhnun_result(td)
        tr, _ = ar._compute_multi_budget_tikhnun(
            tr, str(plan), [str(p) for p in doch],
            finance_paths=[str(p) for p in fin] if fin else [], finance_type=fin_type, academic_year=year,
        )
        return tr
    finally:
        ar._ComponentDedup = NEW_DEDUP


def process_log(log, tmp: Path):
    """Returns (status, {result_key: {path: new_value}}, note)."""
    summary = log.get("summary") or {}
    saved = {k: summary[k] for k in RESULT_KEYS if isinstance(summary.get(k), dict) and summary[k].get("overview")}
    if not saved:
        return "no_tikhnun", None, ""
    stored = [sp for sp in (summary.get("stored_file_paths") or []) if isinstance(sp, dict)]
    stored += [sp for sp in (summary.get("split_gefen_files") or []) if isinstance(sp, dict)]
    if not stored:
        return "no_files", None, ""
    db = get_admin_client()

    plans = {}
    for key, res in saved.items():
        fname = res.get("filename")
        c = [sp for sp in stored if fname and sp.get("name") == fname] or \
            [sp for sp in stored if "תקציב" in (sp.get("name") or "")]
        if len(c) != 1:
            return "plan_missing", None, f"{key}: {fname}"
        plans[key] = c[0]

    # Cheap filter: a plan file the rule change doesn't touch needs no replay.
    local = {}

    def _download(sp):
        if sp["path"] not in local:
            d = tmp / str(len(local)) / sp["name"]
            d.parent.mkdir(parents=True)
            d.write_bytes(db.storage.from_("check-files").download(sp["path"]))
            local[sp["path"]] = d
        return local[sp["path"]]

    touched = {}
    for key, sp in plans.items():
        perut = _perut(_download(sp))
        if perut and _rule_differs(perut):
            touched[key] = _download(sp)
    if not touched:
        return "no_change", None, ""

    gefen, fin, fin_type = [], [], None
    plan_paths = {sp["path"] for sp in plans.values()}
    for sp in stored:
        if sp["path"] in plan_paths:
            continue
        p = _download(sp)
        try:
            kind = identify_file(str(p))
        except Exception:
            kind = None
        if kind == "gefen":
            gefen.append(p)
        elif kind in ("kesafim2000", "payscool", "schoolcash"):
            fin.append(p)
            fin_type = kind
    year = log.get("academic_year")

    out, notes = {}, []
    for key, plan in touched.items():
        saved_leaves = _leaves(saved[key])
        doch_options = [gefen] + [[g] for g in gefen] if len(gefen) > 1 else [gefen]
        if not saved[key].get("overview", {}).get("doch_analyzed"):
            doch_options = [[]] + doch_options
        match = None
        for doch in doch_options:
            for f, ft in ((fin, fin_type), ([], None)):
                old = _replay(plan, doch, f, ft, year, OldDedup)
                if old.get("pending_identification"):
                    continue
                new = _replay(plan, doch, f, ft, year, NEW_DEDUP)
                ol, nl = _leaves(old), _leaves(new)
                changed = [p for p in nl if nl[p] != ol.get(p)]
                if changed and all(saved_leaves.get(p) == ol.get(p) for p in changed):
                    match = {p: _raw(new, p) for p in changed}
                    break
            if match:
                break
        if match:
            out[key] = match
        else:
            notes.append(f"{key}: old computation doesn't reproduce the saved values — skipped")
    if not out:
        return "not_reproduced", None, "; ".join(notes)
    return ("changed_partial" if notes else "changed"), out, "; ".join(notes)


def _describe(log, out):
    parts = []
    for key, ch in out.items():
        for p, v in ch.items():
            if p[-1] in ("sum_chayav", "pct_tanuz", "sum_hefresh_partial"):
                old = _raw(log["summary"][key], p)
                parts.append(f"{key}:{'/'.join(map(str, p))} {old} -> {v}")
    return " | ".join(parts)


def _update_metrics(db, log, key, ch, backup):
    """The dashboard row of each changed budget — only while it still holds this check's
    old values (a later check of the school owns it otherwise)."""
    t = log["summary"][key]
    budgets = {b.get("name"): b for b in t.get("budgets") or []}
    names = {p[1] for p in ch if p[0] == "budget"} or set(budgets) or {"כללי"}
    for name in names:
        b = budgets.get(name) or {}
        old_sc = (b.get("overview") or t.get("overview") or {}).get("sum_chayav")
        q = db.table("check_metrics").select("*").eq("school_id", log["school_id"]).eq("budget_name", name or "כללי")
        if log.get("academic_year"):
            q = q.eq("academic_year", log["academic_year"])
        for row in q.execute().data or []:
            if old_sc is None or abs(float(row.get("sum_chayav") or 0) - float(old_sc)) > 0.01:
                continue
            new_t = copy.deepcopy(t)
            for p, v in ch.items():
                _set(new_t, p, v)
            nb = next((x for x in new_t.get("budgets") or [] if x.get("name") == name), None)
            nov = (nb or {}).get("overview") or new_t.get("overview") or {}
            partial = [r for r in new_t.get("partial_rows") or [] if r.get("budget") == name]
            upd = {"sum_chayav": nov.get("sum_chayav")}
            if "pct_tanuz" in row and row.get("pct_tanuz") is not None:
                upd["pct_tanuz"] = nov.get("pct_tanuz")
            if row.get("partial_count") is not None:
                upd["partial_count"] = len(partial)
                upd["partial_sum"] = sum(r.get("hefresh") or 0 for r in partial)
            backup.write(json.dumps({"table": "check_metrics", "row": row}, ensure_ascii=False, default=str) + "\n")
            print(f"    check_metrics {row['division_type']}/{row['budget_name']}/{row['academic_year']}: {upd}", flush=True)
            db.table("check_metrics").update(upd).eq("school_id", row["school_id"]).eq(
                "division_type", row["division_type"]).eq("budget_name", row["budget_name"]).eq(
                "academic_year", row["academic_year"]).execute()


def write(log, out, backup):
    db = get_admin_client()
    summary = db.table("check_logs").select("summary").eq("id", log["id"]).execute().data[0]["summary"]
    backup.write(json.dumps({"table": "check_logs", "id": log["id"], "summary": summary}, ensure_ascii=False) + "\n")
    for key, ch in out.items():
        _update_metrics(db, log, key, ch, backup)
        for p, v in ch.items():
            _set(summary[key], p, v)
        if key == "tikhnun_result" and isinstance(summary.get("tikhnun_overview"), dict):
            summary["tikhnun_overview"] = summary["tikhnun_result"].get("overview")
    db.table("check_logs").update({"summary": summary}).eq("id", log["id"]).execute()
    run_id = summary.get("run_id")
    if not run_id:
        return
    rows = db.table("run_states").select("result").eq("id", run_id).execute().data
    if not rows or not rows[0].get("result"):
        return
    result = rows[0]["result"]
    backup.write(json.dumps({"table": "run_states", "id": run_id, "result": result}, ensure_ascii=False) + "\n")
    by_file = {summary[k].get("filename"): out[k] for k in out}
    for rk in RUN_KEYS:
        r = result.get(rk)
        if isinstance(r, dict) and r.get("filename") in by_file:
            for p, v in by_file[r["filename"]].items():
                _set(r, p, v)
    db.table("run_states").update({"result": result}).eq("id", run_id).execute()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--log-id")
    args = ap.parse_args()

    db = get_admin_client()
    q = db.table("check_logs").select("id, run_at, school_id, academic_year, summary").order("run_at", desc=True)
    if args.log_id:
        q = q.eq("id", args.log_id)
    logs = q.execute().data or []
    if args.limit:
        logs = logs[:args.limit]

    counts = Counter()
    backup = None
    if args.apply:
        BACKUP_DIR.mkdir(exist_ok=True)
        bpath = BACKUP_DIR / f"component_dedup_backfill_{datetime.now():%Y%m%d_%H%M%S}.jsonl"
        backup = open(bpath, "w", encoding="utf-8")
        print("backup:", bpath, flush=True)
    for i, log in enumerate(logs, 1):
        tmp = Path(tempfile.mkdtemp(prefix="dedup_backfill_"))
        try:
            try:
                status, out, note = process_log(copy.deepcopy(log), tmp)
            except Exception as exc:
                status, out, note = "error", None, f"{type(exc).__name__}: {exc}"[:160]
            counts[status] += 1
            if status not in ("no_change", "no_tikhnun"):
                print(f"[{i}/{len(logs)}] {log['id']} {str(log['run_at'])[:10]} {status} {note} "
                      f"{_describe(log, out) if out else ''}", flush=True)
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
