"""
"תקציב קבוע" drill-down: the plans that make up each fixed-budget row.

A kvua row (one sub-basket of the planning file's "הכל" sheet, e.g. "תוכן דיגיטלי",
or "רווחת התלמיד") is matched to the "פירוט המענים" rows whose col F (תאור סל) names
the same basket, for the same budget and stage. Checked on 82 real planning files:
the plans' col P sums to the row's planned amount (col L) in 585 of 586 rows.

- A plan with several components appears once per component, each repeating the
  basket's col P (and sometimes a different report code) — it is one plan here,
  its amount counted once.
- Plans with no report code (an office answer the school never reports) are listed
  apart (`office_plans`), with no reported amount.
- A plan split between baskets is reported in Gefen as a whole. Its reports fill the
  fixed-budget part first (up to that part's planned amount); only the rest counts
  as flexible. Several fixed baskets of one plan share the fixed part by their col P.
"""

from zihuy_core import normalize_budget_name
from logic.tikhnun_processor import STAGE_MAP

# Columns identifying one plan inside one basket: budget, stage, basket, purchase
# channel, answer type, description, plan number, supplier, total cost, cost from
# budget. Component columns (L, M, N), dates and the report code are left out.
_PLAN_IN_BASKET_COLS = (0, 4, 5, 6, 7, 8, 9, 10, 14, 15)


def _cell(r, i):
    return r[i] if len(r) > i else None


def _text(v) -> str:
    return str(v).strip() if v is not None else ""


def _num(v) -> float:
    if v is None or str(v).strip() == "":
        return 0.0
    try:
        return float(str(v).replace(",", "").strip())
    except Exception:
        return 0.0


def basket_key(raw: str) -> str:
    """The name tikhnun_processor gives a basket in kvua_rows (sal / tatsub)."""
    s = (raw or "").strip()
    if "STEM" in s:
        return "STEM"
    s = s.replace("סל ", "")
    if s == "קידום רווחת התלמיד":
        s = "רווחת התלמיד"
    return s


def plan_key(r) -> str:
    """Same key the "טרם דווח" rebuild matches doch reports with."""
    j = _text(_cell(r, 9))
    if j:
        return j
    return f"{_text(_cell(r, 17))}-{_text(_cell(r, 8))}"


def _stage(raw) -> str:
    s = _text(raw)
    return STAGE_MAP.get(s, s)


def _group_plans(perut_rows: list) -> list:
    """One entry per plan per basket (component rows and exact duplicates merged)."""
    groups: dict = {}
    for r in perut_rows[1:]:
        if not r or not any(v not in (None, "") for v in r):
            continue
        gk = tuple(_text(_cell(r, i)) for i in _PLAN_IN_BASKET_COLS)
        g = groups.get(gk)
        if g is None:
            g = groups[gk] = {
                "budget_norm": normalize_budget_name(_text(_cell(r, 0))),
                "stage": _stage(_cell(r, 4)),
                "basket": basket_key(_text(_cell(r, 5))),
                "name": _text(_cell(r, 8)),
                "mispnum": _text(_cell(r, 9)) or "אין",
                "tikhnun": _num(_cell(r, 15)),
                "cost_total": _num(_cell(r, 14)),
                "codes": [],
                "keys": set(),
            }
        rcode = _text(_cell(r, 17))
        if rcode:
            if rcode not in g["codes"]:
                g["codes"].append(rcode)
            g["keys"].add((plan_key(r), rcode))
    return list(groups.values())


