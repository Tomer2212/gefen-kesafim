"""The "תקציב קבוע" drill-down: each fixed-budget row lists the plans that make it up
(backend/kvua_plans.py), on screen and in the Excel/PDF downloads. Offline."""
import io
import sys
from pathlib import Path

import openpyxl
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from kvua_plans import attach_kvua_plans, basket_key  # noqa: E402
from logic import tikhnun_exporter  # noqa: E402

HEADER = ["h"] * 20
GEFEN = 'תקציב גפ"ן'


def _perut(basket, name, p, code="", plan_num=None, stage="יסודי בלבד", budget=GEFEN,
           component=None, total=None):
    r = [None] * 20
    r[0], r[4], r[5], r[6], r[7], r[8] = budget, stage, basket, "מענה מוסדי", name, name
    r[9] = plan_num
    r[14] = total if total is not None else p
    r[15] = p
    r[17] = code or None
    if component:
        r[11], r[12], r[13] = component
    return r


def _kvua_row(tatsub, sal="מענים פדגוגיים ורגשיים", stage="חטיבת ביניים", kvua=100.0):
    return {"budget_type": GEFEN, "budget_norm": "גפן", "stage": stage, "sal": sal,
            "tatsub": tatsub, "kvua": kvua, "tikhnun": kvua, "hefresh": 0.0}


def _attach(rows, perut, divuach=None, analyzed=("גפן",)):
    tr = {"kvua_rows": rows}
    attach_kvua_plans(tr, [HEADER] + perut, divuach, analyzed)
    return tr["kvua_rows"]


def test_basket_names_match_kvua_rows():
    assert basket_key("קידום לימודי STEM") == "STEM"
    assert basket_key("סל קידום רווחת התלמיד") == "רווחת התלמיד"
    assert basket_key("מורשת וזהות יהודית") == "מורשת וזהות יהודית"


def test_component_rows_are_one_plan_with_its_amount_once():
    # One plan, two components with different report codes, col P repeated on both.
    perut = [_perut("מורשת וזהות יהודית", "נלוות", 50000, "69", 711928, component=("x", "a", 40000), total=61000),
             _perut("מורשת וזהות יהודית", "נלוות", 50000, "70", 711928, component=("y", "b", 11000), total=61000)]
    divuach = {("גפן", "711928", "69"): 30000.0, ("גפן", "711928", "70"): 10000.0}
    [row] = _attach([_kvua_row("מורשת וזהות יהודית", kvua=50000)], perut, divuach)
    assert len(row["plans"]) == 1
    plan = row["plans"][0]
    assert plan["tikhnun"] == 50000 and plan["rcode"] == "69, 70"
    assert plan["divuach"] == 40000 and plan["split"] is None
    assert row["plans_total"] == 50000


def _fixed_flexible(fixed, flexible, reported):
    perut = [_perut("קידום לימודי STEM", "מעבדות", fixed, "56", total=fixed + flexible),
             _perut("סל מענים פדגוגיים ורגשיים", "מעבדות", flexible, "56", total=fixed + flexible)]
    [row] = _attach([_kvua_row("STEM", kvua=fixed)], perut, {("גפן", "56-מעבדות", "56"): reported})
    return row["plans"][0]


def test_reports_fill_the_fixed_part_first():
    plan = _fixed_flexible(5000, 5000, 3516)  # not half: all of it is fixed
    assert plan["divuach"] == 3516 and plan["hefresh"] == 1484
    assert plan["split"] == {"baskets": 2, "plan_total": 10000, "plan_divuach": 3516,
                             "fixed_total": 5000, "flexible_total": 5000}
    plan = _fixed_flexible(10000, 5000, 12000)  # beyond the fixed part → flexible
    assert plan["divuach"] == 10000 and plan["pct"] == 1


def test_fixed_part_split_between_two_fixed_baskets_by_planned_amount():
    perut = [_perut("קידום לימודי STEM", "x", 3000, "43", 9, total=10000),
             _perut("תוכן דיגיטלי", "x", 1000, "43", 9, total=10000),
             _perut("סל מענים פדגוגיים ורגשיים", "x", 6000, "43", 9, total=10000)]
    stem, digital = _attach([_kvua_row("STEM"), _kvua_row("תוכן דיגיטלי")], perut, {("גפן", "9", "43"): 8000.0})
    assert stem["plans"][0]["divuach"] == 3000 and digital["plans"][0]["divuach"] == 1000
    assert stem["plans"][0]["split"]["fixed_total"] == 4000


