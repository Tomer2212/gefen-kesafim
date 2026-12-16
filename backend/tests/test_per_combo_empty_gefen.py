"""Per-budget hashva when Gefen reported nothing against a budget (school 160481, 9.12.26):
the doch listed only planned responses, the PaySchool file had 11 invoices, and the השוואה
tab said "no gaps" — the budget's finance rows were never looked at. Also: a PaySchool
sheet renamed "Data" lost its budget (read from the sheet name only)."""
import openpyxl

from routers import analyze_router as ar
from logic.gefen_processor import load_gefen

YEAR = 'תשפ"ז'
DOCH_HEADER = ["מסלול רכישה", "קוד דווח", "סוג מענה", "שם מענה", "מספר חשבונית", "תאריך חשבונית",
               "קוד ושם ספק", "מהות ההוצאה", "מספר פריט", "כמות", "תאור פריט", "סכום פריט",
               "סטטוס חשבונית", "האם קיים קובץ"]
PLANNED_CODES = [131, 161, 69, 60]

# (סעיף, ח.פ, invoice, amount, status) — as in the school's file: 13 rows, 2 cancelled
PAY_ROWS = [
    ("ה ספרים דיגיטליים(131)", 510557705, 399472026, 3200, "מסוגה"),
    ("ה סביבות תוכן דיגיטלי(161)", 510557705, 399462026, 2000, "מסוגה"),
    ("ה השאלת ספרים(60)", 557417565, 14101212, 33450.14, "מבוטלת"),
    ("ה השאלת ספרים(60)", 557417565, 14101212, 23662.31, "מסוגה"),
    ("ה יוזמות נלוות(69)", 512035361, 571970, 2431, "מסוגה"),
    ("ה יוזמות נלוות(69)", 512035361, 575031, 2332, "מסוגה"),
    ("ה יוזמות נלוות(69)", 511861965, 3936, 1275, "מסוגה"),
    ("ה יוזמות נלוות(69)", 512035361, 5785400, 600.83, "מסוגה"),
    ("ה יוזמות נלוות(69)", 512035361, 1721, 660.83, "מבוטלת"),
    ("ה תיקונים קלים(71)", 60745353, 8571, 928.8, "מסוגה"),
    ("ה תיקונים קלים(71)", 60745353, 8617, 492.39, "פתוחה"),
    ("ה תיקונים קלים(71)", 60745353, 8503, 1110.24, "מסוגה"),
    ("ה תיקונים קלים(71)", 60745353, 8694, 972.1, "מסוגה"),
]


def _doch(tmp_path, reported=()):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "דיווח ביצוע"
    ws.append(DOCH_HEADER)
    for code in PLANNED_CODES:
        ws.append(["מאגרי משרד", code, "x", "y"] + [None] * 9 + ["לא"])
    for code, invoice, supplier, amount in reported:
        ws.append(["מאגרי משרד", code, "x", "y", invoice, "1/1/2026", supplier, None, None, None, None,
                   amount, "אושר", "כן"])
    path = tmp_path / "doch.xlsx"
    wb.save(path)
    df, _ = load_gefen(str(path))
    return df


