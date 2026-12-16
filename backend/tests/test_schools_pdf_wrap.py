"""Table PDF export (POST /schools/export-pdf): long cells wrap instead of running over
their neighbors, and a Hebrew cell's lines stay in reading order (top line = start of text)."""
from reportlab.pdfbase import pdfmetrics

from routers.schools_router import _build_schools_pdf, _ensure_export_fonts, _he, _he_wrapped


def test_short_text_is_unchanged():
    font, _ = _ensure_export_fonts()
    assert _he_wrapped("גפן", font, 9, 60) == _he("גפן")
    assert _he_wrapped("", font, 9, 60) == ""
    assert _he_wrapped(None, font, 9, 60) == ""


def test_long_text_wraps_in_reading_order():
    font, _ = _ensure_export_fonts()
    text = "מנהלת המחוז רינה כהן, מפקחת דנה לוי"
    lines = _he_wrapped(text, font, 9, 60).split("\n")
    assert len(lines) > 1
    for line in lines:
        assert pdfmetrics.stringWidth(line, font, 9) <= 60
    # Each line is reordered on its own; the first one holds the text's first word.
    assert _he("מנהלת") in lines[0]
    assert _he("לוי") in lines[-1]


def test_pdf_builds_with_many_columns():
    headers = ["תאריך", "סטטוס", "התחלה", "סיום", "יועץ מבצע", "משתתפים", "מיקום", "סוג",
               "תחילת שיחה", "משך שיחות", "משך אופליין", 'סה"כ שהושקע']
    rows = [["03.12.26", "בוצעה", "09:00", "10:30", "גפני שלו, יעל אברהמי",
             "מנהלת המחוז רינה כהן, מפקחת דנה לוי", "מקוון", "גפן", "09:02", "1:12:05", "0:30", "1:42:05"]]
    assert _build_schools_pdf("פגישות", headers, rows).startswith(b"%PDF")
