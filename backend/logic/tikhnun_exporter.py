"""
Excel and PDF export for tikhnun (budget planning) analysis sections.
Each section can be exported independently.
"""

from io import BytesIO
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

_BLUE_HDR = PatternFill("solid", fgColor="2D5FA0")
_GRAY_ROW = PatternFill("solid", fgColor="E8EDF5")
_RED_FONT = Font(color="C0392B", name="Arial", bold=True)
_WHT_BOLD = Font(color="FFFFFF", name="Arial", bold=True)
_NRM_FONT = Font(name="Arial")
_NRM_BOLD = Font(name="Arial", bold=True)
_MONEY_FMT = "#,##0"
_PCT_FMT = "0%"
_PCT2_FMT = "0.00%"
_ALIGN_R = Alignment(horizontal="right", vertical="center")
_ALIGN_C = Alignment(horizontal="center", vertical="center")

# Mirrors frontend/src/components/ResultsView.jsx's resolveStageLabel/AMBIGUOUS_STAGE
# exactly: tikhnun_processor.STAGE_MAP always emits "חטיבת ביניים" for any non-תיכון
# plan (including a genuinely יסודי school, since the YOZMA/report-code matching logic
# only buckets by "תיכון"/"חטיבת ביניים"). That raw value is correct internally but
# wrong to show verbatim — the live UI substitutes a DB-resolved stage_override
# ("יסודי"/"חטיבת ביניים", or None if unknown) wherever it sees that ambiguous value.
# Exports must apply the same substitution so the PDF/Excel match what's on screen.
_AMBIGUOUS_STAGE = "יסודי/חטיבת ביניים"


def _resolve_stage_label(raw_value, stage_override):
    if raw_value in ("beinayim", "חטיבת ביניים"):
        return stage_override or _AMBIGUOUS_STAGE
    return raw_value


def _rtl(ws):
    ws.sheet_view.rightToLeft = True


def _hdr(ws, row, col, val):
    c = ws.cell(row=row, column=col, value=val)
    c.fill = _BLUE_HDR
    c.font = _WHT_BOLD
    c.alignment = _ALIGN_C
    return c


def _col(ws, idx, width):
    ws.column_dimensions[get_column_letter(idx)].width = width


def _yozma_pct(multiplier_or_key: str) -> int:
    return 40 if str(multiplier_or_key).endswith("04") else 30


def _yozma_title(base: str, multiplier_or_key: str) -> str:
    # The screen's heading says which ceiling the numbers use ("לפי 40% מכלל התקציב").
    return f"{base} - לפי {_yozma_pct(multiplier_or_key)}% מכלל התקציב"


def _unknown_codes_lines(tikhnun: dict) -> list[str]:
    codes = tikhnun.get("unknown_report_codes") or []
    if not codes:
        return []
    from logic.pdf_exporter import unknown_codes_note
    return [unknown_codes_note(codes)]


def _is_placeholder_supplier(s: dict) -> bool:
    # A planned response with nothing reported yields one supplier with no name, number or
    # amount — nothing to list under the initiative.
    return not str(s.get("supplier_name") or "").strip() and not str(s.get("supplier_number") or "").strip() \
        and not (s.get("total_amount") or 0)


def _wrap_lines(text: str, max_width: float, font_name: str, font_size: float) -> list[str]:
    """Logical-order word wrap, so each line can be bidi-reordered on its own (wrapping an
    already-reordered Hebrew string would put its lines in the wrong order)."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    lines: list[str] = []
    current = ""
    for word in str(text or "").split():
        candidate = f"{current} {word}".strip()
        if current and stringWidth(candidate, font_name, font_size) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def _get_breakdown(tikhnun: dict, breakdown_key: str) -> list:
    """
    Return a breakdown list from the first budget that has it,
    stripping the individual transactions from each supplier.
    breakdown_key: "yozma_breakdown" | "nihul_breakdown"
    """
    for bdict in (tikhnun.get("budgets") or []):
        bd = bdict.get(breakdown_key)
        if bd:
            result = []
            for item in bd:
                sups = [
                    {"number": s.get("supplier_number", ""),
                     "name":   s.get("supplier_name", ""),
                     "total":  s.get("total_amount") or 0}
                    for s in (item.get("suppliers") or [])
                    if not _is_placeholder_supplier(s)
                ]
                result.append({
                    "code":             item.get("code", ""),
                    "initiative_name":  item.get("initiative_name", ""),
                    "plan_number":      item.get("plan_number", ""),
                    "total":            item.get("total_amount") or 0,
                    "suppliers":        sups,
                })
            return result
    return []


def _get_supplier_breakdown(tikhnun: dict) -> list:
    return _get_breakdown(tikhnun, "yozma_breakdown")


def _get_nihul_breakdown(tikhnun: dict) -> list:
    return _get_breakdown(tikhnun, "nihul_breakdown")


def export_tikhnun_excel(tikhnun: dict, section: str, multiplier: str = "03", stage_override: str | None = None) -> bytes:
    """
    Export a single tikhnun section to Excel bytes.
    section: "sikar" | "kvua" | "partial" | "yozma"
    multiplier: "03" | "04" (used only for yozma section)
    stage_override: DB-resolved "יסודי"/"חטיבת ביניים" label (see _resolve_stage_label);
    None keeps the raw tikhnun value, matching pre-existing behavior for any caller
    that doesn't pass it.
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    _rtl(ws)

    if section == "sikar":
        _write_sikar(ws, tikhnun, stage_override)
        ws.title = f"סקירה - {tikhnun.get('selected_budget_name') or 'גפן'}"[:31]
    elif section == "kvua":
        _write_kvua(ws, tikhnun, stage_override)
        ws.title = "מימוש תקציב קבוע"
    elif section == "partial":
        _write_partial(ws, tikhnun)
        ws.title = "טרם דווח"
    elif section == "yozma":
        yozma_key = "yozma_04" if multiplier == "04" else "yozma_03"
        _write_yozma(ws, tikhnun, yozma_key)
        ws.title = "יוזמות וצרכים"
    elif section == "nihul":
        _write_nihul(ws, tikhnun)
        ws.title = "ניהול ותפעול"
    else:
        raise ValueError(f"Unknown section: {section}")

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _fmt_num(v):
    if v is None:
        return ""
    try:
        return int(round(float(v)))
    except Exception:
        return v