def attach_kvua_plans(tikhnun_result: dict, perut_rows: list,
                      plan_divuach: dict | None, analyzed_budgets=None) -> None:
    """Adds `plans` (+ `plans_total`, `plans_office_total`, `office_plans`) to every row of tikhnun_result["kvua_rows"].

    plan_divuach: {(budget_norm, plan_key, report_code): reported amount} from the
    "טרם דווח" rebuild, or None when there is no doch (reported amounts unknown).
    analyzed_budgets: budget names the doch was analyzed for; a plan of another
    budget gets no reported amount either.
    """
    kvua_rows = tikhnun_result.get("kvua_rows") or []
    if not kvua_rows or not perut_rows:
        return
    all_plans = [p for p in _group_plans(perut_rows) if p["tikhnun"] > 0]
    plans = [p for p in all_plans if p["keys"]]
    def _row_key(row):
        bn = row.get("budget_norm") or normalize_budget_name(_text(row.get("budget_type")))
        return (bn, _text(row.get("stage")), row.get("tatsub") or row.get("sal") or "")

    # Baskets with a fixed budget (the kvua rows); any other basket is flexible.
    fixed_baskets = {_row_key(r) for r in kvua_rows}

    # Office answers (no report code). One answer split between baskets has no doch key,
    # so it is told apart by budget + name + number + its total cost (col O).
    office = [p for p in all_plans if not p["keys"]]
    office_sum: dict = {}
    office_fixed: dict = {}
    office_baskets: dict = {}
    for p in office:
        ident = (p["budget_norm"], p["name"], p["mispnum"], p["cost_total"])
        p["_ident"] = ident
        office_sum[ident] = office_sum.get(ident, 0.0) + p["tikhnun"]
        office_baskets[ident] = office_baskets.get(ident, 0) + 1
        if (p["budget_norm"], p["stage"], p["basket"]) in fixed_baskets:
            office_fixed[ident] = office_fixed.get(ident, 0.0) + p["tikhnun"]
    office_total: dict = {}
    office_plans: dict = {}
    for p in office:
        k = (p["budget_norm"], p["stage"], p["basket"])
        ident = p["_ident"]
        entry = {"name": p["name"], "mispnum": p["mispnum"], "tikhnun": p["tikhnun"], "split": None}
        if office_baskets[ident] > 1:
            total = office_sum[ident]
            fixed = office_fixed.get(ident, p["tikhnun"])
            entry["split"] = {"baskets": office_baskets[ident], "plan_total": total,
                              "fixed_total": fixed, "flexible_total": max(0.0, total - fixed)}
        office_total[k] = office_total.get(k, 0.0) + p["tikhnun"]
        office_plans.setdefault(k, []).append(entry)

    # A plan's identity across baskets: its budget + doch keys.
    plan_total: dict = {}
    plan_fixed: dict = {}
    plan_baskets: dict = {}
    for p in plans:
        ident = (p["budget_norm"], frozenset(p["keys"]))
        p["_ident"] = ident
        plan_total[ident] = plan_total.get(ident, 0.0) + p["tikhnun"]
        plan_baskets[ident] = plan_baskets.get(ident, 0) + 1
        if (p["budget_norm"], p["stage"], p["basket"]) in fixed_baskets:
            plan_fixed[ident] = plan_fixed.get(ident, 0.0) + p["tikhnun"]

    by_row: dict = {}
    for p in plans:
        by_row.setdefault((p["budget_norm"], p["stage"], p["basket"]), []).append(p)

    analyzed = set(analyzed_budgets or ())
    for row in kvua_rows:
        key = _row_key(row)
        bn = key[0]
        out = []
        for p in by_row.get(key, []):
            ident = p["_ident"]
            total = plan_total[ident]
            fixed = plan_fixed.get(ident, p["tikhnun"])
            flexible = max(0.0, total - fixed)
            divuach = None
            whole = None
            if plan_divuach is not None and bn in analyzed:
                whole = sum(plan_divuach.get((bn, pk, rc), 0.0) for pk, rc in p["keys"])
                # A plan's reports fill its fixed part first, up to the fixed planned amount;
                # only what is beyond it is flexible. Several fixed baskets share it by col P.
                fixed_reported = min(whole, fixed) if flexible > 0.5 else whole
                divuach = fixed_reported * p["tikhnun"] / fixed if fixed > 0 else fixed_reported
            entry = {
                "rcode": ", ".join(p["codes"]),
                "name": p["name"],
                "mispnum": p["mispnum"],
                "tikhnun": p["tikhnun"],
                "divuach": divuach,
                "hefresh": p["tikhnun"] - divuach if divuach is not None else None,
                "pct": divuach / p["tikhnun"] if divuach is not None else None,
                "split": None,
            }
            if plan_baskets[ident] > 1:
                entry["split"] = {"baskets": plan_baskets[ident], "plan_total": total, "plan_divuach": whole,
                                  "fixed_total": fixed, "flexible_total": flexible}
            out.append(entry)
        out.sort(key=lambda e: (round(e["pct"], 4) if e["pct"] is not None else 0, -e["tikhnun"]))
        row["plans"] = out
        row["plans_total"] = sum(e["tikhnun"] for e in out)
        # Planned in office answers left out above, so the list's total is explained.
        row["plans_office_total"] = office_total.get(key, 0.0)
        # The office answers themselves, shown in their own table ("not reported").
        row["office_plans"] = sorted(office_plans.get(key, []), key=lambda e: -e["tikhnun"])
        # Version of this breakdown (2: reports fill the fixed part first; 3: split office
        # answers), so old checks can be told apart and refreshed.
        row["plans_v"] = 3