def _payscool(tmp_path, rows=PAY_ROWS, sheet='תקציב גפ"ן', title='תקציב גפ"ן-₪39,004.67', name="pay.xlsx"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(['דוח פירוט הוצאות לשנת תשפ"ז'])
    ws.append([title] if title else [])
    ws.append([])
    ws.append(["סעיף", "שם ספק", "ח.פ", "מספר חשבונית", "תאריך חשבונית", 'סה"כ לסעיף', "תאור",
               "סטטוס חשבונית"])
    for section, hp, invoice, amount, status in rows:
        ws.append([section, "ספק", hp, invoice, "1/1/2026", amount, "d", status])
    path = tmp_path / name
    wb.save(path)
    return path


def _planned(budget='תקציב גפ"ן', stage="יסודי"):
    return [{"budget": budget, "stage": stage, "sup_num": None,
             "orig": (None, c) + (None,) * 11 + ("לא",)} for c in PLANNED_CODES]


def _run(df_gefen, pay_path, results_clean):
    return ar._run_per_combo_reconciliation(
        df_gefen, [pay_path], "payscool", results_clean, ar._PAYSCOOL_COL_MAP,
        school_stage="yesodi", academic_year=YEAR,
    )


def test_nothing_reported_in_gefen_shows_every_finance_row(tmp_path):
    res = _run(_doch(tmp_path), _payscool(tmp_path), _planned())
    combo = res["גפן-יסודי"]
    assert combo["not_checked"] is False
    assert len(combo["in_finance_not_gefen"]) == 11  # 13 minus the 2 cancelled
    assert combo["in_gefen_not_finance"] == []


def test_renamed_sheet_budget_comes_from_its_title(tmp_path):
    res = _run(_doch(tmp_path), _payscool(tmp_path, sheet="Data"), _planned())
    assert len(res["גפן-יסודי"]["in_finance_not_gefen"]) == 11


def test_nothing_on_either_side_is_no_gaps(tmp_path):
    pay = _payscool(tmp_path, sheet='תקציב תנופה לצפון', title='תקציב תנופה לצפון-₪2000')
    combo = _run(_doch(tmp_path), pay, _planned())["גפן-יסודי"]
    assert combo["not_checked"] is False
    assert combo["in_finance_not_gefen"] == [] and combo["in_gefen_not_finance"] == []


def test_other_division_rows_stay_out(tmp_path):
    # Code 48 is תיכון-only: a yesodi check never shows it, even with nothing reported.
    rows = PAY_ROWS + [("ה תיכון(48)", 510557705, 777, 500, "מסוגה")]
    res = _run(_doch(tmp_path), _payscool(tmp_path, rows=rows), _planned())
    assert set(res) == {"גפן-יסודי"}
    assert all(r.get("קוד דיווח") != "48" for r in res["גפן-יסודי"]["in_finance_not_gefen"])
    assert len(res["גפן-יסודי"]["in_finance_not_gefen"]) == 11


def test_row_reported_under_another_budget_is_not_a_gap(tmp_path):
    # The 3,200 invoice is reported in Gefen under תנופה: not a גפן gap.
    df_gefen = _doch(tmp_path, reported=[(131, 399472026, "510557705- מטח", 3200)])
    tnufa = {"budget": "תנופה לצפון", "stage": "יסודי", "sup_num": "510557705",
             "orig": (None, 131, None, None, 399472026) + (None,) * 6 + (3200, "אושר", "כן")}
    res = _run(df_gefen, _payscool(tmp_path), _planned() + [tnufa])
    gefen = res["גפן-יסודי"]["in_finance_not_gefen"]
    assert len(gefen) == 10
    assert res["תנופה-יסודי"]["not_checked"] is True  # no תנופה sheet in the finance file


def test_sheet_budget_title_rules(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["בית ספר גפן הצפון"])  # a cell with a budget word that isn't the title
    ws.append([])
    ws.append([])
    ws.append(["סעיף", "שם ספק"])
    assert ar._payscool_sheet_budget(ws, "Data") == "Data"          # as before: no budget
    assert ar._payscool_sheet_budget(ws, 'תקציב תקומה') == "תקומה"  # as before: the sheet name
    ws2 = wb.create_sheet("x")
    ws2.append(['דוח פירוט הוצאות לשנת תשפ"ז'])
    ws2.append(['תקציב ליווי דיפרנציאלי דוקאטי-₪383,996.78'])
    assert ar._payscool_sheet_budget(ws2, 'תקציב גפ"ן') == "דוקאטי"  # the title wins


def test_failed_comparison_is_not_checked_never_no_gaps(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise ValueError("broken file")
    monkeypatch.setattr(ar, "reconcile", boom)
    combo = _run(_doch(tmp_path), _payscool(tmp_path), _planned())["גפן-יסודי"]
    assert combo["not_checked"] is True and combo["not_checked_reason"] == "error"
    assert "לא ניתן היה לבצע השוואה" in combo["not_checked_text"]