def _write_sikar(ws, tikhnun: dict, stage_override: str | None = None):
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 22

    ov = tikhnun.get("overview", {})
    has_doch = tikhnun.get("has_doch", False)

    rows = [
        ("שם מוסד", tikhnun.get("school_name", "")),
        ("סמל מוסד", tikhnun.get("school_code", "")),
        ("שלב מוסד", _resolve_stage_label(tikhnun.get("school_stage", ""), stage_override)),
    ]
    if tikhnun.get("selected_budget_name"):
        rows.append(("סוג תקציב", tikhnun["selected_budget_name"]))
    rows += [
        None,
        ("תקציב גפן", _fmt_num(ov.get("budget"))),
        ("סכום שתוכנן", _fmt_num(ov.get("planned"))),
        ("אחוז תכנון", (ov.get("planned") or 0) / ov["budget"] if ov.get("budget") else None),
        ("תקציב קבוע שנותר לתכנון", _fmt_num(ov.get("fixed_gap_abs"))),
        ("תקציב גמיש שנותר לתכנון", _fmt_num(ov.get("flexible_remaining"))),
        None,
        ("סכום חייב בדיווח", _fmt_num(ov.get("sum_chayav"))),
        ("סכום שדווח", _fmt_num(ov.get("sum_divuach"))),
        ("אחוז דיווח (כללי)", ov.get("pct_divuach")),
    ]
    if has_doch and ov.get("pct_tanuz") is not None:
        rows.append(("אחוז דיווח למודל תמרוץ", ov.get("pct_tanuz")))

    ri = 1
    for item in rows:
        if item is None:
            ri += 1
            continue
        label, val = item
        lc = ws.cell(row=ri, column=1, value=label)
        lc.font = _NRM_BOLD
        lc.alignment = _ALIGN_R
        vc = ws.cell(row=ri, column=2, value=val)
        vc.alignment = _ALIGN_R
        if label == "סמל מוסד":
            vc.number_format = "0"
        elif label in ("אחוז תכנון", "אחוז דיווח (כללי)", "אחוז דיווח למודל תמרוץ"):
            vc.number_format = _PCT2_FMT
        elif isinstance(val, (int, float)) and val > 100:
            vc.number_format = _MONEY_FMT
        if isinstance(val, (int, float)) and val < 0:
            vc.font = _RED_FONT
        ri += 1

    for line in _unknown_codes_lines(tikhnun):
        ri += 1
        nc = ws.cell(row=ri, column=1, value=line)
        nc.font = _NRM_BOLD
        nc.alignment = _ALIGN_R


def _write_kvua(ws, tikhnun: dict, stage_override: str | None = None):
    kvua_rows = tikhnun.get("kvua_rows", [])
    has_multi = tikhnun.get("has_multiple_budget_types", False)

    if has_multi:
        headers = ["סוג תקציב", "שלב חינוך", "סל", "תת סל", "תקציב קבוע", "תקציב שתוכנן", "הפרש שלא תוכנן"]
        widths  = [20, 16, 28, 22, 16, 16, 18]
    else:
        headers = ["שלב חינוך", "סל", "תת סל", "תקציב קבוע", "תקציב שתוכנן", "הפרש שלא תוכנן"]
        widths  = [16, 28, 22, 16, 16, 18]

    for ci, h in enumerate(headers, 1):
        _hdr(ws, 1, ci, h)
    for ci, w in enumerate(widths, 1):
        _col(ws, ci, w)

    for ri, row in enumerate(kvua_rows, 2):
        ci = 1
        if has_multi:
            ws.cell(ri, ci, row.get("budget_type", "")).alignment = _ALIGN_R; ci += 1
        ws.cell(ri, ci, _resolve_stage_label(row.get("stage", ""), stage_override)).alignment = _ALIGN_R; ci += 1
        ws.cell(ri, ci, row.get("sal", "")).alignment = _ALIGN_R; ci += 1
        ws.cell(ri, ci, row.get("tatsub", "")).alignment = _ALIGN_R; ci += 1
        c = ws.cell(ri, ci, _fmt_num(row.get("kvua"))); c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R; ci += 1
        c = ws.cell(ri, ci, _fmt_num(row.get("tikhnun"))); c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R; ci += 1
        h_val = row.get("hefresh", 0)
        c = ws.cell(ri, ci, _fmt_num(h_val)); c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
        if h_val < 0:
            c.font = _RED_FONT

    total_ri = len(kvua_rows) + 2
    for ci in range(1, len(headers) + 1):
        ws.cell(total_ri, ci).fill = _GRAY_ROW

    ci = 1
    if has_multi:
        ci += 1
    ws.cell(total_ri, ci, 'סה"כ').font = _NRM_BOLD
    ws.cell(total_ri, ci).alignment = _ALIGN_R
    ci += 3  # skip stage, sal, tatsub — the totals go under their own columns
    c = ws.cell(total_ri, ci, _fmt_num(sum(r.get("kvua", 0) for r in kvua_rows)))
    c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R; c.font = _NRM_BOLD; ci += 1
    c = ws.cell(total_ri, ci, _fmt_num(sum(r.get("tikhnun", 0) for r in kvua_rows)))
    c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R; c.font = _NRM_BOLD; ci += 1
    total_h = sum(r.get("hefresh", 0) for r in kvua_rows)
    c = ws.cell(total_ri, ci, _fmt_num(total_h))
    c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
    c.font = _RED_FONT if total_h < 0 else _NRM_BOLD

    _write_kvua_plans(ws, kvua_rows, total_ri + 2, stage_override)


_KVUA_PLAN_HEADERS = ["קוד", "שם מענה", "מספר מענה", "תכנון", "דיווח", "הפרש", "אחוז דיווח"]
_KVUA_OFFICE_HEADERS = ["שם מענה", "מספר מענה", "תכנון"]
_KVUA_REPORTED_TITLE = "מענים חייבים בדיווח"
_KVUA_OFFICE_TITLE = "מענים משרדיים שאינם חייבים בדיווח"
# "רווחת התלמיד" holds fixed and flexible money together and the files don't say which
# plans are on the fixed part, so its plans aren't listed (same text as the screen).
_KVUA_WELFARE_NOTE = ("לצערנו במבנה הקבצים הנוכחי של משרד החינוך, לא ניתן לקבוע מהן התוכניות שמרכיבות "
                      "את התקציב הקבוע בסל רווחת התלמיד אלא רק את סכום התקציב הקבוע שתוכנן.")


def _kvua_is_welfare(row: dict) -> bool:
    return row.get("sal") == "רווחת התלמיד" and not row.get("tatsub")


def _kvua_row_title(row: dict, stage_override: str | None) -> str:
    parts = [_resolve_stage_label(row.get("stage", ""), stage_override), row.get("sal", "")]
    title = " · ".join(p for p in parts if p)
    return f"{title} › {row['tatsub']}" if row.get("tatsub") else title