def test_office_answers_and_zero_plans_are_left_out_but_counted():
    perut = [_perut("מייקרוסופט", "מייקרוסופט", 4026),
             _perut("מורשת וזהות יהודית", "מדריך", 5729),
             _perut("מורשת וזהות יהודית", "גינה", 22687, "70", 8044),
             _perut("מורשת וזהות יהודית", "גינת שבעת המינים", 0)]
    ms, mor = _attach([_kvua_row("מייקרוסופט", "תשתיות בית ספריות"), _kvua_row("מורשת וזהות יהודית")], perut, {})
    assert ms["plans"] == [] and ms["plans_office_total"] == 4026
    assert ms["office_plans"] == [{"name": "מייקרוסופט", "mispnum": "אין", "tikhnun": 4026, "split": None}]
    assert [p["name"] for p in mor["plans"]] == ["גינה"]
    assert mor["plans_office_total"] == 5729
    assert [p["name"] for p in mor["office_plans"]] == ["מדריך"]  # the 0 plan is left out


def test_office_answer_split_with_a_flexible_basket():
    perut = [_perut("חיים ביחד בחברה הישראלית", "שעות בודדות", 8219, total=19250),
             _perut("סל חינוך חברתי - קהילתי והעשרה", "שעות בודדות", 11031, total=19250)]
    [row] = _attach([_kvua_row("חיים ביחד בחברה הישראלית", sal="חינוך חברתי - קהילתי והעשרה")], perut, {})
    assert row["office_plans"][0]["split"] == {"baskets": 2, "plan_total": 19250,
                                                "fixed_total": 8219, "flexible_total": 11031}


def test_exact_duplicate_rows_count_once():
    dup = _perut("STEM", "רובוטיקה", 48000, "69", 676213)
    [row] = _attach([_kvua_row("STEM")], [dup, list(dup)], {})
    assert row["plans_total"] == 48000


def test_no_doch_or_unanalyzed_budget_has_no_reports():
    perut = [_perut("STEM", "רובוטיקה", 100, "69", 1)]
    [row] = _attach([_kvua_row("STEM")], perut, None)
    assert row["plans"][0]["divuach"] is None and row["plans"][0]["pct"] is None
    [row] = _attach([_kvua_row("STEM")], perut, {("גפן", "1", "69"): 50.0}, analyzed=())
    assert row["plans"][0]["divuach"] is None


def test_stage_and_budget_must_match():
    perut = [_perut("STEM", "עליונה", 100, "48", 1, stage="עליונה בלבד"),
             _perut("STEM", "תנופה", 100, "43", 2, budget="תקציב תנופה לצפון"),
             _perut("STEM", "ביניים", 100, "43", 3)]
    tikkon, beinayim = _attach([_kvua_row("STEM", stage="תיכון"), _kvua_row("STEM")], perut, {})
    assert [p["name"] for p in tikkon["plans"]] == ["עליונה"]
    assert [p["name"] for p in beinayim["plans"]] == ["ביניים"]


def test_least_reported_first():
    perut = [_perut("STEM", "full", 100, "43", 1), _perut("STEM", "none", 100, "43", 2)]
    [row] = _attach([_kvua_row("STEM")], perut, {("גפן", "1", "43"): 100.0, ("גפן", "2", "43"): 0.0})
    assert [p["name"] for p in row["plans"]] == ["none", "full"]


REAL_PLAN = BACKEND_DIR.parent / "Test" / "EN-YAM" / "תקציב המוסד נכון להיום_310698_עין הים (1).xlsx"


