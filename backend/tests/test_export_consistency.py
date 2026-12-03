"""The downloaded Excel/PDF must show what the check's screen shows (field case 2026-12-03,
school 210641: the file listed a gap the screen didn't, used 30% instead of the school's 40%,
and wrote the תקציב קבוע totals one column off). Offline — synthetic run data."""
import io
import sys
from pathlib import Path

import openpyxl

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND_DIR.parent / ".env")

from logic import combined_exporter, pdf_exporter, tikhnun_exporter  # noqa: E402
from routers import analyze_router as ar  # noqa: E402

ROW = {"קוד דיווח": "43", "מספר אסמכתה": "1", "סכום": "100", "שם ספק": "x", "תאריך": "", "תיאור": ""}
ROOT_ROW = {**ROW, "מספר אסמכתה": "root-only"}


def _combo(budget, stage, gnf=(), not_checked=False):
    c = {"budget": budget, "stage": stage, "not_checked": not_checked,
         "in_finance_not_gefen": [], "in_gefen_not_finance": list(gnf)}
    if not_checked:
        c["not_checked_text"] = f"לא נמצאו נתוני כספים עבור תקציב {budget}"
    return c


def _run(per_combo, tikhnun=None, summary=None):
    return {"status": "done", "per_combo_results": per_combo, "tikhnun": tikhnun,
            "rows_finance_not_gefen": [], "rows_gefen_not_finance": [ROOT_ROW],
            "summary": {"finance_file": {"software": "פייסקול"}, **(summary or {})}}


# --- which budget a download without one uses = the screen's first pill ----------------

def test_default_budget_mirrors_hashva_tab():
    combos = {"גפן-יסודי": _combo("גפן", "יסודי"), "תקומה-יסודי": _combo("תקומה", "יסודי")}
    assert ar._default_hashva_budget(_run(combos, {"budgets": [{"name": "תקומה"}, {"name": "גפן"}]})) == "תקומה"
    assert ar._default_hashva_budget(_run(combos)) == "גפן"
    # An empty budgets list stops the search like JS `[] || …` does, then per-combo decides.
    run = _run(combos, {"budgets": []})
    run["tikhnun_tikkon"] = {"budgets": [{"name": "תקומה"}]}
    assert ar._default_hashva_budget(run) == "גפן"
    assert ar._default_hashva_budget(_run(None)) is None


# --- scoping to a budget ----------------------------------------------------------------

def test_single_combo_scope_is_the_combo():
    scoped = ar._scope_run_to_budget_combo(_run({"גפן-יסודי": _combo("גפן", "יסודי")}), "גפן")
    assert scoped["rows_gefen_not_finance"] == [] and "hashva_not_checked" not in scoped


def test_no_budget_no_per_combo_is_unchanged():
    run = _run(None)
    assert ar._scope_run_to_budget_combo(run, "גפן") is run
    assert ar._scope_run_to_budget_combo(_run({"x": _combo("גפן", "יסודי")}), None)["rows_gefen_not_finance"] == [ROOT_ROW]


def test_two_stages_of_one_budget_are_both_shown():
    combos = {"גפן-תיכון": _combo("גפן", "תיכון", [ROW]), "גפן-חטיבת ביניים": _combo("גפן", "חטיבת ביניים", not_checked=True)}
    scoped = ar._scope_run_to_budget_combo(_run(combos), "גפן")
    assert scoped["rows_gefen_not_finance"] == [ROW]
    assert scoped["hashva_not_checked"] == {"texts": ["לא נמצאו נתוני כספים עבור תקציב גפן"], "all": False}


def test_not_checked_budget_never_says_no_gaps():
    combos = {"תקומה-יסודי": _combo("תקומה", "יסודי", not_checked=True)}
    scoped = ar._scope_run_to_budget_combo(_run(combos), "תקומה")
    assert scoped["hashva_not_checked"]["all"] is True
    missing = ar._scope_run_to_budget_combo(_run(combos), "גפן")
    assert missing["rows_gefen_not_finance"] == [] and missing["hashva_not_checked"]["all"] is True

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    combined_exporter.add_hashva_result_sheets(wb, scoped, "פייסקול", "-תקומה")
    values = [c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value]
    assert "✓ אין פערים" not in values
    assert values.count("לא נמצאו נתוני כספים עבור תקציב תקומה") == 2


def test_unknown_codes_note_sheet():
    run = _run({"גפן-יסודי": _combo("גפן", "יסודי")},
               summary={"unknown_report_codes": [{"code": 199}], "finance_rows_unknown_code": 1})
    wb = openpyxl.load_workbook(io.BytesIO(combined_exporter.export_combined_excel(
        ar._scope_run_to_budget_combo(run, "גפן"), ["hashva"])))
    assert "הערות לבדיקה" in wb.sheetnames
    assert "קוד דיווח 199 אשר אינו מוכר" in wb["הערות לבדיקה"]["A1"].value
    plain = openpyxl.load_workbook(io.BytesIO(combined_exporter.export_combined_excel(
        ar._scope_run_to_budget_combo(_run({"גפן-יסודי": _combo("גפן", "יסודי")}), "גפן"), ["hashva"])))
    assert "הערות לבדיקה" not in plain.sheetnames