def _kvua_plan_notes(row: dict) -> list[str]:
    """The same notes the screen shows under a row's plans."""
    notes = []
    office = (row.get("plans_office_total") or 0) > 0
    if "office_plans" in row:
        # Office answers have their own table; nothing to say about them here.
        if not row.get("plans") and not row["office_plans"]:
            notes.append("אין בתת-סל זה תוכניות שבית הספר מדווח עליהן.")
    elif not row.get("plans"):
        notes.append("מענה משרדי, אין צורך בדיווח." if office
                     else "אין בתת-סל זה תוכניות שבית הספר מדווח עליהן.")
    elif office:
        notes.append(f"עוד {int(round(row['plans_office_total'])):,} ₪ תוכננו בתת-סל זה במענים משרדיים "
                     "שבית הספר לא מדווח עליהם, ולכן אינם מוצגים.")
    if (row.get("plans_total") or 0) > (row.get("kvua") or 0) + 1:
        notes.append("בסל זה התקציב הקבוע והגמיש משותפים — מוצגות כל התוכניות של הסל.")
    if any(p.get("split") for p in row.get("plans") or []):
        notes.append("* מענה שחלקו בסל אחר — הדיווח נזקף קודם לתקציב הקבוע של המענה, עד גובה התכנון שלו.")
    return notes


def _kvua_plan_totals(plans: list) -> tuple:
    """(planned, reported or None, difference or None, pct or None) of a row's plans."""
    has_div = any(p.get("divuach") is not None for p in plans)
    tot_t = sum(p.get("tikhnun") or 0 for p in plans)
    if not has_div:
        return tot_t, None, None, None
    tot_d = sum(p.get("divuach") or 0 for p in plans)
    return tot_t, tot_d, tot_t - tot_d, (tot_d / tot_t if tot_t > 0 else None)


def _write_kvua_plans(ws, kvua_rows: list, start_ri: int, stage_override: str | None = None):
    """The plans of each fixed-budget row (row["plans"], from backend/kvua_plans.py),
    under the main table. Checks saved before the drill-down have no "plans"."""
    if not any("plans" in r for r in kvua_rows):
        return
    ri = start_ri
    c = ws.cell(ri, 1, "פירוט התוכניות לפי תת-סל"); c.font = _NRM_BOLD; c.alignment = _ALIGN_R
    ri += 1
    for row in kvua_rows:
        if "plans" not in row:
            continue
        ri += 1
        c = ws.cell(ri, 1, _kvua_row_title(row, stage_override)); c.font = _NRM_BOLD; c.alignment = _ALIGN_R
        ri += 1
        if _kvua_is_welfare(row):
            ws.cell(ri, 1, _KVUA_WELFARE_NOTE).alignment = _ALIGN_R
            ri += 1
            continue
        plans = row.get("plans") or []
        office_plans = row.get("office_plans") or []
        if plans:
            if "office_plans" in row:
                c = ws.cell(ri, 1, _KVUA_REPORTED_TITLE); c.font = _NRM_BOLD; c.alignment = _ALIGN_R
                ri += 1
            for ci, h in enumerate(_KVUA_PLAN_HEADERS, 1):
                _hdr(ws, ri, ci, h)
            ri += 1
            for p in plans:
                ws.cell(ri, 1, p.get("rcode", "")).alignment = _ALIGN_R
                c = ws.cell(ri, 2, p.get("name", "") + (" *" if p.get("split") else ""))
                c.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
                ws.cell(ri, 3, p.get("mispnum", "")).alignment = _ALIGN_R
                for ci, key in ((4, "tikhnun"), (5, "divuach"), (6, "hefresh")):
                    v = p.get(key)
                    c = ws.cell(ri, ci, _fmt_num(v) if v is not None else "—")
                    c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
                    if key == "hefresh" and v is not None and v < 0:
                        c.font = _RED_FONT
                c = ws.cell(ri, 7, p.get("pct") if p.get("pct") is not None else "—")
                c.number_format = _PCT2_FMT; c.alignment = _ALIGN_R
                ri += 1
            tot_t, tot_d, tot_h, tot_pct = _kvua_plan_totals(plans)
            for ci in range(1, len(_KVUA_PLAN_HEADERS) + 1):
                ws.cell(ri, ci).fill = _GRAY_ROW
            c = ws.cell(ri, 1, 'סה"כ'); c.font = _NRM_BOLD; c.alignment = _ALIGN_R
            for ci, v in ((4, tot_t), (5, tot_d), (6, tot_h)):
                c = ws.cell(ri, ci, _fmt_num(v) if v is not None else "—")
                c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R; c.font = _NRM_BOLD
            c = ws.cell(ri, 7, tot_pct if tot_pct is not None else "—")
            c.number_format = _PCT2_FMT; c.alignment = _ALIGN_R; c.font = _NRM_BOLD
            ri += 1
        for note in _kvua_plan_notes(row):
            ws.cell(ri, 1, note).alignment = _ALIGN_R
            ri += 1
        if office_plans:
            if plans:
                ri += 2
            c = ws.cell(ri, 1, _KVUA_OFFICE_TITLE); c.font = _NRM_BOLD; c.alignment = _ALIGN_R
            ri += 1
            for ci, h in enumerate(_KVUA_OFFICE_HEADERS, 1):
                _hdr(ws, ri, ci, h)
            ri += 1
            for p in office_plans:
                c = ws.cell(ri, 1, p.get("name", ""))
                c.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
                ws.cell(ri, 2, p.get("mispnum", "")).alignment = _ALIGN_R
                c = ws.cell(ri, 3, _fmt_num(p.get("tikhnun") or 0))
                c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
                ri += 1
            for ci in range(1, len(_KVUA_OFFICE_HEADERS) + 1):
                ws.cell(ri, ci).fill = _GRAY_ROW
            c = ws.cell(ri, 1, 'סה"כ'); c.font = _NRM_BOLD; c.alignment = _ALIGN_R
            c = ws.cell(ri, 3, _fmt_num(sum(p.get("tikhnun") or 0 for p in office_plans)))
            c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R; c.font = _NRM_BOLD
            ri += 1


def _write_partial(ws, tikhnun: dict):
    partial_rows = tikhnun.get("partial_rows", [])
    headers = ["קוד דיווח", "שם מענה", "מספר מענה", "תכנון", "דיווח", "הפרש", "אחוז דיווח תוכנית"]
    widths  = [12, 38, 14, 14, 14, 14, 18]

    for ci, h in enumerate(headers, 1):
        _hdr(ws, 1, ci, h)
    for ci, w in enumerate(widths, 1):
        _col(ws, ci, w)

    for ri, row in enumerate(partial_rows, 2):
        ws.cell(ri, 1, row.get("rcode", "")).alignment = _ALIGN_R
        ws.cell(ri, 2, row.get("name", "")).alignment = _ALIGN_R
        ws.cell(ri, 3, row.get("mispnum", "")).alignment = _ALIGN_R
        c = ws.cell(ri, 4, _fmt_num(row.get("tikhnun"))); c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
        c = ws.cell(ri, 5, _fmt_num(row.get("divuach"))); c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
        h_val = row.get("hefresh", 0)
        c = ws.cell(ri, 6, _fmt_num(h_val)); c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
        if h_val < 0:
            c.font = _RED_FONT
        pct = row.get("pct", 0)
        c = ws.cell(ri, 7, pct); c.number_format = _PCT2_FMT; c.alignment = _ALIGN_R

    total_ri = len(partial_rows) + 2
    for ci in range(1, len(headers) + 1):
        ws.cell(total_ri, ci).fill = _GRAY_ROW
    ws.cell(total_ri, 1, 'סה"כ הפרש לטיפול').font = _NRM_BOLD
    ws.cell(total_ri, 1).alignment = _ALIGN_R
    total_h = tikhnun.get("sum_hefresh_partial", 0)
    c = ws.cell(total_ri, 6, _fmt_num(total_h))
    c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R; c.font = _NRM_BOLD


