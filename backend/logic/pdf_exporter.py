"""PDF export for Gefen-Kesafim reconciliation results using ReportLab."""
from io import BytesIO
from pathlib import Path

from bidi.algorithm import get_display
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

# ---------------------------------------------------------------------------
# Font registration — bundled Noto Sans Hebrew (works on Linux + Windows)
# ---------------------------------------------------------------------------

_FONTS_DIR = Path(__file__).parent / "fonts"
_FONT_NAME = "NotoHeb"
_FONT_BOLD = "NotoHebBold"
_FONT_REGISTERED = False


def _ensure_fonts():
    global _FONT_REGISTERED, _FONT_NAME, _FONT_BOLD
    if _FONT_REGISTERED:
        return
    try:
        pdfmetrics.registerFont(TTFont(_FONT_NAME, str(_FONTS_DIR / "NotoSansHebrew-Regular.ttf")))
        pdfmetrics.registerFont(TTFont(_FONT_BOLD, str(_FONTS_DIR / "NotoSansHebrew-Bold.ttf")))
    except Exception:
        _FONT_NAME = "Helvetica"
        _FONT_BOLD = "Helvetica-Bold"
    _FONT_REGISTERED = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _rtl(text: str) -> str:
    """Apply BiDi only to strings that contain Hebrew characters."""
    if not text:
        return ""
    s = str(text)
    if any("֐" <= c <= "׿" for c in s):
        return get_display(s)
    return s


_STAGE_LABELS = {
    "tikkon":   "תיכון",
    "beinayim": "יסודי/חטיבה",
    "both":     "תיכון + יסודי/חטיבה",
}

_DIVISION_LABELS = {
    "tikkon":   "חטיבה עליונה בלבד",
    "beinayim": "יסודי/חטיבה בלבד",
    "both":     "יסודי/חטיבה + חטיבה עליונה",
}

# Display columns — logical RTL order (rightmost first)
_DISPLAY_COLS_LOGICAL = ["קוד דיווח", "שם ספק", "מספר אסמכתה", "תאריך", "סכום", "תיאור"]
_REJECTED_COLS_LOGICAL = ["קוד דיווח", "שם ספק", "מספר אסמכתה", "תאריך", "סכום", "סיבת הדחייה"]

# For ReportLab (LTR rendering), reverse so the rightmost column appears on the right.
_DISPLAY_COLS_VISUAL  = list(reversed(_DISPLAY_COLS_LOGICAL))
_REJECTED_COLS_VISUAL = list(reversed(_REJECTED_COLS_LOGICAL))

# Column widths matching the reversed visual order
# Logical widths: קוד(2) שם(4.5) אסמכתה(3) תאריך(2.5) סכום(2) תיאור/סיבה(3)
# Reversed:       תיאור(3) סכום(2) תאריך(2.5) אסמכתה(3) שם(4.5) קוד(2)
_COL_WIDTHS = [3.0*cm, 2.0*cm, 2.5*cm, 3.0*cm, 4.5*cm, 2.0*cm]

PAGE_WIDTH = A4[0] - 4*cm  # usable width (2cm margins each side)