# --- PDF conclusion: an unknown code is not a stage filter -----------------------------

def _story_text(story):
    out = []
    for f in story:
        if hasattr(f, "text"):
            out.append(f.text)
        for row in getattr(f, "_cellvalues", []) or []:
            for cell in row:
                out.append(getattr(cell, "text", str(cell)))
    return " ".join(out)


def test_pdf_conclusion_ignores_unknown_code_rows():
    pdf_exporter._ensure_fonts()
    summary = {"finance_file": {"software": "פייסקול", "filename": "f.xlsx"}, "division": "beinayim",
               "finance_rows_total": 29, "finance_rows_checked": 28, "gefen_rows": 29,
               "gefen_files": [{"filename": "d.xlsx", "division": "beinayim", "rows": 29}],
               "unknown_report_codes": [{"code": 199}], "finance_rows_unknown_code": 1}
    text = _story_text(pdf_exporter.build_hashva_section_story({"summary": summary}, "hashva"))
    assert pdf_exporter._rtl("תיכון + יסודי/חטיבה") not in text
    assert pdf_exporter._rtl("קוד לא מוכר:") in text
    summary.pop("unknown_report_codes"), summary.pop("finance_rows_unknown_code")
    before = _story_text(pdf_exporter.build_hashva_section_story({"summary": summary}, "hashva"))
    assert pdf_exporter._rtl("תיכון + יסודי/חטיבה") in before  # a real stage filter still says so


# --- תקציב קבוע totals, יוזמות percentage, empty suppliers, long names -----------------

KVUA = [{"stage": "יסודי", "sal": "a", "tatsub": "b", "kvua": 100, "tikhnun": 40, "hefresh": -60, "budget_type": "גפן"},
        {"stage": "יסודי", "sal": "c", "tatsub": "", "kvua": 50, "tikhnun": 50, "hefresh": 0, "budget_type": "תקומה"}]


def _sheet(tikhnun, section, multiplier="03"):
    return openpyxl.load_workbook(io.BytesIO(tikhnun_exporter.export_tikhnun_excel(tikhnun, section, multiplier))).active


def test_kvua_totals_under_their_columns():
    ws = _sheet({"kvua_rows": KVUA}, "kvua")
    total = [c.value for c in ws[4]]
    assert total == ['סה"כ', None, None, 150, 90, -60]
    ws = _sheet({"kvua_rows": KVUA, "has_multiple_budget_types": True}, "kvua")
    assert [c.value for c in ws[4]] == [None, 'סה"כ', None, None, 150, 90, -60]


def test_yozma_says_which_percentage_and_skips_placeholder_supplier():
    tikhnun = {
        "overview": {"flexible_remaining": 19970},
        "yozma_03": {"max": 300, "detail": []}, "yozma_04": {"max": 400, "detail": []},
        "budgets": [{"name": "גפן", "yozma_breakdown": [{
            "code": "70", "plan_number": "744399", "initiative_name": "רכש", "total_amount": 0,
            "suppliers": [{"supplier_name": "", "supplier_number": "", "total_amount": 0}],
        }]}],
    }
    ws = _sheet(tikhnun, "yozma", "04")
    assert ws["A1"].value == "יוזמות וצרכים ייחודיים - לפי 40% מכלל התקציב"
    assert ws["B3"].value == 400 and ws["A6"].value == "תקציב גמיש פנוי" and ws["B6"].value == 19970
    rows = [[c.value for c in r][:3] for r in ws.iter_rows(min_row=8)]
    assert ["קוד 70 — רכש", "מענה 744399", 0] in rows
    assert [None, None, 0] not in rows and ["", "", 0] not in rows
    assert _sheet(tikhnun, "yozma", "03")["A1"].value.endswith("לפי 30% מכלל התקציב")


def test_long_plan_name_wraps_inside_its_cell():
    from reportlab.lib.units import cm
    from reportlab.pdfbase.pdfmetrics import stringWidth
    pdf_exporter._ensure_fonts()
    name = '24 צעדים לחיזוק קריאה בשיטת "עץ החשיבה" (חיזוק קריאה- דיוק, בשטף, הבנה והנאה בלמידה רב חושית ) - 42109'
    lines = tikhnun_exporter._wrap_lines(name, 6 * cm - 12, pdf_exporter._FONT_NAME, 8)
    assert len(lines) > 1 and " ".join(lines) == " ".join(name.split())
    assert all(stringWidth(l, pdf_exporter._FONT_NAME, 8) <= 6 * cm - 12 for l in lines)
    pdf = tikhnun_exporter.export_tikhnun_pdf({"partial_rows": [
        {"rcode": "43", "name": name, "mispnum": "42109", "tikhnun": 64800, "divuach": 0, "hefresh": 64800, "pct": 0}]}, "partial")
    assert pdf.startswith(b"%PDF")