def _write_yozma(ws, tikhnun: dict, yozma_key: str):
    yozma = tikhnun.get(yozma_key, tikhnun.get("yozma_03", {}))

    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 18
    ws.column_dimensions["C"].width = 18
    ws.column_dimensions["D"].width = 18
    ws.column_dimensions["E"].width = 18
    ws.column_dimensions["F"].width = 22

    title = ws.cell(1, 1, _yozma_title("יוזמות וצרכים ייחודיים", yozma_key))
    title.font = Font(name="Arial", bold=True, size=12)
    title.alignment = _ALIGN_R

    ws.cell(3, 1, "תקציב מקסימלי לתכנון יוזמות").font = _NRM_BOLD
    ws.cell(3, 1).alignment = _ALIGN_R
    c = ws.cell(3, 2, _fmt_num(yozma.get("max")))
    c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R

    ws.cell(4, 1, "בתכנון").font = _NRM_BOLD
    ws.cell(4, 1).alignment = _ALIGN_R
    c = ws.cell(4, 2, _fmt_num(yozma.get("betikhnun")))
    c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R

    hefresh_val = yozma.get("hefresh", 0)
    ws.cell(5, 1, "הפרש").font = _NRM_BOLD
    ws.cell(5, 1).alignment = _ALIGN_R
    c = ws.cell(5, 2, _fmt_num(hefresh_val))
    c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
    if hefresh_val < 0:
        c.font = _RED_FONT

    # Row 6 (was blank): the screen's "תקציב גמיש פנוי" line.
    ws.cell(6, 1, "תקציב גמיש פנוי").font = _NRM_BOLD
    ws.cell(6, 1).alignment = _ALIGN_R
    c = ws.cell(6, 2, _fmt_num((tikhnun.get("overview") or {}).get("flexible_remaining")))
    c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R

    for ci, h in enumerate(["סעיף", "תקרה", "בתכנון", "משויך", "טרם שויך", "סכום זמין לתכנון בשקלול תקציב גמיש פנוי"], 1):
        _hdr(ws, 7, ci, h)

    detail = yozma.get("detail", [])
    for ri, item in enumerate(detail, 8):
        ws.cell(ri, 1, item.get("label", "")).alignment = _ALIGN_R
        c = ws.cell(ri, 2, _fmt_num(item.get("cap"))); c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
        betikhnun_val = item.get("betikhnun") or 0
        c = ws.cell(ri, 3, _fmt_num(betikhnun_val)); c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
        meshuyakh_val = item.get("meshuyakh") or 0
        c = ws.cell(ri, 4, _fmt_num(meshuyakh_val)); c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
        c = ws.cell(ri, 5, _fmt_num(betikhnun_val - meshuyakh_val)); c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
        h_val = item.get("hefresh", 0)
        c = ws.cell(ri, 6, _fmt_num(h_val)); c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
        if h_val < 0:
            c.font = _RED_FONT

    # ---- supplier breakdown section ----
    sup_data = _get_supplier_breakdown(tikhnun)
    if sup_data:
        ri = 8 + len(detail) + 1  # blank row after detail

        sec_title = ws.cell(ri, 1, "פירוט ספקים לפי יוזמה")
        sec_title.font = Font(name="Arial", bold=True, size=11)
        sec_title.alignment = _ALIGN_R
        ri += 1

        _hdr(ws, ri, 1, "יוזמה / שם ספק")
        _hdr(ws, ri, 2, "מספר ספק / מענה")
        _hdr(ws, ri, 3, "סכום")
        ri += 1

        for item in sup_data:
            # Initiative header row (gray background)
            for ci in range(1, 4):
                ws.cell(ri, ci).fill = _GRAY_ROW
            hdr_label = f"קוד {item['code']} — {item['initiative_name']}"
            lc = ws.cell(ri, 1, hdr_label)
            lc.font = _NRM_BOLD; lc.alignment = _ALIGN_R
            mc = ws.cell(ri, 2, f"מענה {item['plan_number']}")
            mc.font = _NRM_BOLD; mc.alignment = _ALIGN_R
            tc = ws.cell(ri, 3, _fmt_num(item["total"]))
            tc.number_format = _MONEY_FMT; tc.alignment = _ALIGN_R; tc.font = _NRM_BOLD
            ri += 1

            for sup in item["suppliers"]:
                ws.cell(ri, 1, sup["name"]).alignment = _ALIGN_R
                ws.cell(ri, 2, sup["number"]).alignment = _ALIGN_R
                c = ws.cell(ri, 3, sup["total"])
                c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
                ri += 1


def _write_nihul(ws, tikhnun: dict):
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 20
    ws.column_dimensions["C"].width = 18

    title = ws.cell(1, 1, "ניהול ותפעול - פירוט ספקים")
    title.font = Font(name="Arial", bold=True, size=12)
    title.alignment = _ALIGN_R

    sup_data = _get_nihul_breakdown(tikhnun)
    if not sup_data:
        ws.cell(3, 1, "אין נתוני ניהול ותפעול לבדיקה זו").alignment = _ALIGN_R
        return

    _hdr(ws, 3, 1, "שם ספק")
    _hdr(ws, 3, 2, "מספר ספק")
    _hdr(ws, 3, 3, "סכום")
    ri = 4

    for item in sup_data:
        # Initiative/code header row (gray)
        for ci in range(1, 4):
            ws.cell(ri, ci).fill = _GRAY_ROW
        hdr_label = f"קוד {item['code']} — {item['initiative_name']}"
        lc = ws.cell(ri, 1, hdr_label)
        lc.font = _NRM_BOLD; lc.alignment = _ALIGN_R
        tc = ws.cell(ri, 3, _fmt_num(item["total"]))
        tc.number_format = _MONEY_FMT; tc.alignment = _ALIGN_R; tc.font = _NRM_BOLD
        ri += 1

        for sup in item["suppliers"]:
            ws.cell(ri, 1, sup["name"]).alignment = _ALIGN_R
            ws.cell(ri, 2, sup["number"]).alignment = _ALIGN_R
            c = ws.cell(ri, 3, sup["total"])
            c.number_format = _MONEY_FMT; c.alignment = _ALIGN_R
            ri += 1


# ---------------------------------------------------------------------------
# PDF export
# ---------------------------------------------------------------------------