def _make_result_table(
    rows: list[dict],
    cols: list[str] | None = None,
    header_color: str = "#0c237d",
) -> Table:
    display_cols = cols if cols is not None else _DISPLAY_COLS_VISUAL
    header = [_rtl(c) for c in display_cols]
    data   = [header]
    for row in rows:
        data.append([_rtl(str(row.get(c, "") or "")) for c in display_cols])

    tbl = Table(data, colWidths=_COL_WIDTHS, repeatRows=1)
    tbl.setStyle(TableStyle([
        # Header row
        ("BACKGROUND",    (0, 0), (-1, 0),  colors.HexColor(header_color)),
        ("TEXTCOLOR",     (0, 0), (-1, 0),  colors.white),
        ("FONTNAME",      (0, 0), (-1, 0),  _FONT_BOLD),
        ("FONTSIZE",      (0, 0), (-1, 0),  8),
        ("ALIGN",         (0, 0), (-1, 0),  "RIGHT"),
        # Body
        ("FONTNAME",      (0, 1), (-1, -1), _FONT_NAME),
        ("FONTSIZE",      (0, 1), (-1, -1), 7),
        ("ALIGN",         (0, 1), (-1, -1), "RIGHT"),
        ("ROWBACKGROUNDS",(0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("GRID",          (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
        ("TOPPADDING",    (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING",   (0, 0), (-1, -1), 5),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 5),
    ]))
    return tbl


def _make_summary_table(pairs: list[tuple[str, str]]) -> Table:
    # Columns: [value (wide, left), label (narrow, right)] → reads RTL as label | value
    data = [[_rtl(v), _rtl(k)] for k, v in pairs]
    col_value = PAGE_WIDTH - 4.5*cm
    tbl = Table(data, colWidths=[col_value, 4.5*cm])
    tbl.setStyle(TableStyle([
        ("FONTNAME",      (0, 0), (0, -1), _FONT_NAME),   # value col
        ("FONTNAME",      (1, 0), (1, -1), _FONT_BOLD),   # label col
        ("FONTSIZE",      (0, 0), (-1, -1), 8),
        ("ALIGN",         (0, 0), (-1, -1), "RIGHT"),
        ("TEXTCOLOR",     (0, 0), (0, -1), colors.HexColor("#334155")),
        ("TEXTCOLOR",     (1, 0), (1, -1), colors.HexColor("#64748b")),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING",   (0, 0), (-1, -1), 5),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 5),
        ("LINEBELOW",     (0, -1), (-1, -1), 0.3, colors.HexColor("#e2e8f0")),
    ]))
    return tbl


# ---------------------------------------------------------------------------
# Story builders (return lists of flowables — used by combined exporter)
# ---------------------------------------------------------------------------

def build_school_info_story(tikhnun: dict, stage_override: str | None = None) -> list:
    """Small school-info block prepended to every PDF when tikhnun data is present.
    stage_override: DB-resolved "יסודי"/"חטיבת ביניים" label
    (see tikhnun_exporter._resolve_stage_label); None keeps the raw tikhnun value,
    matching pre-existing behavior for any caller that doesn't pass it."""
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, Spacer
    from logic.tikhnun_exporter import _resolve_stage_label
    h3 = ParagraphStyle("si_h3", fontName=_FONT_BOLD, fontSize=9,
                         textColor=colors.HexColor("#334155"), alignment=2, spaceAfter=4)
    pairs = [
        ("שם מוסד:",  tikhnun.get("school_name",  "")),
        ("סמל מוסד:", str(tikhnun.get("school_code", ""))),
        ("שלב מוסד:", _resolve_stage_label(tikhnun.get("school_stage", ""), stage_override)),
    ]
    if tikhnun.get("selected_budget_name"):
        pairs.append(("סוג תקציב:", tikhnun["selected_budget_name"]))
    return [Paragraph(_rtl("פרטי המוסד"), h3), Spacer(1, 0.2*cm),
            _make_summary_table(pairs), Spacer(1, 0.5*cm)]


def unknown_codes_note(codes: list) -> str:
    """The check's note about report codes the system doesn't know (summary.unknown_report_codes)
    — the same wording as the screen (frontend/src/components/UnknownReportCodes.jsx)."""
    listed = ", ".join(str(c.get("code")) for c in codes)
    if len(codes) == 1:
        return (f"בבדיקה נמצא קוד דיווח {listed} אשר אינו מוכר למערכת. "
                "תוצאות השוואת גפן–כספים אינן כוללות אסמכתאות עם קוד דיווח זה.")
    return (f"בבדיקה נמצאו קודי דיווח {listed} אשר אינם מוכרים למערכת. "
            "תוצאות השוואת גפן–כספים אינן כוללות אסמכתאות עם קודי דיווח אלה.")


def build_hashva_section_story(run_data: dict, section: str) -> list:
    """Flowables for a single hashva-type section (hashva / rejected / nopdf)."""
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, Spacer

    h1  = ParagraphStyle("hs_h1",  fontName=_FONT_BOLD, fontSize=14, textColor=colors.HexColor("#0f172a"), alignment=2, spaceAfter=8)
    h2  = ParagraphStyle("hs_h2",  fontName=_FONT_BOLD, fontSize=11, textColor=colors.HexColor("#0c237d"), alignment=2, spaceAfter=8)
    h2b = ParagraphStyle("hs_h2b", fontName=_FONT_BOLD, fontSize=11, textColor=colors.HexColor("#2C3E50"), alignment=2, spaceAfter=8)
    sec = ParagraphStyle("hs_sec", fontName=_FONT_BOLD, fontSize=10, textColor=colors.HexColor("#475569"), alignment=1, spaceBefore=6, spaceAfter=6)
    h3  = ParagraphStyle("hs_h3",  fontName=_FONT_BOLD, fontSize=9,  textColor=colors.HexColor("#334155"), alignment=2, spaceAfter=4)
    sub = ParagraphStyle("hs_sub", fontName=_FONT_NAME,  fontSize=8,  textColor=colors.HexColor("#64748b"), alignment=2, spaceAfter=8)
    ok  = ParagraphStyle("hs_ok",  fontName=_FONT_BOLD,  fontSize=9,  textColor=colors.HexColor("#15803d"), alignment=1, spaceBefore=4, spaceAfter=4)
    nc  = ParagraphStyle("hs_nc",  fontName=_FONT_BOLD,  fontSize=9,  textColor=colors.HexColor("#b45309"), alignment=1, spaceBefore=4, spaceAfter=4)

    summary       = run_data.get("summary", {})
    gefen_only    = run_data.get("gefen_only", False)
    rows_finance  = run_data.get("rows_finance_not_gefen", [])
    rows_gefen    = run_data.get("rows_gefen_not_finance", [])
    rows_rejected = run_data.get("rows_gefen_rejected", [])
    rows_no_pdf   = run_data.get("rows_gefen_no_pdf", [])
    finance_sw    = summary.get("finance_file", {}).get("software", "תוכנת הכספים")
    division      = summary.get("division", "")
    division_lbl  = _DIVISION_LABELS.get(division, division)
    no_check_msg  = "לא בוצעה בדיקה — לא הועלה קובץ מתוכנת הכספים"
    budget_suffix = f" — {run_data['selected_budget_name']}" if run_data.get("selected_budget_name") else ""
    # Budget combos that could not be checked — the screen shows their text, never "no gaps".
    not_checked   = run_data.get("hashva_not_checked") or {}
    nc_texts      = not_checked.get("texts") or []
    nc_all        = bool(nc_texts) and not_checked.get("all", False)
    unknown_codes = summary.get("unknown_report_codes") or []
    unknown_fin   = summary.get("finance_rows_unknown_code") or 0

    story = []

    if section == "rejected":
        story += [Paragraph(_rtl("אסמכתאות שנדחו"), h1), Spacer(1, 0.4*cm)]
        story.append(_make_result_table(rows_rejected, cols=_REJECTED_COLS_VISUAL, header_color="#2C3E50")
                     if rows_rejected else Paragraph(_rtl("✓ לא נמצאו ליקויים"), ok))

    elif section == "nopdf":
        story += [Paragraph(_rtl("אסמכתאות ללא PDF"), h1), Spacer(1, 0.4*cm)]
        story.append(_make_result_table(rows_no_pdf, header_color="#2C3E50")
                     if rows_no_pdf else Paragraph(_rtl("✓ לא נמצאו ליקויים"), ok))

    else:  # hashva
        story += [
            Paragraph(_rtl("דוח פערי גפן–כספים"), h1),
            Spacer(1, 0.4*cm),
            Paragraph(_rtl("הבדיקה בוצעה עבור קובץ גפן בלבד" if gefen_only else f"הבדיקה בוצעה עבור {division_lbl}"), sub),
            Spacer(1, 0.4*cm),
            Paragraph(_rtl("השוואה גפן - תוכנת הכספים" if gefen_only else f"השוואה גפן - {finance_sw}"), sec),
            Spacer(1, 0.2*cm),
        ]
        if unknown_codes and not gefen_only:
            story += [Paragraph(_rtl(unknown_codes_note(unknown_codes)), nc), Spacer(1, 0.2*cm)]
        story.append(Paragraph(_rtl((f"קיים ב{finance_sw}, לא משויך בגפן" if not gefen_only else "קיים בתוכנת הכספים, לא משויך בגפן") + budget_suffix), h2))
        if gefen_only:
            story.append(Paragraph(_rtl(no_check_msg), nc))
        elif nc_all:
            story += [Paragraph(_rtl(t), nc) for t in nc_texts]
        elif rows_finance:
            story.append(_make_result_table(rows_finance, header_color="#0c237d"))
        else:
            story.append(Paragraph(_rtl("✓ לא נמצאו ליקויים"), ok))

        story += [Spacer(1, 0.5*cm),
                  Paragraph(_rtl((f"משויך בגפן, לא קיים ב{finance_sw}" if not gefen_only else "משויך בגפן, לא קיים בתוכנת הכספים") + budget_suffix), h2)]
        if gefen_only:
            story.append(Paragraph(_rtl(no_check_msg), nc))
        elif nc_all:
            story += [Paragraph(_rtl(t), nc) for t in nc_texts]
        elif rows_gefen:
            story.append(_make_result_table(rows_gefen, header_color="#0c237d"))
        else:
            story.append(Paragraph(_rtl("✓ לא נמצאו ליקויים"), ok))
        if nc_texts and not nc_all:
            story += [Spacer(1, 0.2*cm)] + [Paragraph(_rtl(t), nc) for t in nc_texts]

        gefen_files  = summary.get("gefen_files", [])
        rows_total   = summary.get("finance_rows_total", 0)
        rows_checked = summary.get("finance_rows_checked", 0)
        story += [Spacer(1, 0.8*cm), Paragraph(_rtl("תהליך הבדיקה וממצאים"), h2),
                  Paragraph(_rtl("קבצי גפן"), h3)]
        gefen_pairs: list[tuple[str, str]] = []
        for f in gefen_files:
            gefen_pairs += [("שם קובץ:", f.get("filename", "")),
                            ("שלב:", _STAGE_LABELS.get(f.get("division", ""), f.get("division", ""))),
                            ("אסמכתאות שזוהו:", str(f.get("rows", "")))]
            if f.get("was_deduplicated"):
                gefen_pairs.append(("הערה:", "כפילות שורות זוהתה ונוטרלה אוטומטית"))
        gefen_pairs.append(('סה"כ ייחודיות:', str(summary.get("gefen_rows", ""))))
        story.append(_make_summary_table(gefen_pairs))

        if not gefen_only:
            ff = summary.get("finance_file", {})
            cancelled  = ff.get("cancelled_rows")
            total_disp = rows_total + (cancelled or 0)
            finance_pairs: list[tuple[str, str]] = [
                ("שם קובץ:", ff.get("filename", "")), ("סוג תוכנה:", ff.get("software", "")),
                ("שלב:", _STAGE_LABELS.get(division, division)), ("אסמכתאות שזוהו:", str(total_disp)),
            ]
            if cancelled is not None:
                finance_pairs.append(("אסמכתאות מבוטלות:", str(cancelled)))
            finance_pairs.append(('סה"כ ייחודיות:', str(rows_checked)))
            # Rows of an unknown report code are left out of the comparison — not a stage
            # filter, so they never make the file look like it covers another stage.
            known_total = rows_total - unknown_fin
            if known_total != rows_checked:
                finance_pairs.append(("הערה:", f"מתוך {known_total} שורות, {rows_checked} שייכות לשלב שנבדק"))
            if unknown_fin:
                codes_txt = ", ".join(str(c.get("code")) for c in unknown_codes)
                finance_pairs.append(("קוד לא מוכר:", f"{unknown_fin} אסמכתאות עם קוד דיווח לא מוכר ({codes_txt}) לא נכללו בהשוואה"))
            story += [Spacer(1, 0.3*cm), Paragraph(_rtl("קבצים מתוכנת הכספים"), h3),
                      _make_summary_table(finance_pairs)]

            gefen_label = _STAGE_LABELS.get(division, division)
            filtered    = rows_total - unknown_fin != rows_checked
            n_files     = len(gefen_files)
            gefen_word  = "הועלו" if n_files > 1 else "הועלה"
            both_label  = _STAGE_LABELS.get("both", "")
            story += [
                Spacer(1, 0.3*cm), Paragraph(_rtl("מסקנה ותהליך הבדיקה"), h3),
                _make_summary_table([
                    ("גפן:", f"{gefen_word} קובצי דיווח ביצוע עבור {gefen_label}"),
                    ("תוכנת כספים:", f"הועלה קובץ {finance_sw} עבור {both_label if filtered else gefen_label}"),
                    ("מסקנה:", f"לכן הבדיקה בוצעה עבור {gefen_label} בלבד." if filtered else f"לכן הבדיקה בוצעה עבור {gefen_label}."),
                ]),
            ]
    return story


# ---------------------------------------------------------------------------
# Main export
# ---------------------------------------------------------------------------

def export_pdf(run_data: dict, section: str = "hashva") -> bytes:
    _ensure_fonts()
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=2*cm, leftMargin=2*cm,
                            topMargin=2*cm, bottomMargin=2*cm, title="דוח פערי גפן AI")
    story = build_hashva_section_story(run_data, section)
    doc.build(story)
    return buf.getvalue()