@pytest.mark.skipif(not REAL_PLAN.exists(), reason="sample planning file not present")
def test_real_file_plans_add_up_to_the_planned_amount():
    from logic.tikhnun_processor import build_tikhnun_result, load_tikhnun
    tr = build_tikhnun_result(load_tikhnun(str(REAL_PLAN)))
    wb = openpyxl.load_workbook(REAL_PLAN, read_only=True)
    perut = [list(r) for r in wb["פירוט המענים"].iter_rows(values_only=True)]
    hakol = [list(r) for r in wb["הכל"].iter_rows(values_only=True)]
    wb.close()
    attach_kvua_plans(tr, perut, None)
    planned = {basket_key(r[6] or r[5]): r[11] for r in hakol[1:] if r[8] and (r[6] or "רווחת" in (r[5] or ""))}
    for row in tr["kvua_rows"]:
        key = row["tatsub"] or row["sal"]
        assert row["plans_total"] + row["plans_office_total"] == pytest.approx(planned[key], abs=1), key


# --- downloads ------------------------------------------------------------------------

KVUA_EXPORT = [
    {**_kvua_row("STEM"), "plans_total": 100, "plans_office_total": 0, "plans": [
        {"rcode": "43", "name": "STEM 14454", "mispnum": "14454", "tikhnun": 100, "divuach": 80,
         "hefresh": 20, "pct": 0.8, "split": {"baskets": 2, "plan_total": 300, "plan_divuach": 240}}]},
    {**_kvua_row("מייקרוסופט", "תשתיות בית ספריות"), "plans": [], "plans_total": 0, "plans_office_total": 4026,
     "office_plans": [{"name": "סביבת ענן", "mispnum": "אין", "tikhnun": 4026}]},
]


def _sheet_values(tikhnun):
    ws = openpyxl.load_workbook(io.BytesIO(tikhnun_exporter.export_tikhnun_excel(tikhnun, "kvua"))).active
    return [[c.value for c in row] for row in ws.iter_rows()]


def test_excel_lists_each_rows_plans_under_the_table():
    rows = _sheet_values({"kvua_rows": KVUA_EXPORT})
    assert rows[3][:6] == ['סה"כ', None, None, 200, 200, 0]  # main table unchanged
    flat = [v for r in rows for v in r if v is not None]
    assert "פירוט התוכניות לפי תת-סל" in flat
    plan_row = next(r for r in rows if r[1] == "STEM 14454 *")
    assert plan_row[:7] == ["43", "STEM 14454 *", "14454", 100, 80, 20, 0.8]
    assert "מענים משרדיים שאינם חייבים בדיווח" in flat
    office_row = next(r for r in rows if r[0] == "סביבת ענן")
    assert office_row[:3] == ["סביבת ענן", "אין", 4026]
    assert not any(isinstance(v, str) and ("4,026" in v or v.startswith("אין בתת-סל זה")) for v in flat)


def test_welfare_row_shows_only_the_note():
    welfare = [{**_kvua_row("", sal="רווחת התלמיד"), "plans_total": 100, "plans_office_total": 0, "office_plans": [],
                "plans": [{"rcode": "69", "name": "מסיבת סיום", "mispnum": "1", "tikhnun": 100,
                           "divuach": 0, "hefresh": 100, "pct": 0, "split": None}]}]
    flat = [v for r in _sheet_values({"kvua_rows": welfare}) for v in r if v is not None]
    assert any(isinstance(v, str) and v.startswith("לצערנו במבנה הקבצים") for v in flat)
    assert "מסיבת סיום" not in flat
    pdf = tikhnun_exporter.export_tikhnun_pdf({"kvua_rows": welfare, "school_name": "x"}, "kvua")
    assert pdf.startswith(b"%PDF")


def test_excel_of_a_check_without_the_office_list_keeps_the_note():
    old = [{k: v for k, v in r.items() if k != "office_plans"} for r in KVUA_EXPORT]
    flat = [v for r in _sheet_values({"kvua_rows": old}) for v in r if v is not None]
    assert "מענה משרדי, אין צורך בדיווח." in flat
    assert "מענים משרדיים שאינם חייבים בדיווח" not in flat


def test_excel_of_an_old_check_has_no_breakdown():
    old = [{k: v for k, v in r.items() if not k.startswith("plans")} for r in KVUA_EXPORT]
    flat = [v for r in _sheet_values({"kvua_rows": old}) for v in r if v is not None]
    assert "פירוט התוכניות לפי תת-סל" not in flat


def test_pdf_with_breakdown_builds():
    pdf = tikhnun_exporter.export_tikhnun_pdf({"kvua_rows": KVUA_EXPORT, "school_name": "x"}, "kvua")
    assert pdf.startswith(b"%PDF")