def build_tikhnun_section_story(tikhnun: dict, section: str, multiplier: str = "03", stage_override: str | None = None) -> list:
    """Return ReportLab flowables for a single tikhnun section (used by combined exporter).
    stage_override: DB-resolved "יסודי"/"חטיבת ביניים" label (see _resolve_stage_label);
    None keeps the raw tikhnun value, matching pre-existing behavior for any caller
    that doesn't pass it."""
    from bidi.algorithm import get_display
    from reportlab.lib import colors
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle
    from reportlab.lib.styles import ParagraphStyle
    from logic.pdf_exporter import _ensure_fonts, _FONT_NAME, _FONT_BOLD

    _ensure_fonts()
    font_name = _FONT_NAME
    font_bold = _FONT_BOLD

    def rtl(text):
        if not text: return ""
        s = str(text)
        return get_display(s) if any("֐" <= c <= "׿" for c in s) else s

    def fmt_money(v):
        if v is None: return ""
        try: return f"{int(round(float(v))):,}"
        except: return str(v)

    def fmt_pct(v):
        if v is None: return ""
        try: return f"{float(v)*100:.2f}%"
        except: return str(v)

    HDR_COLOR = colors.HexColor("#2D5FA0")
    GRAY = colors.HexColor("#E8EDF5")

    def _tbl_style(num_cols, num_rows, total_row=None):
        style = [
            ("FONTNAME", (0, 0), (-1, -1), font_name), ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("BACKGROUND", (0, 0), (-1, 0), HDR_COLOR), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), font_bold), ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F5F7FA")]),
            ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#CCCCCC")),
        ]
        if total_row is not None:
            style += [("BACKGROUND", (0, total_row), (-1, total_row), GRAY),
                      ("FONTNAME", (0, total_row), (-1, total_row), font_bold)]
        return TableStyle(style)

    style_title = ParagraphStyle("tkh_title", fontName=font_bold, fontSize=13, alignment=1)

    def _rev(data): return [list(reversed(row)) for row in data]

    story = []

    if section == "sikar":
        story.append(Paragraph(rtl(f"סקירה - {tikhnun.get('selected_budget_name') or 'גפן'}"), style_title))
        story.append(Spacer(1, 0.4*cm))
        ov = tikhnun.get("overview", {})
        has_doch = tikhnun.get("has_doch", False)
        data = [
            [rtl("שדה"), rtl("ערך")],
            [rtl("שם מוסד"), rtl(tikhnun.get("school_name", ""))],
            [rtl("סמל מוסד"), str(tikhnun.get("school_code", ""))],
            [rtl("שלב מוסד"), rtl(_resolve_stage_label(tikhnun.get("school_stage", ""), stage_override))],
        ]
        if tikhnun.get("selected_budget_name"):
            data.append([rtl("סוג תקציב"), rtl(tikhnun["selected_budget_name"])])
        data += [
            [rtl("תקציב גפן"), fmt_money(ov.get("budget"))],
            [rtl("סכום שתוכנן"), fmt_money(ov.get("planned"))],
            [rtl("אחוז תכנון"), fmt_pct((ov.get("planned") or 0) / ov["budget"] if ov.get("budget") else None)],
            [rtl("תקציב קבוע שנותר לתכנון"), fmt_money(ov.get("fixed_gap_abs"))],
            [rtl("תקציב גמיש שנותר לתכנון"), fmt_money(ov.get("flexible_remaining"))],
            [rtl("סכום חייב בדיווח"), fmt_money(ov.get("sum_chayav"))],
            [rtl("סכום שדווח"), fmt_money(ov.get("sum_divuach"))],
            [rtl("אחוז דיווח (כללי)"), fmt_pct(ov.get("pct_divuach"))],
        ]
        if has_doch and ov.get("pct_tanuz") is not None:
            data.append([rtl("אחוז דיווח למודל תמרוץ"), fmt_pct(ov.get("pct_tanuz"))])
        data = _rev(data)
        tbl = Table(data, colWidths=[7*cm, 9*cm])
        tbl.setStyle(_tbl_style(2, len(data)))
        story.append(tbl)
        for line in _unknown_codes_lines(tikhnun):
            story.append(Spacer(1, 0.3*cm))
            story.append(Paragraph(rtl(line), ParagraphStyle("tkh_unknown", fontName=font_bold, fontSize=9,
                                                             alignment=2, textColor=colors.HexColor("#b45309"))))

    elif section == "kvua":
        story.append(Paragraph(rtl("מימוש תקציב קבוע - גפן"), style_title))
        story.append(Spacer(1, 0.4*cm))
        kvua_rows = tikhnun.get("kvua_rows", [])
        has_multi = tikhnun.get("has_multiple_budget_types", False)
        if has_multi:
            headers = ["סוג תקציב", "שלב", "סל", "תת סל", "תקציב קבוע", "תוכנן", "הפרש"]
            col_widths = [3*cm, 2.5*cm, 3.5*cm, 3*cm, 2.5*cm, 2.5*cm, 2.5*cm]
        else:
            headers = ["שלב", "סל", "תת סל", "תקציב קבוע", "תוכנן", "הפרש"]
            col_widths = [2.5*cm, 4*cm, 3.5*cm, 2.8*cm, 2.8*cm, 2.8*cm]
        data = [[rtl(h) for h in headers]]
        for row in kvua_rows:
            r = []
            if has_multi: r.append(rtl(row.get("budget_type", "")))
            r += [rtl(_resolve_stage_label(row.get("stage", ""), stage_override)), rtl(row.get("sal", "")), rtl(row.get("tatsub", "")),
                  fmt_money(row.get("kvua")), fmt_money(row.get("tikhnun")), fmt_money(row.get("hefresh"))]
            data.append(r)
        total_h = sum(r.get("hefresh", 0) for r in kvua_rows)
        totals = [""] * (len(headers) - 3) + [rtl('סה"כ'), "",
                  fmt_money(sum(r.get("kvua", 0) for r in kvua_rows)),
                  fmt_money(sum(r.get("tikhnun", 0) for r in kvua_rows)), fmt_money(total_h)]
        data.append(totals)
        data = _rev(data)
        tbl = Table(data, colWidths=list(reversed(col_widths)))
        tbl.setStyle(_tbl_style(len(headers), len(data), total_row=len(data)-1))
        story.append(tbl)

        # The plans of each row (row["plans"]); checks saved before it have none.
        if any("plans" in r for r in kvua_rows):
            style_sub = ParagraphStyle("tkh_kvua_sub", fontName=font_bold, fontSize=10, alignment=2)
            style_note = ParagraphStyle("tkh_kvua_note", fontName=font_name, fontSize=8, alignment=2,
                                        textColor=colors.HexColor("#64748b"))
            style_note_bold = ParagraphStyle("tkh_kvua_note_b", fontName=font_bold, fontSize=9, alignment=2)
            story.append(Spacer(1, 0.6*cm))
            story.append(Paragraph(rtl("פירוט התוכניות לפי תת-סל"), style_title))
            plan_widths = [1.5*cm, 6*cm, 2*cm, 2.2*cm, 2.2*cm, 2.2*cm, 1.8*cm]
            name_width = plan_widths[1] - 12
            dash = lambda v, f: f(v) if v is not None else "—"
            for row in kvua_rows:
                if "plans" not in row:
                    continue
                story.append(Spacer(1, 0.4*cm))
                story.append(Paragraph(rtl(_kvua_row_title(row, stage_override)), style_sub))
                story.append(Spacer(1, 0.15*cm))
                if _kvua_is_welfare(row):
                    story.append(Paragraph(rtl(_KVUA_WELFARE_NOTE), style_note))
                    continue
                plans = row.get("plans") or []
                office_plans = row.get("office_plans") or []
                if plans:
                    if "office_plans" in row:
                        story.append(Paragraph(rtl(_KVUA_REPORTED_TITLE), style_note_bold))
                        story.append(Spacer(1, 0.1*cm))
                    pdata = [[rtl(h) for h in _KVUA_PLAN_HEADERS]]
                    for p in plans:
                        name = p.get("name", "") + (" *" if p.get("split") else "")
                        name_lines = _wrap_lines(name, name_width, font_name, 8)
                        pdata.append([rtl(p.get("rcode", "")), "\n".join(rtl(line) for line in name_lines),
                                      rtl(p.get("mispnum", "")), fmt_money(p.get("tikhnun")),
                                      dash(p.get("divuach"), fmt_money), dash(p.get("hefresh"), fmt_money),
                                      dash(p.get("pct"), fmt_pct)])
                    tot_t, tot_d, tot_h, tot_pct = _kvua_plan_totals(plans)
                    pdata.append([rtl('סה"כ'), "", "", fmt_money(tot_t), dash(tot_d, fmt_money),
                                  dash(tot_h, fmt_money), dash(tot_pct, fmt_pct)])
                    pdata = _rev(pdata)
                    ptbl = Table(pdata, colWidths=list(reversed(plan_widths)))
                    ptbl.setStyle(_tbl_style(len(_KVUA_PLAN_HEADERS), len(pdata), total_row=len(pdata)-1))
                    story.append(ptbl)
                for note in _kvua_plan_notes(row):
                    story.append(Spacer(1, 0.1*cm))
                    story.append(Paragraph(rtl(note), style_note))
                if office_plans:
                    story.append(Spacer(1, 0.6*cm if plans else 0.1*cm))
                    story.append(Paragraph(rtl(_KVUA_OFFICE_TITLE), style_note_bold))
                    story.append(Spacer(1, 0.1*cm))
                    owidths = [plan_widths[1] + plan_widths[0], plan_widths[2], plan_widths[3]]
                    odata = [[rtl(h) for h in _KVUA_OFFICE_HEADERS]]
                    for p in office_plans:
                        name_lines = _wrap_lines(p.get("name", ""), owidths[0] - 12, font_name, 8)
                        odata.append(["\n".join(rtl(line) for line in name_lines),
                                      rtl(p.get("mispnum", "")), fmt_money(p.get("tikhnun"))])
                    odata.append([rtl('סה"כ'), "", fmt_money(sum(p.get("tikhnun") or 0 for p in office_plans))])
                    odata = _rev(odata)
                    otbl = Table(odata, colWidths=list(reversed(owidths)))
                    otbl.setStyle(_tbl_style(len(_KVUA_OFFICE_HEADERS), len(odata), total_row=len(odata)-1))
                    story.append(otbl)

    elif section == "partial":
        story.append(Paragraph(rtl("טרם דווח"), style_title))
        story.append(Spacer(1, 0.4*cm))
        partial_rows = tikhnun.get("partial_rows", [])
        if not partial_rows:
            story.append(Paragraph(rtl("כל התוכניות דווחו במלואן"),
                                   ParagraphStyle("tkh_hdr", fontName=font_bold, fontSize=9)))
        else:
            headers = ["קוד", "שם מענה", "מס' מענה", "תכנון", "דיווח", "הפרש", "אחוז"]
            col_widths = [1.5*cm, 6*cm, 2*cm, 2.2*cm, 2.2*cm, 2.2*cm, 1.8*cm]
            data = [[rtl(h) for h in headers]]
            # A long plan name used to run over the next columns — wrap it inside its own cell
            # (6 pt padding on each side, the table's font size).
            name_width = col_widths[1] - 12
            for row in partial_rows:
                name_lines = _wrap_lines(row.get("name", ""), name_width, font_name, 8)
                data.append([rtl(row.get("rcode", "")), "\n".join(rtl(line) for line in name_lines),
                              rtl(row.get("mispnum", "")), fmt_money(row.get("tikhnun")),
                              fmt_money(row.get("divuach")), fmt_money(row.get("hefresh")),
                              fmt_pct(row.get("pct"))])
            total_h = tikhnun.get("sum_hefresh_partial", 0)
            data.append([rtl('סה"כ הפרש'), "", "", "", "", fmt_money(total_h), ""])
            data = _rev(data)
            tbl = Table(data, colWidths=list(reversed(col_widths)))
            tbl.setStyle(_tbl_style(len(headers), len(data), total_row=len(data)-1))
            story.append(tbl)

    elif section == "yozma":
        story.append(Paragraph(rtl(_yozma_title("יוזמות וצרכים - פירוט", multiplier)), style_title))
        story.append(Spacer(1, 0.4*cm))
        yozma_key = "yozma_04" if multiplier == "04" else "yozma_03"
        yozma = tikhnun.get(yozma_key, tikhnun.get("yozma_03", {}))
        summary_data = [
            [rtl("תקציב מקסימלי"), fmt_money(yozma.get("max"))],
            [rtl("בתכנון"), fmt_money(yozma.get("betikhnun"))],
            [rtl("הפרש"), fmt_money(yozma.get("hefresh"))],
            [rtl("תקציב גמיש פנוי"), fmt_money((tikhnun.get("overview") or {}).get("flexible_remaining"))],
        ]
        tbl = Table(_rev(summary_data), colWidths=[7*cm, 9*cm])
        tbl.setStyle(_tbl_style(2, 4))
        story.append(tbl)
        story.append(Spacer(1, 0.4*cm))
        # The last header wraps like the partial table's names (it is long, as on the screen).
        headers = ["סעיף", "תקרה", "בתכנון", "משויך", "טרם שויך", "סכום זמין לתכנון בשקלול תקציב גמיש פנוי"]
        col_widths = [4*cm, 2.8*cm, 2.8*cm, 2.8*cm, 2.8*cm, 3.6*cm]
        data = [["\n".join(rtl(line) for line in _wrap_lines(h, w - 12, font_bold, 8))
                 for h, w in zip(headers, col_widths)]]
        for item in yozma.get("detail", []):
            betikhnun_val = item.get("betikhnun") or 0
            meshuyakh_val = item.get("meshuyakh") or 0
            data.append([rtl(item.get("label", "")), fmt_money(item.get("cap")),
                         fmt_money(betikhnun_val), fmt_money(meshuyakh_val),
                         fmt_money(betikhnun_val - meshuyakh_val), fmt_money(item.get("hefresh"))])
        tbl2 = Table(_rev(data), colWidths=list(reversed(col_widths)))
        tbl2.setStyle(_tbl_style(len(headers), len(data)))
        story.append(tbl2)

        # ---- supplier breakdown ----
        sup_data = _get_supplier_breakdown(tikhnun)
        if sup_data:
            from reportlab.lib.units import cm as _cm
            story.append(Spacer(1, 0.5*_cm))
            style_sec = ParagraphStyle("tkh_sup_sec", fontName=font_bold, fontSize=11, alignment=1)
            story.append(Paragraph(rtl("פירוט ספקים לפי יוזמה"), style_sec))
            story.append(Spacer(1, 0.3*_cm))

            # One continuous table: initiative header row + supplier rows per plan entry
            # Columns (RTL visual order): initiative/name | plan/number | amount
            sup_headers = [rtl("יוזמה / שם ספק"), rtl("מספר ספק / מענה"), rtl("סכום")]
            sup_table_data = [sup_headers]
            subhdr_rows = []

            for item in sup_data:
                subhdr_rows.append(len(sup_table_data))
                hdr_label = f"קוד {item['code']} — {item['initiative_name']}"
                sup_table_data.append([
                    rtl(hdr_label),
                    rtl(f"מענה {item['plan_number']}"),
                    fmt_money(item["total"]),
                ])
                for sup in item["suppliers"]:
                    sup_table_data.append([
                        rtl(sup["name"]),
                        rtl(sup["number"]),
                        fmt_money(sup["total"]),
                    ])

            sup_col_widths = [9*_cm, 4*_cm, 4*_cm]
            sup_tbl = Table(_rev(sup_table_data), colWidths=list(reversed(sup_col_widths)))

            base_sup_style = [
                ("FONTNAME",   (0, 0), (-1, -1), font_name),
                ("FONTSIZE",   (0, 0), (-1, -1), 8),
                ("BACKGROUND", (0, 0), (-1, 0),  HDR_COLOR),
                ("TEXTCOLOR",  (0, 0), (-1, 0),  colors.white),
                ("FONTNAME",   (0, 0), (-1, 0),  font_bold),
                ("ALIGN",      (0, 0), (-1, -1), "RIGHT"),
                ("VALIGN",     (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F5F7FA")]),
                ("GRID",       (0, 0), (-1, -1), 0.3, colors.HexColor("#CCCCCC")),
            ]
            for r in subhdr_rows:
                base_sup_style += [
                    ("BACKGROUND", (0, r), (-1, r), GRAY),
                    ("FONTNAME",   (0, r), (-1, r), font_bold),
                    ("TEXTCOLOR",  (0, r), (-1, r), colors.HexColor("#0f172a")),
                ]
            sup_tbl.setStyle(TableStyle(base_sup_style))
            story.append(sup_tbl)

    elif section == "nihul":
        story.append(Paragraph(rtl("ניהול ותפעול - פירוט ספקים"), style_title))
        story.append(Spacer(1, 0.4*cm))

        sup_data = _get_nihul_breakdown(tikhnun)
        if not sup_data:
            style_msg = ParagraphStyle("tkh_nihul_empty", fontName=font_name, fontSize=10, alignment=1)
            story.append(Paragraph(rtl("אין נתוני ניהול ותפעול לבדיקה זו"), style_msg))
        else:
            sup_headers = [rtl("שם ספק"), rtl("מספר ספק"), rtl("סכום")]
            sup_table_data = [sup_headers]
            subhdr_rows = []

            for item in sup_data:
                subhdr_rows.append(len(sup_table_data))
                hdr_label = f"קוד {item['code']} — {item['initiative_name']}"
                sup_table_data.append([rtl(hdr_label), "", fmt_money(item["total"])])
                for sup in item["suppliers"]:
                    sup_table_data.append([rtl(sup["name"]), rtl(sup["number"]), fmt_money(sup["total"])])

            sup_col_widths = [9*cm, 4*cm, 4*cm]
            sup_tbl = Table(_rev(sup_table_data), colWidths=list(reversed(sup_col_widths)))
            base_nihul_style = [
                ("FONTNAME",   (0, 0), (-1, -1), font_name),
                ("FONTSIZE",   (0, 0), (-1, -1), 8),
                ("BACKGROUND", (0, 0), (-1, 0),  HDR_COLOR),
                ("TEXTCOLOR",  (0, 0), (-1, 0),  colors.white),
                ("FONTNAME",   (0, 0), (-1, 0),  font_bold),
                ("ALIGN",      (0, 0), (-1, -1), "RIGHT"),
                ("VALIGN",     (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F5F7FA")]),
                ("GRID",       (0, 0), (-1, -1), 0.3, colors.HexColor("#CCCCCC")),
            ]
            for r in subhdr_rows:
                base_nihul_style += [
                    ("BACKGROUND", (0, r), (-1, r), GRAY),
                    ("FONTNAME",   (0, r), (-1, r), font_bold),
                    ("TEXTCOLOR",  (0, r), (-1, r), colors.HexColor("#0f172a")),
                ]
            sup_tbl.setStyle(TableStyle(base_nihul_style))
            story.append(sup_tbl)

    return story


def export_tikhnun_pdf(tikhnun: dict, section: str, multiplier: str = "03", stage_override: str | None = None) -> bytes:
    """Export a single tikhnun section to PDF bytes using ReportLab.
    stage_override: DB-resolved "יסודי"/"חטיבת ביניים" label (see _resolve_stage_label);
    None keeps the raw tikhnun value, matching pre-existing behavior for any caller
    that doesn't pass it."""
    from io import BytesIO
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.platypus import SimpleDocTemplate, PageBreak
    from logic.pdf_exporter import _ensure_fonts, build_school_info_story

    _ensure_fonts()
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=1.5*cm, leftMargin=1.5*cm,
                            topMargin=2*cm, bottomMargin=2*cm)

    story = []
    # Always prepend school info for non-sikar sections (sikar IS the school info)
    if section != "sikar":
        story.extend(build_school_info_story(tikhnun, stage_override))
        story.append(PageBreak() if section in ("kvua", "partial", "yozma", "nihul") else __import__("reportlab.platypus", fromlist=["Spacer"]).Spacer(1, 0.3*__import__("reportlab.lib.units", fromlist=["cm"]).cm))

    story.extend(build_tikhnun_section_story(tikhnun, section, multiplier, stage_override))
    doc.build(story)
    return buf.getvalue()


# Keep the old PDF helpers block for backward-compat (not used anymore but harmless)
def _legacy_pdf_setup():
    """Kept for reference only — logic moved to build_tikhnun_section_story."""
    pass


def _tbl_style_compat(num_cols, num_rows, total_row=None):
    """Shim for internal callers — unused."""
    pass

    def _rev(data):
        """Reverse column order of every row so RTL columns appear correctly in LTR PDF."""
        return [list(reversed(row)) for row in data]

    story = []

    if section == "sikar":
        story.append(Paragraph(rtl("סקירה - גפן"), style_title))
        story.append(Spacer(1, 0.4*cm))
        ov = tikhnun.get("overview", {})
        has_doch = tikhnun.get("has_doch", False)
        data = [
            [rtl("שדה"), rtl("ערך")],
            [rtl("שם מוסד"), rtl(tikhnun.get("school_name", ""))],
            [rtl("סמל מוסד"), str(tikhnun.get("school_code", ""))],
            [rtl("שלב מוסד"), rtl(tikhnun.get("school_stage", ""))],
            [rtl("תקציב גפן"), fmt_money(ov.get("budget"))],
            [rtl("סכום שתוכנן"), fmt_money(ov.get("planned"))],
            [rtl("תקציב קבוע שנותר"), fmt_money(ov.get("fixed_gap_abs"))],
            [rtl("תקציב גמיש שנותר"), fmt_money(ov.get("flexible_remaining"))],
            [rtl("סכום חייב בדיווח"), fmt_money(ov.get("sum_chayav"))],
            [rtl("סכום שדווח"), fmt_money(ov.get("sum_divuach"))],
            [rtl("אחוז דיווח (כללי)"), fmt_pct(ov.get("pct_divuach"))],
        ]
        if has_doch and ov.get("pct_tanuz") is not None:
            data.append([rtl("אחוז דיווח למודל תמרוץ"), fmt_pct(ov.get("pct_tanuz"))])
        data = _rev(data)  # label col rightmost in RTL
        tbl = Table(data, colWidths=[7*cm, 9*cm])
        tbl.setStyle(_tbl_style(2, len(data)))
        story.append(tbl)

    elif section == "kvua":
        story.append(Paragraph(rtl("מימוש תקציב קבוע - גפן"), style_title))
        story.append(Spacer(1, 0.4*cm))
        kvua_rows = tikhnun.get("kvua_rows", [])
        has_multi = tikhnun.get("has_multiple_budget_types", False)
        if has_multi:
            headers = ["סוג תקציב", "שלב", "סל", "תת סל", "תקציב קבוע", "תוכנן", "הפרש"]
            col_widths = [3*cm, 2.5*cm, 3.5*cm, 3*cm, 2.5*cm, 2.5*cm, 2.5*cm]
        else:
            headers = ["שלב", "סל", "תת סל", "תקציב קבוע", "תוכנן", "הפרש"]
            col_widths = [2.5*cm, 4*cm, 3.5*cm, 2.8*cm, 2.8*cm, 2.8*cm]
        data = [[rtl(h) for h in headers]]
        for row in kvua_rows:
            r = []
            if has_multi:
                r.append(rtl(row.get("budget_type", "")))
            r += [rtl(row.get("stage", "")), rtl(row.get("sal", "")), rtl(row.get("tatsub", "")),
                  fmt_money(row.get("kvua")), fmt_money(row.get("tikhnun")), fmt_money(row.get("hefresh"))]
            data.append(r)
        total_h = sum(r.get("hefresh", 0) for r in kvua_rows)
        totals = [""] * (len(headers) - 3) + [rtl('סה"כ'), "", fmt_money(sum(r.get("kvua", 0) for r in kvua_rows)),
                  fmt_money(sum(r.get("tikhnun", 0) for r in kvua_rows)), fmt_money(total_h)]
        data.append(totals)
        data = _rev(data)
        col_widths = list(reversed(col_widths))
        tbl = Table(data, colWidths=col_widths)
        tbl.setStyle(_tbl_style(len(headers), len(data), total_row=len(data)-1))
        story.append(tbl)

    elif section == "partial":
        story.append(Paragraph(rtl("טרם דווח"), style_title))
        story.append(Spacer(1, 0.4*cm))
        partial_rows = tikhnun.get("partial_rows", [])
        if not partial_rows:
            story.append(Paragraph(rtl("כל התוכניות דווחו במלואן"), style_hdr))
        else:
            headers = ["קוד", "שם מענה", "מס' מענה", "תכנון", "דיווח", "הפרש", "אחוז"]
            col_widths = [1.5*cm, 6*cm, 2*cm, 2.2*cm, 2.2*cm, 2.2*cm, 1.8*cm]
            data = [[rtl(h) for h in headers]]
            for row in partial_rows:
                data.append([
                    rtl(row.get("rcode", "")),
                    rtl(row.get("name", "")),
                    rtl(row.get("mispnum", "")),
                    fmt_money(row.get("tikhnun")),
                    fmt_money(row.get("divuach")),
                    fmt_money(row.get("hefresh")),
                    fmt_pct(row.get("pct")),
                ])
            total_h = tikhnun.get("sum_hefresh_partial", 0)
            data.append([rtl('סה"כ הפרש'), "", "", "", "", fmt_money(total_h), ""])
            data = _rev(data)
            col_widths = list(reversed(col_widths))
            tbl = Table(data, colWidths=col_widths)
            tbl.setStyle(_tbl_style(len(headers), len(data), total_row=len(data)-1))
            story.append(tbl)

    elif section == "yozma":
        story.append(Paragraph(rtl("יוזמות וצרכים - פירוט"), style_title))
        story.append(Spacer(1, 0.4*cm))
        yozma_key = "yozma_04" if multiplier == "04" else "yozma_03"
        yozma = tikhnun.get(yozma_key, tikhnun.get("yozma_03", {}))
        summary_data = [
            [rtl("תקציב מקסימלי"), fmt_money(yozma.get("max"))],
            [rtl("בתכנון"), fmt_money(yozma.get("betikhnun"))],
            [rtl("הפרש"), fmt_money(yozma.get("hefresh"))],
        ]
        summary_data = _rev(summary_data)
        tbl = Table(summary_data, colWidths=[7*cm, 9*cm])
        tbl.setStyle(_tbl_style(2, 3))
        story.append(tbl)
        story.append(Spacer(1, 0.4*cm))
        headers = ["סעיף", "תקרה", "בתכנון", "הפרש שניתן לתכנון"]
        col_widths = [5*cm, 4*cm, 4*cm, 5*cm]
        data = [[rtl(h) for h in headers]]
        for item in yozma.get("detail", []):
            data.append([rtl(item.get("label", "")),
                         fmt_money(item.get("cap")),
                         fmt_money(item.get("betikhnun")),
                         fmt_money(item.get("hefresh"))])
        data = _rev(data)
        col_widths = list(reversed(col_widths))
        tbl2 = Table(data, colWidths=col_widths)
        tbl2.setStyle(_tbl_style(4, len(data)))
        story.append(tbl2)

    doc.build(story)
    return buf.getvalue()
