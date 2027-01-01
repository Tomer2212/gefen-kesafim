import contextvars
import hashlib
import io
import json
import logging
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait as futures_wait, FIRST_COMPLETED
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

import httpx
from rich_html import sanitize_rich_html
from bidi.algorithm import get_display
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, UploadFile, File, Form
from fastapi.responses import Response
from openpyxl import load_workbook, Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, field_validator
from reportlab.lib import colors as rl_colors
from reportlab.lib.pagesizes import A4, landscape as rl_landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

import graph_client
import invite_emails
from academic_years import (
    ACADEMIC_YEARS,
    DEFAULT_ACADEMIC_YEAR,
    GOAL_TEMPLATE_BASE_YEAR,
    INHERITED_YEAR_ADMIN_FIELDS,
    get_academic_year_date_range,
    get_academic_year_for_date,
    get_previous_academic_year,
    has_academic_year_ended,
    latest_ended_academic_year,
    merge_inherited_year_admin,
    resolve_inherited_year_admin,
    resolve_requested_upload_years,
)
from auth import get_current_user, invalidate_profile_cache
from email_resend import send_resend_email
from email_tracking import add_open_pixel
from meeting_labels import (
    CANONICAL_LABELS,
    MEETING_SERVICE_TYPE_LABELS,
    MEETING_SERVICE_TYPE_VALUES,
    MEETING_STATUS_LABELS,
    MEETING_STATUS_VALUES,
    MEETING_TYPE_VALUES,
    NORMALIZERS,
    calendar_status_label,
    is_cancelled_like,
    normalize_meeting_service_type,
    normalize_meeting_status,
    normalize_meeting_type,
    resolve_participant_role_token,
)
from meeting_upload_logic import build_upload_checklist, email_lines, get_or_create_upload_token, recipient_division_scope
import admin_access
import advisor_pending
import advisor_pending_alerts
import attendance_reminders
import booking_lock
import booking_requests
import call_conversations
import meeting_participants
import meeting_plan
import client_entities
import contact_change_meetings
import meeting_activity
import meeting_call_questions
import meeting_end_prompts
import meeting_overlaps
import offline_work_split
import shared_meetings
import overdue_status_alerts
import school_activity
import support_mode
import school_directory
import directory_missing
import school_profile_fields
import gefen_accounts
import slot_policy
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

# ---------------------------------------------------------------------------
# Schools list PDF export helpers
# ---------------------------------------------------------------------------

_EXPORT_FONTS_DIR = Path(__file__).parent.parent / "logic" / "fonts"
_EXPORT_FONT = "SchExportHeb"
_EXPORT_FONT_BOLD = "SchExportHebBold"
_EXPORT_FONTS_OK = False


def _ensure_export_fonts() -> tuple[str, str]:
    global _EXPORT_FONTS_OK, _EXPORT_FONT, _EXPORT_FONT_BOLD
    if _EXPORT_FONTS_OK:
        return _EXPORT_FONT, _EXPORT_FONT_BOLD
    try:
        pdfmetrics.registerFont(TTFont(_EXPORT_FONT, str(_EXPORT_FONTS_DIR / "NotoSansHebrew-Regular.ttf")))
        pdfmetrics.registerFont(TTFont(_EXPORT_FONT_BOLD, str(_EXPORT_FONTS_DIR / "NotoSansHebrew-Bold.ttf")))
    except Exception:
        _EXPORT_FONT = "Helvetica"
        _EXPORT_FONT_BOLD = "Helvetica-Bold"
    _EXPORT_FONTS_OK = True
    return _EXPORT_FONT, _EXPORT_FONT_BOLD


def _he(text: str) -> str:
    s = str(text) if text else ""
    if any("א" <= c <= "ת" for c in s):
        return get_display(s)
    return s


def _he_wrapped(text, font: str, size: float, max_w: float) -> str:
    """A cell's text broken into lines that fit max_w, each line reordered for display.

    Table string cells never wrap, so a long value ran over its neighbors. The lines are cut
    in logical order first — reordering the whole text and then cutting would list a Hebrew
    cell's lines bottom-up.
    """
    s = str(text) if text else ""
    if not s or pdfmetrics.stringWidth(s, font, size) <= max_w:
        return _he(s)
    lines: list[str] = []
    for part in s.split("\n"):
        line = ""
        for word in part.split():
            candidate = f"{line} {word}" if line else word
            if line and pdfmetrics.stringWidth(candidate, font, size) > max_w:
                lines.append(line)
                line = word
            else:
                line = candidate
        lines.append(line)
    return "\n".join(_he(line) for line in lines)


def _build_schools_pdf(title: str, headers: list[str], rows: list[list[str]]) -> bytes:
    font, font_bold = _ensure_export_fonts()
    buf = io.BytesIO()
    page_size = rl_landscape(A4) if len(headers) > 4 else A4
    doc = SimpleDocTemplate(
        buf, pagesize=page_size,
        rightMargin=1.5 * cm, leftMargin=1.5 * cm,
        topMargin=1.5 * cm, bottomMargin=1.5 * cm,
    )
    page_w = page_size[0] - 3 * cm
    col_w = page_w / max(len(headers), 1)
    text_w = col_w - 16  # LEFTPADDING + RIGHTPADDING below
    t_headers = [_he_wrapped(h, font_bold, 9, text_w) for h in reversed(headers)]
    t_rows = [[_he_wrapped(c, font, 9, text_w) for c in reversed(row)] for row in rows]
    tbl = Table([t_headers, *t_rows], colWidths=[col_w] * len(headers), repeatRows=1)
    tbl.setStyle(TableStyle([
        ("FONTNAME",       (0, 0), (-1, 0),  font_bold),
        ("FONTNAME",       (0, 1), (-1, -1), font),
        ("FONTSIZE",       (0, 0), (-1, -1), 9),
        ("BACKGROUND",     (0, 0), (-1, 0),  rl_colors.HexColor("#1e3a5f")),
        ("TEXTCOLOR",      (0, 0), (-1, 0),  rl_colors.white),
        ("ALIGN",          (0, 0), (-1, -1), "RIGHT"),
        ("VALIGN",         (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [rl_colors.white, rl_colors.HexColor("#f8fafc")]),
        ("GRID",           (0, 0), (-1, -1), 0.5, rl_colors.HexColor("#e2e8f0")),
        ("TOPPADDING",     (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING",  (0, 0), (-1, -1), 6),
        ("LEFTPADDING",    (0, 0), (-1, -1), 8),
        ("RIGHTPADDING",   (0, 0), (-1, -1), 8),
    ]))
    title_style = ParagraphStyle("sch_title", fontName=font_bold, fontSize=13, alignment=2)
    doc.build([Paragraph(_he(title), title_style), Spacer(1, 0.4 * cm), tbl])
    return buf.getvalue()

# ---------------------------------------------------------------------------

DIVISION_LABELS = {
    "tikkon": "חטיבה עליונה",
    "beinayim": "חטיבת ביניים",
    "yesodi": "יסודי",
    "combined": "חשבון משולב",
    "other": "אחר",
}

# Fixed goal definitions set by the Ministry of Education — identical for every school,
# every division ("all"), and evaluated separately per budget (תקציב) selected in the UI.
# "kind" is "planning"/"reporting" (shown in the עמידה-tracked "יעדים" table, with goal_type/goal_number
# stored per-school in school_goals) or "date" (shown read-only in "תאריכים חשובים", never saved/toggled).
# Order here is chronological (target_date ascending) — keep it that way.
GOAL_DEFINITIONS = [
    {"key": "training_days_scholarships_deadline",  "division": "all", "kind": "date",      "goal_number": None, "label": "מועד אחרון לבקשת ימי הדרכה, בקשות לתוכניות משרדיות, פעימה ראשונה לבקשת שעות בודדות והמרת שכל\"מ. כמו כן, מועד אחרון לתכנון מלגות למסעות לפולין", "target_date": "2025-06-30"},
    {"key": "menagim_activation_start",             "division": "all", "kind": "date",      "goal_number": None, "label": "תחילת הפעלה של מענים שנבחרו (כמו תוכן דיגיטלי, תוכנות ניהול והעסקת כוח אדם). בנוסף, ייפתח חלון נוסף להגשת בקשה להמרת שכל\"מ", "target_date": "2025-09-01"},
    {"key": "planning_40_sep",                      "division": "all", "kind": "planning",  "goal_number": 40, "label": "יעד תכנון: לפחות 40% מהתקציב.",                         "target_date": "2025-09-15", "date_overrides": {"תשפ\"ז": "2026-09-01"}},
    {"key": "bank_account_forms_nov",                "division": "all", "kind": "date",      "goal_number": None, "label": "מועד הגשת טפסים תקינים לפתיחת חשבון בנק בית ספרי (למוסדות חדשים), לצורך קבלת מקדמה ראשונה בחודש נובמבר", "target_date": "2025-09-15"},
    {"key": "digital_content_cancel_deadline",       "division": "all", "kind": "date",      "goal_number": None, "label": "מועד אחרון לביטול רכישת ספקי תוכן דיגיטלי ללא צורך בתשלום קנס או חיוב", "target_date": "2025-09-20"},
    {"key": "advance_payment_1_oct",                 "division": "all", "kind": "date",      "goal_number": None, "label": "פעימת תשלום מקדמה ראשונה (עד 40%), המותנית בהגשת 40% מהתכנון במועד שנקבע, ובכך שלבית הספר קיים חשבון בנק ורישיון בתוקף", "target_date": "2025-10-01"},
    {"key": "bank_account_forms_dec",                "division": "all", "kind": "date",      "goal_number": None, "label": "מועד הגשת טפסים תקינים לפתיחת חשבון בנק בית ספרי (למוסדות חדשים), לצורך קבלת מקדמה ראשונה בחודש דצמבר", "target_date": "2025-10-15"},
    {"key": "planning_70_oct",                      "division": "all", "kind": "planning",  "goal_number": 70, "label": "יעד תכנון: לפחות 70% מתקציב הגפ\"ן.",                    "target_date": "2025-10-31"},
    {"key": "pedagogical_committee_deadline",        "division": "all", "kind": "date",      "goal_number": None, "label": "המועד אחרון לקיום הוועדה המלווה הפדגוגית ומילוי פרטיה במערכת", "target_date": "2025-10-31"},
    {"key": "workplan_approval_supervision_deadline","division": "all", "kind": "date",      "goal_number": None, "label": "מועד אחרון לאישור תוכניות עבודה על ידי הפיקוח", "target_date": "2025-11-13"},
    {"key": "workplan_approval_authority_deadline",  "division": "all", "kind": "date",      "goal_number": None, "label": "מועד אחרון לאישור תוכניות עבודה על ידי הרשות או הבעלות", "target_date": "2025-11-25"},
    {"key": "workplan_changes_biweekly_start",       "division": "all", "kind": "date",      "goal_number": None, "label": "החל מחודש דצמבר, כל עדכון או שינוי בתוכנית העבודה \"יוקפץ\" אוטומטית לסבב אישורים (פיקוח ורשות) פעמיים בחודש – ב-1 וב-15 לחודש", "target_date": "2025-12-01"},
    {"key": "reporting_valid_10_dec",                "division": "all", "kind": "reporting", "goal_number": 10, "label": "יעד דיווח: ביצוע תקין של לפחות 10% מהתקציב",             "target_date": "2025-12-31"},
    {"key": "bank_account_final_deadline",           "division": "all", "kind": "date",      "goal_number": None, "label": "מועד אחרון מוחלט להסדרת חשבון בנק בית ספרי ורישיון. מוסד שלא יסדיר זאת עד לתאריך זה, לא יוכל להשתתף בתוכנית הגפ\"ן השנה", "target_date": "2025-12-31"},
    {"key": "selections_lock_deadline",              "division": "all", "kind": "date",      "goal_number": None, "label": "נעילת בחירות: לא ניתן יותר לשנות בחירות שנעשו לגבי מרבית המענים המשרדיים. כמו כן, מועד אחרון למחיקת ימי הדרכה שלא אוישו", "target_date": "2025-12-31"},
    {"key": "supplier_payments_deadline",            "division": "all", "kind": "date",      "goal_number": None, "label": "תשלומים לספקים: מועד אחרון לביטול רכישת פריט תוכן דיגיטלי (אחרת תחויבו ב-100% תשלום). כמו כן, חובה להעביר תשלום ראשון (או מלא, תלוי בתקציב) לתוכנות ניהול פדגוגי", "target_date": "2025-12-31"},
    {"key": "second_payment_eligibility_check",      "division": "all", "kind": "date",      "goal_number": None, "label": "זכאות לתשלום: בדיקת זכאות לפעימת התשלום השנייה (מותנה בתכנון של 70% והגשת דוח מהשנה הקודמת)", "target_date": "2025-12-31"},
    {"key": "planning_90_jan",                      "division": "all", "kind": "planning",  "goal_number": 90, "label": "יעד תכנון: 90% מהתקציב.",                               "target_date": "2026-01-31"},
    {"key": "reporting_valid_25_feb",                "division": "all", "kind": "reporting", "goal_number": 25, "label": "יעד דיווח: ביצוע תקין של לפחות 25% מהתקציב",             "target_date": "2026-02-28"},
    {"key": "scholarships_deadline_mar",             "division": "all", "kind": "date",      "goal_number": None, "label": "מועד אחרון להזנת מלגות בגפ\"ן",                          "target_date": "2026-03-31"},
    {"key": "third_payment_apr",                     "division": "all", "kind": "date",      "goal_number": None, "label": "קבלת פעימת תשלום שלישית (השלמה ל-100% מהתקציב), בכפוף לעמידה ביעדי התכנון והדיווח", "target_date": "2026-04-01"},
    {"key": "reporting_valid_70_may",                "division": "all", "kind": "reporting", "goal_number": 70, "label": "יעד דיווח: ביצוע תקין של לפחות 70% מהתקציב",             "target_date": "2026-05-31"},
    {"key": "work_plan_changes_deadline_jun",        "division": "all", "kind": "date",      "goal_number": None, "label": "מועד אחרון לשינויים בתוכנית העבודה",                     "target_date": "2026-07-10"},
    {"key": "feedback_deadline_jul",                 "division": "all", "kind": "date",      "goal_number": None, "label": "המועד האחרון להזנת משוב (פידבק) על תוכניות שצרכתם ממאגר התוכניות", "target_date": "2026-07-10"},
    {"key": "final_changes_approval_supervision",    "division": "all", "kind": "date",      "goal_number": None, "label": "מועד אחרון לאישור סופי של השינויים שהוטמעו על ידי הפיקוח. לאחר מכן, תוכנית העבודה ננעלת סופית לשינויים", "target_date": "2026-07-13"},
    {"key": "reporting_valid_85_jul",                "division": "all", "kind": "reporting", "goal_number": 85, "label": "יעד דיווח: ביצוע תקין של לפחות 85% מהתקציב",             "target_date": "2026-07-15"},
    {"key": "final_changes_approval_authority",      "division": "all", "kind": "date",      "goal_number": None, "label": "מועד אחרון לאישור סופי של השינויים שהוטמעו על ידי הרשות. לאחר מכן, תוכנית העבודה ננעלת סופית לשינויים", "target_date": "2026-07-25"},
    {"key": "receipts_deadline_aug",                 "division": "all", "kind": "date",      "goal_number": None, "label": "מועד אחרון להנפקת אסמכתאות עבור גפן תשפ\"ו",             "target_date": "2026-08-31"},
    {"key": "year_close_critical_deadline",          "division": "all", "kind": "date",      "goal_number": None, "label": "מועד סגירת שנה קריטי: מועד אחרון להעלאת כל החשבוניות, כרטסות הנהלת החשבונות והגשת דו\"ח ביצוע שנתי מאושר וחתום ע\"י המנהל. אי הגשת הדוח כראוי תוביל לקיזוזי תקציב", "target_date": "2026-11-15"},
    {"key": "final_ministry_reconciliation",         "division": "all", "kind": "date",      "goal_number": None, "label": "סיכום והתחשבנות סופית מטעם המשרד", "target_date": "2027-02-01"},
]


def _shift_goal_date(goal_def: dict, academic_year: str) -> str:
    """target_date/label above are written for GOAL_TEMPLATE_BASE_YEAR — shift the year forward
    (day/month unchanged) by however many academic years ahead `academic_year` is, unless an
    explicit one-off override exists for that academic year in `date_overrides`."""
    override = goal_def.get("date_overrides", {}).get(academic_year)
    if override:
        return override
    iso_date = goal_def["target_date"]
    offset = ACADEMIC_YEARS.index(academic_year) - ACADEMIC_YEARS.index(GOAL_TEMPLATE_BASE_YEAR)
    if offset == 0:
        return iso_date
    y, m, d = iso_date.split("-")
    return f"{int(y) + offset}-{m}-{d}"


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

_ONBOARDING_ORDER_METHODS = {"private", "authority", "district", "other"}  # FUNDING_METHOD_OPTIONS


class OnboardingIn(BaseModel):
    """"פרטי ליווי" chosen while a school is being added — a manual add (POST /schools/) or a
    directory copy joining the client list (POST /directory/client-list/{id}). The only place an
    advisor with can_add_school may set them (see _apply_onboarding)."""
    client_status: str | None = None
    service_type: str | None = None
    typed_advisors: dict[str, list[str]] | None = None  # {gefen|current|district: [profile id]}
    # Set once, while adding (decided 2026-12-25) — changing them later stays manager+.
    meeting_allocation_gefen: float | None = None
    meeting_allocation_current: float | None = None
    meeting_allocation_district: float | None = None
    meeting_duration_gefen: int | None = None
    meeting_duration_current: int | None = None
    meeting_duration_district: int | None = None
    # "אמצעי הזמנה" / "מחיר כולל מע\"מ" — also set while adding (an Excel import, decided 2026-12-27).
    order_method: list[str] | None = None
    order_method_other_text: str | None = None
    order_amount_gefen: float | None = None

    @field_validator("order_method")
    @classmethod
    def _check_order_method(cls, v):
        if v is None:
            return None
        if any(m not in _ONBOARDING_ORDER_METHODS for m in v):
            raise ValueError("אמצעי הזמנה לא תקין")
        return list(dict.fromkeys(v)) or None

    @field_validator("order_amount_gefen")
    @classmethod
    def _check_order_amount(cls, v):
        if v is not None and not 0 <= v <= 100_000_000:
            raise ValueError("מחיר לא תקין")
        return v

    @field_validator("meeting_allocation_gefen", "meeting_allocation_current", "meeting_allocation_district")
    @classmethod
    def _check_allocation(cls, v):
        if v is not None and not 0 <= v <= 1000:
            raise ValueError("הקצאת פגישות לא תקינה")
        return v

    @field_validator("meeting_duration_gefen", "meeting_duration_current", "meeting_duration_district")
    @classmethod
    def _check_duration(cls, v):
        if v is not None and not 1 <= v <= 24 * 60:
            raise ValueError("זמן לפגישה לא תקין")
        return v


class SchoolIn(BaseModel):
    name: str
    symbol: str | None = None
    city: str | None = None
    authority: str | None = None
    stage: str | None = None
    ministry_stage: str | None = None             # descriptive only (Ministry of Education wording) — never drives logic; `stage` does
    ministry_stage_other_text: str | None = None  # free text, only meaningful when ministry_stage = 'אחר'
    finance_software: str | None = None
    finance_software_other_text: str | None = None
    principal_name: str | None = None
    principal_phone: str | None = None
    secretary_name: str | None = None
    secretary_phone: str | None = None
    finance_contact_name: str | None = None
    finance_contact_phone: str | None = None
    finance_contact_email: str | None = None
    principal_email: str | None = None
    secretary_email: str | None = None
    school_phone: str | None = None
    address: str | None = None
    district: str | None = None
    notes: str | None = None
    restrict_access_to: list[str] | None = None
    extra_contacts: list[dict] | None = None
    principal_day_off: list[str] | None = None
    secretary_day_off: list[str] | None = None
    finance_contact_day_off: list[str] | None = None
    meeting_coordinator: str | None = None  # deprecated — retained for backfill/rollback only, use meeting_coordinators
    meeting_coordinators: dict[str, str] | None = None
    gefen_files_responsible: dict[str, str] | None = None  # {slot: ref} — who gets the file-upload-request email, independent of meeting participants
    principal_chativa_name: str | None = None
    principal_chativa_phone: str | None = None
    principal_chativa_email: str | None = None
    principal_chativa_day_off: list[str] | None = None
    principal_same_person: bool | None = None
    secretary_chativa_name: str | None = None
    secretary_chativa_phone: str | None = None
    secretary_chativa_email: str | None = None
    secretary_chativa_day_off: list[str] | None = None
    secretary_same_person: bool | None = None
    finance_contact_chativa_name: str | None = None
    finance_contact_chativa_phone: str | None = None
    finance_contact_chativa_email: str | None = None
    finance_contact_chativa_day_off: list[str] | None = None
    finance_same_person: bool | None = None
    education_authority: str | None = None
    sector: str | None = None
    supervision: str | None = None
    grade_levels: list[str] | None = None
    study_days: list[str] | None = None
    student_count: int | None = None
    # Descriptive "פרטי מוסד" fields (school_profile_fields.py) — "אחר" carries free text.
    education_type: str | None = None
    education_type_other_text: str | None = None
    legal_status: str | None = None
    legal_status_other_text: str | None = None
    teaching_language: str | None = None
    teaching_language_other_text: str | None = None
    founded_year: int | None = None
    # יועץ מלווה "טרם הוגדר" — advisor types deliberately left without an advisor (advisor_pending.py).
    advisor_pending_types: list[str] | None = None
    # Not columns — handled by create_school only (excluded from every schools write, _NON_COLUMN_FIELDS).
    onboarding: OnboardingIn | None = None
    # Excel import: the org's directory copy of this symbol becomes the client (instead of a 409).
    use_directory_copy: bool | None = None
    # Excel import "השלם את שאר הפרטים מהמאגר": a field the row leaves empty takes the directory's value.
    fill_from_directory: bool | None = None

    @field_validator("education_type", "legal_status", "teaching_language", mode="before")
    @classmethod
    def _clean_profile_select(cls, v, info):
        return school_profile_fields.clean_select(info.field_name, v)

    @field_validator("founded_year", mode="before")
    @classmethod
    def _clean_founded_year(cls, v):
        return school_profile_fields.clean_founded_year(v)

    @field_validator("advisor_pending_types", mode="before")
    @classmethod
    def _clean_pending_types(cls, v):
        if v is None:
            return None
        try:
            return advisor_pending.clean_types(v)
        except ValueError:
            raise ValueError("סוג יועץ לא תקין")


class SchoolYearAdminDataIn(BaseModel):
    service_type: str | None = None
    client_status: str | None = None
    requested_price: float | None = None
    order_method: list[str] | None = None
    order_method_other_text: str | None = None
    order_amount_gefen: float | None = None
    hours_ordered: float | None = None
    rate: float | None = None
    payment_received: float | None = None
    payment_requests_sent: float | None = None
    contract_sent: bool | None = None
    contract_received: bool | None = None
    receipts_sent: float | None = None
    closure_parents_status: bool | None = None
    closure_authority_status: bool | None = None
    # closure_parents_notes / closure_authority_notes are intentionally NOT writable here —
    # they are a server-maintained summary of year_closure_notes (signed notes), rewritten by
    # _sync_closure_notes_summary. See the "year-closure-notes" endpoints.
    meeting_allocation_gefen: float | None = None
    meeting_allocation_current: float | None = None
    meeting_allocation_district: float | None = None
    meeting_duration_gefen: int | None = None
    meeting_duration_current: int | None = None
    meeting_duration_district: int | None = None
    # תוכנית פגישות — {type: {"MM": count}} (meeting_plan.py); cleaned before it is stored.
    meeting_plan: dict | None = None
    invoice_transaction_status: str | None = None
    payment_method: str | None = None
    invoice_numbers: list[str] | None = None
    deposit_dates: list[str] | None = None
    amount_paid: float | None = None

    @field_validator("meeting_plan", mode="before")
    @classmethod
    def _clean_meeting_plan(cls, v):
        return meeting_plan.normalize_plan(v)


class BulkYearAdminFieldItem(BaseModel):
    school_id: str
    value: Any = None


class BulkYearAdminDataIn(BaseModel):
    field: str
    academic_year: str
    items: list[BulkYearAdminFieldItem]


class BulkSchoolFieldItem(BaseModel):
    school_id: str
    value: Any = None


class BulkSchoolFieldIn(BaseModel):
    field: str
    items: list[BulkSchoolFieldItem]


class BulkAdvisorAssignIn(BaseModel):
    advisor_id: str
    school_ids: list[str]


class BulkAdvisorUnassignIn(BaseModel):
    advisor_id: str
    school_ids: list[str]


class GefenAccountIn(BaseModel):
    division_type: str
    custom_label: str | None = None
    finance_software: str | None = None
    tmura_model: bool | None = None


class GefenAccountSpec(BaseModel):
    id: str | None = None          # informational — accounts are matched by division_type
    covers: list[str]              # grade layers: yesodi / chativa / elyona
    finance_software: str | None = None
    tmura_model: bool | None = None


class GefenAccountsIn(BaseModel):
    accounts: list[GefenAccountSpec]
    # Removing an account (or changing its kind) needs a manager's explicit confirmation —
    # its checks of the year then show as a read-only archive tab.
    confirm_removal: bool = False


class GoalStatusIn(BaseModel):
    division_type: str
    budget_name: str
    goal_key: str
    academic_year: str
    met: bool | None = None


class GefenClosureIn(BaseModel):
    division_type: str
    budget_name: str
    academic_year: str
    status: bool | None = None
    # No `notes` — Gefen closure notes are signed entries in year_closure_notes.


class YearClosureNoteCreateIn(BaseModel):
    academic_year: str
    scope: str  # 'parents' | 'authority' | 'gefen'
    division_type: str | None = None
    budget_name: str | None = None
    content: str
    content_html: str | None = None


class YearClosureNoteEditIn(BaseModel):
    content: str
    content_html: str | None = None


class IncentiveModelIn(BaseModel):
    division_type: str
    budget_name: str
    academic_year: str
    met: bool


class ControlLetterIn(BaseModel):
    received_date: str | None = None
    days_to_answer: int | None = None
    status: str | None = None
    notes: str | None = None


class AdvisorAssignIn(BaseModel):
    advisor_id: str


class MeetingIn(BaseModel):
    meeting_date: str | None = None
    status: str | None = "scheduled"
    status_changed: bool | None = None  # PUT only: the user changed status — see _apply_auto_complete_block
    start_time: str | None = None
    end_time: str | None = None
    advisor_id: str | None = None      # legacy single-advisor field (kept for compat)
    advisor_ids: list[str] | None = None  # multi-advisor array
    participants: list[dict] | None = None
    meeting_type: str | None = None
    meeting_service_type: str | None = None
    actual_duration: str | None = None
    notes: str | None = None
    reminder_enabled: bool | None = False
    academic_year: str | None = None
    primary_contact_key: str | None = None  # which participant's phone to use in the Outlook event subject
    stage_scope: str | None = None  # six-year schools only: 'tichon' | 'chativa' | 'both'
    requested_upload_years: list[str] | None = None  # which academic year(s) the secretary is asked for files for


class MeetingStatusPatchIn(BaseModel):
    status: str | None = None
    notes: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    reminder_enabled: bool | None = None
    requested_upload_years: list[str] | None = None


class MeetingMoveYearIn(BaseModel):
    academic_year: str


class BlockedDateIn(BaseModel):
    start_date: str
    end_date: str
    reason: str
    scope_field: str | None = None   # one of BLOCKED_DATE_SCOPE_FIELDS, or None = applies to all schools
    scope_values: list[str] | None = None


class MeetingImportRowIn(BaseModel):
    row_index: int
    meeting_date: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    school_name: str | None = None
    school_symbol: str | None = None
    stage_scope: str | None = None
    advisor_name_or_email: str | None = None   # future mode
    advisor_name_text: str | None = None        # past mode free text
    meeting_type: str | None = None
    meeting_service_type: str | None = None
    participant_name: str | None = None
    participant_phone: str | None = None
    participant_email: str | None = None
    # Free-text role column (e.g. "מנהל", "מנהלנית", "מנהל, מנהלנית") — resolved against the
    # row's school's actual contacts (principal/secretary/finance/extra_contacts) in
    # _run_meeting_import_validation via meeting_labels.resolve_participant_role_token.
    # Independent of / additive with participant_name/phone/email above, not a replacement.
    participant_roles: str | None = None
    notes: str | None = None
    status: str | None = None
    # Alternative to end_time — exactly one of the two is populated per import batch (the
    # frontend's column-mapping step only exposes one method at a time). planned_duration_hours
    # is available in both modes; actual_duration_hours only makes sense for past documentation
    # (a future meeting hasn't happened yet, so it has no "actual" duration) and is only shown
    # by the frontend when mode == "past". Kept as raw text (not float) since it comes straight
    # from a spreadsheet cell — parsed defensively in _run_meeting_import_validation.
    planned_duration_hours: str | None = None
    actual_duration_hours: str | None = None
    # reminder_enabled is intentionally NOT importable from the file — a spreadsheet column
    # must never directly opt a school into reminder emails. commit_meeting_import instead
    # computes it the same way create_meeting/update_meeting do (_org_reminders_default_on +
    # _reminder_eligible), but scoped ONLY to role-matched participants (resolved_participants,
    # pulled from the school's own verified contact fields) — never to the free-text
    # participant_name/phone/email columns below, since an unverified typo there could silently
    # email a reminder to the wrong address with no one reviewing each imported row the way a
    # single manual creation naturally is.
    # resolution fields — set by the client on the /commit call only
    excluded: bool = False
    school_id: str | None = None
    resolved_advisor_id: str | None = None
    academic_year_override: str | None = None
    meeting_date_override: str | None = None
    resolved_start_time_override: str | None = None
    resolved_end_time_override: str | None = None
    accept_mode_mismatch: bool = False
    accept_conflict: bool = False
    accept_duplicate: bool = False
    # Per-row canonical value chosen in the "unrecognized value" mapping step for the three
    # free-text fields (status / meeting_type / meeting_service_type). One of the canonical
    # values, or the literal "__keep__" meaning "the user deliberately keeps the raw free text".
    status_override: str | None = None
    meeting_type_override: str | None = None
    meeting_service_type_override: str | None = None
    # token (trimmed, as split from participant_roles by comma) -> resolved role key
    # ("principal"/"secretary"/"finance"/"extra_{i}"/"__ignore__"), chosen in the "unrecognized
    # participant role" mapping step. Grouped per (school_id, token) on the frontend since
    # extra_contacts roles are school-specific — see MeetingImportProblemsModal.jsx.
    participant_role_overrides: dict[str, str] | None = None
    # Past mode with advisor_link_mode="link": the user chose to keep this row's "יועץ מבצע" as
    # free text (no matching user) in the problems screen — resolves advisor_unmatched_past.
    advisor_keep_text: bool = False


class MeetingImportValidateIn(BaseModel):
    mode: str  # "past" | "future"
    # Which duration field wins when both planned_duration_hours and actual_duration_hours are
    # present for the same row — the other is used only as a fallback when the preferred one is
    # empty for that specific row. Meaningless (ignored) when end_time is mapped directly.
    duration_priority: str | None = None  # "planned_first" | "actual_first"
    # Past mode only: "link" = match "יועץ מבצע" to an org user (exact email / unique full name),
    # unmatched values become advisor_unmatched_past problems; "text" (default — what tabs loaded
    # before this option send) = keep it as free text in advisor_name_text, as before.
    advisor_link_mode: str | None = None
    rows: list[MeetingImportRowIn]


class MeetingImportCommitIn(BaseModel):
    mode: str
    duration_priority: str | None = None
    advisor_link_mode: str | None = None
    rows: list[MeetingImportRowIn]
    # Optional shared id across chunked commit requests for one logical import (frontend splits
    # large files into several /commit calls to stay under the HTTP timeout). If omitted, a fresh
    # id is generated per request as before — backward compatible.
    import_batch_id: str | None = None


class MeetingImportHistoricalSchoolIn(BaseModel):
    symbol: str
    name: str | None = None


class MeetingImportHistoricalSchoolsIn(BaseModel):
    schools: list[MeetingImportHistoricalSchoolIn]


class DirectCoordinationParticipantIn(BaseModel):
    key: str
    name: str
    email: str | None = None
    role_label: str | None = None  # set for a "מתאם פגישות" participant (e.g. an extra contact's role)


class DirectCoordinationSegmentIn(BaseModel):
    start_date: str
    end_date: str


class DirectCoordinationRangeIn(BaseModel):
    date_segments: list[DirectCoordinationSegmentIn]  # 1-10 OR'd date ranges the school may pick a slot from
    meeting_service_type: str  # "gefen" | "current" | "gefen_current" | "district" | "takuma"
    duration_minutes: int      # 30..300, step 15
    advisor_ids: list[str] = []  # this specific meeting's performing advisor(s) — see send_direct_coordination_request
    coordinator_type: str | None = None  # gefen_current only: "gefen" | "current" — who gets the link when the two coordinators differ
    # "יומן יעיל" (slot_policy) — the shortest free window to keep in the advisors' calendars
    # (0 = no limit) and the start-time grid (30/60). Required by DirectCoordinationModal; None
    # keeps the link on the original earliest-slot behavior.
    min_free_window_minutes: int | None = None
    start_grid_minutes: int | None = None
    participants: list[DirectCoordinationParticipantIn]
    stage_scope: str | None = None  # six-year schools only, gefen/current ranges only: "tichon" | "chativa"
    meeting_type: str = "remote"  # "remote" | "physical" — where the meeting will take place
    allow_time_range_search: bool  # whether the school may re-search with a narrower time window on the public booking page (no default — the frontend forces an explicit answer)
    requested_upload_years: list[str] | None = None  # which academic year(s) the secretary is asked for files (null for a "current" range)


class DirectCoordinationIn(BaseModel):
    ranges: list[DirectCoordinationRangeIn]


class UserInviteIn(BaseModel):
    email: str
    full_name: str | None = None
    role: str = "advisor"
    control_domains: list[str] = []
    control_domain_levels: dict[str, str] = {}
    work_phone: str | None = None


class UserRoleIn(BaseModel):
    role: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require_manager(user: dict):
    if user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")


def _validate_work_phone(phone: str | None) -> str | None:
    if phone is None or phone == "":
        return phone
    if not re.fullmatch(r"05\d{8}", phone):
        raise HTTPException(status_code=400, detail="טלפון עבודה חייב להיות 10 ספרות המתחילות ב-05")
    return phone


def _require_owner(user: dict):
    if user["role"] != "owner":
        raise HTTPException(status_code=403, detail="פעולה זו מיועדת לבעלים בלבד")


def _create_notifications(db, notifications: list[dict], pref_key: str | None = None):
    """Insert notification rows, optionally filtering by per-recipient preferences. Non-fatal."""
    if not notifications:
        return
    try:
        if pref_key:
            ids = [n["recipient_id"] for n in notifications]
            prefs_rows = (db.table("profiles")
                          .select("id, notification_preferences")
                          .in_("id", ids).execute().data or [])
            prefs_map = {r["id"]: (r.get("notification_preferences") or {}) for r in prefs_rows}
            notifications = [n for n in notifications
                             if prefs_map.get(n["recipient_id"], {}).get(pref_key, True)]
        if notifications:
            db.table("notifications").insert(notifications).execute()
    except Exception as exc:
        logger.warning("_create_notifications failed (non-fatal): %s", exc)


class NotificationPreferencesIn(BaseModel):
    meeting_reminder: bool | None = None
    meeting_reminder_minutes: int | None = None
    notify_update_request_submitted: bool | None = None
    notify_update_request_reviewed: bool | None = None
    notify_update_request_result: bool | None = None
    notify_school_created: bool | None = None
    notify_school_deleted: bool | None = None
    notify_advisor_assignment: bool | None = None
    notify_role_changed: bool | None = None
    notify_mention: bool | None = None
    notify_closure_mention: bool | None = None
    notify_task_assigned: bool | None = None
    notify_call_contact_ambiguous: bool | None = None
    notify_voicenter_unknown_call: bool | None = None
    notify_voicenter_rep_unmapped: bool | None = None
    notify_round_capacity: bool | None = None  # round_capacity_daily: a round's advisors short of time
    notify_attendance_reminder: bool | None = None  # attendance_reminders: the daily "שעון נוכחות" popup
    show_error_popup: bool | None = None  # error_reports: the "ספר לנו מה קרה" window after an error (reports still go out)


# ---------------------------------------------------------------------------
# Schools
# ---------------------------------------------------------------------------

_MEETING_COORDINATOR_ROLE_LABEL = {
    "principal": "מנהל/ת",
    "principal_chativa": "מנהל/ת חט\"ב",
    "secretary": "מנהלנ/ית",
    "finance_contact": "אחראי/ת כספים",
}


def _resolve_meeting_coordinator(school: dict) -> dict | None:
    """Resolves school['meeting_coordinator'] (a reference, e.g. 'secretary' or 'extra:1')
    into the actual contact's current name/phone/email. Returns None if unset or the
    reference no longer points to an existing contact (e.g. that extra contact was removed) —
    never raises, so this stays non-fatal enrichment."""
    ref = school.get("meeting_coordinator")
    if not ref:
        return None
    if ref in _MEETING_COORDINATOR_ROLE_LABEL:
        name = school.get(f"{ref}_name")
        if not name:
            return None
        return {
            "role": ref,
            "role_label": _MEETING_COORDINATOR_ROLE_LABEL[ref],
            "name": name,
            "phone": school.get(f"{ref}_phone"),
            "email": school.get(f"{ref}_email"),
        }
    if ref.startswith("extra:"):
        try:
            idx = int(ref.split(":", 1)[1])
        except ValueError:
            return None
        extras = school.get("extra_contacts") or []
        if idx < 0 or idx >= len(extras):
            return None
        ec = extras[idx]
        if not ec.get("name"):
            return None
        return {
            "role": ref,
            "role_label": ec.get("role") or "איש קשר נוסף",
            "name": ec.get("name"),
            "phone": ec.get("phone"),
            "email": ec.get("email"),
        }
    return None


# ---------------------------------------------------------------------------
# Multi-slot meeting coordinators (replaces the single `meeting_coordinator`
# field above). A "slot" is a (service type, division) pair, e.g.
# "gefen_tichon" or "district". See CLAUDE.md plan for the full model.
# ---------------------------------------------------------------------------

_SLOT_LABELS = {
    "gefen": "גפן",
    "gefen_tichon": "גפן - תיכון",
    "gefen_beinayim": 'גפן - חט"ב',
    "current": "שוטף",
    "current_tichon": "שוטף - תיכון",
    "current_beinayim": 'שוטף - חט"ב',
    "district": "מחוז",
}

_COORDINATOR_REF_FIELDS = {
    "principal": ("principal_name", "principal_phone", "principal_email", "מנהל/ת"),
    "principal_chativa": ("principal_chativa_name", "principal_chativa_phone", "principal_chativa_email", 'מנהל/ת חט"ב'),
    "secretary": ("secretary_name", "secretary_phone", "secretary_email", "מנהלנ/ית"),
    "secretary_chativa": ("secretary_chativa_name", "secretary_chativa_phone", "secretary_chativa_email", 'מנהלנ/ית חט"ב'),
    "finance_contact": ("finance_contact_name", "finance_contact_phone", "finance_contact_email", "אחראי/ת כספים"),
    "finance_contact_chativa": ("finance_contact_chativa_name", "finance_contact_chativa_phone", "finance_contact_chativa_email", 'אחראי/ת כספים חט"ב'),
}


def _slots_for_school(school: dict, service_type: str | None) -> list[str]:
    """Decomposes a school's (service_type, stage) into the set of meeting-coordination
    slots that apply to it. `takuma` merges into `gefen`. `district` never splits by
    division. `gefen`/`current` split into _tichon/_beinayim only for six-year
    (stage == 'sheshshnati') schools."""
    base_types: list[str] = []
    if service_type in ("gefen", "gefen_current", "takuma"):
        base_types.append("gefen")
    if service_type in ("current", "gefen_current"):
        base_types.append("current")
    if service_type == "district":
        base_types.append("district")
    is_six_year = school.get("stage") == "sheshshnati"
    slots: list[str] = []
    for t in base_types:
        if t == "district" or not is_six_year:
            slots.append(t)
        else:
            slots.extend([f"{t}_tichon", f"{t}_beinayim"])
    return slots


# ---------------------------------------------------------------------------
# Adding a school — "פרטי ליווי" set as part of the add (manual or from the directory)
# ---------------------------------------------------------------------------

_ONBOARDING_CLIENT_STATUSES = {"active", "inactive", "in_progress", "former"}
_ONBOARDING_PLAN_FIELDS = (
    "meeting_allocation_gefen", "meeting_allocation_current", "meeting_allocation_district",
    "meeting_duration_gefen", "meeting_duration_current", "meeting_duration_district",
    "order_method", "order_method_other_text", "order_amount_gefen",
)
_ONBOARDING_SERVICE_TYPES = {"gefen", "current", "district", "gefen_current", "takuma", "other"}
MISSING_ADVISOR_MESSAGE = "יש לבחור לפחות יועץ מלווה אחד עבור כל סוג שירות פעיל (גפן/שוטף/מחוז), או לסמן \"טרם הוגדר\"."


def _clean_onboarding_advisors(db, user: dict, onboarding: OnboardingIn) -> dict[str, list[str]]:
    """Validates the onboarding values; returns the typed advisor lists (deduped, own org only)."""
    if onboarding.client_status and onboarding.client_status not in _ONBOARDING_CLIENT_STATUSES:
        raise HTTPException(status_code=400, detail="סטטוס לקוח לא תקין")
    if onboarding.service_type and onboarding.service_type not in _ONBOARDING_SERVICE_TYPES:
        raise HTTPException(status_code=400, detail="סוג שירות לא תקין")
    typed: dict[str, list[str]] = {}
    for t, ids in (onboarding.typed_advisors or {}).items():
        if t not in _TYPED_ADVISOR_TABLES:
            raise HTTPException(status_code=400, detail="סוג שירות לא תקין")
        typed[t] = list(dict.fromkeys(i for i in (ids or []) if i))
    all_ids = {i for ids in typed.values() for i in ids}
    if all_ids:
        found = db.table("profiles").select("id").eq("org_id", user["org_id"]).in_("id", list(all_ids)).execute().data or []
        if len(found) != len(all_ids):
            raise HTTPException(status_code=400, detail="יועץ מלווה שנבחר אינו משתמש בארגון")
    return typed


def _require_onboarding_complete(school: dict, service_type: str | None, client_status: str | None,
                                 advisors: dict[str, list[str]], check_slots: bool, pending=None) -> None:
    """The same mandatory fields as adding a school by hand: a meeting coordinator per slot, and
    an accompanying advisor per active service type when the client is active — or the type marked
    "טרם הוגדר" (`pending` = schools.advisor_pending_types)."""
    if check_slots:
        coordinators = school.get("meeting_coordinators") or {}
        missing = [s for s in _slots_for_school(school, service_type) if not coordinators.get(s)]
        if missing:
            raise HTTPException(status_code=400, detail={
                "code": "missing_coordinators",
                "message": f"יש לבחור אחראי/ת לתיאום פגישות עבור: {', '.join(_SLOT_LABELS.get(s, s) for s in missing)}.",
            })
    if advisor_pending.required_gaps(service_type, client_status, advisors, pending)["missing"]:
        raise HTTPException(status_code=400, detail={"code": "missing_advisor", "message": MISSING_ADVISOR_MESSAGE})


def _apply_onboarding(db, user: dict, school_id: str, onboarding: OnboardingIn, typed: dict[str, list[str]],
                      academic_year: str, source: str | None) -> None:
    """Writes the year's client_status/service_type/allocation/meeting length and the typed advisors
    (+ access rows), logging both to school_activity and notifying newly assigned advisors."""
    year_fields = {k: getattr(onboarding, k) for k in ("client_status", "service_type") if getattr(onboarding, k)}
    year_fields.update({k: getattr(onboarding, k) for k in _ONBOARDING_PLAN_FIELDS if getattr(onboarding, k) is not None})
    if "order_method_other_text" in year_fields and "other" not in (year_fields.get("order_method") or []):
        year_fields.pop("order_method_other_text")
    if year_fields.get("order_amount_gefen") is not None:
        year_fields["order_amount_gefen_updated_by"] = user["id"]
        year_fields["order_amount_gefen_updated_at"] = datetime.now(timezone.utc).isoformat()
    if year_fields:
        old = (
            db.table("school_year_admin_data")
            .select("school_id, " + ", ".join(school_activity.TRACKED_YEAR_FIELDS))
            .eq("school_id", school_id).eq("academic_year", academic_year).execute().data or []
        )
        before = dict(old[0]) if old else {"school_id": school_id}
        _fill_inherited_year_admin(db, [before], academic_year)
        db.table("school_year_admin_data").upsert({
            "school_id": school_id, "academic_year": academic_year, **year_fields,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }, on_conflict="school_id,academic_year").execute()
        school_activity.log_school_activity(
            db, school_id=school_id, org_id=user["org_id"], actor_id=user["id"], source=source,
            action="updated", before=before, after={**before, **year_fields},
            fields=tuple(k for k in year_fields if k in school_activity.TRACKED_YEAR_FIELDS), academic_year=academic_year,
        )
    newly_assigned: set[str] = set()
    for t, ids in typed.items():
        if not ids:
            continue
        table = _TYPED_ADVISOR_TABLES[t]
        before = school_activity.fetch_typed_advisors(db, table, [school_id])
        db.table(table).upsert([{"advisor_id": i, "school_id": school_id} for i in ids]).execute()
        db.table("advisor_schools").upsert([{"advisor_id": i, "school_id": school_id} for i in ids]).execute()
        advisor_pending.clear_pending(db, [school_id], t)
        _log_typed_advisor_changes(db, user, t, before, [school_id], source)
        newly_assigned.update(i for i in ids if i not in ((before or {}).get(school_id) or []))
    recipients = [i for i in newly_assigned if i != user["id"]]
    if recipients:
        try:
            rows = db.table("schools").select("name").eq("id", school_id).execute().data or []
            school_name = rows[0]["name"] if rows else "בית ספר"
            _create_notifications(db, [{
                "recipient_id": i, "type": "advisor_assigned", "school_id": school_id,
                "data": {"title": f"שויכת לבית הספר {school_name}", "school_name": school_name,
                         "sender_name": user.get("full_name", ""), "deeplink": f"/school/{school_id}"},
            } for i in recipients], pref_key="notify_advisor_assignment")
        except Exception as exc:
            logger.warning("onboarding advisor_assigned notification failed (non-fatal): %s", exc)


def _resolve_coordinator_ref(school: dict, ref: str | None) -> dict | None:
    """Resolves a single ref string (fixed role incl. *_chativa, or 'extra:<i>') into a
    contact dict. Non-fatal: returns None for unset/dangling refs."""
    if not ref:
        return None
    fields = _COORDINATOR_REF_FIELDS.get(ref)
    if fields:
        name_f, phone_f, email_f, label = fields
        name = school.get(name_f)
        if not name:
            return None
        return {
            "role": ref,
            "role_label": label,
            "name": name,
            "phone": school.get(phone_f),
            "email": school.get(email_f),
        }
    if ref.startswith("extra:"):
        try:
            idx = int(ref.split(":", 1)[1])
        except ValueError:
            return None
        extras = school.get("extra_contacts") or []
        if idx < 0 or idx >= len(extras) or not extras[idx].get("name"):
            return None
        ec = extras[idx]
        return {
            "role": ref,
            "role_label": ec.get("role") or "איש קשר נוסף",
            "name": ec.get("name"),
            "phone": ec.get("phone"),
            "email": ec.get("email"),
        }
    return None


def _resolve_meeting_coordinator_for_slot(school: dict, slot: str) -> dict | None:
    """Resolves the contact assigned to ONE coordination slot (e.g. 'current_tichon')."""
    refs = school.get("meeting_coordinators") or {}
    return _resolve_coordinator_ref(school, refs.get(slot))


def _resolve_all_meeting_coordinators(school: dict, service_type: str | None) -> dict:
    """Bulk resolver — {slot: contact_dict_or_None} for every slot applicable to this
    school given its current service_type/stage."""
    return {
        slot: _resolve_meeting_coordinator_for_slot(school, slot)
        for slot in _slots_for_school(school, service_type)
    }


# ---------------------------------------------------------------------------
# "אחראי/ת קבצי גפן" (schools.gefen_files_responsible) — who receives the day-before
# file-upload-request email for a גפן/מחוז/תקומה meeting, independent of whoever is
# listed as a meeting participant. Deliberately NOT built on top of _slots_for_school:
# here the split is driven ONLY by stage == 'sheshshnati' (district DOES split, unlike
# meeting coordinators, and service_type never gates whether the column/slots exist —
# only whether the "missing contact" warning is shown).
# ---------------------------------------------------------------------------

_GEFEN_FILES_SLOT_LABELS = {"default": "אחראי/ת קבצי גפן", "tichon": "תיכון", "beinayim": 'חט"ב'}


def _gefen_files_slots_for_school(school: dict) -> list[str]:
    return ["tichon", "beinayim"] if school.get("stage") == "sheshshnati" else ["default"]


def _resolve_gefen_files_ref(school: dict, ref: str | None) -> dict | None:
    """Like _resolve_coordinator_ref, but ALSO requires a non-empty email — this field
    exists specifically to know who to email for Gefen files, so a contact with no email
    cannot be a valid resolution even if their name is filled in."""
    contact = _resolve_coordinator_ref(school, ref)
    if not contact or not (contact.get("email") or "").strip():
        return None
    return contact


def _resolve_gefen_files_responsible_for_slot(school: dict, slot: str) -> dict | None:
    refs = school.get("gefen_files_responsible") or {}
    return _resolve_gefen_files_ref(school, refs.get(slot))


def _resolve_all_gefen_files_responsible(school: dict) -> dict:
    return {
        slot: _resolve_gefen_files_responsible_for_slot(school, slot)
        for slot in _gefen_files_slots_for_school(school)
    }


# ---------------------------------------------------------------------------
# Dashboard-only display resolvers for meeting_coordinators / gefen_files_responsible.
# Unlike _resolve_coordinator_ref / _resolve_gefen_files_ref (used by real email flows,
# where a ref with no name/email must resolve to None so no mail gets sent to nobody),
# the dashboard needs to show "a role WAS assigned here, but its contact info is
# incomplete" as a distinct, visible state rather than silently looking unassigned.
# ---------------------------------------------------------------------------

def _resolve_slot_display(school: dict, ref: str | None) -> dict | None:
    """None = slot not assigned (no ref chosen). Otherwise {"role_label", "missing_email"}
    — a ref with no email (or no underlying contact name at all) is still a real
    assignment, just one missing the contact info needed to actually coordinate with them."""
    if not ref:
        return None
    fields = _COORDINATOR_REF_FIELDS.get(ref)
    if fields:
        name_f, phone_f, email_f, label = fields
        email = (school.get(email_f) or "").strip()
        return {"role_label": label, "missing_email": not email}
    if ref.startswith("extra:"):
        try:
            idx = int(ref.split(":", 1)[1])
        except ValueError:
            return None
        extras = school.get("extra_contacts") or []
        if idx < 0 or idx >= len(extras):
            return None
        ec = extras[idx]
        email = (ec.get("email") or "").strip()
        return {"role_label": ec.get("role") or "איש קשר נוסף", "missing_email": not email}
    return None


def _resolve_all_meeting_coordinators_display(school: dict, service_type: str | None) -> dict:
    refs = school.get("meeting_coordinators") or {}
    result: dict = {}
    for slot in _slots_for_school(school, service_type):
        display = _resolve_slot_display(school, refs.get(slot))
        if display:
            display = {**display, "slot_label": _SLOT_LABELS.get(slot, slot)}
        result[slot] = display
    return result


def _resolve_all_gefen_files_responsible_display(school: dict) -> dict:
    refs = school.get("gefen_files_responsible") or {}
    result: dict = {}
    for slot in _gefen_files_slots_for_school(school):
        display = _resolve_slot_display(school, refs.get(slot))
        if display:
            display = {**display, "slot_label": None if slot == "default" else _GEFEN_FILES_SLOT_LABELS.get(slot)}
        result[slot] = display
    return result


def _gefen_files_slots_for_meeting(school: dict, normalized_stage_scope: str | None) -> list[str]:
    """Which gefen_files_responsible slot(s) apply to one specific meeting. `normalized_stage_scope`
    is the meeting's own stage_scope, already run through _normalize_stage_scope (expects
    'tichon' | 'chativa' | 'both' | None)."""
    if school.get("stage") != "sheshshnati":
        return ["default"]
    if normalized_stage_scope == "tichon":
        return ["tichon"]
    if normalized_stage_scope == "chativa":
        return ["beinayim"]
    return ["tichon", "beinayim"]  # "both" or unrecognized/missing — best-effort union, never skip


def _dedupe_participants_by_email(participants: list[dict]) -> list[dict]:
    """Keeps the first participant per (case-insensitive) email, so a person listed twice —
    e.g. picked by role and again as "מתאם פגישות", or two roles sharing one address — gets
    one reminder / one Outlook invite. Participants without an email are kept as they are."""
    seen, out = set(), []
    for p in participants or []:
        email = (p.get("email") or "").strip().lower()
        if email and email in seen:
            continue
        if email:
            seen.add(email)
        out.append(p)
    return out


def _participant_role_label(participant: dict, school: dict) -> str | None:
    """Hebrew role of a meeting-email recipient. Prefers the label saved on the participant,
    then derives it from the participant key ('finance' is the participants' spelling of the
    school's finance_contact fields; extra_<n> is an index into schools.extra_contacts)."""
    label = (participant.get("role_label") or participant.get("label") or "").strip()
    if label:
        return label
    key = participant.get("key") or ""
    if key == "gefen_files_responsible":
        return _GEFEN_FILES_SLOT_LABELS["default"]
    fields = _COORDINATOR_REF_FIELDS.get("finance_contact" if key == "finance" else key)
    if fields:
        return fields[3]
    if key.startswith("extra_"):
        extras = school.get("extra_contacts") or []
        try:
            return extras[int(key.split("_", 1)[1])].get("role") or "איש קשר נוסף"
        except (ValueError, IndexError):
            return "איש קשר נוסף"
    return None


@router.get("/")
def list_schools(
    user: Annotated[dict, Depends(get_current_user)],
    include_deleted: bool = False,
    academic_year: str = DEFAULT_ACADEMIC_YEAR,
    lite: bool = False,
    ids: str | None = None,
    scope: str | None = None,
):
    # `scope="admin"`: ניהול → פגישות of an advisor granted that tab ("הרשאות ניהול") — every
    # active school of the org, like a manager. Without it an advisor's own lists (home screen,
    # pickers elsewhere) stay limited to their schools.
    # `ids` (comma-separated): only these schools, and then also the org's national-directory
    # copies (status 'directory') among them — the meetings screens fetch the schools of the
    # meetings they show this way. Without `ids`, directory copies are never listed.
    # `lite=True`: return only id/name/symbol/city/status with the same role-based row
    # filtering, and skip every enrichment query (profiles, meetings stats, check_metrics,
    # goals, control letters, typed advisors, ...). Used by screens that only need a school
    # picker list (e.g. the "גבייה" admin tab), so they don't pay for the full payload.
    is_advisor = user["role"] not in ("owner", "manager")
    if include_deleted and is_advisor:
        include_deleted = False
    if is_advisor and scope == "admin":
        admin_access.require_any_admin_access(get_admin_client(), user, list(admin_access.CARD_OPENING_KEYS))
        is_advisor = False
    schools = []
    sel = "id, name, symbol, city, status" if lite else "*, gefen_accounts(*), advisor_schools(advisor_id)"
    id_filter = [i.strip() for i in (ids or "").split(",") if i.strip()][:500]
    if ids is not None and not id_filter:
        return []
    # District/ownership client cards (status 'entity') are returned only by id, like directory copies.
    statuses = ["active", "directory", "entity"] if id_filter else ["active"]

    def _scoped(builder):
        if id_filter:
            builder = builder.in_("id", id_filter)
            return builder if include_deleted else builder.in_("status", statuses)
        # include_deleted (admin tab, recycle bin) still never lists directory copies or client cards.
        return builder.not_.in_("status", ["directory", "entity"]) if include_deleted else builder.in_("status", statuses)

    for attempt in range(2):
        try:
            db = get_admin_client()

            if is_advisor:
                # Q_pre: fetch only this advisor's assigned school IDs (fast, indexed)
                assigned = db.table("advisor_schools").select("school_id").eq("advisor_id", user["id"]).execute()
                assigned_ids = [r["school_id"] for r in (assigned.data or [])]

                # Q1: open-to-all schools + directly assigned schools
                # Note: restrict_access_to.cs.[uuid] is intentionally kept OUT of or_() here.
                # PostgREST's or= parser misinterprets JSON array brackets as grouping syntax,
                # causing an APIError. Instead we use a separate direct .filter() call (Q2).
                # The assigned ids are a separate `.in_()` query (Q1b) rather than an
                # `id.in.(...)` term inside or_(): an or_() string can't be split, so an
                # advisor with ~650+ assigned schools would overflow the request URL, while
                # `.in_()` is auto-chunked (supabase_client.py).
                q1_builder = (
                    db.table("schools")
                    .select(sel)
                    .eq("org_id", user["org_id"])
                    .is_("restrict_access_to", "null")
                )
                q1_builder = _scoped(q1_builder)
                q1_rows = q1_builder.execute().data or []
                if assigned_ids:
                    q1b_builder = (
                        db.table("schools")
                        .select(sel)
                        .eq("org_id", user["org_id"])
                        .in_("id", assigned_ids)
                    )
                    q1b_builder = _scoped(q1b_builder)
                    q1_ids = {s["id"] for s in q1_rows}
                    q1_rows += [s for s in (q1b_builder.execute().data or []) if s["id"] not in q1_ids]

                # Q2: schools with an explicit allow-list that includes this advisor.
                # Uses direct .filter() (not inside or_()) so PostgREST parses the JSON value correctly.
                q2_builder = (
                    db.table("schools")
                    .select(sel)
                    .eq("org_id", user["org_id"])
                    .filter("restrict_access_to", "cs", json.dumps([user["id"]]))
                )
                q2_builder = _scoped(q2_builder)
                q2 = q2_builder.execute()

                # Merge Q1 + Q2, deduplicate by ID, re-sort by name
                seen_ids = {s["id"] for s in q1_rows}
                schools = q1_rows + [s for s in (q2.data or []) if s["id"] not in seen_ids]
                schools.sort(key=lambda s: s.get("name") or "")
            else:
                # Q1 (manager/owner): fetch all schools within their org
                all_builder = (
                    db.table("schools")
                    .select(sel)
                    .eq("org_id", user["org_id"])
                    .order("name")
                )
                all_builder = _scoped(all_builder)
                all_res = all_builder.execute()
                schools = all_res.data or []

            break  # success
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_schools attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_schools failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    if lite:
        return schools

    # Each school's Gefen accounts of the requested year (dashboard rows, admin column).
    try:
        year_accounts = gefen_accounts.resolve_year_accounts_bulk(db, schools, academic_year)
        for s in schools:
            s["year_gefen_accounts"] = year_accounts.get(s["id"], [])
    except Exception as exc:
        logger.warning("year gefen accounts enrichment failed (non-fatal): %s", exc)

    # Enrich Q3 (profiles) and Q4 (meetings stats) sequentially — safer with 3s timeout
    # db is the singleton already acquired inside the retry loop above — still valid.
    all_advisor_ids = list({
        row["advisor_id"]
        for s in schools
        for row in (s.get("advisor_schools") or [])
        if row.get("advisor_id")
    })
    school_ids = [s["id"] for s in schools]

    profiles_map: dict = {}
    m_stats: dict = {}

    if all_advisor_ids:
        try:
            p_rows = db.table("profiles").select("id, full_name, email").in_("id", all_advisor_ids).execute()
            profiles_map = {p["id"]: p for p in (p_rows.data or [])}
        except Exception as exc:
            logger.warning("profiles enrichment failed (non-fatal): %s", exc)

    if school_ids:
        try:
            # RPC results are NOT covered by supabase_client.py's auto-pagination and are capped
            # at 1,000 rows too — this returns one row per (school, service_type), i.e. up to
            # ~4× the school count, so page explicitly on that unique pair.
            stats_rows: list = []
            while True:
                page = (
                    db.rpc("get_meetings_stats", {"school_ids": school_ids, "p_academic_year": academic_year})
                    .order("school_id").order("service_type")
                    .range(len(stats_rows), len(stats_rows) + 999)
                    .execute().data or []
                )
                stats_rows.extend(page)
                if len(page) < 1000:
                    break
            # RPC now returns one row per (school_id, service_type). Aggregate back into a
            # per-school grand total + a by_type breakdown (service_type "none" = no סוג set).
            for r in stats_rows:
                sid = r["school_id"]
                entry = m_stats.setdefault(sid, {"completed": 0, "total_minutes": 0, "by_type": {}})
                entry["completed"] += r["completed"]
                entry["total_minutes"] += r["total_minutes"]
                entry["by_type"][r["service_type"]] = {
                    "completed": r["completed"],
                    "total_minutes": r["total_minutes"],
                }
        except Exception as exc:
            logger.warning("meetings stats enrichment failed (non-fatal): %s", exc)

    for school in schools:
        for row in (school.get("advisor_schools") or []):
            row["profiles"] = profiles_map.get(row["advisor_id"])
        school["meetings_stats"] = m_stats.get(school["id"])

    # Enrich Q5 (check_metrics) and Q6 (school_goals) — used by the dashboard's advanced
    # filter (checks/goals). Non-fatal: on failure the schools list still returns, the
    # advanced filter fields simply find no matches.
    metrics_by_school: dict = {}
    goals_by_school: dict = {}
    if school_ids:
        try:
            metrics_rows = (
                db.table("check_metrics")
                .select(
                    "school_id, division_type, budget_name, pct_plan, pct_divuach, pct_tanuz, "
                    "budget_amount, planned_amount, fixed_gap_abs, flexible_remaining, sum_chayav, sum_divuach, "
                    "rejected_count, rejected_sum, no_pdf_count, no_pdf_sum, partial_count, partial_sum, "
                    "finance_not_gefen_count, finance_not_gefen_sum, gefen_not_finance_count, gefen_not_finance_sum"
                )
                .eq("academic_year", academic_year)
                .in_("school_id", school_ids)
                .execute()
            )
            for r in (metrics_rows.data or []):
                metrics_by_school.setdefault(r["school_id"], []).append(r)
        except Exception as exc:
            logger.warning("check_metrics enrichment failed (non-fatal): %s", exc)

        try:
            goal_rows = (
                db.table("school_goals")
                .select("school_id, division_type, budget_name, goal_key, met")
                .eq("academic_year", academic_year)
                .in_("school_id", school_ids)
                .execute()
            )
            for r in (goal_rows.data or []):
                goals_by_school.setdefault(r["school_id"], []).append(r)
        except Exception as exc:
            logger.warning("school_goals enrichment failed (non-fatal): %s", exc)

    # Enrich Q7 ("סגירת שנה" — closure status/notes with parents and with the authority) for
    # the dashboard and admin schools tables. Only the 4 closure fields are selected here
    # (not the whole school_year_admin_data row) so advisors never receive financial fields
    # (pricing, payment status, etc.) they aren't otherwise granted access to.
    closure_by_school: dict = {}
    if school_ids:
        try:
            closure_rows = (
                db.table("school_year_admin_data")
                .select("school_id, closure_parents_status, closure_parents_notes, "
                        "closure_authority_status, closure_authority_notes, "
                        "meeting_allocation_gefen, meeting_allocation_current, meeting_allocation_district, "
                        "meeting_duration_gefen, meeting_duration_current, meeting_duration_district, "
                        "meeting_plan, order_method, order_method_other_text, order_amount_gefen")
                .eq("academic_year", academic_year)
                .in_("school_id", school_ids)
                .execute()
            )
            closure_by_school = {r["school_id"]: r for r in (closure_rows.data or [])}
        except Exception as exc:
            logger.warning("year_closure enrichment failed (non-fatal): %s", exc)

    # Enrich Q7c (year-scoped "פרטי ליווי" fields shown read-only on the dashboard). Both
    # "סוג שירות" and "סטטוס לקוח" carry forward from the most recent earlier year like on
    # the school card; "אמצעי הזמנה" / "מחיר כולל מע"מ" are per-year (no inheritance).
    # Non-fatal.
    service_type_by_school: dict = {}
    client_status_by_school: dict = {}
    if school_ids:
        try:
            resolved = resolve_inherited_year_admin(db, school_ids, academic_year)
            service_type_by_school = {
                sid: fields["service_type"]
                for sid, fields in resolved.items()
                if fields.get("service_type") not in (None, "")
            }
            client_status_by_school = {
                sid: fields["client_status"]
                for sid, fields in resolved.items()
                if fields.get("client_status") not in (None, "")
            }
        except Exception as exc:
            logger.warning("year-admin ליווי enrichment failed (non-fatal): %s", exc)

    # Enrich Q9 (gefen_year_closures — per-division/budget "מערכת גפן" closure status, used by
    # the dashboard's dynamic "סגירת שנה <budget>" columns). Non-fatal.
    gefen_closures_by_school: dict = {}
    if school_ids:
        try:
            gc_rows = (
                db.table("gefen_year_closures")
                .select("school_id, division_type, budget_name, status")
                .eq("academic_year", academic_year)
                .in_("school_id", school_ids)
                .execute()
            )
            for r in (gc_rows.data or []):
                gefen_closures_by_school.setdefault(r["school_id"], []).append(r)
        except Exception as exc:
            logger.warning("gefen_year_closures enrichment failed (non-fatal): %s", exc)

    # Enrich Q7b ("מכתב בקרה" — control letters, one row per division_type of the requested
    # academic year) for the dashboard and admin schools tables.
    control_letters_by_school: dict = {}
    if school_ids:
        try:
            cl_rows = (
                db.table("control_letters")
                .select("school_id, division_type, received_date, days_to_answer, status, notes, "
                        "original_letter_file_name, response_letter_file_name")
                .eq("academic_year", academic_year)
                .in_("school_id", school_ids)
                .execute()
            )
            for r in (cl_rows.data or []):
                control_letters_by_school.setdefault(r["school_id"], []).append(r)
        except Exception as exc:
            logger.warning("control_letters enrichment failed (non-fatal): %s", exc)

    # Enrich Q8 (per-service-type advisor lists — school_advisors_gefen/current/district) for
    # the dashboard/admin "יועץ מלווה [גפן/שוטף/מחוז]" columns. Non-fatal: on failure schools
    # still return, just without these lists populated.
    typed_advisors_by_school: dict = {"gefen": {}, "current": {}, "district": {}}
    if school_ids:
        for service_type, table_name in (
            ("gefen", "school_advisors_gefen"),
            ("current", "school_advisors_current"),
            ("district", "school_advisors_district"),
        ):
            try:
                rows = db.table(table_name).select("school_id, advisor_id").in_("school_id", school_ids).execute()
                for r in (rows.data or []):
                    typed_advisors_by_school[service_type].setdefault(r["school_id"], []).append(r["advisor_id"])
            except Exception as exc:
                logger.warning("%s enrichment failed (non-fatal): %s", table_name, exc)

        typed_advisor_ids = list({
            aid
            for by_school in typed_advisors_by_school.values()
            for ids in by_school.values()
            for aid in ids
        })
        if typed_advisor_ids:
            try:
                tp_rows = db.table("profiles").select("id, full_name, email").in_("id", typed_advisor_ids).execute()
                for p in (tp_rows.data or []):
                    if p["id"] not in profiles_map:
                        profiles_map[p["id"]] = p
            except Exception as exc:
                logger.warning("typed advisors profile enrichment failed (non-fatal): %s", exc)

    for school in schools:
        school["check_metrics"] = metrics_by_school.get(school["id"], [])
        school["gefen_closures"] = gefen_closures_by_school.get(school["id"], [])
        school["goal_statuses"] = goals_by_school.get(school["id"], [])
        school["year_closure"] = closure_by_school.get(school["id"]) or {}
        school["service_type"] = service_type_by_school.get(school["id"])
        school["client_status"] = client_status_by_school.get(school["id"])
        _year_row = closure_by_school.get(school["id"]) or {}
        school["order_method"] = _year_row.get("order_method")
        school["order_method_other_text"] = _year_row.get("order_method_other_text")
        school["order_amount_gefen"] = _year_row.get("order_amount_gefen")
        school["control_letters"] = control_letters_by_school.get(school["id"], [])
        school["meeting_coordinator_contact"] = _resolve_meeting_coordinator(school)
        school["meeting_coordinators_resolved"] = _resolve_all_meeting_coordinators(school, school["service_type"])
        school["gefen_files_responsible_resolved"] = _resolve_all_gefen_files_responsible(school)
        school["meeting_coordinators_display"] = _resolve_all_meeting_coordinators_display(school, school["service_type"])
        school["gefen_files_responsible_display"] = _resolve_all_gefen_files_responsible_display(school)
        for service_type in ("gefen", "current", "district"):
            advisor_ids = typed_advisors_by_school[service_type].get(school["id"], [])
            school[f"advisors_{service_type}"] = [profiles_map[aid] for aid in advisor_ids if aid in profiles_map]

    return schools


_NON_COLUMN_FIELDS = {"onboarding", "use_directory_copy", "fill_from_directory"}


def _find_existing_school_by_symbol(db, org_id: str, symbol: str | None) -> dict | None:
    """Looks up an existing school in the org by exact symbol match, regardless of status
    (active or soft-deleted/pending_deletion) — there is no DB-level uniqueness constraint on
    `symbol`, so every school-creation path must call this before inserting to avoid silent
    duplicates. Returns {id, name, status} or None."""
    symbol = (symbol or "").strip()
    if not symbol:
        return None
    res = db.table("schools").select("id, name, status").eq("org_id", org_id).eq("symbol", symbol).execute()
    # A live school wins over a recycle-bin one sharing the symbol.
    rows = sorted(res.data or [], key=lambda r: r.get("status") == "pending_deletion")
    return rows[0] if rows else None


def _symbol_taken_detail(db, user: dict, school_id: str, old_symbol: str | None, new_symbol: str | None) -> dict | None:
    """When a card's symbol changes to one another card of the org already has, the 409 detail
    (`symbol_taken`) — else None. Only a real change is checked, so a pre-existing duplicate
    never blocks an unrelated save. 2026-12-31 (גפני שלו, 682682): a card saved with a typo got
    a second card from the directory, and fixing the typo left two cards of one school.
    An advisor who can't see the other card learns only that it exists, as in create_school."""
    new = (new_symbol or "").strip()
    if not new or new == (old_symbol or "").strip():
        return None
    rows = (
        db.table("schools").select("id, name, status").eq("org_id", user["org_id"]).eq("symbol", new)
        .neq("id", school_id).neq("status", "deleted").execute().data or []
    )
    if not rows:
        return None
    # A client card first, then a directory copy, a recycle-bin one last.
    order = {"active": 0, "directory": 1, "entity": 2, "pending_deletion": 3}
    other = sorted(rows, key=lambda r: order.get(r.get("status"), 9))[0]
    hidden = user["role"] not in ("owner", "manager") and (
        other["status"] == "pending_deletion" or not _advisor_has_school_access(db, user, other["id"])
    )
    return {
        "code": "symbol_taken",
        "message": f"סמל מוסד {new} כבר קיים בכרטיס אחר" + ("" if hidden else f": {other['name']}"),
        "symbol": new,
        "existing_school_id": None if hidden else other["id"],
        "existing_school_name": None if hidden else other["name"],
        "existing_school_status": other["status"],
    }


def _require_symbol_free(db, user: dict, school_id: str, old_symbol: str | None, new_symbol: str | None) -> None:
    detail = _symbol_taken_detail(db, user, school_id, old_symbol, new_symbol)
    if detail:
        raise HTTPException(status_code=409, detail=detail)


def _relink_if_symbol_changed(db, user: dict, school_id: str, old_symbol: str | None, saved: dict) -> None:
    """After a saved symbol change of a real school: its directory link follows the new symbol."""
    new = (saved.get("symbol") or "").strip()
    if new and new != (old_symbol or "").strip() and (saved.get("client_type") or "school") == "school":
        school_directory.relink_after_symbol_change(db, user["org_id"], school_id, new, user["id"])
        # A symbol the directory doesn't know → email support once (never raises).
        directory_missing.after_school_saved(db, user, saved, "symbol_change")


def _notify_school_created(db, user: dict, school_id: str, school_name: str) -> None:
    """Notifies owners (and managers when an advisor adds) about a school joining the client
    list — a manual add, or a directory school added (POST /directory/client-list/{id})."""
    try:
        if user["role"] in ("advisor", "manager"):
            notif_title = f'{user.get("full_name", "יועץ")} הוסיף את בית הספר {school_name}'
            if user["role"] == "advisor":
                # Notify all owners + all managers
                recipients = db.table("profiles").select("id").eq("org_id", user["org_id"]).in_("role", ["owner", "manager"]).execute()
            else:
                # Manager created — notify owners only
                recipients = db.table("profiles").select("id").eq("org_id", user["org_id"]).eq("role", "owner").execute()
            notif_rows = [{
                "recipient_id": r["id"],
                "type": "school_created",
                "school_id": school_id,
                "data": {
                    "title": notif_title,
                    "school_name": school_name,
                    "sender_name": user.get("full_name", ""),
                    "deeplink": f"/school/{school_id}",
                }
            } for r in (recipients.data or []) if r["id"] != user["id"]]
            _create_notifications(db, notif_rows, pref_key="notify_school_created")
    except Exception as exc:
        logger.warning("school_created notification failed (non-fatal): %s", exc)


@router.post("/")
def create_school(
    body: SchoolIn,
    user: Annotated[dict, Depends(get_current_user)],
    x_client_surface: Annotated[str | None, Header()] = None,
):
    if user["role"] not in ("owner", "manager", "advisor"):
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")
    db = get_admin_client()
    if not _check_permission(db, user, "can_add_school"):
        raise HTTPException(status_code=403, detail="אין הרשאה להוסיף בתי ספר")
    # service_type isn't known at this point (set via a separate school_year_admin_data call
    # right after creation), so full per-slot coverage can't be checked here — the frontend
    # already validates full slot coverage client-side before ever sending this request. This
    # is just a defensive minimum: at least one coordinator must be set (old single-value field,
    # for any caller not yet migrated, or the new per-slot map).
    has_any_coordinator = bool(body.meeting_coordinator) or bool(body.meeting_coordinators and any(body.meeting_coordinators.values()))
    if not has_any_coordinator:
        raise HTTPException(status_code=400, detail="יש להגדיר אחראי/ת לתיאום פגישות")
    # "פרטי ליווי" sent with the add (the advisor path of AddSchoolPage). Slots aren't checked here
    # for the same reason as above: the school's accounts (its stage) are saved after creation.
    onboarding_advisors: dict[str, list[str]] = {}
    if body.onboarding:
        onboarding_advisors = _clean_onboarding_advisors(db, user, body.onboarding)
        _require_onboarding_complete({}, body.onboarding.service_type, body.onboarding.client_status,
                                     onboarding_advisors, check_slots=False, pending=body.advisor_pending_types)
    existing = _find_existing_school_by_symbol(db, user["org_id"], body.symbol)
    if existing and existing["status"] == "directory" and body.use_directory_copy:
        # Excel import: the card the org already has for this symbol becomes the client — never a second card.
        activated = _activate_directory_copy(db, user, existing["id"], body, x_client_surface)
        if body.onboarding:
            _apply_onboarding(db, user, existing["id"], body.onboarding, onboarding_advisors,
                              DEFAULT_ACADEMIC_YEAR, school_activity.client_surface(x_client_surface))
        return activated
    if existing:
        # An advisor who can't see that school learns only that it exists — never its name or id.
        hidden = user["role"] not in ("owner", "manager") and not _advisor_has_school_access(db, user, existing["id"])
        raise HTTPException(status_code=409, detail={
            "code": "duplicate_symbol",
            "message": "בית ספר עם סמל מוסד זה כבר קיים במערכת" + (" — פנו למנהל" if hidden else ""),
            "existing_school_id": None if hidden else existing["id"],
            "existing_school_name": None if hidden else existing["name"],
            "existing_school_status": existing["status"],
        })
    payload = body.model_dump(exclude_none=True, exclude=_NON_COLUMN_FIELDS)
    stage = body.stage
    if body.fill_from_directory and body.symbol:
        entry = school_directory.entries_by_symbol(db, [body.symbol]).get(body.symbol.strip())
        if entry:
            # The row's own values win; the directory fills only what it leaves empty.
            payload = {**school_directory.fill_values(entry), **{k: v for k, v in payload.items() if v not in ("", [])}}
            stage = stage or school_directory.SINGLE_LEVEL_STAGE.get(payload.get("ministry_stage") or "")
    if not str(payload.get("name") or "").strip():
        raise HTTPException(status_code=400, detail="חסר שם בית ספר")
    payload["org_id"] = user["org_id"]
    row = db.table("schools").insert(payload).execute()
    new_school = row.data[0]
    new_school_id = new_school["id"]
    school_activity.log_school_activity(
        db, school_id=new_school_id, org_id=user["org_id"], actor_id=user["id"],
        source=school_activity.client_surface(x_client_surface), action="created", after=new_school,
    )
    # Tie it to the national directory when its symbol is there (no school column changes).
    school_directory.link_school_if_in_directory(
        db, user["org_id"], new_school_id, body.symbol,
        "import" if x_client_surface == "import" else "create", user["id"],
    )
    # Not there → email support once, to update the directory from the Ministry's report (never raises).
    directory_missing.after_school_saved(db, user, new_school, school_activity.client_surface(x_client_surface))
    # Auto-assign advisor creators so subsequent account creation is authorized
    if user["role"] == "advisor":
        try:
            db.table("advisor_schools").upsert({"advisor_id": user["id"], "school_id": new_school_id}).execute()
        except Exception as e:
            logger.warning("Failed to auto-assign advisor to new school (non-fatal): %s", e)
    if body.onboarding:
        _apply_onboarding(db, user, new_school_id, body.onboarding, onboarding_advisors,
                          DEFAULT_ACADEMIC_YEAR, school_activity.client_surface(x_client_surface))
    # A caller that sends only the legacy `stage` (Excel import, meeting-import quick add) gets
    # the accounts that stage implies; the school-card surfaces then PUT their own list.
    if gefen_accounts.STAGE_ACCOUNTS.get(stage or ""):
        try:
            _replace_gefen_accounts(db, new_school_id, DEFAULT_ACADEMIC_YEAR, [
                {"covers": c} for c in gefen_accounts.STAGE_ACCOUNTS[stage]
            ])
        except Exception as e:
            logger.warning("Failed to create gefen accounts for new school (non-fatal): %s", e)
    _notify_school_created(db, user, new_school_id, new_school.get("name", "בית ספר"))
    return new_school


def _activate_directory_copy(db, user: dict, school_id: str, body: SchoolIn, x_client_surface: str | None) -> dict:
    """An Excel-import row whose symbol the org already has as a directory copy: that copy gets
    the row's values (an empty cell never erases what the copy has) and joins the client list."""
    source = school_activity.client_surface(x_client_surface)
    changes = {
        k: v for k, v in body.model_dump(exclude_none=True, exclude=_NON_COLUMN_FIELDS).items()
        # stage mirrors the accounts — set below; an empty access list still means "restricted", like any import
        if (v not in ("", []) or k == "restrict_access_to") and k not in ("symbol", "stage")
    }
    # "גישה" = everyone (null) is a choice of the import too (decided 2026-12-28), not an empty cell.
    if "restrict_access_to" in body.model_fields_set and body.restrict_access_to is None:
        changes["restrict_access_to"] = None
    before = (db.table("schools").select("*").eq("id", school_id).execute().data or [None])[0]
    updated = (
        db.table("schools").update({**changes, "status": "active"})
        .eq("id", school_id).eq("org_id", user["org_id"]).eq("status", "directory").execute().data or []
    )
    if not updated:  # added to the client list meanwhile (another tab / user)
        raise HTTPException(status_code=409, detail={
            "code": "duplicate_symbol", "message": "בית ספר עם סמל מוסד זה כבר קיים במערכת",
            "existing_school_id": school_id, "existing_school_name": (before or {}).get("name"),
            "existing_school_status": "active",
        })
    school = updated[0]
    school_activity.log_school_activity(
        db, school_id=school_id, org_id=user["org_id"], actor_id=user["id"], source=source,
        action="updated", before=before, after=school,
        fields=tuple(school_activity.TRACKED_SCHOOL_FIELDS) + ("status",),
    )
    if user["role"] == "advisor":
        try:
            db.table("advisor_schools").upsert({"advisor_id": user["id"], "school_id": school_id}).execute()
        except Exception as e:
            logger.warning("Failed to auto-assign advisor to activated school (non-fatal): %s", e)
    # The row's accounts only when the copy has none yet — never replace accounts it already has.
    if gefen_accounts.STAGE_ACCOUNTS.get(body.stage or ""):
        try:
            has_accounts = db.table("gefen_accounts").select("id").eq("school_id", school_id).limit(1).execute().data
            if not has_accounts:
                _replace_gefen_accounts(db, school_id, DEFAULT_ACADEMIC_YEAR, [
                    {"covers": c} for c in gefen_accounts.STAGE_ACCOUNTS[body.stage]
                ])
        except Exception as e:
            logger.warning("Failed to create gefen accounts for activated school (non-fatal): %s", e)
    _notify_school_created(db, user, school_id, school.get("name") or "בית ספר")
    return school


_IMPORT_CONTACT_NAME_FIELDS = (
    "principal_name", "principal_chativa_name", "secretary_name", "secretary_chativa_name",
    "finance_contact_name", "finance_contact_chativa_name",
)


class ImportPreviewIn(BaseModel):
    symbols: list[str]


def _can_import_schools(db, user: dict) -> bool:
    """"ייבוא מאקסל": the owner, or anyone allowed both to add schools and to import them."""
    if user.get("role") == "owner":
        return True
    if user.get("role") not in ("manager", "advisor"):
        return False
    return _check_permission(db, user, "can_add_school") and _check_permission(db, user, "can_import_schools")


def _require_can_import_schools(db, user: dict) -> None:
    if not _can_import_schools(db, user):
        raise HTTPException(status_code=403, detail="אין הרשאה לייבא בתי ספר מאקסל")


# What the import compares for an existing school (the card now vs. the file).
_IMPORT_YEAR_FIELDS = (
    "service_type", "client_status",
    "meeting_allocation_gefen", "meeting_allocation_current", "meeting_allocation_district",
    "meeting_duration_gefen", "meeting_duration_current", "meeting_duration_district",
    "order_method", "order_method_other_text", "order_amount_gefen",
)


def _import_school_access(db, user: dict, rows: list[dict]) -> tuple[set[str], set[str]]:
    """(the schools the caller may see, the schools they may edit directly) among `rows`.
    Same rules as the card: _advisor_has_school_access / update_school."""
    ids = [r["id"] for r in rows]
    if user["role"] in ("owner", "manager"):
        return set(ids), set(ids)
    if not ids:
        return set(), set()
    assigned = {
        r["school_id"] for r in (
            db.table("advisor_schools").select("school_id").eq("advisor_id", user["id"]).in_("school_id", ids).execute().data or []
        )
    }
    opens_all = admin_access.opens_every_school_card(db, user)
    visible = {
        r["id"] for r in rows
        if r.get("restrict_access_to") is None or opens_all or user["id"] in (r.get("restrict_access_to") or [])
        or r["id"] in assigned
    }
    editable = set(visible) if _check_permission(db, user, "can_edit_school_directly") else set()
    return visible, editable


def _import_current_values(db, school_rows: list[dict]) -> dict[str, dict]:
    """The card's current values of the schools the import may update: their SchoolIn columns,
    the current year's "פרטי ליווי" (inherited) and the typed advisors."""
    ids = [r["id"] for r in school_rows]
    columns = set(SchoolIn.model_fields) - _NON_COLUMN_FIELDS
    out = {r["id"]: {"school": {k: v for k, v in r.items() if k in columns}, "year": {}, "advisors": {}} for r in school_rows}
    if not ids:
        return out
    try:
        resolved = resolve_inherited_year_admin(db, ids, DEFAULT_ACADEMIC_YEAR)
        for sid, row in resolved.items():
            if sid in out:
                out[sid]["year"] = {k: row.get(k) for k in _IMPORT_YEAR_FIELDS}
    except Exception as exc:
        logger.warning("import_preview year values failed (non-fatal): %s", exc)
    for t, table in _TYPED_ADVISOR_TABLES.items():
        try:
            for r in db.table(table).select("advisor_id, school_id").in_("school_id", ids).execute().data or []:
                out[r["school_id"]]["advisors"].setdefault(t, []).append(r["advisor_id"])
        except Exception as exc:
            logger.warning("import_preview %s failed (non-fatal): %s", table, exc)
    return out


@router.post("/import/preview")
def import_preview(body: ImportPreviewIn, user: Annotated[dict, Depends(get_current_user)]):
    """Excel import: what the org and the national directory already know about each symbol.
    match = client (an active school) | recycle (in the recycle bin) | org_copy (the org's
    directory copy — the import makes it the client) | directory_only | not_in_directory.
    `directory` = the values "השלם מהמאגר" would fill (never a placeholder phone).
    `contacts` = the contact names the org's card already has (to check a row's meeting coordinators).
    An existing school (client / recycle) also has `edit_mode` — direct | request (an update request
    for approval) | null — and `current` = the card's values, for the comparison window. A school the
    caller can't see is only `no_access`: nothing of it is returned (an advisor never sees the
    recycle bin)."""
    db = get_admin_client()
    _require_can_import_schools(db, user)
    symbols = sorted({str(s or "").strip() for s in body.symbols if str(s or "").strip()})
    if len(symbols) > 5000:
        raise HTTPException(status_code=400, detail="יותר מדי שורות בקובץ")
    for attempt in range(2):
        try:
            db = get_admin_client()
            org_rows = (
                db.table("schools").select("*")
                .eq("org_id", user["org_id"]).in_("symbol", symbols)
                .in_("status", ["active", "pending_deletion", "directory"]).execute().data or []
            ) if symbols else []
            entries = school_directory.entries_by_symbol(db, symbols)
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("import_preview attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("import_preview failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    rank = {"active": 0, "pending_deletion": 1, "directory": 2}
    by_symbol: dict[str, dict] = {}
    for r in sorted(org_rows, key=lambda r: rank.get(r["status"], 9)):
        by_symbol.setdefault((r.get("symbol") or "").strip(), r)
    matched = list(by_symbol.values())
    visible, editable = _import_school_access(db, user, matched)
    is_staff = user["role"] in ("owner", "manager")
    if not is_staff:  # the recycle bin is the owner's / managers'
        visible -= {r["id"] for r in matched if r["status"] == "pending_deletion"}
    may_request = is_staff or _check_permission(db, user, "can_request_school_update")
    current = _import_current_values(db, [r for r in matched if r["id"] in visible and r["status"] != "directory"])
    match_for = {"active": "client", "pending_deletion": "recycle", "directory": "org_copy"}
    result = {}
    for sym in symbols:
        org = by_symbol.get(sym)
        entry = entries.get(sym)
        seen = bool(org) and org["id"] in visible
        item = {
            "match": match_for[org["status"]] if org else ("directory_only" if entry else "not_in_directory"),
            "school_id": org["id"] if seen else None,
            "school_name": org["name"] if seen else None,
            "directory": school_directory.fill_values(entry) if entry else None,
            "contacts": {k: org[k] for k in _IMPORT_CONTACT_NAME_FIELDS if seen and org.get(k)},
        }
        if org and not seen:
            item["no_access"] = True
        elif org and org["status"] != "directory":
            item["edit_mode"] = "direct" if org["id"] in editable else ("request" if may_request else None)
            item["current"] = current.get(org["id"])
        result[sym] = item
    return {"symbols": result}


@router.get("/import/users")
def import_users(user: Annotated[dict, Depends(get_current_user)]):
    """The org's users for matching the file's advisor cells (name / email / work phone) — for
    whoever may import, also an advisor who can't open the users list."""
    db = get_admin_client()
    _require_can_import_schools(db, user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            return (
                db.table("profiles").select("id, full_name, email, work_phone, role")
                .eq("org_id", user["org_id"]).order("full_name").execute().data or []
            )
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("import_users failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


_PROFILE_BULK_FIELDS = {
    f for k in school_profile_fields.SELECT_FIELDS for f in (k, f"{k}_other_text")
} | {"founded_year"}


def _clean_profile_changes(changes: dict) -> None:
    """Validates the descriptive "פרטי מוסד" fields of a raw change dict in place ("" -> None);
    ValueError on a value SchoolIn would refuse."""
    for field in list(changes):
        if field in school_profile_fields.SELECT_FIELDS:
            changes[field] = school_profile_fields.clean_select(field, changes[field])
        elif field == "founded_year":
            changes[field] = school_profile_fields.clean_founded_year(changes[field])
        elif field in _PROFILE_BULK_FIELDS:
            changes[field] = (str(changes[field]).strip() or None) if changes[field] is not None else None


# NOTE: this literal route must stay registered before `PUT /{school_id}` below — otherwise
# that dynamic path param would swallow requests to "/schools/bulk-field" first.
@router.put("/bulk-field")
def bulk_update_school_field(
    body: BulkSchoolFieldIn,
    user: Annotated[dict, Depends(get_current_user)],
    x_client_surface: Annotated[str | None, Header()] = None,
):
    """Applies one field+value to many `schools` rows in a single upsert call. Used by
    AdminPage's bulk-edit — and its single-cell saves — for columns that live directly on
    `schools` (finance_software + its "other" free text) rather than on
    `school_year_admin_data`. Only a fixed allowlist of safe fields may be targeted — never
    identity fields like symbol/name — as defense in depth beyond the frontend's own
    restrictions."""
    # Also an advisor with "הרשאות ניהול" → בתי ספר → "עריכה מלאה".
    admin_access.require_admin_access(get_admin_client(), user, "admin_schools_edit")
    allowed_bulk_fields = {"finance_software", "finance_software_other_text", "education_authority", "sector", "ministry_stage", "ministry_stage_other_text",
                           *_PROFILE_BULK_FIELDS}
    if body.field not in allowed_bulk_fields:
        raise HTTPException(status_code=400, detail="שדה לא תקין לעריכה מרובה")
    try:
        for item in body.items:
            cleaned = {body.field: item.value}
            _clean_profile_changes(cleaned)
            item.value = cleaned[body.field]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not body.items:
        raise HTTPException(status_code=400, detail="לא נבחרו בתי ספר")

    for attempt in range(2):
        try:
            db = get_admin_client()
            school_ids = [item.school_id for item in body.items]
            existing = (
                db.table("schools")
                .select("id")
                .eq("org_id", user["org_id"])
                .in_("id", school_ids)
                .execute()
            )
            allowed_ids = {r["id"] for r in (existing.data or [])}
            failed = [{"school_id": sid, "error": "בית הספר לא נמצא"} for sid in school_ids if sid not in allowed_ids]
            ok_items = [item for item in body.items if item.school_id in allowed_ids]
            if not ok_items:
                return {"field": body.field, "updated": [], "failed": failed}

            # One UPDATE per distinct value (a bulk edit has one; an undo a few). Not an upsert:
            # its INSERT path trips the NOT NULL `name` constraint before ON CONFLICT applies.
            ids_by_value: dict = {}
            for item in ok_items:
                ids_by_value.setdefault(item.value, []).append(item.school_id)
            before_by_id = school_activity.fetch_schools(db, [item.school_id for item in ok_items])
            updated = []
            for value, ids in ids_by_value.items():
                patch = {body.field: value}
                if body.field == "finance_software" and value != "other":
                    # The free-text name only belongs to "other" — drop it on any other pick.
                    patch["finance_software_other_text"] = None
                if body.field == "ministry_stage" and value != "אחר":
                    patch["ministry_stage_other_text"] = None
                if body.field in school_profile_fields.SELECT_FIELDS and value != school_profile_fields.OTHER:
                    patch[f"{body.field}_other_text"] = None
                res = (
                    db.table("schools").update(patch)
                    .eq("org_id", user["org_id"]).in_("id", ids)
                    .execute()
                )
                updated.extend({"school_id": r["id"], "data": r} for r in (res.data or []))
            school_activity.log_school_activity_bulk(db, [
                dict(school_id=u["school_id"], org_id=user["org_id"], actor_id=user["id"],
                     source=school_activity.client_surface(x_client_surface), action="updated",
                     before=before_by_id.get(u["school_id"]), after=u["data"])
                for u in updated
            ])
            return {"field": body.field, "updated": updated, "failed": failed}
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("bulk_update_school_field attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("bulk_update_school_field failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


class AdvisorPendingIn(BaseModel):
    school_ids: list[str]
    advisor_type: str
    pending: bool


# Literal path — must stay registered before PUT /{school_id}.
@router.put("/advisor-pending")
def set_advisor_pending(
    body: AdvisorPendingIn,
    user: Annotated[dict, Depends(get_current_user)],
    x_client_surface: Annotated[str | None, Header()] = None,
):
    """Marks / unmarks one advisor type as "טרם הוגדר" on many schools (ניהול → בתי ספר grid,
    single cell or bulk). Marking skips a school that has an advisor of that type — the grid
    removes its advisors first. Returns the schools changed and those skipped."""
    # Also an advisor with "הרשאות ניהול" → בתי ספר → "עריכה מלאה".
    admin_access.require_admin_access(get_admin_client(), user, "admin_schools_edit")
    if body.advisor_type not in advisor_pending.ADVISOR_TYPES:
        raise HTTPException(status_code=400, detail="סוג יועץ לא תקין")
    if not body.school_ids:
        raise HTTPException(status_code=400, detail="לא נבחרו בתי ספר")
    db = get_admin_client()
    rows = (
        db.table("schools").select("id, advisor_pending_types")
        .eq("org_id", user["org_id"]).in_("id", body.school_ids).execute().data or []
    )
    with_advisor: set[str] = set()
    if body.pending and rows:
        with_advisor = {
            r["school_id"] for r in db.table(_TYPED_ADVISOR_TABLES[body.advisor_type])
            .select("school_id").in_("school_id", [r["id"] for r in rows]).execute().data or []
        }
    before_by_id = school_activity.fetch_schools(db, [r["id"] for r in rows])
    updated, skipped = [], []
    for r in rows:
        marked = r.get("advisor_pending_types") or []
        if body.pending and r["id"] in with_advisor:
            skipped.append(r["id"])
            continue
        new = sorted(set(marked) | {body.advisor_type}) if body.pending else [t for t in marked if t != body.advisor_type]
        if set(new) == set(marked):
            continue
        res = db.table("schools").update({"advisor_pending_types": new or None}).eq("id", r["id"]).eq("org_id", user["org_id"]).execute()
        if res.data:
            updated.append(res.data[0])
    school_activity.log_school_activity_bulk(db, [
        dict(school_id=u["id"], org_id=user["org_id"], actor_id=user["id"],
             source=school_activity.client_surface(x_client_surface), action="updated",
             before=before_by_id.get(u["id"]), after=u, fields=("advisor_pending_types",))
        for u in updated
    ])
    return {"updated": [{"school_id": u["id"], "advisor_pending_types": u.get("advisor_pending_types")} for u in updated],
            "skipped_with_advisor": skipped}


@router.put("/{school_id}")
def update_school(
    school_id: str,
    body: SchoolIn,
    user: Annotated[dict, Depends(get_current_user)],
    background_tasks: BackgroundTasks,
    x_client_surface: Annotated[str | None, Header()] = None,
):
    db = get_admin_client()
    if user["role"] not in ("owner", "manager") and not _can_complete_directory_copy(db, user, school_id):
        _require_direct_edit(db, user, school_id)
    # Fetch current restrict_access_to before update (for diff → notifications).
    old_school = db.table("schools").select(f"name, symbol, restrict_access_to, {_CONTACT_PHONES_SELECT}").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    old_restrict = set(old_school.data[0].get("restrict_access_to") or []) if old_school.data else set()
    school_name = old_school.data[0]["name"] if old_school.data else "בית ספר"
    activity_before = school_activity.fetch_school(db, school_id) if old_school.data else None
    if old_school.data:
        _require_symbol_free(db, user, school_id, old_school.data[0].get("symbol"), body.symbol)

    update_data = body.model_dump(exclude_none=True, exclude=_NON_COLUMN_FIELDS)
    # schools.stage mirrors the Gefen accounts (PUT /{school_id}/accounts) — a tab loaded before
    # the accounts editor existed may still send it; dropping it keeps the mirror consistent.
    update_data.pop("stage", None)
    # Allow explicitly clearing restrict_access_to (null = כולם)
    if "restrict_access_to" in body.model_fields_set and body.restrict_access_to is None:
        update_data["restrict_access_to"] = None
    # Clearing a descriptive "פרטי מוסד" field is a real change (its validator turns "" into None).
    for field in _PROFILE_BULK_FIELDS:
        if field in body.model_fields_set and getattr(body, field) is None:
            update_data[field] = None
    row = (
        db.table("schools")
        .update(update_data)
        .eq("id", school_id)
        .eq("org_id", user["org_id"])
        .execute()
    )
    if not row.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    school_activity.log_school_activity(
        db, school_id=school_id, org_id=user["org_id"], actor_id=user["id"],
        source=school_activity.client_surface(x_client_surface), action="updated",
        before=activity_before, after=row.data[0],
    )
    _relink_if_symbol_changed(db, user, school_id, old_school.data[0].get("symbol") if old_school.data else None, row.data[0])

    # A contact phone changed → calls with that number may belong to past meetings too.
    if _school_phone_suffixes(old_school.data[0] if old_school.data else None) != _school_phone_suffixes(row.data[0]):
        background_tasks.add_task(_resync_school_meetings_after_contact_change, user["org_id"], school_id)

    # Non-fatal: notify advisors added/removed from restrict_access_to
    if "restrict_access_to" in body.model_fields_set:
        try:
            new_restrict = set(body.restrict_access_to or [])
            added = new_restrict - old_restrict
            removed = old_restrict - new_restrict
            notif_rows = [
                *[{
                    "recipient_id": aid,
                    "type": "advisor_assigned",
                    "school_id": school_id,
                    "data": {
                        "title": f"קיבלת גישה לבית הספר {school_name}",
                        "school_name": school_name,
                        "sender_name": user.get("full_name", ""),
                        "deeplink": f"/school/{school_id}",
                    }
                } for aid in added],
                *[{
                    "recipient_id": aid,
                    "type": "advisor_removed",
                    "school_id": school_id,
                    "data": {
                        "title": f"הגישה שלך לבית הספר {school_name} הוסרה",
                        "school_name": school_name,
                        "sender_name": user.get("full_name", ""),
                    }
                } for aid in removed],
            ]
            if notif_rows:
                _create_notifications(db, notif_rows, pref_key="notify_advisor_assignment")
        except Exception as exc:
            logger.warning("restrict_access_to change notification failed (non-fatal): %s", exc)

    return row.data[0]


@router.get("/{school_id}/symbol-check")
def check_school_symbol(
    school_id: str,
    symbol: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Read-only: whether changing this card's symbol to `symbol` would clash with another card —
    asked by the card before its save starts (its accounts / advisors are written before the card,
    so a refusal from PUT alone would leave a half-saved edit). {taken: <symbol_taken detail>|null}."""
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    cur = db.table("schools").select("symbol").eq("id", school_id).eq("org_id", user["org_id"]).execute().data or []
    return {"taken": _symbol_taken_detail(db, user, school_id, cur[0].get("symbol") if cur else None, symbol)}


def _cancel_future_calendar_events(db, org_id: str, school_id: str) -> None:
    """Marks a recycle-bin school's future scheduled meetings cancelled in Outlook. Non-fatal."""
    try:
        today = datetime.now(timezone.utc).date().isoformat()
        future = db.table("meetings").select("*").eq("school_id", school_id).gte("meeting_date", today).eq("status", "scheduled").execute()
        for m in (future.data or []):
            if m.get("calendar_sync"):
                with graph_client.calendar_sync_lock(db, m["id"]) as acquired:
                    if acquired:
                        subject = _build_meeting_subject(db, school_id, m.get("participants"), m.get("primary_contact_key"), m.get("meeting_service_type"))
                        subject = f"[{MEETING_STATUS_LABELS.get('cancelled', 'בוטלה')}] {subject}"
                        sync_map = graph_client.sync_meeting_update(
                            db, org_id, m, m["calendar_sync"], subject,
                            show_as="free", clear_attendees=True,
                        )
                        graph_client.persist_calendar_sync(db, m["id"], sync_map)
    except Exception as exc:
        logger.warning("calendar cancel-sync failed for deleted school %s (non-fatal): %s", school_id, exc)


def _soft_delete_school(db, school_id: str, org_id: str, actor_id: str, source: str | None,
                       request_id: str | None = None) -> str:
    """Deleting a client school. A school in the national directory goes back to it (status
    'directory': every meeting and detail kept, reachable by everyone, "add to the client list"
    brings it back); only a school the directory doesn't know goes to the recycle bin.
    Returns the new status."""
    rows = db.table("schools").select("symbol, client_type").eq("id", school_id).eq("org_id", org_id).execute().data or []
    school = rows[0] if rows else {}
    if (school.get("client_type") or "school") == "school" and school_directory.ensure_linked(
        db, org_id, school_id, school.get("symbol"), actor_id,
    ):
        school_directory.return_to_directory(db, school_id, org_id, actor_id, source)
        return "directory"
    db.table("schools").update({
        "status": "pending_deletion",
        "deleted_at": datetime.now(timezone.utc).isoformat(),
        "deleted_by": actor_id,
    }).eq("id", school_id).eq("org_id", org_id).execute()
    school_activity.log_school_activity(
        db, school_id=school_id, org_id=org_id, actor_id=actor_id,
        source=source, action="deleted", request_id=request_id,
    )
    return "pending_deletion"


@router.delete("/{school_id}")
def delete_school(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    if not _check_permission(db, user, "can_delete_schools"):
        raise HTTPException(status_code=403, detail="אין הרשאה למחוק בתי ספר")
    if user["role"] == "advisor":
        assigned = db.table("advisor_schools").select("school_id").eq("advisor_id", user["id"]).eq("school_id", school_id).execute()
        if not assigned.data:
            raise HTTPException(status_code=403, detail="אין גישה לבית ספר זה")
    school_row = db.table("schools").select("name").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_row.data:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
    school_name = school_row.data[0]["name"]
    from datetime import datetime, timezone
    new_status = _soft_delete_school(db, school_id, user["org_id"], user["id"], None)

    # Cancel the Outlook events for a recycle-bin school's future meetings — they shouldn't keep
    # sitting on advisors' calendars. Restoring the school re-creates them; the meeting DB rows are
    # untouched. A school returned to the directory stays fully usable (its meetings show and
    # work there, and "add to the client list" recreates nothing), so its events are left alone.
    if new_status == "pending_deletion":
        _cancel_future_calendar_events(db, user["org_id"], school_id)

    try:
        owner_ids = [r["id"] for r in (db.table("profiles").select("id").eq("role", "owner").eq("org_id", user["org_id"]).execute().data or [])]
        notif_rows = [{
            "recipient_id": oid,
            "type": "school_deleted",
            "data": {
                "title": (
                    f'{user.get("full_name", "מנהל")} הסיר את בית הספר {school_name} מרשימת הלקוחות (הוחזר למאגר בתי הספר)'
                    if new_status == "directory"
                    else f'{user.get("full_name", "מנהל")} העביר את בית הספר {school_name} לסל המחזור'
                ),
                "school_name": school_name,
                "sender_name": user.get("full_name", ""),
            }
        } for oid in owner_ids if oid != user["id"]]
        _create_notifications(db, notif_rows, pref_key="notify_school_deleted")
    except Exception as exc:
        logger.warning("school_deleted notification failed (non-fatal): %s", exc)
    return {"ok": True, "status": new_status}



@router.post("/{school_id}/restore")
def restore_school(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    if user["role"] != "owner":
        raise HTTPException(status_code=403, detail="רק בעלים יכולים לשחזר בית ספר")
    for attempt in range(2):
        try:
            db = get_admin_client()
            restored = db.table("schools").update({
                "status": "active",
                "deleted_at": None,
                "restored_by": user["id"],
                # A restored "historical" import stub becomes a normal active school.
                "created_via": None,
            }).eq("id", school_id).eq("org_id", user["org_id"]).execute()
            if restored.data:
                school_activity.log_school_activity(
                    db, school_id=school_id, org_id=user["org_id"], actor_id=user["id"],
                    source=None, action="restored",
                )
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשחזור בית הספר — נסה שוב")

    # Non-fatal: notify assigned advisors that the school was restored
    try:
        db = get_admin_client()
        school_row = db.table("schools").select("name").eq("id", school_id).execute()
        school_name = school_row.data[0]["name"] if school_row.data else "בית ספר"
        advisor_rows = db.table("advisor_schools").select("advisor_id").eq("school_id", school_id).execute()
        advisor_ids = [r["advisor_id"] for r in (advisor_rows.data or [])]
        notif_rows = [{
            "recipient_id": aid,
            "type": "advisor_assigned",
            "school_id": school_id,
            "data": {
                "title": f"בית הספר {school_name} שוחזר על ידי הבעלים והוחזר לטיפולך",
                "school_name": school_name,
                "sender_name": user.get("full_name", ""),
                "deeplink": f"/school/{school_id}",
            }
        } for aid in advisor_ids]
        _create_notifications(db, notif_rows, pref_key="notify_advisor_assignment")
    except Exception as exc:
        logger.warning("restore_school advisor notification failed (non-fatal): %s", exc)

    # Restore Outlook events for this school's future meetings that were soft-cancelled
    # (marked "[בוטלה]" + showAs=free) when the school was deleted — reviving the same
    # event rather than creating a duplicate, same as any cancelled->scheduled transition.
    try:
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date().isoformat()
        future = db.table("meetings").select("*").eq("school_id", school_id).gte("meeting_date", today).eq("status", "scheduled").execute()
        for m in (future.data or []):
            calendar_sync = m.get("calendar_sync") or {}
            was_soft_cancelled = any(v.get("status") == "soft_cancelled" for v in calendar_sync.values())
            if calendar_sync and not was_soft_cancelled:
                continue  # already synced normally (wasn't touched by the delete flow)
            with graph_client.calendar_sync_lock(db, m["id"]) as acquired:
                if acquired:
                    subject = _build_meeting_subject(db, school_id, m.get("participants"), m.get("primary_contact_key"), m.get("meeting_service_type"))
                    if was_soft_cancelled:
                        sync_map = graph_client.sync_meeting_update(db, user["org_id"], m, calendar_sync, subject, show_as="busy", clear_attendees=False)
                    else:
                        sync_map = graph_client.sync_meeting_create(db, user["org_id"], m, subject)
                    if sync_map:
                        graph_client.persist_calendar_sync(db, m["id"], sync_map)
    except Exception as exc:
        logger.warning("calendar re-sync failed for restored school %s (non-fatal): %s", school_id, exc)

    return {"ok": True}


# ---------------------------------------------------------------------------
# School year admin data (מסך ניהול → בתי ספר: מחירים, חוזים, תשלומים)
# ---------------------------------------------------------------------------

def _advisor_has_school_access(db, user: dict, school_id: str) -> bool:
    """Whether an advisor (non-manager) may view/edit this school's data."""
    school_row = (
        db.table("schools")
        .select("restrict_access_to")
        .eq("id", school_id)
        .eq("org_id", user["org_id"])
        .execute()
    )
    if not school_row.data:
        return False
    restrict = school_row.data[0].get("restrict_access_to")
    if restrict is None:
        return True
    if user.get("role") == "advisor" and admin_access.opens_every_school_card(db, user):
        return True
    if user["id"] in restrict:
        return True
    assigned = (
        db.table("advisor_schools")
        .select("school_id")
        .eq("advisor_id", user["id"])
        .eq("school_id", school_id)
        .execute()
    )
    return bool(assigned.data)


def _require_school_in_org(db, user: dict, school_id: str) -> None:
    """Raises 404 unless `school_id` belongs to the caller's org. For advisor-role callers,
    also raises 403 unless they have assignment/restrict_access_to access to the school.
    Use this on every owner/manager branch that currently skips an org check — mirrors the
    pattern already used by `_advisor_has_school_access` / `update_school` / `get_school`."""
    school_row = db.table("schools").select("id, restrict_access_to").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_row.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    if not _caller_has_school_access(db, user, school_row.data[0]):
        raise HTTPException(status_code=403, detail="אין גישה לבית ספר זה")


def _attach_updater_names(db, rows: list[dict]) -> None:
    """Non-fatal enrichment: resolve order_amount_gefen_updated_by → full_name."""
    updater_ids = list({r["order_amount_gefen_updated_by"] for r in rows if r.get("order_amount_gefen_updated_by")})
    if not updater_ids:
        return
    try:
        p_rows = db.table("profiles").select("id, full_name").in_("id", updater_ids).execute()
        names_map = {p["id"]: p["full_name"] for p in (p_rows.data or [])}
        for r in rows:
            uid = r.get("order_amount_gefen_updated_by")
            r["order_amount_gefen_updated_by_name"] = names_map.get(uid) if uid else None
    except Exception as exc:
        logger.warning("profile enrichment for year_admin_data failed (non-fatal): %s", exc)


def _fill_inherited_year_admin(db, rows: list[dict], academic_year: str) -> None:
    """Fills client_status / service_type on year-admin-data rows returned to the client
    with the carry-forward value (most recent earlier year), exactly like the GET does,
    when the row's own value is empty. Never overrides an explicit value and never writes
    to the DB — it only shapes the response. Every endpoint that returns a
    school_year_admin_data row MUST pass it through here: the frontend merges/replaces its
    state with the response, so a raw row (nulls for inherited fields) used to wipe
    "סוג שירות"/"סטטוס לקוח" from the screen after any other ליווי field was saved.
    Non-fatal."""
    rows = [r for r in rows if r and r.get("school_id")]
    if not rows:
        return
    try:
        resolved = resolve_inherited_year_admin(db, [r["school_id"] for r in rows], academic_year)
        for r in rows:
            fields = resolved.get(r["school_id"], {})
            for f in INHERITED_YEAR_ADMIN_FIELDS:
                if r.get(f) in (None, "") and fields.get(f) not in (None, ""):
                    r[f] = fields[f]
    except Exception as exc:
        logger.warning("year_admin_data inheritance fill failed (non-fatal): %s", exc)


@router.get("/year-admin-data")
def list_year_admin_data(
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str = DEFAULT_ACADEMIC_YEAR,
):
    # Also an advisor granted ניהול → בתי ספר — then without any financial field (end of function).
    admin_access.require_admin_access(get_admin_client(), user, "admin_tab_schools")
    data = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            # Scoped to the caller's org via an inner join on schools (DB-side filter, no
            # id list in the URL), and paged past PostgREST's 1,000-row cap.
            data = _fetch_all_rows(
                db.table("school_year_admin_data")
                .select("*, schools!inner(org_id)")
                .eq("academic_year", academic_year)
                .eq("schools.org_id", user["org_id"]),
                order_col="school_id",
            )
            for r in data:
                r.pop("schools", None)
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_year_admin_data attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("list_year_admin_data failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    _attach_updater_names(db, data)
    result = {r["school_id"]: r for r in data}

    # Carry-forward: client_status / service_type inherit from the most recent earlier year
    # for any school without an explicit value in `academic_year`. Non-fatal.
    try:
        earlier = _fetch_all_rows(
            db.table("school_year_admin_data")
            .select("id, school_id, schools!inner(org_id)")
            .in_("academic_year", ACADEMIC_YEARS[: ACADEMIC_YEARS.index(academic_year)] or [])
            .eq("schools.org_id", user["org_id"]),
            order_col="id",
        ) if academic_year in ACADEMIC_YEARS else []
        inherit_ids = {r["school_id"] for r in (earlier or [])} | set(result.keys())
        if inherit_ids:
            merge_inherited_year_admin(
                result, resolve_inherited_year_admin(db, inherit_ids, academic_year), academic_year
            )
    except Exception as exc:
        logger.warning("list_year_admin_data inheritance merge failed (non-fatal): %s", exc)

    # "חשבונות במערכת גפן" of this year for every school of the org (inherited / fallback
    # resolved) — the admin table's column follows its year selector. Non-fatal.
    try:
        org_schools = _fetch_all_rows(
            db.table("schools").select("id, stage").eq("org_id", user["org_id"]), order_col="id",
        ) or []
        for sid, entries in gefen_accounts.resolve_year_accounts_bulk(db, org_schools, academic_year).items():
            result.setdefault(sid, {"school_id": sid, "academic_year": academic_year})["resolved_gefen_accounts"] = entries
    except Exception as exc:
        logger.warning("list_year_admin_data gefen accounts enrichment failed (non-fatal): %s", exc)

    # "מכתב בקרה" of this year (control letters are per academic year) — the admin table's
    # control-letter columns follow its year selector. Non-fatal.
    try:
        cl_rows = _fetch_all_rows(
            db.table("control_letters")
            .select("school_id, division_type, received_date, days_to_answer, status, notes, "
                    "original_letter_file_name, response_letter_file_name, schools!inner(org_id)")
            .eq("academic_year", academic_year)
            .eq("schools.org_id", user["org_id"]),
            order_col="school_id",
        ) or []
        for r in cl_rows:
            r.pop("schools", None)
            entry = result.setdefault(r["school_id"], {"school_id": r["school_id"], "academic_year": academic_year})
            entry.setdefault("control_letters", []).append(r)
    except Exception as exc:
        logger.warning("list_year_admin_data control letters enrichment failed (non-fatal): %s", exc)

    # "משתתפים קבועים" carried forward from an earlier year (meeting_participants) for schools whose
    # plan of this year has none — the plan window shows them and a bulk edit keeps them. Non-fatal.
    try:
        need = [sid for sid, r in result.items()
                if not isinstance((r.get("meeting_plan") or {}).get(meeting_participants.KEY), dict)]
        if need and ACADEMIC_YEARS.index(academic_year) > 0:
            for sid, eff in meeting_participants.effective_for_schools(db, need, academic_year).items():
                result[sid]["meeting_participants_effective"] = eff["participants"]
                result[sid]["meeting_participants_from_year"] = eff["from_year"]
    except Exception as exc:
        logger.warning("list_year_admin_data meeting participants enrichment failed (non-fatal): %s", exc)

    if user["role"] == "advisor":
        result = {sid: {k: v for k, v in row.items() if k in admin_access.SCHOOLS_TAB_YEAR_FIELDS}
                  for sid, row in result.items()}
    return result


@router.get("/{school_id}/year-admin-data")
def get_year_admin_data(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str = DEFAULT_ACADEMIC_YEAR,
):
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)

    row = (
        db.table("school_year_admin_data")
        .select("*")
        .eq("school_id", school_id)
        .eq("academic_year", academic_year)
        .execute()
    )
    data = row.data[0] if row.data else {}
    if data:
        _attach_updater_names(db, [data])

    # Carry-forward: fill client_status / service_type from the most recent earlier year
    # when this year's row is missing them (or missing entirely). Non-fatal.
    if not data:
        data = {"school_id": school_id, "academic_year": academic_year}
        _fill_inherited_year_admin(db, [data], academic_year)
        out = {k: v for k, v in data.items() if k in INHERITED_YEAR_ADMIN_FIELDS and v not in (None, "")}
        out.update(_effective_meeting_participants(db, school_id, academic_year))
        return out
    _fill_inherited_year_admin(db, [data], academic_year)
    data.update(_effective_meeting_participants(db, school_id, academic_year))
    return data


def _effective_meeting_participants(db, school_id: str, academic_year: str) -> dict:
    """"משתתפים קבועים" of the school as the year sees them (meeting_participants — carried forward
    from an earlier year when this year's work plan has none). Non-fatal: {} on failure."""
    try:
        eff = meeting_participants.effective_for_schools(db, [school_id], academic_year).get(school_id)
    except Exception as exc:
        logger.warning("meeting participants lookup failed (non-fatal): %s", exc)
        return {}
    if not eff:
        return {"meeting_participants_effective": None, "meeting_participants_from_year": None}
    return {"meeting_participants_effective": eff["participants"], "meeting_participants_from_year": eff["from_year"]}


@router.get("/{school_id}/meeting-participants")
def get_meeting_participants(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str = DEFAULT_ACADEMIC_YEAR,
):
    """The school's fixed participants per meeting type for a year (raw roles / {extra, name}) —
    used to pre-mark participants in direct coordination and in a new staff meeting."""
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    eff = _effective_meeting_participants(db, school_id, academic_year)
    return {"participants": eff.get("meeting_participants_effective"),
            "from_year": eff.get("meeting_participants_from_year")}


# Advisors (non-manager) may only update the Gefen order amount and the "סגירת שנה" fields
# from the school card — every other admin-table field is manager+ only. Shared by the
# single-row and bulk year-admin-data endpoints so there is one source of truth for this gate.
_YEAR_ADMIN_ADVISOR_ALLOWED_FIELDS = {
    "order_amount_gefen",
    "closure_parents_status", "closure_authority_status",
}

# The card's "פרטי ליווי" + "יועצים מלווים" fields — also open to an advisor who edits the card
# directly (decided 2026-12-28), on the card only (never the admin grid's bulk edit).
_YEAR_ADMIN_DIRECT_EDIT_FIELDS = _YEAR_ADMIN_ADVISOR_ALLOWED_FIELDS | {
    "client_status", "service_type", "order_method", "order_method_other_text", "meeting_plan",
    *(f"meeting_{kind}_{t}" for kind in ("allocation", "duration") for t in ("gefen", "current", "district")),
}


def _edits_card_directly(db, user: dict, school_id: str) -> bool:
    """An advisor with "can_edit_school_directly" on a school they have access to (decided
    2026-12-28: any school whose card they can open, not only one they accompany). The one
    rule of every direct-edit path. Owners/managers are checked by their callers."""
    if user["role"] != "advisor" or not _check_permission(db, user, "can_edit_school_directly"):
        return False
    return _advisor_has_school_access(db, user, school_id)


def _require_direct_edit(db, user: dict, school_id: str) -> None:
    """403 unless a non-manager caller edits this school directly (_edits_card_directly)."""
    if not _check_permission(db, user, "can_edit_school_directly"):
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")
    if not _advisor_has_school_access(db, user, school_id):
        raise HTTPException(status_code=403, detail="אין גישה לבית ספר זה")


def _require_advisors_editor(db, user: dict, school_id: str) -> None:
    """The school's accompanying advisors: owner/manager, or an advisor who edits the card directly."""
    if user["role"] in ("owner", "manager"):
        school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
        if not school_check.data:
            raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
        return
    if not _edits_card_directly(db, user, school_id):
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")


def _check_year_admin_field_access(db, user: dict, school_id: str, fields: set[str], card: bool = False) -> None:
    """Raises HTTPException(403/404) if `user` may not write `fields` on this school's year-admin-data row.
    `card` = a save from the school card, where a direct-edit advisor may also write its ליווי fields."""
    if user["role"] in ("owner", "manager"):
        school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
        if not school_check.data:
            raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
        return
    if not _advisor_has_school_access(db, user, school_id):
        raise HTTPException(status_code=403, detail="אין גישה לבית ספר זה")
    extra = fields - _YEAR_ADMIN_ADVISOR_ALLOWED_FIELDS
    # "הרשאות ניהול" → בתי ספר → "עריכה מלאה": every non-financial field, from the card or the
    # admin grid (single cell or bulk) — admin_access.SCHOOLS_EDIT_YEAR_FIELDS.
    if extra and not (extra - admin_access.SCHOOLS_EDIT_YEAR_FIELDS) and admin_access.has_admin_access(
            db, user, "admin_schools_edit"):
        return
    if extra and not (extra - admin_access.TASKS_EDIT_YEAR_FIELDS) and admin_access.has_admin_access(
            db, user, "admin_tasks_manage"):
        return
    if extra and not (card and not (extra - _YEAR_ADMIN_DIRECT_EDIT_FIELDS) and _edits_card_directly(db, user, school_id)):
        raise HTTPException(status_code=403, detail="אין הרשאה לעדכן שדות אלו")


@router.put("/{school_id}/year-admin-data")
def upsert_year_admin_data(
    school_id: str,
    body: SchoolYearAdminDataIn,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str = DEFAULT_ACADEMIC_YEAR,
    x_client_surface: Annotated[str | None, Header()] = None,
):
    from datetime import datetime, timezone

    for attempt in range(2):
        try:
            db = get_admin_client()
            _check_year_admin_field_access(db, user, school_id, set(body.model_fields_set), card=True)

            update_data = body.model_dump(exclude_unset=True)

            old_row = (
                db.table("school_year_admin_data")
                .select("school_id, " + ", ".join(school_activity.TRACKED_YEAR_FIELDS))
                .eq("school_id", school_id)
                .eq("academic_year", academic_year)
                .execute()
            )
            old_amount = old_row.data[0]["order_amount_gefen"] if old_row.data else None
            activity_before = dict(old_row.data[0]) if old_row.data else {"school_id": school_id}
            _fill_inherited_year_admin(db, [activity_before], academic_year)
            if "order_amount_gefen" in update_data and update_data["order_amount_gefen"] != old_amount:
                update_data["order_amount_gefen_updated_by"] = user["id"]
                update_data["order_amount_gefen_updated_at"] = datetime.now(timezone.utc).isoformat()

            update_data["school_id"] = school_id
            update_data["academic_year"] = academic_year
            update_data["updated_at"] = datetime.now(timezone.utc).isoformat()

            row = (
                db.table("school_year_admin_data")
                .upsert(update_data, on_conflict="school_id,academic_year")
                .execute()
            )
            data = row.data[0] if row.data else update_data
            _attach_updater_names(db, [data])
            _fill_inherited_year_admin(db, [data], academic_year)
            school_activity.log_school_activity(
                db, school_id=school_id, org_id=user["org_id"], actor_id=user["id"],
                source=school_activity.client_surface(x_client_surface), action="updated",
                before=activity_before, after=data, fields=school_activity.TRACKED_YEAR_FIELDS,
                academic_year=academic_year,
            )
            return data
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("upsert_year_admin_data attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("upsert_year_admin_data failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.put("/year-admin-data/bulk")
def bulk_upsert_year_admin_data(
    body: BulkYearAdminDataIn,
    user: Annotated[dict, Depends(get_current_user)],
    x_client_surface: Annotated[str | None, Header()] = None,
):
    """Applies one field+value to many schools' year-admin-data rows in a single upsert call.
    Each item carries its own `value` (not a single shared value) so the exact same endpoint
    serves both the forward bulk-apply (same new value for everyone) and the undo/revert
    (each school's own previous value) used by AdminPage's bulk-edit feature."""
    if body.field not in SchoolYearAdminDataIn.model_fields:
        raise HTTPException(status_code=400, detail="שדה לא תקין")
    if not body.items:
        raise HTTPException(status_code=400, detail="לא נבחרו בתי ספר")

    for attempt in range(2):
        try:
            db = get_admin_client()
            ok_items: list[BulkYearAdminFieldItem] = []
            failed: list[dict] = []
            for item in body.items:
                try:
                    _check_year_admin_field_access(db, user, item.school_id, {body.field})
                    ok_items.append(item)
                except HTTPException as exc:
                    failed.append({"school_id": item.school_id, "error": exc.detail})

            if not ok_items:
                return {"field": body.field, "academic_year": body.academic_year, "updated": [], "failed": failed}
            if body.field == "meeting_plan":
                try:
                    ok_items = [BulkYearAdminFieldItem(school_id=i.school_id, value=meeting_plan.normalize_plan(i.value))
                                for i in ok_items]
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail="תוכנית העבודה לא תקינה")

            tracked = body.field in school_activity.TRACKED_YEAR_FIELDS
            before_by_school: dict = {}
            if tracked:
                try:
                    ok_ids = [item.school_id for item in ok_items]
                    prev = (
                        db.table("school_year_admin_data")
                        .select("school_id, " + ", ".join(school_activity.TRACKED_YEAR_FIELDS))
                        .eq("academic_year", body.academic_year)
                        .in_("school_id", ok_ids)
                        .execute()
                    ).data or []
                    before_by_school = {sid: {"school_id": sid} for sid in ok_ids}
                    before_by_school.update({r["school_id"]: dict(r) for r in prev})
                    _fill_inherited_year_admin(db, list(before_by_school.values()), body.academic_year)
                except Exception as exc:
                    logger.warning("year admin activity before-state read failed (non-fatal): %s", exc)
                    before_by_school = {}

            now = datetime.now(timezone.utc).isoformat()
            rows = [
                {
                    "school_id": item.school_id,
                    "academic_year": body.academic_year,
                    body.field: item.value,
                    "updated_at": now,
                }
                for item in ok_items
            ]
            res = (
                db.table("school_year_admin_data")
                .upsert(rows, on_conflict="school_id,academic_year")
                .execute()
            )
            data_by_school = {r["school_id"]: r for r in (res.data or [])}
            _attach_updater_names(db, list(data_by_school.values()))
            _fill_inherited_year_admin(db, list(data_by_school.values()), body.academic_year)
            updated = [{"school_id": sid, "data": d} for sid, d in data_by_school.items()]
            if tracked:
                school_activity.log_school_activity_bulk(db, [
                    dict(school_id=sid, org_id=user["org_id"], actor_id=user["id"],
                         source=school_activity.client_surface(x_client_surface), action="updated",
                         before=before_by_school.get(sid), after={body.field: d.get(body.field)},
                         fields=school_activity.TRACKED_YEAR_FIELDS, academic_year=body.academic_year)
                    for sid, d in data_by_school.items()
                ])
            return {"field": body.field, "academic_year": body.academic_year, "updated": updated, "failed": failed}
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("bulk_upsert_year_admin_data attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("bulk_upsert_year_admin_data failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.post("/{school_id}/year-admin-data/contract-file")
async def upload_contract_file(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    file: UploadFile = File(...),
    academic_year: str = DEFAULT_ACADEMIC_YEAR,
):
    import secrets
    import shutil
    import tempfile

    _require_manager(user)
    if academic_year not in ACADEMIC_YEARS:
        raise HTTPException(status_code=400, detail="שנת לימודים לא מוכרת")
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)

    run_dir = Path(tempfile.mkdtemp(prefix=f"contract_{school_id}_"))
    try:
        suffix = Path(file.filename or "").suffix
        suffix = suffix if suffix.isascii() else ""  # storage rejects a Hebrew suffix ("חוזה.סופי")
        dest = run_dir / f"contract{suffix}"
        dest.write_bytes(await file.read())
        # Storage keys must be ASCII — the Hebrew year (תשפ"ו) was rejected, so no upload ever worked.
        year_key = get_academic_year_date_range(academic_year)[0].year
        storage_key = f"contracts/{school_id}/{year_key}/{secrets.token_hex(8)}{suffix}"
        db.storage.from_("check-files").upload(storage_key, dest.read_bytes())
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)

    row = (
        db.table("school_year_admin_data")
        .upsert(
            {
                "school_id": school_id,
                "academic_year": academic_year,
                "contract_file_storage_key": storage_key,
                "contract_file_name": file.filename,
            },
            on_conflict="school_id,academic_year",
        )
        .execute()
    )
    data = row.data[0] if row.data else {"contract_file_storage_key": storage_key, "contract_file_name": file.filename}
    _fill_inherited_year_admin(db, [data], academic_year)
    return data


@router.get("/{school_id}/year-admin-data/contract-file")
def download_contract_file(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str = DEFAULT_ACADEMIC_YEAR,
):
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)

    row = (
        db.table("school_year_admin_data")
        .select("contract_file_storage_key, contract_file_name")
        .eq("school_id", school_id)
        .eq("academic_year", academic_year)
        .execute()
    )
    if not row.data or not row.data[0].get("contract_file_storage_key"):
        raise HTTPException(status_code=404, detail="לא הועלה קובץ חוזה")

    storage_key = row.data[0]["contract_file_storage_key"]
    filename = row.data[0].get("contract_file_name") or "contract"
    content = db.storage.from_("check-files").download(storage_key)
    # HTTP headers must be ASCII — a raw Hebrew file name broke the download (500).
    import urllib.parse
    suffix = Path(filename).suffix
    ascii_fallback = f"contract{suffix if suffix.isascii() else ''}"  # "חוזה.סופי" has a Hebrew suffix
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{urllib.parse.quote(filename)}"},
    )


def _control_letter_year(academic_year: str | None) -> str:
    # No year = a tab loaded before letters became per year: it meant "the" letter, i.e. the
    # one being handled now — the latest ended year (never the live, still-locked year, which
    # would refuse its saves and show it an empty letter).
    if academic_year is None:
        academic_year = latest_ended_academic_year() or DEFAULT_ACADEMIC_YEAR
    if academic_year not in ACADEMIC_YEARS:
        raise HTTPException(status_code=400, detail="שנת לימודים לא מוכרת")
    return academic_year


def _require_control_letter_year_ended(academic_year: str) -> None:
    """A year's control letter arrives only after the year ends, so its data may be written
    only from Sep 1 of the next year (has_academic_year_ended). Mirrored client-side by
    ControlLetterTab / FieldMetricEditor (disabled controls + the same hover text)."""
    if not has_academic_year_ended(academic_year):
        previous = get_previous_academic_year(academic_year)
        message = f"ניתן יהיה לעדכן נתונים של מכתב הבקרה של שנת הלימודים {academic_year} רק לאחר סיומה."
        if previous:
            message += (f" במידה וברצונכם לעדכן נתונים עבור מכתב הבקרה של שנת הלימודים {previous}"
                        " אנא החליפו שנת לימודים בחלק העליון של העמוד מצד שמאל.")
        raise HTTPException(status_code=409, detail={"code": "control_letter_year_open", "message": message})


@router.get("/{school_id}/control-letters")
def list_control_letters(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str | None = None,
):
    academic_year = _control_letter_year(academic_year)
    for attempt in range(2):
        try:
            db = get_admin_client()
            _require_school_in_org(db, user, school_id)
            rows = (
                db.table("control_letters").select("*")
                .eq("school_id", school_id).eq("academic_year", academic_year)
                .execute()
            )
            return rows.data or []
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_control_letters attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("list_control_letters failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.put("/{school_id}/control-letters/{division_type}")
def upsert_control_letter(
    school_id: str,
    division_type: str,
    body: ControlLetterIn,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str | None = None,
):
    academic_year = _control_letter_year(academic_year)
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    _require_control_letter_year_ended(academic_year)

    update_data = body.model_dump(exclude_unset=True)
    update_data["school_id"] = school_id
    update_data["division_type"] = division_type
    update_data["academic_year"] = academic_year

    row = (
        db.table("control_letters")
        .upsert(update_data, on_conflict="school_id,division_type,academic_year")
        .execute()
    )
    return row.data[0] if row.data else update_data


def _upload_control_letter_file(school_id: str, division_type: str, user: dict, file: UploadFile, kind: str, academic_year: str | None):
    import shutil
    import tempfile

    academic_year = _control_letter_year(academic_year)
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    _require_control_letter_year_ended(academic_year)

    suffix = Path(file.filename or "").suffix.lower()
    if suffix != ".pdf":
        raise HTTPException(status_code=400, detail="ניתן להעלות קובצי PDF בלבד")

    run_dir = Path(tempfile.mkdtemp(prefix=f"control_letter_{school_id}_"))
    try:
        dest = run_dir / f"{kind}.pdf"
        content = file.file.read()
        dest.write_bytes(content)
        # Hebrew year labels contain a quote; the year's start keeps the key ASCII.
        year_key = get_academic_year_date_range(academic_year)[0].year
        storage_key = f"control-letters/{school_id}/{year_key}/{division_type}/{kind}/{secrets.token_hex(8)}.pdf"
        db.storage.from_("check-files").upload(storage_key, dest.read_bytes())
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)

    update_data = {
        "school_id": school_id,
        "division_type": division_type,
        "academic_year": academic_year,
        f"{kind}_letter_storage_key": storage_key,
        f"{kind}_letter_file_name": file.filename,
    }
    row = (
        db.table("control_letters")
        .upsert(update_data, on_conflict="school_id,division_type,academic_year")
        .execute()
    )
    return row.data[0] if row.data else update_data


def _download_control_letter_file(school_id: str, division_type: str, user: dict, kind: str, academic_year: str | None):
    academic_year = _control_letter_year(academic_year)
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)

    row = (
        db.table("control_letters")
        .select(f"{kind}_letter_storage_key, {kind}_letter_file_name")
        .eq("school_id", school_id)
        .eq("division_type", division_type)
        .eq("academic_year", academic_year)
        .execute()
    )
    storage_key = row.data[0].get(f"{kind}_letter_storage_key") if row.data else None
    if not storage_key:
        raise HTTPException(status_code=404, detail="לא הועלה קובץ")

    import urllib.parse

    filename = row.data[0].get(f"{kind}_letter_file_name") or f"{kind}.pdf"
    content = db.storage.from_("check-files").download(storage_key)
    # RFC 5987 filename* — a raw Hebrew name in a header can't be latin-1 encoded and the
    # response failed (500), so clicking a letter's name downloaded nothing.
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=\"{kind}.pdf\"; filename*=UTF-8''{urllib.parse.quote(filename)}"},
    )


def _delete_control_letter_file(school_id: str, division_type: str, user: dict, kind: str, academic_year: str | None):
    academic_year = _control_letter_year(academic_year)
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    _require_control_letter_year_ended(academic_year)

    row = (
        db.table("control_letters")
        .update({f"{kind}_letter_storage_key": None, f"{kind}_letter_file_name": None})
        .eq("school_id", school_id)
        .eq("division_type", division_type)
        .eq("academic_year", academic_year)
        .execute()
    )
    return row.data[0] if row.data else {}


@router.post("/{school_id}/control-letters/{division_type}/original-file")
async def upload_control_letter_original_file(
    school_id: str,
    division_type: str,
    user: Annotated[dict, Depends(get_current_user)],
    file: UploadFile = File(...),
    academic_year: str | None = None,
):
    return _upload_control_letter_file(school_id, division_type, user, file, "original", academic_year)


@router.get("/{school_id}/control-letters/{division_type}/original-file")
def download_control_letter_original_file(
    school_id: str,
    division_type: str,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str | None = None,
):
    return _download_control_letter_file(school_id, division_type, user, "original", academic_year)


@router.delete("/{school_id}/control-letters/{division_type}/original-file")
def delete_control_letter_original_file(
    school_id: str,
    division_type: str,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str | None = None,
):
    return _delete_control_letter_file(school_id, division_type, user, "original", academic_year)


@router.post("/{school_id}/control-letters/{division_type}/response-file")
async def upload_control_letter_response_file(
    school_id: str,
    division_type: str,
    user: Annotated[dict, Depends(get_current_user)],
    file: UploadFile = File(...),
    academic_year: str | None = None,
):
    return _upload_control_letter_file(school_id, division_type, user, file, "response", academic_year)


@router.get("/{school_id}/control-letters/{division_type}/response-file")
def download_control_letter_response_file(
    school_id: str,
    division_type: str,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str | None = None,
):
    return _download_control_letter_file(school_id, division_type, user, "response", academic_year)


@router.delete("/{school_id}/control-letters/{division_type}/response-file")
def delete_control_letter_response_file(
    school_id: str,
    division_type: str,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str | None = None,
):
    return _delete_control_letter_file(school_id, division_type, user, "response", academic_year)


@router.post("/collection/gefen-organized-check")
async def gefen_organized_check(
    user: Annotated[dict, Depends(get_current_user)],
    file: UploadFile = File(...),
    academic_year: str = DEFAULT_ACADEMIC_YEAR,
):
    """Parse a "גפן-ספקים" export, sum ordered amounts per school symbol (column F),
    and compare against each relevant school's order_amount_gefen ("מחיר כולל מע"מ").
    Relevant = client_status == "active" and "private" in order_method.
    """
    import shutil
    import tempfile
    from datetime import datetime, timezone

    _require_manager(user)

    run_dir = Path(tempfile.mkdtemp(prefix="gefen_organized_"))
    try:
        dest = run_dir / (file.filename or "gefen_suppliers.xlsx")
        dest.write_bytes(await file.read())
        wb = load_workbook(dest, data_only=True, read_only=True)
        ws = wb.active

        totals: dict[str, float] = {}
        for row in ws.iter_rows(min_row=2):
            symbol_cell = row[5].value if len(row) > 5 else None  # column F
            amount_cell = row[31].value if len(row) > 31 else None  # column AF
            status_cell = row[34].value if len(row) > 34 else None  # column AI — "סטטוס הזמנה"
            if symbol_cell is None:
                continue
            if isinstance(status_cell, str) and status_cell.strip() == 'ההזמנה בוטלה ע"י המוסד':
                continue
            try:
                symbol = str(int(float(symbol_cell))).strip()
            except (TypeError, ValueError):
                continue
            try:
                amount = float(amount_cell) if amount_cell not in (None, "") else 0.0
            except (TypeError, ValueError):
                amount = 0.0
            totals[symbol] = totals.get(symbol, 0.0) + amount
        wb.close()
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)

    for attempt in range(2):
        try:
            db = get_admin_client()
            schools_rows = _fetch_all_rows(
                db.table("schools").select("id, symbol").eq("status", "active").eq("org_id", user["org_id"]),
                order_col="id",
            )
            yad_rows = _fetch_all_rows(
                db.table("school_year_admin_data")
                .select("school_id, client_status, order_method, order_amount_gefen, schools!inner(org_id)")
                .eq("academic_year", academic_year)
                .eq("schools.org_id", user["org_id"]),
                order_col="school_id",
            )
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("gefen_organized_check attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("gefen_organized_check failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    yad_by_school = {r["school_id"]: r for r in yad_rows}
    # client_status carries forward from earlier years (same rule as the collection table),
    # so a school "active" only by inheritance must still be checked. Non-fatal.
    try:
        merge_inherited_year_admin(
            yad_by_school,
            resolve_inherited_year_admin(db, [s["id"] for s in schools_rows], academic_year),
            academic_year,
        )
    except Exception as exc:
        logger.warning("gefen_organized_check inheritance merge failed (non-fatal): %s", exc)
    now_iso = datetime.now(timezone.utc).isoformat()
    result_map: dict[str, dict] = {}

    for school in schools_rows:
        yad = yad_by_school.get(school["id"], {})
        if yad.get("client_status") != "active" or "private" not in (yad.get("order_method") or []):
            continue

        symbol = str(school.get("symbol") or "").strip()
        checked_amount = totals.get(symbol, 0.0)
        order_amount = yad.get("order_amount_gefen")
        matched = bool(order_amount) and order_amount > 0 and checked_amount == order_amount

        update_data = {
            "school_id": school["id"],
            "academic_year": academic_year,
            "gefen_organized_matched": matched,
            "gefen_organized_checked_amount": checked_amount,
            "gefen_organized_checked_at": now_iso,
            "gefen_organized_uploaded_file_name": file.filename,
        }
        row = db.table("school_year_admin_data").upsert(update_data, on_conflict="school_id,academic_year").execute()
        result_map[school["id"]] = row.data[0] if row.data else update_data

    _fill_inherited_year_admin(db, list(result_map.values()), academic_year)
    return result_map


class GefenOrganizedMismatchRow(BaseModel):
    name: str
    authority: str | None = None
    symbol: str | None = None
    order_amount: float = 0
    checked_amount: float = 0


class GefenOrganizedMismatchExportIn(BaseModel):
    rows: list[GefenOrganizedMismatchRow]
    academic_year: str = DEFAULT_ACADEMIC_YEAR


@router.post("/collection/gefen-organized-mismatches-export")
def export_gefen_organized_mismatches(
    body: GefenOrganizedMismatchExportIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    _require_manager(user)

    wb = Workbook()
    ws = wb.active
    ws.title = "גפן מסודר - אי התאמות"
    ws.sheet_view.rightToLeft = True
    ws.append(["שם מוסד", "סמל מוסד", "בעלות", 'מחיר כולל מע"מ', "גובה הזמנה בפועל", "פער"])
    for r in body.rows:
        ws.append([r.name, r.symbol, r.authority, r.order_amount, r.checked_amount, r.checked_amount - r.order_amount])
    for row in ws.iter_rows(min_row=2, min_col=4, max_col=6):
        for cell in row:
            cell.number_format = "#,##0"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    # HTTP headers must be ASCII — the Hebrew academic year breaks Content-Disposition
    # entirely if embedded raw. RFC 5987's filename* handles non-ASCII names correctly
    # (with an ASCII fallback for older clients).
    import urllib.parse
    filename = f"gefen-organized-mismatches-{body.academic_year}.xlsx"
    encoded_name = urllib.parse.quote(filename)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=\"gefen-organized-mismatches.xlsx\"; filename*=UTF-8''{encoded_name}"},
    )


# ---------------------------------------------------------------------------
# Gefen accounts (divisions)
# ---------------------------------------------------------------------------

@router.get("/{school_id}/accounts")
def list_accounts(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    for attempt in range(2):
        try:
            db = get_admin_client()
            school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
            if not school_check.data:
                raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
            rows = (
                db.table("gefen_accounts")
                .select("*")
                .eq("school_id", school_id)
                .order("division_type")
                .execute()
            )
            return rows.data
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_accounts attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_accounts failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.post("/{school_id}/accounts")
def create_account(
    school_id: str,
    body: GefenAccountIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Legacy single-account add (browser tabs loaded before the accounts editor existed) —
    adds the account to the current academic year's list."""
    if user["role"] not in ("owner", "manager", "advisor"):
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")
    if body.division_type not in DIVISION_LABELS:
        raise HTTPException(status_code=400, detail="סוג חטיבה לא חוקי")
    db = get_admin_client()
    if user["role"] == "advisor":
        if not _check_permission(db, user, "can_add_school"):
            raise HTTPException(status_code=403, detail="אין הרשאה להוסיף חטיבות")
        assigned = db.table("advisor_schools").select("school_id").eq("advisor_id", user["id"]).eq("school_id", school_id).execute()
        if not (assigned.data):
            raise HTTPException(status_code=403, detail="אין גישה לבית ספר זה")
    school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    current = gefen_accounts.resolve_year_accounts(db, school_id, DEFAULT_ACADEMIC_YEAR)
    specs = [{"covers": a["covers"]} for a in current if a["division_type"] != body.division_type]
    specs.append({
        "covers": gefen_accounts.account_covers({"division_type": body.division_type}),
        "finance_software": body.finance_software, "tmura_model": body.tmura_model,
    })
    try:
        _replace_gefen_accounts(db, school_id, DEFAULT_ACADEMIC_YEAR, specs, allow_removal=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    rows = db.table("gefen_accounts").select("*").eq("school_id", school_id).eq("division_type", body.division_type).execute().data
    return rows[0] if rows else {}


@router.put("/{school_id}/accounts/{account_id}")
def update_account(
    school_id: str,
    account_id: str,
    body: GefenAccountIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    _require_manager(user)
    db = get_admin_client()
    school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    data = {k: v for k, v in body.model_dump().items() if k != "division_type" and v is not None}
    row = (
        db.table("gefen_accounts")
        .update(data)
        .eq("id", account_id)
        .eq("school_id", school_id)
        .execute()
    )
    if not row.data:
        raise HTTPException(status_code=404, detail="החטיבה לא נמצאה")
    return row.data[0]


@router.delete("/{school_id}/accounts/{account_id}")
def delete_account(
    school_id: str,
    account_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Legacy single-account removal (manager+) — removes the account from the current
    academic year's list; its catalog row (and checks) stay, as an archive."""
    _require_manager(user)
    db = get_admin_client()
    school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    row = db.table("gefen_accounts").select("division_type").eq("id", account_id).eq("school_id", school_id).execute().data
    if row:
        current = gefen_accounts.resolve_year_accounts(db, school_id, DEFAULT_ACADEMIC_YEAR)
        specs = [{"covers": a["covers"]} for a in current if a["division_type"] != row[0]["division_type"]]
        _replace_gefen_accounts(db, school_id, DEFAULT_ACADEMIC_YEAR, specs, allow_removal=True)
    return {"ok": True}


# Update-request key for one year's Gefen accounts, e.g. 'gefen_accounts@תשפ"ז'.
GEFEN_ACCOUNTS_REQUEST_PREFIX = "gefen_accounts@"


class GefenAccountsRemovalNeedsConfirmation(Exception):
    """The new list drops (or changes the kind of) accounts the year had."""

    def __init__(self, removed: list[dict]):
        super().__init__("confirm_removal")
        self.removed = removed


def _year_explicit_value(db, school_id: str, academic_year: str):
    rows = (
        db.table("school_year_admin_data").select("year_gefen_accounts")
        .eq("school_id", school_id).eq("academic_year", academic_year).execute()
    ).data or []
    return (rows[0] if rows else {}).get("year_gefen_accounts")


def _write_year_accounts(db, school_id: str, academic_year: str, entries: list[dict]) -> None:
    db.table("school_year_admin_data").upsert(
        {"school_id": school_id, "academic_year": academic_year,
         "year_gefen_accounts": [{"division_type": e["division_type"], "covers": e["covers"]} for e in entries]},
        on_conflict="school_id,academic_year",
    ).execute()


def _replace_gefen_accounts(db, school_id: str, academic_year: str, specs: list[dict], allow_removal: bool = False) -> dict:
    """Sets the school's Gefen accounts for `academic_year` to `specs` ({covers,
    finance_software?, tmura_model?}). Dropping an account the year had (or changing its kind)
    raises GefenAccountsRemovalNeedsConfirmation unless `allow_removal` — the caller decides
    who may confirm. Catalog rows are created as needed and never deleted, so a removed
    account's checks stay visible as an archive tab and re-adding it revives the tab. Later
    years that inherit this year's list are frozen to their current value first, so a past
    year's edit never leaks forward. Re-derives schools.stage from the current year."""
    error = gefen_accounts.validate_covers_list([sp.get("covers") for sp in specs])
    if error:
        raise ValueError(error)
    old = gefen_accounts.resolve_year_accounts(db, school_id, academic_year)
    new = gefen_accounts.sort_accounts([
        {"division_type": gefen_accounts.division_type_for(sp["covers"]), "covers": gefen_accounts.normalize_covers(sp["covers"]), "spec": sp}
        for sp in specs
    ])
    new_types = {e["division_type"] for e in new}
    removed = [e for e in old if e["division_type"] not in new_types]
    if removed and not allow_removal:
        view = gefen_accounts.year_view(db, school_id, academic_year)
        counts = {a["division_type"]: a["checks_count"] for a in view["active"]}
        raise GefenAccountsRemovalNeedsConfirmation([
            {"label": gefen_accounts.covers_label(e["covers"]), "checks_count": counts.get(e["division_type"], 0)}
            for e in removed
        ])

    for later in gefen_accounts.years_after(academic_year):
        if _year_explicit_value(db, school_id, later) is None:
            _write_year_accounts(db, school_id, later, gefen_accounts.resolve_year_accounts(db, school_id, later))
    # No earlier year has a value of its own (the school's lists still come from its catalog /
    # stage): pin the earliest year to that, or it would follow the catalog rows added below.
    earlier = gefen_accounts._years_up_to(academic_year)[:-1]
    if earlier and all(_year_explicit_value(db, school_id, y) is None for y in earlier):
        _write_year_accounts(db, school_id, earlier[0], gefen_accounts.resolve_year_accounts(db, school_id, earlier[0]))

    catalog = {a["division_type"]: a for a in gefen_accounts.fetch_accounts(db, school_id)}
    for e in new:
        sp = e["spec"]
        row = {"covers": e["covers"], "custom_label": gefen_accounts.covers_label(e["covers"])}
        for k in ("finance_software", "tmura_model"):
            if sp.get(k) is not None:
                row[k] = sp[k]
        if e["division_type"] in catalog:
            db.table("gefen_accounts").update(row).eq("id", catalog[e["division_type"]]["id"]).execute()
        else:
            db.table("gefen_accounts").insert({"school_id": school_id, "division_type": e["division_type"], **row}).execute()
    _write_year_accounts(db, school_id, academic_year, new)

    current_year = gefen_accounts.resolve_year_accounts(db, school_id, DEFAULT_ACADEMIC_YEAR)
    db.table("schools").update({"stage": gefen_accounts.derive_stage(current_year)}).eq("id", school_id).execute()
    if not catalog and not old and new:
        _rebuild_goals_after_accounts_defined(db, school_id)
    return {"before": old, "after": [{"division_type": e["division_type"], "covers": e["covers"]} for e in new]}


def _rebuild_goals_after_accounts_defined(db, school_id: str) -> None:
    """A school's first accounts were just saved. Its earlier checks were filed under a
    division guessed from report codes (יסודי vs חט"ב can't be told apart) and wrote no goals
    (analyze_router._maybe_auto_update_goals skips a school with no accounts). Per academic
    year whose accounts are now known: re-file each (division, budget) of the latest checks
    under the real account in check_metrics, drop automation-only goals and metrics left
    under a guessed division, and run the goal automation from the latest check — as if that
    check had just run, with no popup. Non-fatal: never fails the accounts save."""
    try:
        from routers.analyze_router import _compute_check_metrics_rows
        from goals_logic import apply_goal_automation, normalize_metric_rows

        logs = (
            db.table("check_logs")
            .select("run_at, academic_year, gefen_account_id, summary")
            .eq("school_id", school_id)
            .order("run_at", desc=True)
            .execute()
            .data
        ) or []
        if not logs:
            return

        org_flag_on = True
        try:
            sch = db.table("schools").select("org_id").eq("id", school_id).single().execute().data or {}
            if sch.get("org_id"):
                org = db.table("organizations").select("goal_auto_update_enabled").eq("id", sch["org_id"]).single().execute().data or {}
                org_flag_on = org.get("goal_auto_update_enabled", True)
        except Exception:
            pass

        by_year: dict[str, list[dict]] = {}
        for log in logs:
            by_year.setdefault(log.get("academic_year") or DEFAULT_ACADEMIC_YEAR, []).append(log)

        for ay, year_logs in by_year.items():
            active = {a["division_type"] for a in gefen_accounts.resolve_year_accounts(db, school_id, ay)}
            if not active:
                continue  # this year still has no accounts — leave it as it is
            latest: dict[tuple[str, str], tuple[str, dict]] = {}
            for log in year_logs:  # newest first: the first hit per combo is its latest check
                rows = _compute_check_metrics_rows(
                    school_id, log.get("gefen_account_id"), ay, _pseudo_run_from_summary(log.get("summary")), db=db
                )
                for r in rows:
                    latest.setdefault((r["division_type"], r["budget_name"]), (log.get("run_at"), r))

            guessed = sorted(
                {r["division_type"] for r in (
                    db.table("check_metrics").select("division_type")
                    .eq("school_id", school_id).eq("academic_year", ay).execute().data or []
                )} - active
            )
            if guessed:
                db.table("check_metrics").delete().eq("school_id", school_id).eq("academic_year", ay).in_("division_type", guessed).execute()
            for _run_at, row in latest.values():
                db.table("check_metrics").upsert(row, on_conflict="school_id,division_type,budget_name,academic_year").execute()

            goal_rows = (
                db.table("school_goals").select("id, division_type, notes")
                .eq("school_id", school_id).eq("academic_year", ay).execute().data or []
            )
            stale_ids = [
                g["id"] for g in goal_rows
                if g["division_type"] not in active
                and not any((n or {}).get("source") == "manual" for n in (g.get("notes") or []))
            ]
            if stale_ids:
                db.table("school_goals").delete().in_("id", stale_ids).execute()

            if not org_flag_on:
                continue
            for run_at, row in latest.values():
                apply_goal_automation(
                    db, school_id=school_id, metric_rows=normalize_metric_rows([dict(row)]),
                    check_run_at=run_at, academic_year=ay, org_flag_on=True,
                )
    except Exception as exc:
        logger.warning("_rebuild_goals_after_accounts_defined failed (non-fatal) for school %s: %s", school_id, exc)


def _can_complete_directory_copy(db, user: dict, school_id: str) -> bool:
    """A directory copy (status 'directory') of the caller's org is a school still being added:
    anyone allowed to add schools may fill in its card before it joins the client list, like
    the blank card of a manual add. Once it is a client, the regular edit rules apply."""
    rows = db.table("schools").select("status").eq("id", school_id).eq("org_id", user["org_id"]).execute().data or []
    return bool(rows) and rows[0]["status"] == "directory" and _check_permission(db, user, "can_add_school")


def _require_accounts_editor(db, user: dict, school_id: str) -> None:
    if user["role"] in ("owner", "manager") or _can_complete_directory_copy(db, user, school_id):
        return
    if _check_permission(db, user, "can_edit_school_directly"):
        _require_direct_edit(db, user, school_id)
        return
    if not _check_permission(db, user, "can_add_school"):
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")
    assigned = db.table("advisor_schools").select("school_id").eq("advisor_id", user["id"]).eq("school_id", school_id).execute()
    if not assigned.data:
        raise HTTPException(status_code=403, detail="אין גישה לבית ספר זה")


@router.get("/{school_id}/gefen-accounts")
def get_year_gefen_accounts(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str = DEFAULT_ACADEMIC_YEAR,
):
    """The school's Gefen accounts for one academic year: {active, archived} — archived =
    accounts not active this year that have checks of this year (read-only tabs)."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            _require_school_in_org(db, user, school_id)
            return gefen_accounts.year_view(db, school_id, academic_year)
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_year_gefen_accounts attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_year_gefen_accounts failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.put("/{school_id}/accounts")
def replace_accounts(
    school_id: str,
    body: GefenAccountsIn,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str = DEFAULT_ACADEMIC_YEAR,
    x_client_surface: Annotated[str | None, Header()] = None,
):
    """"חשבונות במערכת גפן" of one academic year — replaces the year's whole list (0-3).
    Removing an account: an advisor gets 403 needs_manager (the card then offers an update
    request); a manager without confirm_removal gets 409 confirm_removal with the accounts
    and their check counts, for the confirmation dialog."""
    db = get_admin_client()
    _require_accounts_editor(db, user, school_id)
    _require_school_in_org(db, user, school_id)
    is_manager = user["role"] in ("owner", "manager")
    try:
        result = _replace_gefen_accounts(
            db, school_id, academic_year, [a.model_dump() for a in body.accounts],
            allow_removal=is_manager and body.confirm_removal,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except GefenAccountsRemovalNeedsConfirmation as exc:
        if not is_manager:
            raise HTTPException(status_code=403, detail={
                "code": "needs_manager", "removed": exc.removed,
                "message": "הסרת חשבון גפן דורשת אישור של מנהל",
            })
        raise HTTPException(status_code=409, detail={"code": "confirm_removal", "removed": exc.removed})
    school_activity.log_school_activity(
        db, school_id=school_id, org_id=user["org_id"], actor_id=user["id"],
        source=school_activity.client_surface(x_client_surface), action="updated",
        academic_year=academic_year,
        before={"gefen_accounts": [gefen_accounts.covers_label(e["covers"]) for e in result["before"]]},
        after={"gefen_accounts": [gefen_accounts.covers_label(e["covers"]) for e in result["after"]]},
        fields=("gefen_accounts",),
    )
    return gefen_accounts.year_view(db, school_id, academic_year)


# ---------------------------------------------------------------------------
# Goals (יעדים)
# ---------------------------------------------------------------------------

@router.get("/goal-definitions")
def list_goal_definitions(user: Annotated[dict, Depends(get_current_user)]):
    """Ministry-wide goal list (key/kind/goal_number/label only) for the dashboard's
    advanced-filter goal dropdown — a single source of truth instead of duplicating
    GOAL_DEFINITIONS on the frontend."""
    return [
        {"key": d["key"], "kind": d["kind"], "goal_number": d["goal_number"], "label": d["label"]}
        for d in GOAL_DEFINITIONS
        if d["kind"] in ("planning", "reporting")
    ]


@router.get("/{school_id}/goals")
def list_goals(
    school_id: str,
    division_type: str,
    budget_name: str,
    academic_year: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    for attempt in range(2):
        try:
            db = get_admin_client()
            _require_school_in_org(db, user, school_id)
            defs = sorted(
                (d for d in GOAL_DEFINITIONS if d["division"] in ("all", division_type)),
                key=lambda d: d["target_date"],
            )
            tracked_defs = [d for d in defs if d["kind"] in ("planning", "reporting")]
            date_defs = [d for d in defs if d["kind"] == "date"]

            statuses = (
                db.table("school_goals")
                .select("goal_key, met, notes")
                .eq("school_id", school_id)
                .eq("division_type", division_type)
                .eq("budget_name", budget_name)
                .eq("academic_year", academic_year)
                .execute()
            )
            status_map = {r["goal_key"]: r for r in (statuses.data or [])}

            # Org-level automation flag (non-fatal — default ON if unavailable)
            goal_automation_enabled = True
            try:
                if user.get("org_id"):
                    org = (db.table("organizations").select("goal_auto_update_enabled")
                           .eq("id", user["org_id"]).single().execute().data) or {}
                    goal_automation_enabled = org.get("goal_auto_update_enabled", True)
            except Exception as exc:
                logger.warning("list_goals org flag lookup failed (non-fatal): %s", exc)

            from goals_logic import il_now
            today_il = il_now().date()

            goals = []
            for d in tracked_defs:
                tgt = _shift_goal_date(d, academic_year)
                try:
                    date_passed = today_il > date.fromisoformat(tgt)
                except (ValueError, TypeError):
                    date_passed = False
                sg = status_map.get(d["key"]) or {}
                goals.append({
                    "key": d["key"],
                    "goal_type": d["kind"],
                    "goal_number": d["goal_number"],
                    "target_date": tgt,
                    "current_status": None,
                    "met": sg.get("met"),
                    "notes": sg.get("notes") or [],
                    "automation_active": goal_automation_enabled and not date_passed,
                })
            important_dates = [
                {
                    "label": d["label"].replace(GOAL_TEMPLATE_BASE_YEAR, academic_year),
                    "target_date": _shift_goal_date(d, academic_year),
                }
                for d in date_defs
            ]
            return {
                "goals": goals,
                "important_dates": important_dates,
                "goal_automation_enabled": goal_automation_enabled,
            }
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_goals attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_goals failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.patch("/{school_id}/goals")
def set_goal_status(
    school_id: str,
    body: GoalStatusIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    from datetime import datetime, timezone

    goal_def = next((d for d in GOAL_DEFINITIONS if d["key"] == body.goal_key), None)
    if not goal_def or goal_def["kind"] not in ("planning", "reporting"):
        raise HTTPException(status_code=400, detail="יעד לא נמצא")

    db = get_admin_client()
    # Was missing entirely (only Depends(get_current_user), no access check) — any authenticated
    # user, including an advisor with zero assignment to this school, could update ANY school's
    # goal. Same access rule already enforced by upsert_control_letter/get_year_admin_data.
    _require_school_in_org(db, user, school_id)

    # Append a "הערות" audit line for every manual toggle (kept append-only alongside the
    # automation's own lines — see goals_logic). Manual edits are always allowed, regardless
    # of the org automation flag or whether the goal's target date has passed.
    from goals_logic import build_manual_note_entry
    try:
        prev = (
            db.table("school_goals")
            .select("notes")
            .eq("school_id", school_id)
            .eq("division_type", body.division_type)
            .eq("budget_name", body.budget_name)
            .eq("goal_key", body.goal_key)
            .eq("academic_year", body.academic_year)
            .execute()
            .data
        )
        notes = list((prev[0].get("notes") if prev else None) or [])
    except Exception:
        notes = []
    notes.append(build_manual_note_entry(user.get("full_name"), body.met))

    row = (
        db.table("school_goals")
        .upsert(
            {
                "school_id": school_id,
                "division_type": body.division_type,
                "budget_name": body.budget_name,
                "goal_key": body.goal_key,
                "goal_type": goal_def["kind"],
                "goal_number": goal_def["goal_number"],
                "academic_year": body.academic_year,
                "met": body.met,
                "notes": notes,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            on_conflict="school_id,division_type,budget_name,goal_key,academic_year",
        )
        .execute()
    )
    return row.data[0]


# ---------------------------------------------------------------------------
# "סגירת שנה" — Gefen-system closure per (division, budget) — see gefen_year_closures.
# Combos are discovered dynamically from check_metrics (the same source the dashboard and
# "בדיקות" tab already use). On top of those, the "גפן" budget always has a default section
# per division of the school's stage (six-year = beinayim + tikkon; no/other stage = one
# 'general' section), so a school can be marked closed before any check. The stage wins
# over a check's division for "גפן": a check-derived "גפן" combo outside the stage's
# divisions is hidden unless it already holds a status or notes. A check showing the
# school's main budget is פל"ג rather than גפן drops the default "גפן" section (see
# _default_gefen_divisions). Default sections are virtual — a gefen_year_closures row is
# written only when a status/note is saved.
# ---------------------------------------------------------------------------

_DIVISION_ORDER = {"general": -1, "yesodi": 0, "beinayim": 1, "combined": 2, "tikkon": 3, "other": 4}

GEFEN_DEFAULT_BUDGET = "גפן"
PLG_BUDGET = 'פל"ג'  # normalize_budget_name()'s name for the budget that replaces גפן in some schools
GENERAL_DIVISION = "general"
_STAGE_GEFEN_DIVISIONS = {
    "yesodi": ["yesodi"], "beinayim": ["beinayim"], "tikkon": ["tikkon"],
    "sheshshnati": ["beinayim", "tikkon"],
}


def _stage_gefen_divisions(stage: str | None, accounts: list[dict] | None = None) -> list[str]:
    """The school's divisions: one per Gefen account; a school with no account yet (saved
    before accounts were kept for every school) falls back to its stage."""
    if accounts:
        return [a["division_type"] for a in gefen_accounts.sort_accounts(accounts)]
    return _STAGE_GEFEN_DIVISIONS.get(stage or "", [GENERAL_DIVISION])


def _default_gefen_divisions(stage: str | None, check_combos: set, accounts: list[dict] | None = None) -> list[str]:
    """Divisions that get a default "גפן" closure section — the stage's divisions, minus any
    whose checks show פל"ג instead of גפן (in that division, or anywhere in the school when
    no check of the year found גפן at all). Mirrored by defaultGefenDivisions() in
    DashboardPage.jsx."""
    budgets_by_division: dict = {}
    for division_type, budget_name in check_combos:
        budgets_by_division.setdefault(division_type, set()).add(budget_name)
    all_budgets = set().union(*budgets_by_division.values()) if budgets_by_division else set()
    school_is_plg = PLG_BUDGET in all_budgets and GEFEN_DEFAULT_BUDGET not in all_budgets

    def is_plg(division_type):
        budgets = budgets_by_division.get(division_type, set())
        return PLG_BUDGET in budgets and GEFEN_DEFAULT_BUDGET not in budgets

    return [d for d in _stage_gefen_divisions(stage, accounts) if not (school_is_plg or is_plg(d))]


@router.get("/{school_id}/gefen-closures")
def list_gefen_closures(
    school_id: str,
    academic_year: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    for attempt in range(2):
        try:
            db = get_admin_client()
            _require_school_in_org(db, user, school_id)

            metric_rows = (
                db.table("check_metrics")
                .select("division_type, budget_name")
                .eq("school_id", school_id)
                .eq("academic_year", academic_year)
                .execute()
                .data
            ) or []
            check_combos = {
                (r["division_type"], r["budget_name"]) for r in metric_rows if r.get("division_type") and r.get("budget_name")
            }

            school_rows = (
                db.table("schools").select("stage").eq("id", school_id).execute().data
            ) or []
            stage = school_rows[0].get("stage") if school_rows else None
            # The year's Gefen accounts decide the default sections; labels also cover accounts
            # not active this year (a saved section of a removed account keeps its name).
            accounts = gefen_accounts.resolve_year_accounts(db, school_id, academic_year, stage)
            catalog = gefen_accounts.fetch_accounts(db, school_id)
            stage_divisions = _stage_gefen_divisions(stage, accounts)
            default_divisions = _default_gefen_divisions(stage, check_combos, accounts)
            label_by_division = {
                a["division_type"]: gefen_accounts.account_label(a) or DIVISION_LABELS.get(a["division_type"], a["division_type"])
                for a in [*catalog, *accounts]
            }

            closure_rows = (
                db.table("gefen_year_closures")
                .select("division_type, budget_name, status, notes")
                .eq("school_id", school_id)
                .eq("academic_year", academic_year)
                .execute()
                .data
            ) or []
            closure_by_combo = {(r["division_type"], r["budget_name"]): r for r in closure_rows}

            # A "גפן" section that already holds a status or notes never disappears (e.g. after
            # the school's stage changes, or a check classified it under another division).
            saved_gefen = {
                (r["division_type"], r["budget_name"]) for r in closure_rows
                if r["budget_name"] == GEFEN_DEFAULT_BUDGET and (r.get("status") is not None or r.get("notes"))
            }
            if GENERAL_DIVISION not in stage_divisions:
                check_combos = {
                    c for c in check_combos
                    if c[1] != GEFEN_DEFAULT_BUDGET or c[0] in stage_divisions or c in saved_gefen
                }
            combos = check_combos | {(d, GEFEN_DEFAULT_BUDGET) for d in default_divisions} | saved_gefen

            def _label(division_type):
                if division_type == GENERAL_DIVISION:
                    return ""
                return label_by_division.get(division_type, DIVISION_LABELS.get(division_type, division_type))

            result = [
                {
                    "division_type": division_type,
                    "division_label": _label(division_type),
                    "budget_name": budget_name,
                    "status": closure_by_combo.get((division_type, budget_name), {}).get("status"),
                    "notes": closure_by_combo.get((division_type, budget_name), {}).get("notes"),
                }
                for division_type, budget_name in combos
            ]
            result.sort(key=lambda r: (_DIVISION_ORDER.get(r["division_type"], 99), r["budget_name"]))
            return result
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_gefen_closures attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_gefen_closures failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.patch("/{school_id}/gefen-closures")
def set_gefen_closure(
    school_id: str,
    body: GefenClosureIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)

    # Only "status" is written here (notes live in year_closure_notes) — exclude_unset keeps
    # the upsert from touching the server-maintained `notes` summary column on conflict.
    update_data = body.model_dump(include={"status"}, exclude_unset=True)
    update_data.update({
        "school_id": school_id,
        "division_type": body.division_type,
        "budget_name": body.budget_name,
        "academic_year": body.academic_year,
        "updated_by": user["id"],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })

    row = (
        db.table("gefen_year_closures")
        .upsert(update_data, on_conflict="school_id,division_type,budget_name,academic_year")
        .execute()
    )
    return row.data[0]


# ---------------------------------------------------------------------------
# "סגירת שנה" notes — signed, per-author entries (date · user · content) for each notes
# area of the tab: parents account, authority account, and every (division, budget) Gefen
# combo. Every user — owner/manager included — may edit/delete only notes they wrote
# themselves; legacy notes migrated from the old free-text fields with no known author
# (author_id NULL) may be deleted by the owner only.
#
# The old free-text columns (school_year_admin_data.closure_parents_notes /
# closure_authority_notes, gefen_year_closures.notes) are kept as a server-maintained
# summary (newest first, one signed line per note) so the dashboard/admin table columns and
# task field-conditions that read them keep working. Nothing else may write them.
# ---------------------------------------------------------------------------

_YEAR_CLOSURE_NOTE_SCOPES = ("parents", "authority", "gefen")


def _format_closure_note_line(note: dict, author_name: str | None) -> str:
    from zoneinfo import ZoneInfo
    created = datetime.fromisoformat(note["created_at"].replace("Z", "+00:00"))
    stamp = created.astimezone(ZoneInfo("Asia/Jerusalem")).strftime("%d/%m/%y %H:%M")
    if not author_name and not note.get("author_id") and not note.get("is_legacy"):
        author_name = support_mode.SYSTEM_NAME  # written in superadmin support mode
    return f"{stamp} · {author_name or 'משתמש לא ידוע'}: {note['content']}"


def _sync_closure_notes_summary(db, school_id: str, academic_year: str, scope: str,
                                division_type: str | None, budget_name: str | None) -> None:
    """Rewrites the legacy free-text column for one notes area from year_closure_notes.
    Non-fatal: the signed notes themselves are already saved; only the summary is stale."""
    try:
        q = (db.table("year_closure_notes").select("author_id, is_legacy, content, created_at")
             .eq("school_id", school_id).eq("academic_year", academic_year).eq("scope", scope))
        if scope == "gefen":
            q = q.eq("division_type", division_type).eq("budget_name", budget_name)
        notes = q.order("created_at", desc=True).execute().data or []

        author_ids = list({n["author_id"] for n in notes if n.get("author_id")})
        names = {}
        if author_ids:
            names = {p["id"]: p.get("full_name") for p in
                     (db.table("profiles").select("id, full_name").in_("id", author_ids).execute().data or [])}
        summary = "\n".join(_format_closure_note_line(n, names.get(n.get("author_id"))) for n in notes) or None

        now = datetime.now(timezone.utc).isoformat()
        if scope == "gefen":
            db.table("gefen_year_closures").upsert({
                "school_id": school_id, "division_type": division_type, "budget_name": budget_name,
                "academic_year": academic_year, "notes": summary, "updated_at": now,
            }, on_conflict="school_id,division_type,budget_name,academic_year").execute()
        else:
            db.table("school_year_admin_data").upsert({
                "school_id": school_id, "academic_year": academic_year,
                f"closure_{scope}_notes": summary, "updated_at": now,
            }, on_conflict="school_id,academic_year").execute()
    except Exception as exc:
        logger.warning("year closure notes summary sync failed (non-fatal): %s", exc)


def _get_year_closure_note(db, school_id: str, note_id: str) -> dict:
    rows = (db.table("year_closure_notes").select("*")
            .eq("id", note_id).eq("school_id", school_id).execute().data)
    if not rows:
        raise HTTPException(status_code=404, detail="ההערה לא נמצאה")
    return rows[0]


@router.get("/{school_id}/year-closure-notes")
def list_year_closure_notes(
    school_id: str,
    academic_year: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    rows = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            _require_school_in_org(db, user, school_id)
            rows = (db.table("year_closure_notes").select("*")
                    .eq("school_id", school_id).eq("academic_year", academic_year)
                    .order("created_at", desc=True).execute().data or [])
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_year_closure_notes attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_year_closure_notes failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    author_ids = list({r["author_id"] for r in rows if r.get("author_id")})
    profiles_map = {}
    if author_ids:
        try:
            db = get_admin_client()
            p_rows = db.table("profiles").select("id, full_name").in_("id", author_ids).execute()
            profiles_map = {p["id"]: p for p in (p_rows.data or [])}
        except Exception as exc:
            logger.warning("list_year_closure_notes profile enrichment failed (non-fatal): %s", exc)
    for r in rows:
        r["author_name"] = (profiles_map.get(r.get("author_id")) or {}).get("full_name")
        if not r.get("author_id") and not r.get("is_legacy"):
            r["author_name"] = support_mode.SYSTEM_NAME  # written in superadmin support mode
    return rows


@router.post("/{school_id}/year-closure-notes")
def create_year_closure_note(
    school_id: str,
    body: YearClosureNoteCreateIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="לא ניתן לשמור הערה ריקה")
    if body.scope not in _YEAR_CLOSURE_NOTE_SCOPES:
        raise HTTPException(status_code=400, detail="אזור הערות לא תקין")
    is_gefen = body.scope == "gefen"
    if is_gefen and not (body.division_type and body.budget_name):
        raise HTTPException(status_code=400, detail="חסרים חטיבה ותקציב")
    division_type = body.division_type if is_gefen else None
    budget_name = body.budget_name if is_gefen else None
    content_html = _sanitize_note_html(body.content_html)

    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    note = db.table("year_closure_notes").insert({
        "school_id": school_id,
        "academic_year": body.academic_year,
        "scope": body.scope,
        "division_type": division_type,
        "budget_name": budget_name,
        "author_id": user["id"],
        "content": content,
        "content_html": content_html,
    }).execute().data[0]
    _sync_closure_notes_summary(db, school_id, body.academic_year, body.scope, division_type, budget_name)
    _notify_closure_note_mentions(db, user, school_id, note, content)
    note["author_name"] = user.get("full_name")
    return note


def _closure_note_area_label(note: dict) -> str:
    if note.get("scope") == "parents":
        return "חשבון הורים"
    if note.get("scope") == "authority":
        return "חשבון רשות"
    division_type = note.get("division_type")
    division = "" if division_type == GENERAL_DIVISION else DIVISION_LABELS.get(division_type, division_type or "")
    return f'{note.get("budget_name") or "גפן"} — {division}' if division else (note.get("budget_name") or "גפן")


def _notify_closure_note_mentions(db, user: dict, school_id: str, note: dict, content: str,
                                  previous_content: str = "") -> None:
    """The "סגירת שנה" twin of _notify_note_mentions: notifies every org user newly tagged
    (@Full Name) in a closure note, so repeated saves notify each person once. Non-fatal."""
    try:
        profiles = db.table("profiles").select("id, full_name").eq("org_id", user["org_id"]).execute().data or []
        mentioned_ids = [
            p["id"] for p in profiles
            if p.get("full_name") and f'@{p["full_name"]}' in content
            and f'@{p["full_name"]}' not in (previous_content or "") and p["id"] != user["id"]
        ]
        if mentioned_ids:
            school_row = db.table("schools").select("name, authority, symbol").eq("id", school_id).execute()
            school = school_row.data[0] if school_row.data else {}
            school_name = school.get("name") or "בית ספר"
            academic_year = note.get("academic_year")
            notif_rows = [{
                "recipient_id": uid,
                "type": "closure_mention",
                "ref_id": note["id"],
                "school_id": school_id,
                "data": {
                    "title": f'{user.get("full_name", "משתמש")} תייג אותך בהערת סגירת שנה ב-{school_name}',
                    "school_name": school_name,
                    "school_authority": school.get("authority"),
                    "school_symbol": school.get("symbol"),
                    "sender_name": user.get("full_name", ""),
                    "note_preview": content[:100],
                    "note_id": note["id"],
                    "academic_year": academic_year,
                    "scope": note.get("scope"),
                    "area_label": _closure_note_area_label(note),
                    "deeplink": f"/school/{school_id}?tab=closure&year={academic_year}&note={note['id']}",
                },
            } for uid in mentioned_ids]
            _create_notifications(db, notif_rows, pref_key="notify_closure_mention")
    except Exception as exc:
        logger.warning("year closure note mention notify failed (non-fatal): %s", exc)


@router.patch("/{school_id}/year-closure-notes/{note_id}")
def edit_year_closure_note(
    school_id: str,
    note_id: str,
    body: YearClosureNoteEditIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="לא ניתן לשמור הערה ריקה")
    content_html = _sanitize_note_html(body.content_html)
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    note = _get_year_closure_note(db, school_id, note_id)
    if note.get("author_id") != user["id"]:
        raise HTTPException(status_code=403, detail="ניתן לערוך רק הערות שכתבת בעצמך")
    db.table("year_closure_notes").update({
        "content": content,
        "content_html": content_html,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", note_id).eq("school_id", school_id).execute()
    _sync_closure_notes_summary(db, school_id, note["academic_year"], note["scope"], note.get("division_type"), note.get("budget_name"))
    _notify_closure_note_mentions(db, user, school_id, note, content, note.get("content") or "")
    return {"ok": True, "content_html": content_html}


@router.delete("/{school_id}/year-closure-notes/{note_id}")
def delete_year_closure_note(
    school_id: str,
    note_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    note = _get_year_closure_note(db, school_id, note_id)
    author_id = note.get("author_id")
    allowed = (author_id == user["id"]) if author_id else (user["role"] == "owner")
    if not allowed:
        raise HTTPException(status_code=403, detail="ניתן למחוק רק הערות שכתבת בעצמך")
    db.table("year_closure_notes").delete().eq("id", note_id).eq("school_id", school_id).execute()
    _sync_closure_notes_summary(db, school_id, note["academic_year"], note["scope"], note.get("division_type"), note.get("budget_name"))
    return {"ok": True}


# ---------------------------------------------------------------------------
# Incentive model selection (יוזמות וצרכים — 30%/40% ceiling)
# ---------------------------------------------------------------------------
# Kept entirely separate from school_goals: answering here never writes back to the
# יעדים tab, and vice versa. See yozma_incentive_selections table.

_INCENTIVE_REPORTING_GOAL_KEYS = ("reporting_valid_70_may", "reporting_valid_85_jul")


@router.get("/{school_id}/incentive-model")
def get_incentive_model(
    school_id: str,
    division_type: str,
    budget_name: str,
    academic_year: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    for attempt in range(2):
        try:
            db = get_admin_client()
            _require_school_in_org(db, user, school_id)

            existing = (
                db.table("yozma_incentive_selections")
                .select("pct, source")
                .eq("school_id", school_id)
                .eq("division_type", division_type)
                .eq("budget_name", budget_name)
                .eq("academic_year", academic_year)
                .execute()
                .data
            )
            if existing:
                return {"resolved": True, "pct": existing[0]["pct"], "source": existing[0]["source"], "target_year": None}

            target_year = get_previous_academic_year(academic_year)
            if not target_year:
                return {"resolved": False, "needs_prompt": True, "target_year": None}

            goal_rows = (
                db.table("school_goals")
                .select("goal_key, met")
                .eq("school_id", school_id)
                .eq("division_type", division_type)
                .eq("budget_name", budget_name)
                .eq("academic_year", target_year)
                .in_("goal_key", _INCENTIVE_REPORTING_GOAL_KEYS)
                .execute()
                .data
            ) or []
            met_map = {r["goal_key"]: r["met"] for r in goal_rows}

            pct = None
            if any(met_map.get(k) is True for k in _INCENTIVE_REPORTING_GOAL_KEYS):
                pct = 40
            elif all(met_map.get(k) is False for k in _INCENTIVE_REPORTING_GOAL_KEYS):
                pct = 30

            if pct is None:
                return {"resolved": False, "needs_prompt": True, "target_year": target_year}

            row = (
                db.table("yozma_incentive_selections")
                .upsert(
                    {
                        "school_id": school_id,
                        "division_type": division_type,
                        "budget_name": budget_name,
                        "academic_year": academic_year,
                        "pct": pct,
                        "source": "auto_goals",
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    },
                    on_conflict="school_id,division_type,budget_name,academic_year",
                )
                .execute()
            )
            return {"resolved": True, "pct": row.data[0]["pct"], "source": "auto_goals", "target_year": None}
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_incentive_model attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_incentive_model failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.patch("/{school_id}/incentive-model")
def set_incentive_model(
    school_id: str,
    body: IncentiveModelIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)

    row = (
        db.table("yozma_incentive_selections")
        .upsert(
            {
                "school_id": school_id,
                "division_type": body.division_type,
                "budget_name": body.budget_name,
                "academic_year": body.academic_year,
                "pct": 40 if body.met else 30,
                "source": "manual",
                "decided_by": user["id"],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            on_conflict="school_id,division_type,budget_name,academic_year",
        )
        .execute()
    )
    return row.data[0]


# ---------------------------------------------------------------------------
# Advisor assignments
# ---------------------------------------------------------------------------

@router.get("/{school_id}/advisors")
def list_advisors(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    for attempt in range(2):
        try:
            db = get_admin_client()
            _require_advisors_editor(db, user, school_id)
            rows = (
                db.table("advisor_schools")
                .select("advisor_id, profiles(id, email, full_name, role)")
                .eq("school_id", school_id)
                .execute()
            )
            return [r["profiles"] for r in rows.data if r.get("profiles")]
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_advisors attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_advisors failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.post("/{school_id}/advisors")
def assign_advisor(
    school_id: str,
    body: AdvisorAssignIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    _require_manager(user)
    db = get_admin_client()
    school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    # temp_access_expires_at explicitly nulled — a manual/permanent assignment always wins
    # over any pending or already-active temporary grant for the same advisor+school pair
    # (see _process_temp_advisor_access below, which never touches a row with a null expiry).
    db.table("advisor_schools").upsert(
        {"advisor_id": body.advisor_id, "school_id": school_id, "temp_access_expires_at": None}
    ).execute()
    try:
        db.table("temp_advisor_access").update({"status": "superseded"}).eq(
            "advisor_id", body.advisor_id
        ).eq("school_id", school_id).in_("status", ["pending", "active"]).execute()
    except Exception as exc:
        logger.warning("marking temp_advisor_access superseded failed (non-fatal): %s", exc)
    try:
        school_row = db.table("schools").select("name").eq("id", school_id).execute()
        school_name = school_row.data[0]["name"] if school_row.data else "בית ספר"
        _create_notifications(db, [{
            "recipient_id": body.advisor_id,
            "type": "advisor_assigned",
            "school_id": school_id,
            "data": {
                "title": f"שויכת לבית הספר {school_name}",
                "school_name": school_name,
                "sender_name": user.get("full_name", ""),
                "deeplink": f"/school/{school_id}",
            }
        }], pref_key="notify_advisor_assignment")
    except Exception as exc:
        logger.warning("advisor_assigned notification failed (non-fatal): %s", exc)
    return {"ok": True}


def _ensure_can_view_school_card(db, user: dict) -> None:
    """Raise 403 when the 'צפייה בכרטיס בית ספר' permission is off for this account type.
    Owner always passes (via _check_permission). Central gate for every school-card read
    path (the card endpoint itself + each tab's GET), so the permission overrides any
    advisor assignment / access grant."""
    if not _check_permission(db, user, "can_view_school_card"):
        raise HTTPException(status_code=403, detail="אין הרשאה לצפות בכרטיס בית ספר")


def _advisor_has_access_to_school_row(db, advisor_id: str, school: dict) -> bool:
    """Read-only mirror of the existing ad-hoc 3-way access check duplicated across this file
    (restrict_access_to null/list, or an advisor_schools row) — for a caller that already has
    the school row in hand (unlike _advisor_has_school_access above, which takes a school_id and
    fetches it itself). Named distinctly from that function (was previously an accidental
    same-name redefinition at module scope — Python silently keeps only the LAST def with a
    given name, so every one of _advisor_has_school_access's 9 call sites above was actually
    calling THIS function instead, with an incompatible (user_dict, school_id_str) argument
    order — a school_id string has no .get() method, so any non-manager advisor calling any of
    those endpoints (year-admin-data, control-letters, goals, ...) got a 500, not the intended
    403/allow. Fixed by giving this one its own name so the two stop colliding."""
    rat = school.get("restrict_access_to")
    if rat is None or advisor_id in (rat or []):
        return True
    row = (
        db.table("advisor_schools").select("advisor_id")
        .eq("advisor_id", advisor_id).eq("school_id", school["id"]).execute().data
    )
    return bool(row)


def _caller_has_school_access(db, user: dict, school: dict) -> bool:
    """May the CALLER open this school's card? Owner/manager: always (org scope is checked by
    the caller's query). An advisor: assigned / restrict_access_to as before, or holding the
    "פגישות" or "משימות" tab of "הרשאות ניהול" (admin_access.CARD_OPENING_KEYS; decided
    2026-12-24: such an advisor opens every school's card, at the advisor level of editing).
    Never use it to ask whether ANOTHER advisor has
    access — that stays _advisor_has_access_to_school_row (booking candidates, matrices)."""
    if user["role"] in ("owner", "manager"):
        return True
    if _advisor_has_access_to_school_row(db, user["id"], school):
        return True
    return admin_access.opens_every_school_card(db, user)


def _hide_granted_call_content(db, user: dict, school: dict, calls: list[dict]) -> list[dict]:
    """What was SAID in a colleague's call (AI summary / transcript) needs "שמיעת הקלטות,
    קריאת סיכומים ותמלולים". An advisor who reaches this school only through "הרשאות ניהול"
    (פגישות / משימות open every card) gets those calls without their content; at their own schools
    nothing changes, and their own calls always keep it. Same rule as calls_router.list_calls."""
    if user["role"] != "advisor" or not calls:
        return calls
    if _advisor_has_access_to_school_row(db, user["id"], school):
        return calls
    if admin_access.has_admin_access(db, user, "admin_calls_recordings"):
        return calls
    return [
        c if user["id"] in (c.get("advisor_id"), c.get("counterpart_user_id"))
        else {**c, "ai_summary": None, "ai_transcript_available": False}
        for c in calls
    ]


@router.get("/{school_id}/advisor-access")
def check_advisor_access(
    school_id: str,
    advisor_ids: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Round: advisor-access grant modal. advisor_ids is a comma-separated list; returns
    {advisor_id: bool} for whether each advisor currently has access to the school."""
    admin_access.require_admin_access(get_admin_client(), user, "admin_tab_meetings")
    db = get_admin_client()
    school_row = db.table("schools").select("id, restrict_access_to").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_row.data:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
    school = school_row.data[0]
    ids = [a for a in advisor_ids.split(",") if a]
    return {aid: _advisor_has_access_to_school_row(db, aid, school) for aid in ids}


class AdvisorAccessMatrixIn(BaseModel):
    school_ids: list[str]
    advisor_ids: list[str]


@router.post("/advisor-access-matrix")
def advisor_access_matrix(
    body: AdvisorAccessMatrixIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Batch version of /{school_id}/advisor-access for cross-school meeting tables (ניהול-
    פגישות / אזור אישי), which render many schools' rows at once and need to know per-row
    which advisors lack access before the AdvisorCell picker can meaningfully flag them.
    Returns {school_id: {advisor_id: bool}}."""
    admin_access.require_admin_access(get_admin_client(), user, "admin_tab_meetings")
    db = get_admin_client()
    if not body.school_ids or not body.advisor_ids:
        return {}
    schools = db.table("schools").select("id, restrict_access_to").eq("org_id", user["org_id"]).in_("id", body.school_ids).execute().data or []
    school_ids = [s["id"] for s in schools]
    rows = (
        db.table("advisor_schools").select("advisor_id, school_id")
        .in_("school_id", school_ids).in_("advisor_id", body.advisor_ids).execute().data or []
    )
    granted: dict[str, set[str]] = {}
    for r in rows:
        granted.setdefault(r["school_id"], set()).add(r["advisor_id"])
    result = {}
    for s in schools:
        rat = s.get("restrict_access_to")
        school_granted = granted.get(s["id"], set())
        result[s["id"]] = {
            aid: (rat is None or aid in (rat or []) or aid in school_granted)
            for aid in body.advisor_ids
        }
    return result


class GrantTempAccessIn(BaseModel):
    starts_at: str
    expires_at: str
    source: str | None = None


@router.post("/{school_id}/advisors/{advisor_id}/grant-temp-access")
def grant_temp_advisor_access(
    school_id: str,
    advisor_id: str,
    body: GrantTempAccessIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    # Also an advisor allowed to schedule other advisors' meetings ("הרשאות ניהול") — the
    # meetings tab offers temporary access when they pick an advisor without access.
    # Permanent access (POST /{school_id}/advisors) stays manager-only.
    if not _manages_others_meetings(db, user):
        raise HTTPException(status_code=403, detail="אין הרשאה")
    school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    advisor_check = db.table("profiles").select("id").eq("id", advisor_id).eq("org_id", user["org_id"]).execute()
    if not advisor_check.data:
        raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
    now = datetime.now(timezone.utc)
    starts_at = datetime.fromisoformat(body.starts_at.replace("Z", "+00:00"))
    row = {
        "school_id": school_id,
        "advisor_id": advisor_id,
        "starts_at": body.starts_at,
        "expires_at": body.expires_at,
        "status": "pending",
        "granted_by": user["id"],
        "source": body.source,
    }
    inserted = db.table("temp_advisor_access").insert(row).execute().data[0]
    if starts_at <= now:
        _activate_temp_access_row(db, inserted)
    return {"ok": True, "id": inserted["id"]}


def _format_date_dmy(iso_str: str) -> str:
    try:
        return datetime.fromisoformat(iso_str.replace("Z", "+00:00")).strftime("%d/%m/%Y")
    except Exception:
        return iso_str


def _activate_temp_access_row(db, row: dict) -> str:
    """Turns a pending temp_advisor_access row into a real advisor_schools grant. Never
    downgrades an existing permanent grant (temp_access_expires_at IS NULL) back to
    temporary — that row is left untouched and this one is marked superseded instead.
    Overlapping temp grants for the same advisor+school extend to the later expiry rather
    than being overwritten by whichever activates last. Returns the resulting status."""
    existing = (
        db.table("advisor_schools").select("temp_access_expires_at")
        .eq("advisor_id", row["advisor_id"]).eq("school_id", row["school_id"]).execute().data
    )
    if existing and existing[0].get("temp_access_expires_at") is None:
        db.table("temp_advisor_access").update({"status": "superseded"}).eq("id", row["id"]).execute()
        return "superseded"
    new_expiry = row["expires_at"]
    if existing and existing[0].get("temp_access_expires_at"):
        new_expiry = max(existing[0]["temp_access_expires_at"], row["expires_at"])
    db.table("advisor_schools").upsert(
        {"advisor_id": row["advisor_id"], "school_id": row["school_id"], "temp_access_expires_at": new_expiry}
    ).execute()
    db.table("temp_advisor_access").update({"status": "active"}).eq("id", row["id"]).execute()

    try:
        school_row = db.table("schools").select("name").eq("id", row["school_id"]).execute().data
        school_name = school_row[0]["name"] if school_row else "בית ספר"
        _create_notifications(db, [{
            "recipient_id": row["advisor_id"],
            "type": "temp_access_granted",
            "school_id": row["school_id"],
            "data": {
                "title": f"קיבלת גישה זמנית לבית הספר {school_name}, בתוקף עד {_format_date_dmy(new_expiry)}.",
                "school_name": school_name,
                "deeplink": f"/school/{row['school_id']}",
            },
        }])
    except Exception as exc:
        logger.warning("_activate_temp_access_row: notification failed (non-fatal): %s", exc)

    return "active"


def process_temp_advisor_access(db) -> dict:
    """Cron-driven (piggybacks on /tasks/process-scheduled-tasks — pg_cron job
    'tasks-process-scheduled-tasks', every 5 minutes) — activates
    pending grants whose start date has arrived, and revokes advisor_schools access whose
    temp_access_expires_at has passed. Never touches a permanent (null-expiry) row."""
    now_iso = datetime.now(timezone.utc).isoformat()
    activated, expired = 0, 0

    pending = (
        db.table("temp_advisor_access").select("*")
        .eq("status", "pending").lte("starts_at", now_iso).execute().data or []
    )
    for row in pending:
        try:
            if _activate_temp_access_row(db, row) == "active":
                activated += 1
        except Exception as exc:
            logger.warning("process_temp_advisor_access: activation failed for row %s: %s", row["id"], exc)

    due = (
        db.table("advisor_schools").select("advisor_id, school_id")
        .not_.is_("temp_access_expires_at", "null").lte("temp_access_expires_at", now_iso)
        .execute().data or []
    )
    school_names = {}
    if due:
        try:
            rows = db.table("schools").select("id, name").in_("id", list({p["school_id"] for p in due})).execute().data or []
            school_names = {r["id"]: r["name"] for r in rows}
        except Exception as exc:
            logger.warning("process_temp_advisor_access: school-name lookup failed (non-fatal): %s", exc)
    for pair in due:
        try:
            db.table("advisor_schools").delete().eq("advisor_id", pair["advisor_id"]).eq("school_id", pair["school_id"]).execute()
            db.table("temp_advisor_access").update({"status": "expired"}).eq(
                "advisor_id", pair["advisor_id"]
            ).eq("school_id", pair["school_id"]).eq("status", "active").execute()
            expired += 1
            try:
                school_name = school_names.get(pair["school_id"], "בית ספר")
                _create_notifications(db, [{
                    "recipient_id": pair["advisor_id"],
                    "type": "temp_access_expired",
                    "school_id": pair["school_id"],
                    "data": {"title": f"הגישה הזמנית שלך לבית הספר {school_name} הסתיימה.", "school_name": school_name},
                }])
            except Exception as exc:
                logger.warning("process_temp_advisor_access: expiry notification failed (non-fatal): %s", exc)
        except Exception as exc:
            logger.warning("process_temp_advisor_access: expiry failed for %s: %s", pair, exc)

    return {"activated": activated, "expired": expired}


@router.delete("/{school_id}/advisors/{advisor_id}")
def unassign_advisor(
    school_id: str,
    advisor_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    _require_manager(user)
    db = get_admin_client()
    school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    existing = db.table("advisor_schools").select("advisor_id").eq("school_id", school_id).execute()
    current_ids = [r["advisor_id"] for r in (existing.data or [])]
    if advisor_id in current_ids and len(current_ids) <= 1:
        raise HTTPException(
            status_code=400,
            detail="לא ניתן להסיר את היועץ היחיד המשויך לבית הספר. יש לשייך יועץ אחר לפני ההסרה.",
        )
    try:
        school_row = db.table("schools").select("name").eq("id", school_id).execute()
        school_name = school_row.data[0]["name"] if school_row.data else "בית ספר"
    except Exception:
        school_name = "בית ספר"
    db.table("advisor_schools").delete().eq("advisor_id", advisor_id).eq("school_id", school_id).execute()
    try:
        _create_notifications(db, [{
            "recipient_id": advisor_id,
            "type": "advisor_removed",
            "data": {
                "title": f"הוסרת מבית הספר {school_name}",
                "school_name": school_name,
                "sender_name": user.get("full_name", ""),
            }
        }], pref_key="notify_advisor_assignment")
    except Exception as exc:
        logger.warning("advisor_removed notification failed (non-fatal): %s", exc)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Per-service-type advisor assignments ("יועץ מלווה [גפן/שוטף/מחוז]") — school_advisors_gefen/
# current/district. These are the "default advisor for this service type" lists, separate from
# advisor_schools (which stays the general access-control table). Assigning to a typed list also
# upserts into advisor_schools (so the advisor keeps/gains access); unassigning from a typed list
# only removes from advisor_schools if the advisor isn't left in any other typed list.
# ---------------------------------------------------------------------------

_TYPED_ADVISOR_TABLES = {
    "gefen": "school_advisors_gefen",
    "current": "school_advisors_current",
    "district": "school_advisors_district",
}


def _typed_advisor_table(service_type: str) -> str:
    table = _TYPED_ADVISOR_TABLES.get(service_type)
    if not table:
        raise HTTPException(status_code=400, detail="סוג שירות לא תקין")
    return table


def _log_typed_advisor_changes(db, user: dict, service_type: str, before: dict | None,
                               school_ids: list[str], source: str | None) -> None:
    """Logs `advisors_<type>` list changes (before → current DB state) for the given schools.
    Non-fatal; `before` is None when its read failed (then nothing is logged)."""
    if before is None:
        return
    after = school_activity.fetch_typed_advisors(db, _TYPED_ADVISOR_TABLES[service_type], school_ids)
    if after is None:
        return
    field = f"advisors_{service_type}"
    school_activity.log_school_activity_bulk(db, [
        dict(school_id=sid, org_id=user["org_id"], actor_id=user["id"], source=source,
             action="updated", before={field: before.get(sid, [])}, after={field: after.get(sid, [])},
             fields=(field,))
        for sid in school_ids
    ])


@router.get("/{school_id}/advisors/{service_type}")
def list_typed_advisors(
    school_id: str,
    service_type: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    table = _typed_advisor_table(service_type)
    for attempt in range(2):
        try:
            db = get_admin_client()
            _require_advisors_editor(db, user, school_id)
            rows = (
                db.table(table)
                .select("advisor_id, profiles(id, email, full_name, role)")
                .eq("school_id", school_id)
                .execute()
            )
            return [r["profiles"] for r in rows.data if r.get("profiles")]
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_typed_advisors attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_typed_advisors failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.post("/{school_id}/advisors/{service_type}")
def assign_typed_advisor(
    school_id: str,
    service_type: str,
    body: AdvisorAssignIn,
    user: Annotated[dict, Depends(get_current_user)],
    x_client_surface: Annotated[str | None, Header()] = None,
):
    table = _typed_advisor_table(service_type)
    db = get_admin_client()
    _require_advisors_editor(db, user, school_id)
    in_org = db.table("profiles").select("id").eq("id", body.advisor_id).eq("org_id", user["org_id"]).execute()
    if not in_org.data:
        raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
    advisors_before = school_activity.fetch_typed_advisors(db, table, [school_id])
    db.table(table).upsert({"advisor_id": body.advisor_id, "school_id": school_id}).execute()
    db.table("advisor_schools").upsert({"advisor_id": body.advisor_id, "school_id": school_id}).execute()
    advisor_pending.clear_pending(db, [school_id], service_type)
    _log_typed_advisor_changes(db, user, service_type, advisors_before, [school_id],
                               school_activity.client_surface(x_client_surface))
    try:
        school_row = db.table("schools").select("name").eq("id", school_id).execute()
        school_name = school_row.data[0]["name"] if school_row.data else "בית ספר"
        _create_notifications(db, [{
            "recipient_id": body.advisor_id,
            "type": "advisor_assigned",
            "school_id": school_id,
            "data": {
                "title": f"שויכת לבית הספר {school_name}",
                "school_name": school_name,
                "sender_name": user.get("full_name", ""),
                "deeplink": f"/school/{school_id}",
            }
        }], pref_key="notify_advisor_assignment")
    except Exception as exc:
        logger.warning("advisor_assigned (typed) notification failed (non-fatal): %s", exc)
    return {"ok": True}


@router.delete("/{school_id}/advisors/{service_type}/{advisor_id}")
def unassign_typed_advisor(
    school_id: str,
    service_type: str,
    advisor_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    x_client_surface: Annotated[str | None, Header()] = None,
):
    table = _typed_advisor_table(service_type)
    db = get_admin_client()
    _require_advisors_editor(db, user, school_id)

    advisors_before = school_activity.fetch_typed_advisors(db, table, [school_id])
    db.table(table).delete().eq("advisor_id", advisor_id).eq("school_id", school_id).execute()
    _log_typed_advisor_changes(db, user, service_type, advisors_before, [school_id],
                               school_activity.client_surface(x_client_surface))

    # Only drop the advisor from the general advisor_schools access table if they're no longer
    # in ANY of the three typed lists for this school, and never if they're the school's last
    # advisor overall (mirrors the guard in unassign_advisor).
    still_typed = False
    for other_table in _TYPED_ADVISOR_TABLES.values():
        rows = (
            db.table(other_table)
            .select("advisor_id")
            .eq("school_id", school_id)
            .eq("advisor_id", advisor_id)
            .execute()
        )
        if rows.data:
            still_typed = True
            break

    if not still_typed:
        existing = db.table("advisor_schools").select("advisor_id").eq("school_id", school_id).execute()
        current_ids = [r["advisor_id"] for r in (existing.data or [])]
        if advisor_id in current_ids and len(current_ids) > 1:
            db.table("advisor_schools").delete().eq("advisor_id", advisor_id).eq("school_id", school_id).execute()
            try:
                school_row = db.table("schools").select("name").eq("id", school_id).execute()
                school_name = school_row.data[0]["name"] if school_row.data else "בית ספר"
                _create_notifications(db, [{
                    "recipient_id": advisor_id,
                    "type": "advisor_removed",
                    "data": {
                        "title": f"הוסרת מבית הספר {school_name}",
                        "school_name": school_name,
                        "sender_name": user.get("full_name", ""),
                    }
                }], pref_key="notify_advisor_assignment")
            except Exception as exc:
                logger.warning("advisor_removed (typed) notification failed (non-fatal): %s", exc)
        # If they're the last advisor overall, we silently leave them in advisor_schools —
        # the frontend's own "at least one advisor per active service type" validation is what
        # actually prevents unassigning someone required by the currently-selected service_type.

    return {"ok": True}


# NOTE: these two literal routes are safe to register in any order relative to
# `/{school_id}/advisors/{service_type}` above — different segment counts/literals, no overlap.
@router.post("/advisors/{service_type}/bulk-assign")
def bulk_assign_typed_advisor(
    service_type: str,
    body: BulkAdvisorAssignIn,
    user: Annotated[dict, Depends(get_current_user)],
    x_client_surface: Annotated[str | None, Header()] = None,
):
    """Adds one advisor to many schools' typed advisor list in a single call — ADDITIVE only,
    never removes other advisors already assigned there. Returns which schools were newly
    assigned vs. already had this advisor, so the frontend's Undo can revert only the former
    (schools that already had the advisor before this bulk action must be left untouched)."""
    # Also an advisor with "הרשאות ניהול" → בתי ספר → "עריכה מלאה".
    admin_access.require_admin_access(get_admin_client(), user, "admin_schools_edit")
    table = _typed_advisor_table(service_type)
    if not body.school_ids:
        raise HTTPException(status_code=400, detail="לא נבחרו בתי ספר")

    db = get_admin_client()
    # Filter the requested school_ids down to the caller's org before acting — mirrors
    # bulk_update_school_field's approach (a manager must not be able to touch another org's
    # schools by guessing/supplying their UUIDs here).
    org_schools = (
        db.table("schools").select("id").eq("org_id", user["org_id"]).in_("id", body.school_ids).execute()
    )
    org_school_ids = {r["id"] for r in (org_schools.data or [])}
    body.school_ids = [sid for sid in body.school_ids if sid in org_school_ids]
    if not body.school_ids:
        raise HTTPException(status_code=400, detail="לא נבחרו בתי ספר")
    existing = (
        db.table(table)
        .select("school_id")
        .eq("advisor_id", body.advisor_id)
        .in_("school_id", body.school_ids)
        .execute()
    )
    already_assigned = {r["school_id"] for r in (existing.data or [])}
    newly_assigned = [sid for sid in body.school_ids if sid not in already_assigned]

    if newly_assigned:
        rows = [{"advisor_id": body.advisor_id, "school_id": sid} for sid in newly_assigned]
        advisors_before = school_activity.fetch_typed_advisors(db, table, newly_assigned)
        db.table(table).upsert(rows).execute()
        db.table("advisor_schools").upsert(rows).execute()
        advisor_pending.clear_pending(db, newly_assigned, service_type)
        _log_typed_advisor_changes(db, user, service_type, advisors_before, newly_assigned,
                                   school_activity.client_surface(x_client_surface))
        try:
            school_rows = db.table("schools").select("id, name").in_("id", newly_assigned).execute()
            names = {r["id"]: r["name"] for r in (school_rows.data or [])}
            _create_notifications(db, [{
                "recipient_id": body.advisor_id,
                "type": "advisor_assigned",
                "school_id": sid,
                "data": {
                    "title": f"שויכת לבית הספר {names.get(sid, 'בית ספר')}",
                    "school_name": names.get(sid, "בית ספר"),
                    "sender_name": user.get("full_name", ""),
                    "deeplink": f"/school/{sid}",
                },
            } for sid in newly_assigned], pref_key="notify_advisor_assignment")
        except Exception as exc:
            logger.warning("advisor_assigned (bulk typed) notification failed (non-fatal): %s", exc)

    return {
        "advisor_id": body.advisor_id,
        "service_type": service_type,
        "newly_assigned": newly_assigned,
        "already_assigned": sorted(already_assigned),
    }


@router.post("/advisors/{service_type}/bulk-unassign")
def bulk_unassign_typed_advisor(
    service_type: str,
    body: BulkAdvisorUnassignIn,
    user: Annotated[dict, Depends(get_current_user)],
    x_client_surface: Annotated[str | None, Header()] = None,
):
    """Used exclusively by the Undo of bulk_assign_typed_advisor — removes the advisor from
    exactly the given school_ids (the ones a prior bulk-assign newly added, never schools that
    already had this advisor beforehand), mirroring the same 'drop from advisor_schools only if
    not left in any other typed list' guard as the single-school unassign endpoint."""
    # Also an advisor with "הרשאות ניהול" → בתי ספר → "עריכה מלאה".
    admin_access.require_admin_access(get_admin_client(), user, "admin_schools_edit")
    table = _typed_advisor_table(service_type)
    if not body.school_ids:
        raise HTTPException(status_code=400, detail="לא נבחרו בתי ספר")

    db = get_admin_client()
    org_schools = (
        db.table("schools").select("id").eq("org_id", user["org_id"]).in_("id", body.school_ids).execute()
    )
    org_school_ids = {r["id"] for r in (org_schools.data or [])}
    body.school_ids = [sid for sid in body.school_ids if sid in org_school_ids]
    if not body.school_ids:
        raise HTTPException(status_code=400, detail="לא נבחרו בתי ספר")
    advisors_before = school_activity.fetch_typed_advisors(db, table, body.school_ids)
    db.table(table).delete().eq("advisor_id", body.advisor_id).in_("school_id", body.school_ids).execute()
    _log_typed_advisor_changes(db, user, service_type, advisors_before, body.school_ids,
                               school_activity.client_surface(x_client_surface))

    for school_id in body.school_ids:
        still_typed = False
        for other_table in _TYPED_ADVISOR_TABLES.values():
            rows = (
                db.table(other_table)
                .select("advisor_id")
                .eq("school_id", school_id)
                .eq("advisor_id", body.advisor_id)
                .execute()
            )
            if rows.data:
                still_typed = True
                break
        if not still_typed:
            existing = db.table("advisor_schools").select("advisor_id").eq("school_id", school_id).execute()
            current_ids = [r["advisor_id"] for r in (existing.data or [])]
            if body.advisor_id in current_ids and len(current_ids) > 1:
                db.table("advisor_schools").delete().eq("advisor_id", body.advisor_id).eq("school_id", school_id).execute()

    return {"ok": True}


# ---------------------------------------------------------------------------
# Update requests (advisors submit → owner/manager approve)
# ---------------------------------------------------------------------------

class UpdateRequestIn(BaseModel):
    proposed_changes: dict


class ReviewRequestIn(BaseModel):
    status: str  # "approved" | "rejected"
    reviewer_note: str | None = None
    approved_fields: list[str] | None = None  # if set, only these fields are applied on approval


_approver_ids_cache: dict[str, tuple[list[str], float]] = {}
_APPROVER_TTL = 300  # 5 minutes


def invalidate_approver_ids_cache() -> None:
    global _approver_ids_cache
    _approver_ids_cache = {}


def _get_approver_ids(db, org_id: str) -> list[str]:
    """Return IDs of who should receive approval notifications within an org.
    Always includes all owners. Includes each manager only if they have
    can_approve_update_requests permission (via override or role default).
    Result cached per org for 5 minutes.
    """
    global _approver_ids_cache
    now = time.monotonic()
    cached = _approver_ids_cache.get(org_id)
    if cached and (now - cached[1]) < _APPROVER_TTL:
        return cached[0]

    all_candidates = (
        db.table("profiles")
        .select("id, role")
        .in_("role", ["owner", "manager"])
        .eq("org_id", org_id)
        .execute()
    )
    candidates = all_candidates.data or []
    owners = [r for r in candidates if r["role"] == "owner"]
    managers = [r for r in candidates if r["role"] == "manager"]
    ids = [r["id"] for r in owners]
    # Include each manager individually based on their effective permission
    for mgr in managers:
        mgr_user = {"id": mgr["id"], "role": "manager", "org_id": org_id}
        if _check_permission(db, mgr_user, "can_approve_update_requests"):
            ids.append(mgr["id"])
    _approver_ids_cache[org_id] = (ids, now)
    return ids


@router.post("/{school_id}/update-requests")
def submit_update_request(
    school_id: str,
    body: UpdateRequestIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    # Only a school the caller may see — the saved request (returned below) holds the card's current
    # values of the requested fields, so another school's request would reveal them.
    if user["role"] not in ("owner", "manager") and not _advisor_has_school_access(db, user, school_id):
        raise HTTPException(status_code=403, detail="אין גישה לבית ספר זה")
    is_delete_action = body.proposed_changes.get("_action") == "delete_school"
    if not is_delete_action and not _check_permission(db, user, "can_edit_school_directly"):
        if not _check_permission(db, user, "can_request_school_update"):
            raise HTTPException(status_code=403, detail="אין הרשאה להגיש בקשות עריכה")
    if not is_delete_action and body.proposed_changes.get("symbol"):
        cur = db.table("schools").select("symbol").eq("id", school_id).execute().data or []
        _require_symbol_free(db, user, school_id, cur[0].get("symbol") if cur else None,
                             str(body.proposed_changes["symbol"]))
    # Snapshot the values being changed at submit time, so the school's activity log can show
    # "before" for every requested field (also after the request is resolved). Non-fatal.
    original_values = None
    if not is_delete_action:
        try:
            snap = db.table("schools").select("*").eq("id", school_id).execute().data
            if snap:
                original_values = {k: snap[0].get(k) for k in body.proposed_changes if k != "_action"}
                # "gefen_accounts@<year>": the year's accounts (labels) before the request.
                for k in body.proposed_changes:
                    if k.startswith(GEFEN_ACCOUNTS_REQUEST_PREFIX):
                        year = k[len(GEFEN_ACCOUNTS_REQUEST_PREFIX):]
                        original_values[k] = [
                            gefen_accounts.covers_label(e["covers"])
                            for e in gefen_accounts.resolve_year_accounts(db, school_id, year, snap[0].get("stage"))
                        ]
        except Exception as exc:
            logger.warning("update request original_values snapshot failed (non-fatal): %s", exc)
    row = db.table("school_update_requests").insert({
        "school_id": school_id,
        "requester_id": user["id"],
        "proposed_changes": body.proposed_changes,
        "original_values": original_values,
        "status": "pending",
    }).execute()
    req_id = row.data[0]["id"]
    try:
        school_row = db.table("schools").select("*").eq("id", school_id).execute()
        school_name = school_row.data[0]["name"] if school_row.data else "בית ספר"
        approver_ids = _get_approver_ids(db, user["org_id"])
        if is_delete_action:
            notif_title = f'{user.get("full_name", "יועץ")} הגיש בקשה למחיקת בית הספר {school_name}'
            extra_data = {"is_delete_request": True}
        else:
            notif_title = f'{user.get("full_name", "יועץ")} ביקש לערוך את פרטי {school_name}'
            # Include current field values so approvers can see what's changing from→to
            school_obj = school_row.data[0] if school_row.data else {}
            current_values = {
                k: school_obj.get(k)
                for k in body.proposed_changes
                if k != "_action"
            }
            extra_data = {"current_values": current_values}
        notif_rows = [{
            "recipient_id": aid,
            "type": "update_request_submitted",
            "ref_id": req_id,
            "school_id": school_id,
            "data": {
                "title": notif_title,
                "school_name": school_name,
                "sender_name": user.get("full_name", ""),
                "proposed_changes": body.proposed_changes,
                "deeplink": "/notifications",
                **extra_data,
            }
        } for aid in approver_ids if aid != user["id"]]
        _create_notifications(db, notif_rows, pref_key="notify_update_request_submitted")
    except Exception as exc:
        logger.warning("update_request_submitted notification failed (non-fatal): %s", exc)
    return row.data[0]


@router.get("/update-requests")
def list_update_requests(user: Annotated[dict, Depends(get_current_user)]):
    for attempt in range(2):
        try:
            db = get_admin_client()
            if user["role"] in ("owner", "manager"):
                school_ids_res = db.table("schools").select("id").eq("org_id", user["org_id"]).execute()
                school_ids = [r["id"] for r in (school_ids_res.data or [])]
                if not school_ids:
                    return []
                rows = (
                    db.table("school_update_requests")
                    .select("*, schools(name), requester:profiles!requester_id(full_name, email)")
                    .in_("school_id", school_ids)
                    .order("created_at", desc=True)
                    .execute()
                )
            else:
                rows = (
                    db.table("school_update_requests")
                    .select("*, schools(name), requester:profiles!requester_id(full_name, email)")
                    .eq("requester_id", user["id"])
                    .order("created_at", desc=True)
                    .execute()
                )
            return rows.data
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_update_requests attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_update_requests failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.patch("/update-requests/{req_id}")
def review_update_request(
    req_id: str,
    body: ReviewRequestIn,
    user: Annotated[dict, Depends(get_current_user)],
    background_tasks: BackgroundTasks,
):
    _require_manager(user)
    if body.status not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="סטטוס לא חוקי")

    # Phase 1: read + validate only (NO status update — must happen after physical action)
    req = None
    school_name = "בית ספר"
    is_delete_req = False
    for attempt in range(2):
        try:
            db = get_admin_client()
            if not _check_permission(db, user, "can_approve_update_requests"):
                raise HTTPException(status_code=403, detail="אין הרשאה לאשר בקשות עדכון")
            req_row = db.table("school_update_requests").select("*").eq("id", req_id).execute()
            if not req_row.data:
                raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
            req = req_row.data[0]
            if req.get("school_id"):
                school_row = db.table("schools").select("name").eq("id", req["school_id"]).eq("org_id", user["org_id"]).execute()
                if not school_row.data:
                    # Another org's request — never let a reviewer apply it to that org's school.
                    raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
                school_name = school_row.data[0]["name"]
            if req["status"] != "pending":
                raise HTTPException(status_code=400, detail="הבקשה כבר טופלה")
            is_delete_req = req.get("proposed_changes", {}).get("_action") == "delete_school"
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("review_update_request attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("review_update_request failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    # Phase 2: apply changes (school deletion may cascade-delete many rows → may timeout)
    school_deleted = False
    school_status = None
    if body.status == "approved" and req.get("proposed_changes"):
        changes = dict(req["proposed_changes"])
        if changes.get("_action") == "delete_school":
            for del_attempt in range(2):
                try:
                    db = get_admin_client()
                    school_status = _soft_delete_school(db, req["school_id"], user["org_id"], user["id"], "update_request", req_id)
                    school_deleted = True
                    break
                except Exception as del_exc:
                    if del_attempt == 0:
                        logger.warning("school soft-delete attempt 1 failed: %s — resetting and retrying", del_exc)
                        reset_admin_client()
                        time.sleep(0.3)
                    else:
                        logger.error("school soft-delete failed after 2 attempts: %s", del_exc, exc_info=True)
                        raise HTTPException(status_code=500, detail="שגיאה זמנית בעדכון בית הספר — נסה שוב")
        else:
            db = get_admin_client()
            # Partial approval: if approved_fields is specified, only apply those fields
            if body.approved_fields is not None:
                changes = {k: v for k, v in changes.items() if k in body.approved_fields}
            changes.pop("stage", None)  # derived from the Gefen accounts — see update_school
            # Before anything is applied: a symbol another card already has is refused.
            symbol_before = None
            if changes.get("symbol"):
                cur = db.table("schools").select("symbol").eq("id", req["school_id"]).eq("org_id", user["org_id"]).execute().data or []
                if cur:
                    symbol_before = cur[0].get("symbol")
                    _require_symbol_free(db, user, req["school_id"], symbol_before, changes["symbol"])
            # "gefen_accounts@<year>" (a list of account labels): approving applies the year's
            # list — the approver is a manager, so removals are confirmed by the approval itself.
            for key in [k for k in changes if k.startswith(GEFEN_ACCOUNTS_REQUEST_PREFIX)]:
                labels = changes.pop(key) or []
                year = key[len(GEFEN_ACCOUNTS_REQUEST_PREFIX):]
                try:
                    _replace_gefen_accounts(
                        db, req["school_id"], year,
                        [{"covers": gefen_accounts.covers_from_label(lbl)} for lbl in labels],
                        allow_removal=True,
                    )
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc))
            if "add_advisor_to_school" in changes:
                advisor_id = changes.pop("add_advisor_to_school")
                db.table("advisor_schools").upsert({"advisor_id": advisor_id, "school_id": req["school_id"]}).execute()
            try:
                _clean_profile_changes(changes)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            if changes:
                touches_phones = any(k in changes for k in (*_CONTACT_PHONE_FIELDS, *_CONTACT_VISIBILITY_FIELDS, "extra_contacts"))
                old_phones = None
                if touches_phones:
                    old_res = db.table("schools").select(_CONTACT_PHONES_SELECT).eq("id", req["school_id"]).eq("org_id", user["org_id"]).execute()
                    old_phones = _school_phone_suffixes(old_res.data[0]) if old_res.data else None
                activity_before = school_activity.fetch_school(db, req["school_id"])
                updated = db.table("schools").update(changes).eq("id", req["school_id"]).execute()
                if updated.data:
                    school_activity.log_school_activity(
                        db, school_id=req["school_id"], org_id=user["org_id"], actor_id=user["id"],
                        source="update_request", action="updated", request_id=req_id,
                        before=activity_before, after=updated.data[0],
                    )
                    if "symbol" in changes:
                        _relink_if_symbol_changed(db, user, req["school_id"], symbol_before, updated.data[0])
                # A contact phone changed → calls with that number may belong to past meetings too.
                if old_phones is not None and updated.data and _school_phone_suffixes(updated.data[0]) != old_phones:
                    background_tasks.add_task(_resync_school_meetings_after_contact_change, user["org_id"], req["school_id"])

    # Phase 3: update request status — AFTER physical action succeeds
    from datetime import datetime, timezone
    # Per-field decision, persisted on the request so the school activity log can show
    # "אושר/נדחה ע"י X" per row (partial approvals used to live only in notification data).
    field_decisions = None
    if not is_delete_req:
        field_decisions = {
            k: ("approved" if body.status == "approved"
                and (body.approved_fields is None or k in body.approved_fields) else "rejected")
            for k in (req.get("proposed_changes") or {}) if k != "_action"
        }
    status_saved = False
    for status_attempt in range(2):
        try:
            db = get_admin_client()
            db.table("school_update_requests").update({
                "status": body.status,
                "reviewer_id": user["id"],
                "reviewer_note": body.reviewer_note,
                "resolved_at": datetime.now(timezone.utc).isoformat(),
                "field_decisions": field_decisions,
            }).eq("id", req_id).execute()
            status_saved = True
            break
        except Exception as exc:
            if status_attempt == 0:
                logger.warning("status update attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("status update failed after 2 attempts (non-fatal — action already applied): %s", exc)

    # The request no longer needs action from anyone — mark every approver's copy of the
    # "submitted" notification as read, not just the reviewer's (non-fatal). Only once the
    # status is saved: a request still 'pending' in the DB must stay highlighted for the others.
    if status_saved:
        try:
            db = get_admin_client()
            db.table("notifications").update({"read_at": datetime.now(timezone.utc).isoformat()}) \
                .eq("type", "update_request_submitted").eq("ref_id", req_id).is_("read_at", "null").execute()
        except Exception as exc:
            logger.warning("mark submitted notifications read failed (non-fatal): %s", exc)

    # Phase 4: notifications — each section independently non-fatal
    action_label = "מחיקת" if is_delete_req else "עריכת"
    notif_school_id = None if school_deleted else req.get("school_id")
    deeplink_advisor = "/notifications" if school_deleted else f'/school/{req.get("school_id")}'

    # Compute partial-approval metadata for advisor notification
    all_field_keys = [k for k in (req.get("proposed_changes") or {}) if k != "_action"]
    approved_fields_list = body.approved_fields  # None = full decision; list = partial
    is_partial = (
        not is_delete_req
        and approved_fields_list is not None
        and body.status == "approved"
        and len(approved_fields_list) < len(all_field_keys)
    )
    if is_partial:
        advisor_title = f'בקשתך לעריכת {school_name} אושרה באופן חלקי'
    elif body.status == "approved":
        advisor_title = f'בקשתך ל{action_label} {school_name} אושרה'
    else:
        advisor_title = f'בקשתך ל{action_label} {school_name} נדחתה'

    try:
        db = get_admin_client()
        _create_notifications(db, [{
            "recipient_id": req["requester_id"],
            "type": f"update_request_{body.status}",
            "ref_id": req_id,
            "school_id": notif_school_id,
            "data": {
                "title": advisor_title,
                "school_name": school_name,
                "sender_name": user.get("full_name", ""),
                "reviewer_note": body.reviewer_note,
                "deeplink": deeplink_advisor,
                "proposed_changes": req.get("proposed_changes"),
                "approved_fields": approved_fields_list,
                "is_partial": is_partial,
            }
        }], pref_key="notify_update_request_reviewed")
    except Exception as exc:
        logger.warning("advisor review notification failed (non-fatal): %s", exc)

    if user.get("role") != "owner":
        try:
            db = get_admin_client()
            req_submitter_name = ""
            try:
                sub_row = db.table("profiles").select("full_name").eq("id", req["requester_id"]).execute()
                req_submitter_name = sub_row.data[0]["full_name"] if sub_row.data else ""
            except Exception:
                pass
            owner_rows = db.table("profiles").select("id").eq("role", "owner").eq("org_id", user["org_id"]).execute()
            owner_ids = [r["id"] for r in (owner_rows.data or []) if r["id"] != user["id"]]
            if is_delete_req and body.status == "approved":
                owner_title = f'{user.get("full_name", "מנהל")} אישר את בקשת המחיקה של {school_name}'
                if req_submitter_name:
                    owner_title += f' שהוגשה על ידי {req_submitter_name}'
                owner_title += ' — הנתונים יימחקו סופית תוך 30 יום'
            elif is_delete_req:
                owner_title = f'{user.get("full_name", "מנהל")} דחה את בקשת המחיקה של {school_name}'
                if req_submitter_name:
                    owner_title += f' שהוגשה על ידי {req_submitter_name}'
            else:
                if is_partial:
                    status_verb = "אישר באופן חלקי"
                elif body.status == "approved":
                    status_verb = "אישר"
                else:
                    status_verb = "דחה"
                owner_title = f'{user.get("full_name", "מנהל")} {status_verb} את בקשת העריכה של {school_name}'
                if req_submitter_name:
                    owner_title += f' שהוגשה על ידי {req_submitter_name}'
            owner_notif_rows = [{
                "recipient_id": oid,
                "type": "update_request_result",
                "ref_id": req_id,
                "school_id": notif_school_id,
                "data": {
                    "title": owner_title,
                    "school_name": school_name,
                    "reviewer_name": user.get("full_name", ""),
                    "requester_name": req_submitter_name,
                    "status": body.status,
                    "reviewer_note": body.reviewer_note,
                    "deeplink": "/notifications",
                    "proposed_changes": req.get("proposed_changes"),
                    "approved_fields": approved_fields_list,
                    "is_partial": is_partial,
                }
            } for oid in owner_ids]
            _create_notifications(db, owner_notif_rows, pref_key="notify_update_request_result")
        except Exception as exc:
            logger.warning("owner review notification failed (non-fatal): %s", exc)

    return {"ok": True, "school_status": school_status}


@router.get("/notifications")
def get_notifications(
    user: Annotated[dict, Depends(get_current_user)],
    limit: int = 25,
    offset: int = 0,
    unread_only: bool = False,
):
    """Return a page of notifications for the current user from the unified notifications
    table, plus a total unread count and any pending goal-auto-update popups — both
    independent of the requested page so they stay correct regardless of how far the
    caller has paginated. `unread_only` narrows the page (not the count) to unread rows."""
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    for attempt in range(2):
        try:
            db = get_admin_client()
            page_q = (
                db.table("notifications")
                .select("*")
                .eq("recipient_id", user["id"])
            )
            if unread_only:
                page_q = page_q.is_("read_at", "null")
            rows = (
                page_q
                .order("created_at", desc=True)
                .range(offset, offset + limit)
                .execute()
            )
            items = rows.data or []
            has_more = len(items) > limit
            items = items[:limit]
            # Enrich update_request_submitted notifications with the current request status
            # so the frontend can show the correct reviewed state on remount (non-fatal)
            # (plus who decided, when, and per-field decisions for the "החלטה" column).
            try:
                req_cols = "id, status, reviewer_id, resolved_at, field_decisions, reviewer_note"
                req_map = {}
                action_ids = [n["ref_id"] for n in items
                              if n.get("type") == "update_request_submitted" and n.get("ref_id")]
                if action_ids:
                    req_rows = (db.table("school_update_requests")
                                .select(req_cols)
                                .in_("id", action_ids)
                                .execute())
                    req_map.update({("update_request_submitted", r["id"]): r for r in (req_rows.data or [])})
                # Same enrichment for the parallel profile-update-request flow
                p_action_ids = [n["ref_id"] for n in items
                                if n.get("type") == "profile_update_request_submitted" and n.get("ref_id")]
                if p_action_ids:
                    p_rows = (db.table("profile_update_requests")
                              .select(req_cols)
                              .in_("id", p_action_ids)
                              .execute())
                    req_map.update({("profile_update_request_submitted", r["id"]): r for r in (p_rows.data or [])})
                reviewer_names = {}
                reviewer_ids = list({r["reviewer_id"] for r in req_map.values() if r.get("reviewer_id")})
                if reviewer_ids:
                    try:
                        rv_rows = db.table("profiles").select("id, full_name, email").in_("id", reviewer_ids).execute()
                        reviewer_names = {p["id"]: p.get("full_name") or p.get("email") or "" for p in (rv_rows.data or [])}
                    except Exception as rv_exc:
                        logger.warning("reviewer name enrichment failed (non-fatal): %s", rv_exc)
                for n in items:
                    key = (n.get("type"), n.get("ref_id"))
                    if key[0] not in ("update_request_submitted", "profile_update_request_submitted") or not key[1]:
                        continue
                    r = req_map.get(key) or {}
                    n["data"] = {**(n.get("data") or {}),
                                 "request_status": r.get("status"),
                                 "request_reviewer_name": reviewer_names.get(r.get("reviewer_id")),
                                 "request_resolved_at": r.get("resolved_at"),
                                 "request_field_decisions": r.get("field_decisions"),
                                 "request_reviewer_note": r.get("reviewer_note")}
            except Exception as enrich_exc:
                logger.warning("request status enrichment failed (non-fatal): %s", enrich_exc)
            # goal_auto_updated / reconciliation_check_completed are delivered ONLY as
            # ephemeral bottom-left popups (GoalUpdatePopup / ReconciliationCompletedPopup) —
            # they must not appear in the bell list or count. Each is fetched as its own query
            # below (independent of the page window) so a pending popup is never missed just
            # because it falls outside the currently loaded page.
            POPUP_ONLY_TYPES = ("goal_auto_updated", "reconciliation_check_completed")
            items = [n for n in items if n.get("type") not in POPUP_ONLY_TYPES]

            # Total unread count, decoupled from the current page so it stays accurate
            # no matter how many pages have been loaded (non-fatal: falls back to 0).
            count = 0
            try:
                count_res = (
                    db.table("notifications")
                    .select("id", count="exact", head=True)
                    .eq("recipient_id", user["id"])
                    .not_.in_("type", list(POPUP_ONLY_TYPES))
                    .is_("read_at", "null")
                    .execute()
                )
                count = count_res.count or 0
            except Exception as count_exc:
                logger.warning("unread count query failed (non-fatal): %s", count_exc)

            goal_updates = []
            try:
                goal_res = (
                    db.table("notifications")
                    .select("*")
                    .eq("recipient_id", user["id"])
                    .eq("type", "goal_auto_updated")
                    .is_("read_at", "null")
                    .order("created_at", desc=True)
                    .limit(20)
                    .execute()
                )
                goal_updates = goal_res.data or []
            except Exception as goal_exc:
                logger.warning("goal_auto_updates query failed (non-fatal): %s", goal_exc)

            reconciliation_completions = []
            try:
                rc_res = (
                    db.table("notifications")
                    .select("*")
                    .eq("recipient_id", user["id"])
                    .eq("type", "reconciliation_check_completed")
                    .is_("read_at", "null")
                    .order("created_at", desc=True)
                    .limit(20)
                    .execute()
                )
                reconciliation_completions = rc_res.data or []
            except Exception as rc_exc:
                logger.warning("reconciliation_completions query failed (non-fatal): %s", rc_exc)

            return {
                "count": count, "items": items, "has_more": has_more,
                "goal_auto_updates": goal_updates,
                "reconciliation_completions": reconciliation_completions,
            }
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_notifications attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.warning("get_notifications failed after 2 attempts: %s", exc)
                return {"count": 0, "items": [], "goal_auto_updates": [], "reconciliation_completions": [], "has_more": False}  # silent fallback — not critical


@router.patch("/notifications/read-all")
def mark_all_notifications_read(user: Annotated[dict, Depends(get_current_user)]):
    from datetime import datetime, timezone
    try:
        db = get_admin_client()
        db.table("notifications").update({"read_at": datetime.now(timezone.utc).isoformat()}).eq("recipient_id", user["id"]).is_("read_at", "null").execute()
    except Exception as exc:
        logger.warning("mark_all_notifications_read failed: %s", exc)
    return {"ok": True}


@router.patch("/notifications/{notification_id}/read")
def mark_notification_read(notification_id: str, user: Annotated[dict, Depends(get_current_user)]):
    from datetime import datetime, timezone
    try:
        db = get_admin_client()
        db.table("notifications").update({"read_at": datetime.now(timezone.utc).isoformat()}).eq("id", notification_id).eq("recipient_id", user["id"]).is_("read_at", "null").execute()
    except Exception as exc:
        logger.warning("mark_notification_read failed: %s", exc)
    return {"ok": True}


@router.get("/upcoming-meetings")
def get_upcoming_meetings(user: Annotated[dict, Depends(get_current_user)]):
    """Return today's meetings where the current user is a performing advisor (for frontend
    meeting reminders). Same for every role — an owner/manager must NOT get reminder popups
    for other advisors' meetings just because they can see the whole org."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("Asia/Jerusalem")).date().isoformat()
    for attempt in range(2):
        try:
            db = get_admin_client()
            # Same "my meetings" definition as list_my_meetings: org-scoped via the embedded
            # inner-join, filtered DB-side on advisor_ids containing the caller.
            meetings = (
                db.table("meetings")
                .select("id, school_id, meeting_date, start_time, end_time, status, advisor_ids, notes, schools!inner(org_id, name)")
                .eq("schools.org_id", user["org_id"])
                .filter("advisor_ids", "cs", json.dumps([user["id"]]))
                .eq("meeting_date", today)
                # Both consumers (pre-meeting popup + end-of-meeting status popup) are only
                # meaningful for a still-scheduled meeting — never remind about a cancelled one.
                .eq("status", "scheduled")
                .execute()
                .data or []
            )
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("get_upcoming_meetings failed after 2 attempts (non-fatal): %s", exc)
                return []

    for m in meetings:
        m["school_name"] = (m.pop("schools", None) or {}).get("name", "")
        m["school_advisor_ids"] = []
    if meetings:
        # Fetch school-level advisors so the frontend knows fallback recipients for status reminders
        try:
            s_ids = list({m["school_id"] for m in meetings})
            school_advisors_rows = db.table("advisor_schools").select("school_id, advisor_id").in_("school_id", s_ids).execute().data or []
            school_advisors_map: dict = {}
            for row in school_advisors_rows:
                school_advisors_map.setdefault(row["school_id"], []).append(row["advisor_id"])
            for m in meetings:
                m["school_advisor_ids"] = school_advisors_map.get(m["school_id"], [])
        except Exception as exc:
            logger.warning("get_upcoming_meetings school-advisors enrichment failed (non-fatal): %s", exc)
    return meetings


@router.patch("/users/me/notification-preferences")
def update_notification_preferences(
    body: NotificationPreferencesIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    # Read fresh, never from the cached profile: a stale copy (or auth's fallback after a failed
    # lookup) would overwrite the user's other choices.
    try:
        rows = db.table("profiles").select("notification_preferences").eq("id", user["id"]).execute().data or []
    except Exception as exc:
        logger.warning("update_notification_preferences read failed: %s", exc)
        raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    current = (rows[0].get("notification_preferences") if rows else None) or {
        "meeting_reminder": True, "meeting_reminder_minutes": 10}
    # Every field of NotificationPreferencesIn is a key of the same name — each one sent is saved
    # (only some were before, so most "התאמה אישית" toggles silently didn't stick).
    new_prefs = {**current, **body.model_dump(exclude_none=True)}
    db.table("profiles").update({"notification_preferences": new_prefs}).eq("id", user["id"]).execute()
    invalidate_profile_cache(user["id"])
    if body.notify_attendance_reminder is False:
        try:
            attendance_reminders.close_for_user(db, user["id"])
        except Exception as exc:
            logger.warning("attendance reminder close_for_user failed (non-fatal): %s", exc)
    return {"ok": True, "notification_preferences": new_prefs}


def _fetch_all_rows(query, order_col: str | None = None, order_desc: bool = False, page_size: int = 1000):
    """Execute a Supabase/PostgREST query across as many pages as needed.

    PostgREST caps a single response at 1,000 rows by default (db-max-rows) regardless of how
    many rows actually match the query's filters — a plain `.execute()` on a large org's
    meetings silently truncates at exactly 1,000 with no error, which looks like data loss to
    the user. `query` must already have every semantic filter (`.eq`/`.gte`/`.in_`/...) applied;
    this only pages through that already-filtered result set via `.range()`, it does not scan an
    unfiltered table (see CLAUDE.md "DB-level filtering — no Python-side table scans").

    Paging itself now happens centrally (supabase_client.py auto-paginates any GET that hits
    the row cap, with a primary-key tie-breaker), so this is a single execute(). A manual
    `.range()` loop here would re-run an auto-chunked large `.in_()` query from the top on
    every page (quadratic). `page_size` is kept for call-site compatibility.
    """
    if order_col:
        query = query.order(order_col, desc=order_desc)
    return query.execute().data or []


# ---------------------------------------------------------------------------
# Meetings stats (aggregate per school — used by dashboard columns)
# ---------------------------------------------------------------------------

@router.get("/meetings-stats")
def get_meetings_stats(user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()

    try:
        if user["role"] in ("owner", "manager"):
            # Owners/managers see every school in their org — scope via an embedded inner-join
            # on schools.org_id (not a school_id IN list, which blows the URL limit for a large
            # org; and not an unfiltered scan, which would pull other orgs' meetings too).
            meetings_rows = _fetch_all_rows(
                db.table("meetings")
                .select("school_id, status, start_time, end_time, meeting_service_type, schools!inner(org_id)")
                .eq("schools.org_id", user["org_id"])
            )
        else:
            # Advisors: fetch org schools + assignments in parallel, then meetings
            with ThreadPoolExecutor(max_workers=2) as pool:
                schools_future = pool.submit(
                    lambda: db.table("schools").select("id, restrict_access_to").eq("org_id", user["org_id"]).execute()
                )
                assigned_future = pool.submit(
                    lambda: db.table("advisor_schools").select("school_id").eq("advisor_id", user["id"]).execute()
                )
                all_schools = schools_future.result().data or []
                advisor_ids = {r["school_id"] for r in (assigned_future.result().data or [])}

            accessible = {
                s["id"] for s in all_schools
                if s.get("restrict_access_to") is None
                or user["id"] in (s.get("restrict_access_to") or [])
                or s["id"] in advisor_ids
            }
            if not accessible:
                return {}
            # Fetch org-scoped meetings via the embedded join (no school_id IN list — see
            # list_all_meetings), then keep only this advisor's accessible schools.
            org_rows = _fetch_all_rows(
                db.table("meetings")
                .select("school_id, status, start_time, end_time, meeting_service_type, schools!inner(org_id)")
                .eq("schools.org_id", user["org_id"])
            )
            meetings_rows = [m for m in org_rows if m.get("school_id") in accessible]
    except Exception as exc:
        logger.warning("get_meetings_stats failed: %s", exc)
        return {}
    stats: dict = {}
    for m in meetings_rows:
        sid = m["school_id"]
        if sid not in stats:
            stats[sid] = {"completed": 0, "total_minutes": 0, "by_type": {}}
        if m.get("status") == "completed":
            svc = m.get("meeting_service_type") or "none"
            bt = stats[sid]["by_type"].setdefault(svc, {"completed": 0, "total_minutes": 0})
            stats[sid]["completed"] += 1
            bt["completed"] += 1
            st, et = m.get("start_time"), m.get("end_time")
            if st and et:
                try:
                    sh, sm = map(int, st.split(":"))
                    eh, em = map(int, et.split(":"))
                    diff = (eh * 60 + em) - (sh * 60 + sm)
                    if diff > 0:
                        stats[sid]["total_minutes"] += diff
                        bt["total_minutes"] += diff
                except Exception:
                    pass
    return stats


@router.get("/meetings/all")
def list_all_meetings(
    user: Annotated[dict, Depends(get_current_user)],
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    advisor_id: str | None = None,
    school_id: str | None = None,
    search: str | None = None,
    academic_year: str | None = None,
):
    """Org-wide meetings list for the admin 'פגישות' tab. Owner/manager only."""
    admin_access.require_admin_access(get_admin_client(), user, "admin_tab_meetings")
    meetings: list = []

    for attempt in range(2):
        try:
            db = get_admin_client()

            # Org scoping is done via a PostgREST embedded inner-join on schools.org_id — NOT by
            # fetching every school id and passing `school_id=in.(...)`. A large org (600+ schools)
            # turned that IN list into a ~25KB URL that the server rejected with a bare 400
            # ("JSON could not be generated"), surfacing to the user as a 503. Deliberately NOT
            # filtered by school status — a soft-deleted ("recycle bin") school's meeting history
            # must stay visible here even though the school itself is off the active roster.
            q = (
                db.table("meetings")
                .select("*, schools!inner(id, name, symbol, city, authority, district, org_id, client_type)")
                .eq("schools.org_id", user["org_id"])
            )
            if school_id:
                q = q.eq("schools.id", school_id)
            if search and search.strip():
                s = search.strip().replace(",", "")
                q = q.or_(f"name.ilike.%{s}%,symbol.ilike.%{s}%,city.ilike.%{s}%", reference_table="schools")
            if status:
                q = q.eq("status", status)
            if date_from:
                q = q.gte("meeting_date", date_from)
            if date_to:
                q = q.lte("meeting_date", date_to)
            if advisor_id:
                q = q.filter("advisor_ids", "cs", json.dumps([advisor_id]))
            if academic_year:
                q = q.eq("academic_year", academic_year)
            # A wide filter (a full academic year, no status) can match many thousands of rows
            # for a large org — PostgREST caps a single .execute() at 1,000, so page through it.
            meetings = _fetch_all_rows(q, order_col="meeting_date", order_desc=True)
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_all_meetings attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_all_meetings failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    for m in meetings:
        sc = m.pop("schools", None) or {}
        m["school_client_type"] = sc.get("client_type") or "school"
        m["school_name"] = sc.get("name", "")
        m["school_symbol"] = sc.get("symbol", "")
        m["school_city"] = sc.get("city", "")
        m["school_authority"] = sc.get("authority", "")
        m["school_district"] = sc.get("district", "")

    all_ids: set[str] = set()
    for m in meetings:
        for uid in (m.get("advisor_ids") or []):
            all_ids.add(uid)
        if m.get("advisor_id"):
            all_ids.add(m["advisor_id"])

    if all_ids:
        try:
            db = get_admin_client()
            profiles = db.table("profiles").select("id, full_name, email").in_("id", list(all_ids)).execute().data or []
            profiles_map = {p["id"]: p for p in profiles}
            for m in meetings:
                ids = m.get("advisor_ids") or ([m["advisor_id"]] if m.get("advisor_id") else [])
                m["advisor_profiles"] = [profiles_map[uid] for uid in ids if uid in profiles_map]
        except Exception as exc:
            logger.warning("list_all_meetings profile enrichment failed (non-fatal): %s", exc)
            for m in meetings:
                m["advisor_profiles"] = []
    else:
        for m in meetings:
            m["advisor_profiles"] = []

    note_counts = _count_meeting_notes([m["id"] for m in meetings])
    for m in meetings:
        m["notes_count"] = note_counts.get(m["id"], 0)

    return meetings


# ---------------------------------------------------------------------------
# Personal meetings (current user's own meetings — all roles)
# ---------------------------------------------------------------------------

@router.get("/meetings/my")
def list_my_meetings(
    user: Annotated[dict, Depends(get_current_user)],
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    academic_year: str | None = None,
):
    """Return meetings where the current user is listed as an advisor. Available to all roles."""
    for attempt in range(2):
        try:
            db = get_admin_client()

            # Org scoping via a PostgREST embedded inner-join on schools.org_id (see the detailed
            # comment in list_all_meetings — a 600+ school org made the old school_id=in.(...)
            # list a ~25KB URL the server rejected with a 400). Deliberately NOT filtered by
            # school status — a soft-deleted school's meeting history must stay visible here too.
            q = (
                db.table("meetings")
                .select("*, schools!inner(id, name, symbol, city, authority, district, org_id, client_type)")
                .eq("schools.org_id", user["org_id"])
                .filter("advisor_ids", "cs", json.dumps([user["id"]]))
            )
            if status:
                q = q.eq("status", status)
            if date_from:
                q = q.gte("meeting_date", date_from)
            if date_to:
                q = q.lte("meeting_date", date_to)
            if academic_year:
                q = q.eq("academic_year", academic_year)
            # Same 1,000-row PostgREST response cap as list_all_meetings — page through it.
            meetings = _fetch_all_rows(q, order_col="meeting_date", order_desc=True)
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_my_meetings attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_my_meetings failed: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    for m in meetings:
        sc = m.pop("schools", None) or {}
        m["school_client_type"] = sc.get("client_type") or "school"
        m["school_name"] = sc.get("name", "")
        m["school_symbol"] = sc.get("symbol", "")
        m["school_city"] = sc.get("city", "")
        m["school_authority"] = sc.get("authority", "")
        m["school_district"] = sc.get("district", "")

    if meetings:
        try:
            db = get_admin_client()
            all_ids: set[str] = set()
            for m in meetings:
                for uid in (m.get("advisor_ids") or []):
                    all_ids.add(uid)
            if all_ids:
                profiles = db.table("profiles").select("id, full_name, email") \
                    .in_("id", list(all_ids)).execute().data or []
                profiles_map = {p["id"]: p for p in profiles}
                for m in meetings:
                    ids = m.get("advisor_ids") or []
                    m["advisor_profiles"] = [profiles_map[uid] for uid in ids if uid in profiles_map]
        except Exception as exc:
            logger.warning("list_my_meetings profile enrichment failed (non-fatal): %s", exc)
            for m in meetings:
                m.setdefault("advisor_profiles", [])

    note_counts = _count_meeting_notes([m["id"] for m in meetings])
    for m in meetings:
        m["notes_count"] = note_counts.get(m["id"], 0)

    return meetings


# ---------------------------------------------------------------------------
# Meeting status reminders (manual trigger by manager/owner)
# ---------------------------------------------------------------------------

@router.post("/meetings/{meeting_id}/send-status-reminder")
def send_status_reminder(
    meeting_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    force: bool = False,
):
    """Send a manual status-update reminder to the meeting's advisors."""
    from datetime import datetime, timezone, timedelta
    admin_access.require_admin_access(get_admin_client(), user, "admin_meetings_manage_others")

    for attempt in range(2):
        try:
            db = get_admin_client()

            # Fetch meeting — joined through schools to enforce org scoping (meetings has
            # no org_id column of its own).
            m_res = (
                db.table("meetings").select("*, schools!inner(org_id)")
                .eq("id", meeting_id).eq("schools.org_id", user["org_id"]).execute()
            )
            if not m_res.data:
                raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
            meeting = m_res.data[0]
            meeting.pop("schools", None)

            if meeting["status"] != "scheduled":
                raise HTTPException(status_code=400, detail="הפגישה אינה במצב 'נקבעה'")

            now = datetime.now(timezone.utc)
            cutoff = (now - timedelta(hours=72)).isoformat()

            # Check for existing recent reminder (within 72h)
            existing_res = db.table("meeting_status_reminders").select("id, sent_at, recipient_id") \
                .eq("meeting_id", meeting_id).gte("sent_at", cutoff).execute()

            if existing_res.data and not force:
                last = max(existing_res.data, key=lambda r: r["sent_at"])
                recipient_ids = list({r["recipient_id"] for r in existing_res.data})
                p_res = db.table("profiles").select("id, full_name, email") \
                    .in_("id", recipient_ids).execute()
                profiles_map = {p["id"]: p for p in (p_res.data or [])}
                return {
                    "already_sent": True,
                    "last_sent_at": last["sent_at"],
                    "recipients": [profiles_map.get(rid, {"id": rid}) for rid in recipient_ids],
                }

            # Determine recipients: meeting advisors, else school's assigned advisors
            advisor_ids = meeting.get("advisor_ids") or []
            if not advisor_ids and meeting.get("advisor_id"):
                advisor_ids = [meeting["advisor_id"]]
            if not advisor_ids:
                school_advisors = db.table("advisor_schools").select("advisor_id") \
                    .eq("school_id", meeting["school_id"]).execute()
                advisor_ids = [r["advisor_id"] for r in (school_advisors.data or [])]

            if not advisor_ids:
                raise HTTPException(status_code=400, detail="לא נמצאו יועצים מוקצים לפגישה זו")

            records = [{
                "meeting_id": meeting_id,
                "school_id": meeting["school_id"],
                "recipient_id": aid,
                "sent_by": user["id"],
            } for aid in advisor_ids]
            db.table("meeting_status_reminders").insert(records).execute()

            p_res = db.table("profiles").select("id, full_name, email") \
                .in_("id", advisor_ids).execute()
            profiles_map = {p["id"]: p for p in (p_res.data or [])}
            return {
                "ok": True,
                "already_sent": False,
                "recipients": [profiles_map.get(aid, {"id": aid}) for aid in advisor_ids],
                "sent_at": now.isoformat(),
            }
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("send_status_reminder attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("send_status_reminder failed: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת")


@router.get("/meetings/pending-status-reminders")
def get_pending_status_reminders(user: Annotated[dict, Depends(get_current_user)]):
    """Return pending (unshown) manual status reminders for the current user."""
    from datetime import datetime, timezone, timedelta
    for attempt in range(2):
        try:
            db = get_admin_client()
            now = datetime.now(timezone.utc)
            cutoff = (now - timedelta(hours=72)).isoformat()

            rem_res = db.table("meeting_status_reminders").select("id, meeting_id, school_id, sent_at") \
                .eq("recipient_id", user["id"]).is_("shown_at", "null").gte("sent_at", cutoff).execute()
            reminders = rem_res.data or []
            if not reminders:
                return []

            meeting_ids = list({r["meeting_id"] for r in reminders})
            m_res = db.table("meetings").select(
                "id, school_id, meeting_date, start_time, end_time, status, notes, advisor_ids"
            ).in_("id", meeting_ids).execute()
            meetings_map = {m["id"]: m for m in (m_res.data or [])}

            school_ids = list({r["school_id"] for r in reminders})
            s_res = db.table("schools").select("id, name").in_("id", school_ids).execute()
            schools_map = {s["id"]: s["name"] for s in (s_res.data or [])}

            result = []
            for r in reminders:
                m = meetings_map.get(r["meeting_id"])
                if not m:
                    continue
                if m["status"] != "scheduled":
                    try:
                        db.table("meeting_status_reminders").update({"shown_at": now.isoformat()}).eq("id", r["id"]).execute()
                    except Exception:
                        pass
                    continue
                result.append({
                    "reminder_id": r["id"],
                    "id": m["id"],
                    "school_id": m["school_id"],
                    "school_name": schools_map.get(m["school_id"], ""),
                    "meeting_date": m["meeting_date"],
                    "start_time": m["start_time"],
                    "end_time": m["end_time"],
                    "status": m["status"],
                    "notes": m.get("notes"),
                    "advisor_ids": m.get("advisor_ids") or [],
                })
            return result
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("get_pending_status_reminders failed (non-fatal): %s", exc)
                return []


@router.patch("/meetings/status-reminders/{reminder_id}/mark-shown")
def mark_status_reminder_shown(
    reminder_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Mark a manual status reminder as shown (called after popup is dismissed)."""
    from datetime import datetime, timezone
    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("meeting_status_reminders").update({"shown_at": datetime.now(timezone.utc).isoformat()}) \
                .eq("id", reminder_id).eq("recipient_id", user["id"]).execute()
            return {"ok": True}
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("mark_status_reminder_shown failed (non-fatal): %s", exc)
                return {"ok": False}


# ---------------------------------------------------------------------------
# Automated meeting reminder emails (daily cron-triggered, Phase 1)
# ---------------------------------------------------------------------------

CRON_SECRET = os.getenv("CRON_SECRET", "")


_HEBREW_WEEKDAY_NAMES = {
    0: "יום שני", 1: "יום שלישי", 2: "יום רביעי", 3: "יום חמישי",
    4: "יום שישי", 5: "יום שבת", 6: "יום ראשון",
}


def _due_meeting_dates(today):
    """Dates whose meetings should be reminded today. The daily trigger only
    runs Sun-Thu (Israeli business week); Thursday's run must also absorb
    Saturday and Sunday meetings since there is no Fri/Sat run to catch them."""
    from datetime import timedelta
    tomorrow = today + timedelta(days=1)
    dates = [tomorrow]
    if today.weekday() == 3:  # Thursday
        dates += [tomorrow + timedelta(days=1), tomorrow + timedelta(days=2)]  # Saturday, Sunday
    return dates


def _day_phrases(meeting_date: str, today: "date") -> tuple[str, str]:
    """Returns (ל-form, ב-form) of the meeting day, e.g. ('למחר', 'מחר') or
    ('ליום ראשון', 'ביום ראשון') — used when the reminder is sent more than
    one day ahead (Thursday's run absorbing Saturday/Sunday meetings)."""
    from datetime import date, timedelta
    d = date.fromisoformat(meeting_date)
    if d == today:
        return "להיום", "היום"
    if d == today + timedelta(days=1):
        return "למחר", "מחר"
    day_name = _HEBREW_WEEKDAY_NAMES[d.weekday()]
    return f"ל{day_name}", f"ב{day_name}"


BLOCKED_DATE_SCOPE_FIELDS = ("sector", "district", "authority", "stage", "supervision", "city")


def _find_blocking_rule(db, org_id: str, date_iso: str, school: dict | None = None) -> dict | None:
    """Returns the first blocked_dates row covering date_iso for this org — either an
    org-wide rule (scope_field is null) or a rule scoped to a school field/value that matches
    the given school. `school` is only needed when checking scoped rules; a caller that only
    cares about org-wide blocking (e.g. before it knows which school) can omit it."""
    rows = (
        db.table("blocked_dates").select("*").eq("org_id", org_id)
        .lte("start_date", date_iso).gte("end_date", date_iso)
        .execute().data or []
    )
    for r in rows:
        if not r.get("scope_field"):
            return r
        if school and school.get(r["scope_field"]) in (r.get("scope_values") or []):
            return r
    return None


def _is_date_blocked(db, org_id: str, date_iso: str, school: dict | None = None) -> bool:
    return _find_blocking_rule(db, org_id, date_iso, school) is not None


@router.get("/blocked-dates")
def list_blocked_dates(user: Annotated[dict, Depends(get_current_user)]):
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("blocked_dates").select("*").eq("org_id", user["org_id"])
                .order("start_date").execute().data or []
            )
            return rows
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_blocked_dates attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("list_blocked_dates failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


def _require_blocked_dates_editor(user: dict) -> None:
    """Owner/manager, or an advisor granted משימות → ניהול (the round setup's "פרטים טכניים"
    step adds and removes blocked dates)."""
    if user["role"] in ("owner", "manager"):
        return
    admin_access.require_admin_access(get_admin_client(), user, "admin_tasks_manage")


@router.post("/blocked-dates")
def create_blocked_date(body: BlockedDateIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_blocked_dates_editor(user)
    if not body.reason.strip():
        raise HTTPException(status_code=400, detail="יש להזין הערה עבור טווח התאריכים החסום")
    if body.scope_field and body.scope_field not in BLOCKED_DATE_SCOPE_FIELDS:
        raise HTTPException(status_code=400, detail="שדה פלח לא תקין")
    if body.end_date < body.start_date:
        raise HTTPException(status_code=400, detail="תאריך הסיום חייב להיות אחרי תאריך ההתחלה")
    db = get_admin_client()
    data = {
        "org_id": user["org_id"],
        "start_date": body.start_date,
        "end_date": body.end_date,
        "reason": body.reason.strip(),
        "scope_field": body.scope_field,
        "scope_values": body.scope_values if body.scope_field else None,
        "created_by": user["id"],
    }
    try:
        res = db.table("blocked_dates").insert(data).execute()
        return res.data[0]
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"שגיאת DB: {str(e)}")


@router.delete("/blocked-dates/{blocked_date_id}")
def delete_blocked_date(blocked_date_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_blocked_dates_editor(user)
    db = get_admin_client()
    db.table("blocked_dates").delete().eq("id", blocked_date_id).eq("org_id", user["org_id"]).execute()
    return {"ok": True}


@router.get("/{school_id}/blocked-date-check")
def check_blocked_date(school_id: str, date: str, user: Annotated[dict, Depends(get_current_user)]):
    for attempt in range(2):
        try:
            db = get_admin_client()
            # Resolve org from the CALLER, not from the school row — a school_id that belongs
            # to a different org must 404, not silently compute blocking rules against that
            # other org's blocked_dates.
            # NOT .single() — that raises PGRST116 on zero matches (e.g. a cross-org
            # school_id, which is the normal/expected case here, not an error), which would
            # get caught below as a generic exception and misreported as a 503 instead of
            # the intended 404.
            school_rows = (
                db.table("schools").select(",".join(("org_id",) + BLOCKED_DATE_SCOPE_FIELDS))
                .eq("id", school_id).eq("org_id", user["org_id"]).execute().data
            )
            school = school_rows[0] if school_rows else None
            if not school:
                raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
            rule = _find_blocking_rule(db, user["org_id"], date, school)
            return {"blocked": rule is not None, "reason": rule["reason"] if rule else None}
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("check_blocked_date attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("check_blocked_date failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


def _org_reminders_default_on(db, school_id: str) -> bool:
    """Automation 1 (organizations.meeting_reminders_enabled) is used ONLY to decide the
    default state of a new meeting's reminder toggle at creation time — it is NOT consulted
    at send time (send_due_reminders). Fails OPEN (True) on any lookup failure.
    A district/ownership client card (client_entities) never gets reminders: always False."""
    try:
        s = db.table("schools").select("org_id, client_type").eq("id", school_id).single().execute().data or {}
        if client_entities.is_entity(s):
            return False
        oid = s.get("org_id")
        if not oid:
            return True
        o = db.table("organizations").select("meeting_reminders_enabled").eq("id", oid).single().execute().data or {}
        val = o.get("meeting_reminders_enabled")
        return True if val is None else bool(val)
    except Exception as exc:
        logger.warning("_org_reminders_default_on lookup failed (non-fatal, fail-open): %s", exc)
        return True


def _reminder_eligible(meeting_date, participants, org_on: bool) -> bool:
    """A meeting qualifies for an auto-enabled reminder toggle only if automation 1 is on,
    it has at least one participant, and its date is strictly in the future (Asia/Jerusalem)
    — the daily cron only ever sends 'the day before', never same-day."""
    if not org_on or not participants or not meeting_date:
        return False
    try:
        from zoneinfo import ZoneInfo
        today_il = datetime.now(ZoneInfo("Asia/Jerusalem")).date()
        return date.fromisoformat(str(meeting_date)) > today_il
    except Exception:
        return False


def _hebrew_join(names: list[str]) -> str:
    names = [n for n in names if n]
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " ו" + names[-1]


def _opt_out_footer_html(opt_out_link: str | None) -> str:
    """Shared footer line for the reminder/upload-request email builders below — mirrors
    booking_logic._opt_out_footer_html's wording/placement for the direct-coordination and
    booking-agent emails, kept as a separate copy here to avoid importing booking_logic just
    for this one string (schools_router already imports it locally where actually needed)."""
    if not opt_out_link:
        return ""
    return f'<p style="margin: 8px 0 0 0; font-size: 11px; color: #94a3b8;">' \
           f'<a href="{opt_out_link}" style="color: #94a3b8;">להסרה מרשימת התפוצה</a></p>'


_REMINDER_LOCATION_LABEL_HE = {"remote": "מרחוק", "physical": "באופן פיזי בבית הספר"}


def _build_reminder_email_html(recipient_name: str, when_lamed: str, when_bet: str, meeting_date: str,
                                start_time: str | None, advisor_name: str, meeting_service_type: str = "gefen",
                                meeting_type: str | None = None, opt_out_link: str | None = None) -> str:
    from datetime import date
    first_name = (recipient_name or "").strip().split(" ")[0]
    greeting = f"היי {first_name}," if first_name else "היי,"
    date_fmt = date.fromisoformat(meeting_date).strftime("%d/%m/%y")
    advisor_clause = f" עם {advisor_name}" if advisor_name else ""
    time_clause = f", בשעה {start_time}" if start_time else ""
    loc_label = _REMINDER_LOCATION_LABEL_HE.get(meeting_type, _REMINDER_LOCATION_LABEL_HE["remote"])
    location_clause = f", שתתקיים {loc_label}"
    # Round 16 — this used to hardcode "על תקציב הגפ\"ן" regardless of the meeting's actual
    # type, so a שוטף/מחוז reminder said the wrong thing. Now reflects meeting_service_type;
    # "gefen" keeps the exact original wording (no visible change for existing recipients).
    if meeting_service_type == "current":
        body_line = f'רצינו להזכיר לך על הפגישה השוטפת על התוכנה הכספית שמתוכננת {when_lamed}, בתאריך <b>{date_fmt}</b>{time_clause}{advisor_clause}{location_clause}.'
    elif meeting_service_type == "gefen_current":
        body_line = f'רצינו להזכיר לך על הפגישה שמתוכננת {when_lamed}, בתאריך <b>{date_fmt}</b>{time_clause}{advisor_clause}{location_clause} על תקציב הגפ"ן ועל התוכנה הכספית.'
    elif meeting_service_type == "district":
        body_line = f'רצינו להזכיר לך על הפגישה שמתוכננת {when_lamed}, בתאריך <b>{date_fmt}</b>{time_clause}{advisor_clause}{location_clause} בנושא המחוז.'
    elif meeting_service_type == "takuma":
        body_line = f'רצינו להזכיר לך על הפגישה שמתוכננת {when_lamed}, בתאריך <b>{date_fmt}</b>{time_clause}{advisor_clause}{location_clause} בנושא תקומה.'
    else:
        body_line = f'רצינו להזכיר לך על הפגישה שמתוכננת {when_lamed}, בתאריך <b>{date_fmt}</b>{time_clause}{advisor_clause}{location_clause} על תקציב הגפ"ן.'
    opt_out_html = _opt_out_footer_html(opt_out_link)
    return f"""
<html>
<body dir="rtl" style="font-family: Arial, sans-serif; font-size: 14px; color: #1e293b;
                       background: #f8fafc; margin: 0; padding: 24px;">
  <div style="max-width: 520px; margin: 0 auto; background: white;
              border-radius: 12px; border: 1px solid #e2e8f0; overflow: hidden;">
    <div style="background: #0070F3; padding: 20px 24px;">
      <p style="margin: 0; color: white; font-size: 14px; font-weight: 700;">גפן AI</p>
      <p style="margin: 4px 0 0 0; color: rgba(255,255,255,0.8); font-size: 12px;">תזכורת פגישה</p>
    </div>
    <div style="padding: 28px 24px;">
      <p style="margin: 0 0 16px 0; font-size: 15px;">{greeting}</p>
      <p style="margin: 0 0 16px 0; color: #334155; line-height: 1.8;">
        {body_line}
      </p>
      <p style="margin: 0; color: #334155; line-height: 1.8;">
        נתראה {when_bet} :)
      </p>
    </div>
    <div style="background: #f1f5f9; padding: 12px 24px; text-align: center;">
      <p style="margin: 0; font-size: 11px; color: #94a3b8;">נשלח אוטומטית מגפן AI</p>
      {opt_out_html}
    </div>
  </div>
</body>
</html>"""


def _build_secretary_upload_email_html(recipient_name: str, when_bet: str, school_name: str,
                                        year_groups: list[tuple[str, list[tuple[str, str | None]]]], upload_url: str,
                                        meeting_date: str, start_time: str | None, advisor_name: str,
                                        opt_out_link: str | None = None) -> str:
    """year_groups = [(year, [(file label, download hint)])] — see meeting_upload_logic.email_lines."""
    from datetime import date
    from meeting_upload_logic import HOW_TO_DOWNLOAD_NOTE, files_list_email_html
    first_name = (recipient_name or "").strip().split(" ")[0]
    greeting = f"היי {first_name}," if first_name else "היי,"
    date_fmt = date.fromisoformat(meeting_date).strftime("%d/%m/%y")
    time_clause = f", בשעה {start_time}" if start_time else ""
    advisor_clause = f" עם {advisor_name}" if advisor_name else ""
    # Grouped by academic year — a header line per year followed by that year's own file
    # list, rather than suffixing the year onto every single line (friendlier to read,
    # especially when several academic years' files are requested in the same email).
    items_html = "".join(
        "<p style='margin:0 0 6px 0; font-weight:700; color:#1e293b;'>"
        f"עבור שנת הלימודים {year}:</p>"
        + files_list_email_html(lines)
        for year, lines in year_groups
    )
    opt_out_html = _opt_out_footer_html(opt_out_link)
    return f"""
<html>
<body dir="rtl" style="font-family: Arial, sans-serif; font-size: 14px; color: #1e293b;
                       background: #f8fafc; margin: 0; padding: 24px;">
  <div style="max-width: 560px; margin: 0 auto; background: white;
              border-radius: 12px; border: 1px solid #e2e8f0; overflow: hidden;">
    <div style="background: #0070F3; padding: 20px 24px;">
      <p style="margin: 0; color: white; font-size: 14px; font-weight: 700;">גפן AI</p>
      <p style="margin: 4px 0 0 0; color: rgba(255,255,255,0.8); font-size: 12px;">בקשת קבצים לפגישה</p>
    </div>
    <div style="padding: 28px 24px;">
      <p style="margin: 0 0 16px 0; font-size: 15px;">{greeting}</p>
      <p style="margin: 0 0 16px 0; color: #334155; line-height: 1.8;">
        לקראת הפגישה שתתקיים {when_bet}, <b>{date_fmt}</b>{time_clause}{advisor_clause} על תקציב הגפ"ן,
        נשמח <b>שתעלו עוד היום</b> את <b>קבצי האקסל הבאים</b> בקישור המצורף כדי שנוכל להיערך בהתאם:
      </p>
      {items_html}
      <div style="text-align: center; margin-bottom: 8px;">
        <a href="{upload_url}"
           style="display: inline-block; background: #0070F3; color: white;
                  font-size: 14px; font-weight: 700; padding: 12px 28px;
                  border-radius: 8px; text-decoration: none;">
          העלאת קבצים
        </a>
      </div>
      <p style="margin: 8px 0 0 0; font-size: 13px; color: #64748b; text-align: center;">{HOW_TO_DOWNLOAD_NOTE}</p>
    </div>
    <div style="background: #f1f5f9; padding: 12px 24px; text-align: center;">
      <p style="margin: 0; font-size: 11px; color: #94a3b8;">נשלח אוטומטית מגפן AI</p>
      {opt_out_html}
    </div>
  </div>
</body>
</html>"""


# The reminders run every hour (pg_cron `meeting-send-due-reminders`); Israel time decides.
# 08:00 is the main send; later hours only find meetings created/moved into the window since.
REMINDER_FIRST_HOUR = 8
REMINDER_LAST_HOUR = 16
REMINDER_SAME_DAY_MIN_LEAD_MINUTES = 180
REMINDER_CLAIM_STALE_MINUTES = 10
# A row from before meeting_reminders.meeting_date existed counts for a date only if it was
# sent this close before it (Thursday's run reaches Sunday = 3 days ahead).
_LEGACY_REMINDER_LOOKBACK_DAYS = 4


def _reminder_now() -> datetime:
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Jerusalem"))


def _reminder_window_open(now_il: datetime) -> bool:
    """Sun-Thu (Python weekday 6, 0-3), 08:00 through the 16:00 run."""
    return now_il.weekday() in (6, 0, 1, 2, 3) and REMINDER_FIRST_HOUR <= now_il.hour <= REMINDER_LAST_HOUR


def _same_day_far_enough(meeting: dict, now_il: datetime) -> bool:
    """A meeting of today is reminded only when it has a start time at least 3 hours away."""
    try:
        hh, mm = str(meeting.get("start_time") or "").split(":")[:2]
        start = now_il.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    except (ValueError, TypeError):
        return False
    return start - now_il >= timedelta(minutes=REMINDER_SAME_DAY_MIN_LEAD_MINUTES)


def _reminded_for_date(rows: list, meeting_date: str) -> bool:
    """True when meeting_reminders already holds a row for the meeting's current date."""
    target = date.fromisoformat(meeting_date)
    for r in rows:
        if r.get("meeting_date"):
            if str(r["meeting_date"])[:10] == meeting_date:
                return True
            continue
        try:
            sent_on = date.fromisoformat(str(r.get("sent_at") or "")[:10])
        except ValueError:
            continue
        if target - timedelta(days=_LEGACY_REMINDER_LOOKBACK_DAYS) <= sent_on <= target:
            return True
    return False


def _claim_meeting_reminder(db, meeting_id: str, meeting_date: str) -> bool:
    """Takes the (meeting, date) claim; False = another run has it. A claim left unfinished by
    a run that died mid-send (older than 10 min) is taken over once; a finished one never is —
    even if logging its rows failed, which would otherwise resend every hour."""
    row = {"meeting_id": meeting_id, "meeting_date": meeting_date}
    for attempt in range(2):
        try:
            db.table("meeting_reminder_claims").insert(row).execute()
            return True
        except Exception as exc:
            if "duplicate" not in str(exc).lower() and "23505" not in str(exc):
                logger.error("send_due_reminders: claim failed for meeting %s: %s", meeting_id, exc)
                return False
            if attempt:
                return False
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=REMINDER_CLAIM_STALE_MINUTES)).isoformat()
            try:
                db.table("meeting_reminder_claims").delete() \
                    .eq("meeting_id", meeting_id).eq("meeting_date", meeting_date) \
                    .lt("claimed_at", cutoff).is_("finished_at", "null").execute()
            except Exception as del_exc:
                logger.warning("send_due_reminders: stale claim cleanup failed for %s: %s", meeting_id, del_exc)
                return False
    return False


@router.post("/meetings/send-due-reminders")
def send_due_reminders(request: Request, school_id: str | None = None):
    """Cron-triggered every hour (pg_cron; GitHub Actions as a backup); sends only Sun-Thu
    08:00-16:00 Israel time. Sends a reminder email to each participant of meetings scheduled
    for the 'due' date(s) per _due_meeting_dates(), plus today's meetings at least 3 hours
    ahead. Tracked per-recipient in meeting_reminders with the meeting's date, so a meeting is
    attempted once per date — a moved meeting is reminded again for its new date — and
    per-recipient failures are visible. meeting_reminder_claims keeps overlapping runs apart.

    `school_id` is an optional manual-testing filter (NOT used by the real cron
    trigger, which never passes it): when set, only that school's due meetings
    are considered, so a manual test run never touches other real schools'
    meetings/participants."""
    if not CRON_SECRET or request.headers.get("X-Cron-Secret") != CRON_SECRET:
        raise HTTPException(status_code=401, detail="unauthorized")

    now_il = _reminder_now()
    today_il = now_il.date()
    # The manual test filter (school_id) is never held back by the send window.
    if not school_id and not _reminder_window_open(now_il):
        return {"ok": True, "sent": 0, "failed": 0, "skipped_meetings": 0, "outside_hours": True}
    # Tomorrow (Thursday: through Sunday) + today's meetings still far enough ahead.
    due_dates = [d.isoformat() for d in _due_meeting_dates(today_il)] + [today_il.isoformat()]

    meetings = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            query = (
                db.table("meetings")
                .select("id, school_id, meeting_date, start_time, end_time, status, participants, advisor_ids, meeting_service_type, meeting_type, reminder_enabled, academic_year, requested_upload_years, stage_scope")
                .eq("status", "scheduled")
                .in_("meeting_date", due_dates)
            )
            if school_id:
                query = query.eq("school_id", school_id)
            res = query.execute()
            meetings = res.data or []
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("send_due_reminders attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("send_due_reminders failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת")

    meetings = [
        m for m in meetings
        if m["meeting_date"] != today_il.isoformat() or _same_day_far_enough(m, now_il)
    ]
    # A שוטף meeting with its toggle off has nobody to email (no file request for שוטף).
    meetings = [m for m in meetings if m.get("reminder_enabled") or m.get("meeting_service_type") != "current"]

    # Hourly runs: drop every meeting already handled for its CURRENT date before loading
    # anything else, so a run with no new/moved meeting costs just these two small queries.
    # A meeting moved after its reminder has no row for the new date → it is due again.
    if meetings:
        try:
            db = get_admin_client()
            r_rows = (
                db.table("meeting_reminders").select("meeting_id, meeting_date, sent_at")
                .in_("meeting_id", [m["id"] for m in meetings]).execute().data or []
            )
        except Exception as exc:
            logger.error("send_due_reminders: sent-reminders lookup failed: %s", exc, exc_info=True)
            raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת")
        rows_by_meeting: dict[str, list] = {}
        for r in r_rows:
            rows_by_meeting.setdefault(r["meeting_id"], []).append(r)
        meetings = [m for m in meetings if not _reminded_for_date(rows_by_meeting.get(m["id"], []), m["meeting_date"])]

    if not meetings:
        return {"ok": True, "sent": 0, "failed": 0, "skipped_meetings": 0}

    school_ids = list({m["school_id"] for m in meetings})
    schools_map = {}
    try:
        db = get_admin_client()
        s_res = db.table("schools").select(
            "id, name, stage, finance_software, org_id, "
            "principal_name, principal_phone, principal_email, "
            "principal_chativa_name, principal_chativa_phone, principal_chativa_email, "
            "secretary_name, secretary_phone, secretary_email, "
            "secretary_chativa_name, secretary_chativa_phone, secretary_chativa_email, "
            "finance_contact_name, finance_contact_phone, finance_contact_email, "
            "finance_contact_chativa_name, finance_contact_chativa_phone, finance_contact_chativa_email, "
            "extra_contacts, gefen_files_responsible, client_type"
        ).in_("id", school_ids).execute()
        schools_map = {s["id"]: s for s in (s_res.data or [])}
    except Exception as exc:
        logger.warning("send_due_reminders: school name lookup failed (non-fatal): %s", exc)
    # A district/ownership client card's meetings never get a reminder or a file request.
    meetings = [m for m in meetings if not client_entities.is_entity(schools_map.get(m["school_id"]))]

    # Per-org automation toggle for the secretary/finance file-upload-request email
    # (organizations.secretary_upload_request_enabled). This is an INDEPENDENT send-time
    # switch — it can send the מנהלנית her upload request even when the meeting's own
    # reminder toggle is off. Automation 1 (meeting_reminders_enabled) is NOT read here at
    # all: it only sets the per-meeting toggle default at creation time. Missing org_id or a
    # failed lookup fails OPEN (True).
    org_ids = list({s.get("org_id") for s in schools_map.values() if s.get("org_id")})
    org_settings_map = {}
    if org_ids:
        try:
            db = get_admin_client()
            o_res = db.table("organizations").select(
                "id, secretary_upload_request_enabled"
            ).in_("id", org_ids).execute()
            org_settings_map = {o["id"]: o for o in (o_res.data or [])}
        except Exception as exc:
            logger.warning("send_due_reminders: org automation settings lookup failed (non-fatal, fail-open): %s", exc)

    advisor_ids = list({aid for m in meetings for aid in (m.get("advisor_ids") or [])})
    advisor_names_map = {}
    advisor_emails_map = {}
    if advisor_ids:
        try:
            db = get_admin_client()
            p_res = db.table("profiles").select("id, full_name, email").in_("id", advisor_ids).execute()
            advisor_names_map = {p["id"]: p.get("full_name") for p in (p_res.data or [])}
            advisor_emails_map = {p["id"]: (p.get("email") or "").strip() for p in (p_res.data or [])}
        except Exception as exc:
            logger.warning("send_due_reminders: advisor name lookup failed (non-fatal): %s", exc)

    # Opt-out suppression — batched once for every participant email / school across every due
    # meeting (Architecture Invariant #7: no per-row query loop). client_status_map is reused
    # below both to decide suppression and whether to attach an opt-out link to sendable
    # reminders — fetched unconditionally since either use needs it regardless of whether
    # anyone has actually opted out yet.
    import task_logic  # local import — task_logic imports from this module at module level
    all_participant_emails = {
        (p.get("email") or "").strip().lower()
        for m in meetings for p in (m.get("participants") or []) if (p.get("email") or "").strip()
    }
    # Resolved gefen_files_responsible contacts are folded in as synthetic participants per
    # meeting below (even when absent from meeting.participants) — they must be included here
    # too, or an opted-out contact reachable ONLY via this new field would bypass suppression.
    for m in meetings:
        if (m.get("meeting_service_type") or "gefen") == "current":
            continue
        school = schools_map.get(m["school_id"], {})
        for slot in _gefen_files_slots_for_meeting(school, _normalize_stage_scope(m.get("stage_scope"))):
            contact = _resolve_gefen_files_responsible_for_slot(school, slot)
            if contact and contact.get("email"):
                all_participant_emails.add(contact["email"].strip().lower())
    all_participant_emails = list(all_participant_emails)
    client_status_map = {}
    opted_out_emails = set()
    try:
        db = get_admin_client()
        opted_out_emails = task_logic.fetch_opted_out_emails(db, all_participant_emails)
        client_status_map = {
            sid: fields.get("client_status")
            for sid, fields in resolve_inherited_year_admin(db, school_ids, DEFAULT_ACADEMIC_YEAR).items()
        }
    except Exception as exc:
        logger.warning("send_due_reminders: opt-out lookup failed (non-fatal, treated as none opted out): %s", exc)

    sent, failed, skipped_meetings = 0, 0, 0
    for m in meetings:
        try:
            participants = _dedupe_participants_by_email(
                [p for p in (m.get("participants") or []) if (p.get("email") or "").strip()]
            )
            school = schools_map.get(m["school_id"], {})

            # Round 16 — a שוטף meeting needs no files, so its secretary/finance reminder uses
            # the plain template (same as the principal's) instead of the file-upload-request one.
            meeting_service_type = m.get("meeting_service_type") or "gefen"

            # "אחראי/ת קבצי גפן" — who gets the file-upload-request email, resolved directly from
            # the school record (schools.gefen_files_responsible), completely independent of
            # meeting.participants. Replaces the old participant-key-based detection, which
            # silently sent no upload email at all for any meeting created without a
            # secretary/finance participant — confirmed possible via several different
            # meeting-creation paths (quick-add, bulk import, direct coordination, task wizard,
            # self-service booking links).
            upload_contacts_by_email: dict[str, dict] = {}
            if meeting_service_type != "current":
                gefen_slots = _gefen_files_slots_for_meeting(school, _normalize_stage_scope(m.get("stage_scope")))
                for slot in gefen_slots:
                    contact = _resolve_gefen_files_responsible_for_slot(school, slot)
                    if contact and contact.get("email"):
                        # One person may hold several slots — then they answer for all of them.
                        entry = upload_contacts_by_email.setdefault(contact["email"].strip().lower(), {**contact, "slots": []})
                        entry["slots"].append(slot)

            # Fold any resolved gefen-files contact not already in participants into the list as
            # a synthetic participant, so the existing per-participant send/log logic below
            # handles them identically — no duplicated sending code needed.
            participant_emails_lower = {p["email"].strip().lower() for p in participants}
            participants = participants + [
                {"name": c.get("name"), "email": c["email"], "key": "gefen_files_responsible", "role_label": c.get("role_label")}
                for email_lower, c in upload_contacts_by_email.items()
                if email_lower not in participant_emails_lower
            ]

            if not participants:
                continue

            db = get_admin_client()

            when_lamed, when_bet = _day_phrases(m["meeting_date"], today_il)
            advisor_name = _hebrew_join([advisor_names_map.get(aid) for aid in (m.get("advisor_ids") or [])])
            subject = f"תזכורת: פגישה {when_bet}"
            # All meeting emails go out via Resend (never the support Gmail mailbox); replies are
            # routed to the meeting's first advisor that has an email address.
            reply_to = next(
                (advisor_emails_map[aid] for aid in (m.get("advisor_ids") or []) if advisor_emails_map.get(aid)),
                None,
            )

            org_settings = org_settings_map.get(school.get("org_id"), {})
            upload_request_on = org_settings.get("secretary_upload_request_enabled", True)

            # Two independent send triggers:
            #  - row_on (meeting.reminder_enabled) → regular participants get a reminder.
            #  - upload_request_on (automation 2) → the resolved גפן-files contact(s) get the
            #    file-upload request, EVEN IF row_on is false.
            # Automation 1 is intentionally not consulted here.
            row_on = bool(m.get("reminder_enabled"))
            has_upload_contact = bool(upload_contacts_by_email)
            if not row_on and not (upload_request_on and has_upload_contact):
                # Nothing to send for this meeting — skip before touching meeting_reminders.
                continue

            # Two overlapping runs (pg_cron + the GitHub backup) must never both send.
            if not _claim_meeting_reminder(db, m["id"], m["meeting_date"]):
                skipped_meetings += 1
                continue

            for p in participants:
                email_addr = p["email"].strip()
                is_upload_contact = email_addr.lower() in upload_contacts_by_email

                # Decide what (if anything) this recipient gets. Skipped recipients are still
                # logged as "skipped" in meeting_reminders — the same table the "already
                # attempted today" guard above reads from — so re-running the same day doesn't
                # re-evaluate them, and reporting stays consistent with actually-sent recipients.
                is_opted_out = (
                    email_addr.lower() in opted_out_emails
                    and client_status_map.get(m["school_id"]) != "active"
                )
                if is_opted_out:
                    send_mode = None
                elif is_upload_contact:
                    # Upload contact: gets the file request if automation 2 is on; otherwise
                    # falls back to a plain reminder when the meeting's own toggle is on.
                    send_mode = "upload" if upload_request_on else ("reminder" if row_on else None)
                else:
                    send_mode = "reminder" if row_on else None

                if send_mode is None:
                    try:
                        db.table("meeting_reminders").insert({
                            "meeting_id": m["id"], "school_id": m["school_id"],
                            "meeting_date": m["meeting_date"],
                            "recipient_email": email_addr, "recipient_name": p.get("name"),
                            "recipient_role": _participant_role_label(p, school),
                            "message_type": "upload_request" if is_upload_contact else "reminder",
                            "status": "skipped",
                            "error_message": "recipient opted out (client_status not active)" if is_opted_out else None,
                        }).execute()
                    except Exception as log_exc:
                        logger.error("send_due_reminders: failed to log skipped reminder for meeting %s / %s: %s",
                                     m["id"], email_addr, log_exc)
                    continue

                opt_out_link = None
                if client_status_map.get(m["school_id"]) != "active":
                    email_lower = email_addr.lower()
                    opt_out_link = f"{os.getenv('APP_URL', '')}/tasks/opt-out?email={email_lower}&token={task_logic.make_optout_token(email_lower)}"

                # What was actually sent, stored for the meeting-messages popover.
                message_subject, body_html, open_token = None, None, None
                if send_mode == "upload":
                    try:
                        # Each recipient gets their own link and only their own divisions' files.
                        division_scope = recipient_division_scope(upload_contacts_by_email[email_addr.lower()]["slots"])
                        token = get_or_create_upload_token(
                            db, m["id"], m["meeting_date"],
                            recipient_email=email_addr, recipient_name=p.get("name"), division_scope=division_scope,
                        )
                        upload_years = resolve_requested_upload_years(m)
                        year_checklists = [(y, build_upload_checklist(db, school, y, division_scope)) for y in upload_years]
                        # Grouped by academic year — each year gets its own "עבור שנת הלימודים
                        # X:" header followed by that year's own file list, rather than
                        # suffixing the year onto every single line.
                        year_groups = [(y, email_lines(cl["items"], cl.get("multi_division", False))) for y, cl in year_checklists]
                        upload_url = f"{os.getenv('APP_URL', '')}/upload/{token}"
                        html = _build_secretary_upload_email_html(
                            recipient_name=p.get("name") or "",
                            when_bet=when_bet,
                            school_name=school.get("name", ""),
                            year_groups=year_groups,
                            upload_url=upload_url,
                            meeting_date=m["meeting_date"],
                            start_time=m.get("start_time"),
                            advisor_name=advisor_name,
                            opt_out_link=opt_out_link,
                        )
                        status, error = "sent", None
                        message_subject, body_html = f"בקשת קבצים לפגישה {when_bet}", html
                        tracked_html, open_token = add_open_pixel(html)
                        try:
                            send_resend_email(email_addr, message_subject, tracked_html, reply_to=reply_to,
                                              org_id=school.get("org_id"), kind="upload_request")
                            sent += 1
                        except Exception as email_exc:
                            status, error = "failed", str(email_exc)
                            failed += 1
                            logger.warning("send_due_reminders: failed to send upload-request email to %s for meeting %s: %s",
                                           email_addr, m["id"], email_exc)
                    except Exception as exc:
                        status, error = "failed", str(exc)
                        failed += 1
                        logger.warning("send_due_reminders: upload-request setup failed for %s / meeting %s: %s",
                                       email_addr, m["id"], exc)
                else:
                    html = _build_reminder_email_html(
                        recipient_name=p.get("name") or "",
                        when_lamed=when_lamed,
                        when_bet=when_bet,
                        meeting_date=m["meeting_date"],
                        start_time=m.get("start_time"),
                        advisor_name=advisor_name,
                        meeting_service_type=meeting_service_type,
                        meeting_type=m.get("meeting_type"),
                        opt_out_link=opt_out_link,
                    )
                    status, error = "sent", None
                    message_subject, body_html = subject, html
                    tracked_html, open_token = add_open_pixel(html)
                    try:
                        send_resend_email(email_addr, subject, tracked_html, reply_to=reply_to,
                                          org_id=school.get("org_id"), kind="reminder")
                        sent += 1
                    except Exception as email_exc:
                        status, error = "failed", str(email_exc)
                        failed += 1
                        logger.warning("send_due_reminders: failed to email %s for meeting %s: %s",
                                       email_addr, m["id"], email_exc)
                try:
                    db.table("meeting_reminders").insert({
                        "meeting_id": m["id"],
                        "school_id": m["school_id"],
                        "meeting_date": m["meeting_date"],
                        "recipient_email": email_addr,
                        "recipient_name": p.get("name"),
                        "recipient_role": _participant_role_label(p, school),
                        "message_type": "upload_request" if send_mode == "upload" else "reminder",
                        "subject": message_subject,
                        "body_html": body_html,
                        "open_token": open_token,
                        "status": status,
                        "error_message": error,
                    }).execute()
                except Exception as log_exc:
                    logger.error("send_due_reminders: failed to log reminder for meeting %s / %s: %s",
                                 m["id"], email_addr, log_exc)
            try:
                db.table("meeting_reminder_claims").update({"finished_at": datetime.now(timezone.utc).isoformat()})                     .eq("meeting_id", m["id"]).eq("meeting_date", m["meeting_date"]).execute()
            except Exception as fin_exc:
                logger.error("send_due_reminders: failed to mark claim finished for meeting %s: %s", m["id"], fin_exc)
        except Exception as exc:
            logger.error("send_due_reminders: meeting %s failed: %s", m["id"], exc, exc_info=True)

    return {"ok": True, "sent": sent, "failed": failed, "skipped_meetings": skipped_meetings, "total_due": len(meetings)}


QUEUE_SENDING_STALE_MINUTES = 10


def claim_queue_row(db, table: str, row_id: str, extra: dict | None = None) -> bool:
    """Atomically moves one queue row from "pending" to "sending". False means another run
    already took it. Shared by the email/message queues (see also process_message_queue)."""
    claimed = (
        db.table(table).update({"status": "sending", **(extra or {})})
        .eq("id", row_id).eq("status", "pending").execute().data
    )
    return bool(claimed)


@router.post("/meetings/process-booking-email-queue")
def process_booking_email_queue(request: Request):
    """Cron-triggered (same GitHub Actions convention as send-due-reminders). Drains a small
    batch of pending 'סוכן ניהול' booking-request emails, rate-limiting bulk sends against
    Microsoft Graph the same way the existing reminder cron already does for its own queue."""
    if not CRON_SECRET or request.headers.get("X-Cron-Secret") != CRON_SECRET:
        raise HTTPException(status_code=401, detail="unauthorized")

    import booking_logic
    import task_logic  # local import — task_logic imports from this module at module level
    from booking_draft_state import _update_draft

    db = get_admin_client()
    BATCH_SIZE = 20
    # A row stays "sending" only if the run handling it was killed (e.g. a deploy restarting
    # the backend) — almost always before its email went out, so it goes back to the queue.
    try:
        stuck_before = (datetime.now(timezone.utc) - timedelta(minutes=QUEUE_SENDING_STALE_MINUTES)).isoformat()
        db.table("meeting_booking_email_queue").update({"status": "pending"}) \
            .eq("status", "sending").lt("attempted_at", stuck_before).execute()
    except Exception as exc:
        logger.warning("process_booking_email_queue: stuck-row recovery failed (non-fatal): %s", exc)
    rows = (
        db.table("meeting_booking_email_queue")
        .select("*")
        .eq("status", "pending")
        .order("created_at")
        .limit(BATCH_SIZE)
        .execute()
        .data or []
    )

    sent, failed = 0, 0
    for row in rows:
        # Claim the row first (pending → sending, atomically), so two overlapping runs — a cron
        # tick while the previous one is still going — can never both send it.
        if not claim_queue_row(db, "meeting_booking_email_queue", row["id"], {"attempted_at": datetime.now(timezone.utc).isoformat()}):
            continue
        try:
            school = db.table("schools").select(
                "id, name, secretary_name, secretary_email, finance_contact_name, finance_contact_email"
            ).eq("id", row["school_id"]).execute().data
            school = school[0] if school else None
            advisor = db.table("profiles").select("id, full_name").eq("id", row["advisor_id"]).execute().data
            advisor = advisor[0] if advisor else None
            token_row = db.table("meeting_booking_tokens").select("token, months").eq("id", row["token_id"]).execute().data
            token_row = token_row[0] if token_row else None

            if not school or not advisor or not token_row:
                raise ValueError("missing school/advisor/token for queued row")

            to_email = school.get("secretary_email") or school.get("finance_contact_email")
            recipient_name = school.get("secretary_name") or school.get("finance_contact_name") or ""
            if not to_email:
                raise ValueError(f"school {row['school_id']} has no secretary/finance email")

            try:
                opted_out_map = task_logic.opted_out_recipients(
                    db, DEFAULT_ACADEMIC_YEAR, {row["school_id"]: to_email},
                )
            except Exception as exc:
                logger.warning("process_booking_email_queue: opt-out lookup failed (non-fatal): %s", exc)
                opted_out_map = {}
            if row["school_id"] in opted_out_map:
                db.table("meeting_booking_email_queue").update({
                    "status": "skipped", "attempted_at": "now()",
                    "error_message": "recipient opted out (client_status not active)",
                }).eq("id", row["id"]).execute()
                continue

            client_status = resolve_inherited_year_admin(
                db, [row["school_id"]], DEFAULT_ACADEMIC_YEAR
            ).get(row["school_id"], {}).get("client_status")
            opt_out_link = None
            if client_status != "active":
                email_lower = to_email.strip().lower()
                opt_out_link = f"{os.getenv('APP_URL', '')}/tasks/opt-out?email={email_lower}&token={task_logic.make_optout_token(email_lower)}"

            booking_url = f"{os.getenv('APP_URL', '')}/book/{token_row['token']}"
            official_school_name = school_directory.official_name(db, row["org_id"], school)
            html = booking_logic.build_booking_request_email_html(
                recipient_name=recipient_name,
                school_name=official_school_name,
                advisor_name=advisor.get("full_name") or "",
                months=token_row["months"],
                booking_url=booking_url,
                opt_out_link=opt_out_link,
            )
            subject = f"קביעת פגישה - {official_school_name}"
            booking_logic.send_booking_request_email(row["org_id"], row["advisor_id"], to_email, subject, html)

            db.table("meeting_booking_email_queue").update({
                "status": "sent", "attempted_at": "now()",
            }).eq("id", row["id"]).execute()
            sent += 1
        except Exception as exc:
            logger.warning("process_booking_email_queue: failed to send row %s: %s", row["id"], exc)
            try:
                db.table("meeting_booking_email_queue").update({
                    "status": "failed", "error_message": str(exc), "attempted_at": "now()",
                }).eq("id", row["id"]).execute()
            except Exception as log_exc:
                logger.error("process_booking_email_queue: failed to mark row %s failed: %s", row["id"], log_exc)
            failed += 1

    # Once a draft has zero remaining pending rows, flip it to 'sent'.
    try:
        draft_org_map = {r["draft_id"]: r["org_id"] for r in rows}
        for draft_id, org_id in draft_org_map.items():
            remaining = (
                db.table("meeting_booking_email_queue")
                .select("id")
                .eq("draft_id", draft_id)
                .in_("status", ["pending", "sending"])
                .execute()
                .data or []
            )
            if not remaining:
                _update_draft(draft_id, org_id, {"status": "sent"})
    except Exception as exc:
        logger.warning("process_booking_email_queue: failed to finalize draft statuses (non-fatal): %s", exc)

    return {"ok": True, "sent": sent, "failed": failed, "batch_size": len(rows)}


def _reconcile_decision(db, org_id: str, meeting: dict, prefetched: dict | None) -> tuple[dict, dict, int]:
    """Reads each performing advisor's event (an event of someone no longer on the meeting is
    ignored) and returns (shared_meetings.decide result, events, checked). A failed check is left
    out of `events`, so it is never read as a deletion or a move."""
    sync_map = meeting.get("calendar_sync") or {}
    advisors = meeting_overlaps.advisor_ids(meeting) or list(sync_map)
    events, checked = {}, 0
    for advisor_id in advisors:
        entry = sync_map.get(advisor_id) or {}
        event_id = entry.get("external_event_id")
        if not event_id:
            continue
        checked += 1
        listing = prefetched[advisor_id] if prefetched is not None and advisor_id in prefetched else {}
        if listing is None:
            continue
        result = listing[event_id] if event_id in listing else graph_client.get_event(db, org_id, advisor_id, event_id)
        if result == graph_client.EVENT_CHECK_SKIPPED:
            continue
        if result is None and graph_client.mailbox_changed(db, org_id, advisor_id, entry):
            continue
        events[advisor_id] = result
    if any(v is None for v in events.values()) and len(advisors) > 1:
        # Someone who is no longer a user of the org can't be the one the meeting stays with.
        advisors = [a["id"] for a in shared_meetings.org_advisors(db, org_id, meeting)] or advisors
    return shared_meetings.decide(meeting, advisors, graph_client.written_event_time(meeting), events), events, checked


def _reconcile_meeting_from_outlook(db, org_id: str, meeting: dict, prefetched: dict | None = None) -> dict:
    """Shared by the periodic poll (backup safety net) and the real-time webhook
    handler: checks every performing advisor's event for this meeting and applies any
    confirmed change back onto the meeting (rules: shared_meetings.decide):
    - deleted by one advisor while others remain → only that advisor leaves the meeting, and no
      other calendar is touched; deleted by all → the meeting is cancelled;
    - moved by one advisor → the meeting, the other advisors' calendars, and a notification to them;
    - a calendar our own push didn't reach → pushed again.

    Deliberately narrow in scope: we never pull the subject/title back from Outlook —
    our own naming logic (school/city/contact) stays authoritative for that. Any check that
    fails/errors is never treated as "deleted".

    prefetched (poll only): {advisor_id: graph_client.list_events_in_range result}. An
    event found in its advisor's listing is used as-is; an advisor whose listing failed
    is inconclusive; an event absent from a complete listing is confirmed individually via
    get_event — absence alone never means deleted. The webhook path passes nothing and queries
    each event directly.

    A change is applied only after both the meeting and the events are read again under the
    meeting's sync lock: a save that landed meanwhile must not be mistaken for an advisor's move.

    Returns {"action": "updated"|"cancelled"|"advisor_removed"|"repushed"|"skipped"|"none", "checked": N}.
    """
    plan, events, checked = _reconcile_decision(db, org_id, meeting, prefetched)
    if not (plan["gone"] or plan["moved_by"] or plan["repush"] or plan["end_time"]):
        return {"action": "none" if len(events) == checked else "skipped", "checked": checked}

    moved_before, sync_map = None, {}
    try:
        with graph_client.calendar_sync_lock(db, meeting["id"]) as acquired:
            if not acquired:
                return {"action": "skipped", "checked": checked}
            rows = db.table("meetings").select("*").eq("id", meeting["id"]).execute().data
            meeting = rows[0] if rows else None
            if not meeting or meeting.get("status") != "scheduled":
                return {"action": "none", "checked": checked}
            plan, events, _ = _reconcile_decision(db, org_id, meeting, None)
            sync_map = dict(meeting.get("calendar_sync") or {})
            school_id, meeting_id = meeting.get("school_id"), meeting["id"]
            action = "none"

            if plan["cancel"]:
                activity_before = meeting_activity.fetch_tracked(db, meeting_id)
                db.table("meetings").update({"status": "cancelled"}).eq("id", meeting_id).execute()
                meeting_activity.log_meeting_activity(
                    db, meeting_id=meeting_id, school_id=school_id, org_id=org_id,
                    actor_id=None, actor_type="outlook", source="outlook", action="updated",
                    before=activity_before, after={"status": "cancelled"},
                    meta={"calendar_owner_ids": plan["gone"], "event_deleted": True},
                )
                graph_client.persist_calendar_sync(db, meeting_id, {})
                return {"action": "cancelled", "checked": checked}

            if plan["gone"]:
                activity_before = meeting_activity.fetch_tracked(db, meeting_id)
                # As they are now — someone may have joined while the calendars were being read.
                remaining = [a for a in meeting_overlaps.advisor_ids(activity_before or meeting) if a not in plan["gone"]]
                db.table("meetings").update({"advisor_ids": remaining}).eq("id", meeting_id).execute()
                meeting_activity.log_meeting_activity(
                    db, meeting_id=meeting_id, school_id=school_id, org_id=org_id,
                    actor_id=None, actor_type="outlook", source="outlook", action="advisor_left",
                    before=activity_before, after={"advisor_ids": remaining},
                    meta={"calendar_owner_ids": plan["gone"], "event_deleted": True},
                )
                meeting = {**meeting, "advisor_ids": remaining}
                sync_map = {a: e for a, e in sync_map.items() if a not in plan["gone"]}
                action = "advisor_removed"

            # What each calendar shows right now — if a push below fails, that is still what it shows.
            for a, ev in events.items():
                if ev and a in sync_map:
                    sync_map[a] = {**sync_map[a], "event_time": shared_meetings.event_time(ev)}

            push_to: set = set(plan["repush"])
            if plan["end_time"]:
                activity_before = meeting_activity.fetch_tracked(db, meeting_id)
                db.table("meetings").update({"end_time": plan["end_time"]}).eq("id", meeting_id).is_("end_time", "null").execute()
                meeting_activity.log_meeting_activity(
                    db, meeting_id=meeting_id, school_id=school_id, org_id=org_id,
                    actor_id=None, actor_type="outlook", source="outlook", action="updated",
                    before=activity_before, after={"end_time": plan["end_time"]},
                )
                meeting = {**meeting, "end_time": plan["end_time"]}
                action = "updated"
            if plan["moved_by"]:
                new_date, new_start, new_end = shared_meetings.event_time(events[plan["moved_by"]])
                update = {"meeting_date": new_date, "start_time": new_start, "end_time": new_end}
                before_move = dict(meeting)
                if new_date != str(meeting.get("meeting_date")):
                    update["auto_complete_blocked"] = False  # a new occurrence — see _apply_auto_complete_block
                # What each calendar shows is saved before the meeting changes: if anything below
                # dies midway, a calendar still showing the old time is recognized as not updated
                # rather than as a move back — while the mover keeps their old entry, so that if
                # the meeting wasn't updated their move is still seen as one.
                mover_entry = {plan["moved_by"]: (meeting.get("calendar_sync") or {}).get(plan["moved_by"]) or {}}
                graph_client.persist_calendar_sync(db, meeting_id, {**sync_map, **mover_entry})
                activity_before = meeting_activity.fetch_tracked(db, meeting_id)
                db.table("meetings").update(update).eq("id", meeting_id).execute()
                meeting = {**meeting, **update}
                moved_before = before_move
                meeting_activity.log_meeting_activity(
                    db, meeting_id=meeting_id, school_id=school_id, org_id=org_id,
                    actor_id=None, actor_type="outlook", source="outlook", action="updated",
                    before=activity_before,
                    after={"meeting_date": new_date, "start_time": new_start, "end_time": new_end},
                    meta={"calendar_owner_ids": [plan["moved_by"]]},
                )
                push_to = set(meeting_overlaps.advisor_ids(meeting)) - {plan["moved_by"]}
                action = "updated"

            if push_to:
                subject = _build_meeting_subject(db, school_id, meeting.get("participants"), meeting.get("primary_contact_key"), meeting.get("meeting_service_type"))
                sync_map = graph_client.sync_meeting_update(
                    db, org_id, meeting, sync_map, subject, show_as="busy", only=push_to)
                if action == "none":
                    action = "repushed"
            graph_client.persist_calendar_sync(db, meeting_id, sync_map)
    except Exception as exc:
        logger.warning("_reconcile_meeting_from_outlook: failed for meeting %s: %s", (meeting or {}).get("id"), exc)
        action = "skipped"  # what wasn't pushed is retried next round

    if moved_before:
        shared_meetings.notify_moved(db, org_id, meeting, moved_before, plan["moved_by"], sync_map)
        # Moved in Outlook to another day: its calls follow. On its own thread — this runs inside
        # the Graph webhook request, which must answer quickly (a provider pull can take seconds).
        if str(meeting.get("meeting_date")) != str(moved_before.get("meeting_date")):
            threading.Thread(target=contextvars.copy_context().run,  # keeps support mode (support_mode.py)
                             args=(_resync_meeting_calls_after_move, org_id, meeting["id"]),
                             name=f"outlook-move-calls-{meeting['id']}", daemon=True).start()
    return {"action": action, "checked": checked}


def _run_outlook_poll(meetings: list[dict], schools_map: dict) -> dict:
    """The Graph-facing half of poll_outlook_changes. Fetches each (org, advisor)
    calendar ONCE via calendarView over the window spanning that advisor's synced
    meetings, then reconciles every meeting against those listings — Graph calls scale
    with the number of advisors, not meetings (the old per-meeting GET loop took >60s
    once a bulk import brought hundreds of synced meetings, and the cron timed out)."""
    from datetime import date, timedelta

    db = get_admin_client()

    # (org_id, advisor_id) -> [min meeting_date, max meeting_date]
    windows: dict[tuple, list] = {}
    for m in meetings:
        org_id = schools_map.get(m.get("school_id"))
        if not org_id or not m.get("meeting_date"):
            continue
        for advisor_id, entry in (m.get("calendar_sync") or {}).items():
            if not (entry or {}).get("external_event_id"):
                continue
            w = windows.setdefault((org_id, advisor_id), [m["meeting_date"], m["meeting_date"]])
            w[0] = min(w[0], m["meeting_date"])
            w[1] = max(w[1], m["meeting_date"])

    # A day of margin before and two after (midnight-crossing meetings, and calendarView
    # reads offset-less bounds as UTC while our dates are Israel-local).
    listings: dict[str, dict] = {}  # org_id -> {advisor_id: listing | None}
    for (org_id, advisor_id), (lo, hi) in windows.items():
        start = (date.fromisoformat(lo) - timedelta(days=1)).isoformat() + "T00:00:00"
        end = (date.fromisoformat(hi) + timedelta(days=2)).isoformat() + "T00:00:00"
        listings.setdefault(org_id, {})[advisor_id] = graph_client.list_events_in_range(db, org_id, advisor_id, start, end)

    checked = updated = cancelled = skipped = removed = 0
    for m in meetings:
        org_id = schools_map.get(m.get("school_id"))
        if not org_id:
            continue
        try:
            # Re-read the singleton per meeting: if a failure anywhere reset it mid-run, the
            # rest of the run picks up the fresh client instead of reusing a broken one.
            db = get_admin_client()
            result = _reconcile_meeting_from_outlook(db, org_id, m, prefetched=listings.get(org_id, {}))
        except Exception as exc:
            logger.warning("poll_outlook_changes: reconcile failed for meeting %s (non-fatal): %s", m.get("id"), exc)
            continue
        checked += result["checked"]
        if result["action"] == "updated":
            updated += 1
        elif result["action"] == "cancelled":
            cancelled += 1
        elif result["action"] == "advisor_removed":
            removed += 1
        elif result["action"] == "skipped":
            skipped += 1

    failed_listings = sum(1 for per_org in listings.values() for v in per_org.values() if v is None)
    summary = {
        "meetings": len(meetings), "advisors": len(windows), "failed_listings": failed_listings,
        "checked": checked, "updated": updated, "cancelled": cancelled, "skipped": skipped, "advisors_removed": removed,
    }
    logger.info("poll_outlook_changes finished: %s", summary)
    return summary


@router.post("/meetings/poll-outlook-changes")
def poll_outlook_changes(request: Request, background_tasks: BackgroundTasks):
    """Cron-triggered backup safety net (best-effort schedule, currently firing
    roughly every 1-3h in practice — see the real-time webhook handler in
    calendar_router.py for the primary, near-instant reconciliation path).
    Reconciles all synced future meetings via _reconcile_meeting_from_outlook,
    catching anything a missed/lost webhook notification would otherwise leave stale.

    The DB reads run inline (a DB outage still fails the cron run visibly); the Graph
    work runs as a background task so the caller never waits on Outlook. The work is
    idempotent, so an occasional overlap with the next tick is harmless."""
    if not CRON_SECRET or request.headers.get("X-Cron-Secret") != CRON_SECRET:
        raise HTTPException(status_code=401, detail="unauthorized")

    from datetime import datetime, timezone

    db = get_admin_client()
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        meetings = (
            db.table("meetings")
            .select("id, school_id, meeting_date, start_time, end_time, status, calendar_sync, advisor_ids, advisor_id")
            .eq("status", "scheduled")
            .gte("meeting_date", today)
            .not_.is_("calendar_sync", "null")
            .execute()
            .data or []
        )
    except Exception as exc:
        logger.error("poll_outlook_changes failed to fetch meetings: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת")

    meetings = [m for m in meetings if m.get("calendar_sync")]
    if not meetings:
        return {"queued": 0}

    school_ids = list({m["school_id"] for m in meetings if m.get("school_id")})
    schools_map = {}
    if school_ids:
        try:
            srows = db.table("schools").select("id, org_id").in_("id", school_ids).execute().data or []
            schools_map = {s["id"]: s.get("org_id") for s in srows}
        except Exception as exc:
            logger.warning("poll_outlook_changes school lookup failed (non-fatal): %s", exc)

    background_tasks.add_task(_run_outlook_poll_safely, meetings, schools_map)
    return {"queued": len(meetings)}


def _run_outlook_poll_safely(meetings: list[dict], schools_map: dict) -> None:
    try:
        _run_outlook_poll(meetings, schools_map)
    except Exception as exc:
        logger.error("poll_outlook_changes background run failed: %s", exc, exc_info=True)


@router.get("/meetings/{meeting_id}/reminder-status")
def get_meeting_reminder_status(
    meeting_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Per-recipient reminder send status for a single meeting (for the UI).
    Previously had no auth-beyond-JWT check at all (any logged-in user, any org, could
    read any meeting_id's reminder log) — now requires a role + org/assignment check via
    the owning school, same as the other meeting-scoped endpoints."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            m_res = (
                db.table("meetings").select("school_id, meeting_date, schools!inner(id, restrict_access_to, org_id)")
                .eq("id", meeting_id).eq("schools.org_id", user["org_id"]).execute()
            )
            if not m_res.data:
                return {"reminders": []}
            school_row = m_res.data[0]["schools"]
            if not _caller_has_school_access(db, user, school_row):
                return {"reminders": []}
            res = (
                db.table("meeting_reminders")
                .select("recipient_email, recipient_name, status, error_message, sent_at, meeting_date")
                .eq("meeting_id", meeting_id)
                .order("sent_at")
                .execute()
            )
            # The row's badge describes the meeting's current date: a send for a date the
            # meeting was moved from isn't "sent" for it (the popover still lists it).
            current = m_res.data[0].get("meeting_date")
            rows = [r for r in (res.data or []) if not r.get("meeting_date") or r["meeting_date"] == current]
            return {"reminders": rows}
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("get_meeting_reminder_status failed (non-fatal): %s", exc)
                # ok:false — MeetingRow retries on its next poll instead of trusting an empty list.
                return {"reminders": [], "ok": False}


@router.get("/profile-update-requests")
def list_profile_update_requests(user: Annotated[dict, Depends(get_current_user)]):
    """The current user's own profile-update requests (for the 'pending approval' indicator)."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("profile_update_requests")
                .select("*")
                .eq("requester_id", user["id"])
                .order("created_at", desc=True)
                .limit(50)
                .execute()
            )
            return rows.data or []
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_profile_update_requests attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.warning("list_profile_update_requests failed after 2 attempts: %s", exc)
                return []


# ---------------------------------------------------------------------------
# Single school fetch (used when navigating via deeplink / notification)
# ---------------------------------------------------------------------------
# NOTE: this catch-all single-path-segment route MUST stay below every other
# GET route with a literal first segment (e.g. /profile-update-requests,
# /update-requests, /notifications, /users/me, ...) — FastAPI matches routes
# in registration order, so a literal route registered after this one would
# never be reached; the request would hit get_school(school_id="...") instead
# and fail with a Postgres "invalid input syntax for type uuid" error.

# Literal path — must stay registered before GET /{school_id}.
@router.get("/advisor-pending")
def list_advisor_pending_schools(user: Annotated[dict, Depends(get_current_user)]):
    """Client schools whose accompanying advisor is "טרם הוגדר" (or missing) — the daily popup /
    bell row of owners and managers, read live (advisor_pending_alerts.schools_without_advisor)."""
    _require_manager(user)
    for attempt in range(2):
        try:
            return {"schools": advisor_pending_alerts.schools_without_advisor(get_admin_client(), user["org_id"])}
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_advisor_pending_schools attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("list_advisor_pending_schools failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.get("/{school_id}")
def get_school(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("schools")
                .select("*, gefen_accounts(*), advisor_schools(advisor_id)")
                .eq("id", school_id)
                .eq("org_id", user["org_id"])
                .execute()
            )
            if not rows.data:
                raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
            school_data = rows.data[0]
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_school attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_school failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    # School-card visibility permission — central gate (default ON for manager+advisor;
    # owner always passes). Toggled off per role in "ניהול → הרשאות".
    _ensure_can_view_school_card(db, user)

    # Access check for advisors
    is_advisor = user["role"] not in ("owner", "manager")
    if is_advisor and not admin_access.opens_every_school_card(db, user):
        restrict = school_data.get("restrict_access_to")
        if restrict is not None and user["id"] not in (restrict or []):
            assigned = (
                db.table("advisor_schools")
                .select("school_id")
                .eq("advisor_id", user["id"])
                .eq("school_id", school_id)
                .execute()
            )
            if not assigned.data:
                # Structured, so the card can say WHY (not assigned to this school) rather than
                # the "card permission is off" screen — e.g. an advisor tagged in a note of a
                # school they don't accompany. The name is safe to share: same org (checked above).
                raise HTTPException(status_code=403, detail={
                    "code": "no_school_access",
                    "message": "אין הרשאה לצפות בבית ספר זה",
                    "school_name": school_data.get("name"),
                })

    # Enrich advisor_schools + restrict_access_to with profile data in a single query (non-fatal)
    advisor_ids = [r["advisor_id"] for r in (school_data.get("advisor_schools") or []) if r.get("advisor_id")]
    restrict_ids = school_data.get("restrict_access_to") or []
    all_profile_ids = list(set(advisor_ids + restrict_ids))
    school_data["restrict_access_profiles"] = []
    if all_profile_ids:
        try:
            p_rows = db.table("profiles").select("id, full_name, email, role").in_("id", all_profile_ids).execute()
            profiles_map = {p["id"]: p for p in (p_rows.data or [])}
            for row in school_data.get("advisor_schools") or []:
                row["profiles"] = profiles_map.get(row["advisor_id"])
            school_data["restrict_access_profiles"] = [profiles_map[i] for i in restrict_ids if i in profiles_map]
        except Exception as exc:
            logger.warning("get_school profiles enrichment failed (non-fatal): %s", exc)

    school_data["meeting_coordinator_contact"] = _resolve_meeting_coordinator(school_data)
    try:
        _resolved_year_admin = resolve_inherited_year_admin(db, [school_id], DEFAULT_ACADEMIC_YEAR).get(school_id, {})
        _service_type_for_coord = _resolved_year_admin.get("service_type")
    except Exception as exc:
        logger.warning("get_school service_type lookup for coordinators failed (non-fatal): %s", exc)
        _service_type_for_coord = None
    school_data["meeting_coordinators_resolved"] = _resolve_all_meeting_coordinators(school_data, _service_type_for_coord)
    school_data["gefen_files_responsible_resolved"] = _resolve_all_gefen_files_responsible(school_data)
    school_data["meeting_coordinators_display"] = _resolve_all_meeting_coordinators_display(school_data, _service_type_for_coord)
    school_data["gefen_files_responsible_display"] = _resolve_all_gefen_files_responsible_display(school_data)

    # Per-service-type advisor lists ("יועץ מלווה [גפן/שוטף/מחוז]") — needed by every role (not
    # just manager+) since meetings-tab default-advisor logic reads these regardless of who's
    # viewing the school. Non-fatal: on failure the lists are simply empty.
    for service_type, table_name in _TYPED_ADVISOR_TABLES.items():
        try:
            rows = (
                db.table(table_name)
                .select("advisor_id, profiles(id, email, full_name, role)")
                .eq("school_id", school_id)
                .execute()
            )
            school_data[f"advisors_{service_type}"] = [r["profiles"] for r in rows.data if r.get("profiles")]
        except Exception as exc:
            logger.warning("%s enrichment failed on get_school (non-fatal): %s", table_name, exc)
            school_data[f"advisors_{service_type}"] = []

    # Whether the school is tied to the national directory (offers "החזר למאגר"). Non-fatal.
    try:
        school_data["directory_linked"] = bool(
            db.table("school_directory_links").select("id").eq("school_id", school_id).execute().data
        )
    except Exception as exc:
        logger.warning("directory link enrichment failed on get_school (non-fatal): %s", exc)
        school_data["directory_linked"] = False

    return school_data


# ---------------------------------------------------------------------------
# Users (owner/manager only)
# ---------------------------------------------------------------------------

AVATAR_BUCKET = "avatars"


def _public_avatar_url(key: str | None) -> str | None:
    """Public URL for an object in the (public) avatars bucket. `key` is the object
    name *within* the bucket (no bucket prefix). None when no avatar.
    Tolerates a legacy `avatars/` prefix from an earlier build of this feature."""
    if not key:
        return None
    obj = key[len("avatars/"):] if key.startswith("avatars/") else key
    base = os.getenv("SUPABASE_URL", "").rstrip("/")
    return f"{base}/storage/v1/object/public/{AVATAR_BUCKET}/{obj}"


@router.get("/users/me")
def get_me(user: Annotated[dict, Depends(get_current_user)]):
    result = dict(user)
    result["avatar_url"] = _public_avatar_url(user.get("avatar_storage_key"))

    # org subscription info
    if user.get("org_id"):
        for attempt in range(2):
            try:
                db = get_admin_client()
                org_res = (
                    db.table("organizations")
                    .select("subscription_status, trial_started_at, trial_ends_at, name, auto_complete_meetings_from_activity_enabled")
                    .eq("id", user["org_id"])
                    .single()
                    .execute()
                )
                result["org"] = org_res.data or {}
                break
            except Exception as exc:
                if attempt == 0:
                    logger.warning("get_me org fetch attempt 1 failed: %s — resetting", exc)
                    reset_admin_client()
                    time.sleep(0.3)
                else:
                    logger.warning("get_me org fetch failed after 2 attempts: %s", exc)
                    result["org"] = {}

    try:
        db = get_admin_client()
        result["can_view_school_card"] = _check_permission(db, user, "can_view_school_card")
        result["can_add_school"] = _check_permission(db, user, "can_add_school")
        result["can_import_schools"] = _can_import_schools(db, user)
        result["can_delete_schools"] = _check_permission(db, user, "can_delete_schools")
        result["can_edit_school_directly"] = _check_permission(db, user, "can_edit_school_directly")
        result["can_request_school_update"] = _check_permission(db, user, "can_request_school_update")
        result["can_delete_own_meetings"] = _check_permission(db, user, "can_delete_own_meetings")
        result["can_delete_school_files"] = _check_permission(db, user, "can_delete_school_files")
        result["can_invite_users"] = _check_permission(db, user, "can_invite_users")
        result["can_delete_users"] = _check_permission(db, user, "can_delete_users")
        result["can_manage_user_permissions"] = _check_permission(db, user, "can_manage_user_permissions")
        result["can_manage_manager_permissions"] = _check_permission(db, user, "can_manage_manager_permissions")
        result["can_remove_call_from_school"] = _check_permission(db, user, "can_remove_call_from_school")
        # Org settings are for owner/managers only — an advisor override can never open them.
        _is_staff = user.get("role") in ("owner", "manager")
        result["can_change_user_role"] = _is_staff and _check_permission(db, user, "can_change_user_role")
        result["can_view_billing"] = _is_staff and _check_permission(db, user, "can_view_billing")
        result["can_edit_org_settings"] = _is_staff and _check_permission(db, user, "can_edit_org_settings")
        result["can_view_org_settings"] = _is_staff and (
            result["can_edit_org_settings"] or _check_permission(db, user, "can_view_org_settings")
        )
        # Advisors only: manager/owner always edit their own profile directly.
        result["can_edit_own_work_phone"] = (
            user.get("role") != "advisor" or _check_permission(db, user, "can_edit_own_work_phone")
        )
        result["can_edit_own_knowledge_areas"] = (
            user.get("role") != "advisor" or _check_permission(db, user, "can_edit_own_knowledge_areas")
        )
    except Exception as exc:
        logger.warning("get_me permission check failed (non-fatal): %s", exc)
        # Fall back to the same PERMISSION_DEFAULTS system-default layer _check_permission
        # itself uses on a lookup failure (not an unconditional True) — an org that has
        # explicitly turned one of these off for a role must stay off during a transient
        # error too, not silently revert to "allowed".
        _role = user.get("role")
        result["can_view_school_card"] = _role == "owner" or PERMISSION_DEFAULTS["can_view_school_card"].get(_role, False)
        result["can_add_school"] = _role == "owner" or PERMISSION_DEFAULTS["can_add_school"].get(_role, False)
        result["can_import_schools"] = _role == "owner" or (
            PERMISSION_DEFAULTS["can_add_school"].get(_role, False) and PERMISSION_DEFAULTS["can_import_schools"].get(_role, False))
        result["can_delete_schools"] = _role == "owner"
        result["can_edit_school_directly"] = _role in ("owner", "manager")
        result["can_request_school_update"] = _role == "owner" or PERMISSION_DEFAULTS["can_request_school_update"].get(_role, False)
        result["can_delete_own_meetings"] = user.get("role") in ("owner", "manager")
        result["can_delete_school_files"] = _role == "owner" or PERMISSION_DEFAULTS["can_delete_school_files"].get(_role, False)
        result["can_invite_users"] = user.get("role") in ("owner", "manager")
        result["can_delete_users"] = user.get("role") == "owner"
        result["can_manage_user_permissions"] = user.get("role") == "owner"
        result["can_manage_manager_permissions"] = user.get("role") == "owner"
        result["can_remove_call_from_school"] = user.get("role") in ("owner", "manager")
        result["can_view_org_settings"] = user.get("role") == "owner"
        result["can_edit_org_settings"] = user.get("role") == "owner"
        result["can_edit_own_work_phone"] = user.get("role") != "advisor"
        result["can_edit_own_knowledge_areas"] = user.get("role") != "advisor"
        result["can_change_user_role"] = user.get("role") == "owner"
        result["can_view_billing"] = user.get("role") == "owner"

    # "הרשאות ניהול" — the ניהול tabs/actions an advisor was granted (owner/manager: []).
    # Fail-closed inside admin_access (a failed lookup = no tabs).
    try:
        db = get_admin_client()
        result["admin_tabs"] = admin_access.admin_tabs_for(db, user)
        result["admin_actions"] = admin_access.admin_actions_for(db, user)
    except Exception as exc:
        logger.warning("get_me admin access lookup failed (non-fatal): %s", exc)
        result["admin_tabs"] = []
        result["admin_actions"] = []

    return result



class OnboardingDismissIn(BaseModel):
    key: str  # "add_school" | "add_user"


@router.patch("/users/me/onboarding")
def dismiss_onboarding(
    body: OnboardingDismissIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    if body.key not in {"add_school", "add_user"}:
        raise HTTPException(status_code=400, detail="מפתח לא חוקי")
    db = get_admin_client()
    merged = {**(user.get("onboarding_dismissed") or {}), body.key: True}
    db.table("profiles").update({"onboarding_dismissed": merged}).eq("id", user["id"]).execute()
    invalidate_profile_cache(user["id"])
    return {"ok": True}


class MyProfileIn(BaseModel):
    full_name: str | None = None
    gender: str | None = None  # 'male' | 'female' | None (no selection)
    birth_date: str | None = None  # 'YYYY-MM-DD' or None (cleared)
    work_phone: str | None = None
    control_domains: list[str] | None = None
    control_domain_levels: dict[str, str] | None = None


# Which self-service profile field is gated by which permission key.
_SELF_EDIT_PERMISSION = {
    "work_phone": "can_edit_own_work_phone",
    "control_domains": "can_edit_own_knowledge_areas",
    "control_domain_levels": "can_edit_own_knowledge_areas",
}
_VALID_CONTROL_DOMAINS = {"gefen", "kesafim2000", "payscool", "schoolcash"}
_VALID_DOMAIN_LEVELS = {"beginner", "advanced", "expert"}
_DOMAIN_LEVEL_RANK = {"beginner": 1, "advanced": 2, "expert": 3}
_PROFILE_FIELD_LABELS = {"work_phone": "טלפון עבודה", "control_domains": "תחומי ידע", "control_domain_levels": "רמת ידע"}


def _validate_birth_date(value: str | None) -> str | None:
    """Accept 'YYYY-MM-DD' (not in the future) or empty/None → None."""
    if value is None or str(value).strip() == "":
        return None
    s = str(value).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise HTTPException(status_code=400, detail="תאריך לידה לא חוקי")
    try:
        d = date.fromisoformat(s)
    except ValueError:
        raise HTTPException(status_code=400, detail="תאריך לידה לא חוקי")
    if d > date.today():
        raise HTTPException(status_code=400, detail="תאריך לידה לא יכול להיות בעתיד")
    if d.year < 1900:
        raise HTTPException(status_code=400, detail="תאריך לידה לא חוקי")
    return s


def _validate_control_domains(domains: list[str] | None) -> list[str]:
    domains = domains or []
    bad = [d for d in domains if d not in _VALID_CONTROL_DOMAINS]
    if bad:
        raise HTTPException(status_code=400, detail="תחום ידע לא חוקי")
    # dedupe, preserve order
    seen, out = set(), []
    for d in domains:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _validate_control_domain_levels(levels: dict[str, str] | None) -> dict[str, str]:
    levels = levels or {}
    bad = [v for v in levels.values() if v not in _VALID_DOMAIN_LEVELS]
    if bad:
        raise HTTPException(status_code=400, detail="רמת ידע לא חוקית")
    return dict(levels)


@router.patch("/users/me/profile")
def update_my_profile(
    body: MyProfileIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    # Only touch fields the client actually sent, so saving one field never wipes another.
    sent = body.model_fields_set
    updates: dict = {}          # applied directly to profiles
    pending: dict = {}          # routed through the approval flow (advisor + permission off)

    if "full_name" in sent:
        name = (body.full_name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="שם לא יכול להיות ריק")
        updates["full_name"] = name

    if "gender" in sent:
        if body.gender not in (None, "male", "female"):
            raise HTTPException(status_code=400, detail="מגדר לא חוקי")
        updates["gender"] = body.gender

    if "birth_date" in sent:
        # Self-service, no permission gate — everyone records their own birth date.
        updates["birth_date"] = _validate_birth_date(body.birth_date)

    # Self-service gated fields: work_phone + control_domains.
    gated_values = {}
    if "work_phone" in sent:
        gated_values["work_phone"] = _validate_work_phone(body.work_phone)
    if "control_domains" in sent:
        gated_values["control_domains"] = _validate_control_domains(body.control_domains)
    if "control_domain_levels" in sent:
        gated_values["control_domain_levels"] = _validate_control_domain_levels(body.control_domain_levels)

    if gated_values:
        db = get_admin_client()
        is_advisor = user.get("role") == "advisor"
        for field, value in gated_values.items():
            allowed_direct = (not is_advisor) or _check_permission(db, user, _SELF_EDIT_PERMISSION[field])
            if allowed_direct:
                updates[field] = value
            else:
                pending[field] = value

    if not updates and not pending:
        return {"ok": True}

    db = get_admin_client()

    if updates:
        db.table("profiles").update(updates).eq("id", user["id"]).execute()
        invalidate_profile_cache(user["id"])

    pending_fields: list[str] = []
    if pending:
        pending_fields = list(pending.keys())
        # Snapshot current values so approvers see from→to, mirroring the school-card flow.
        try:
            cur_row = db.table("profiles").select("work_phone, control_domains, control_domain_levels").eq("id", user["id"]).execute()
            cur = cur_row.data[0] if cur_row.data else {}
        except Exception:
            cur = {}
        current_values = {k: cur.get(k) for k in pending}

        req_row = db.table("profile_update_requests").insert({
            "user_id": user["id"],
            "requester_id": user["id"],
            "org_id": user.get("org_id"),
            "proposed_changes": pending,
            "status": "pending",
        }).execute()
        req_id = req_row.data[0]["id"]

        try:
            approver_ids = _get_approver_ids(db, user["org_id"])
            changed_labels = "، ".join(_PROFILE_FIELD_LABELS.get(k, k) for k in pending)
            notif_title = f'{user.get("full_name", "יועץ")} ביקש לעדכן את הפרטים האישיים ({changed_labels})'
            notif_rows = [{
                "recipient_id": aid,
                "type": "profile_update_request_submitted",
                "ref_id": req_id,
                "school_id": None,
                "data": {
                    "title": notif_title,
                    "sender_name": user.get("full_name", ""),
                    "proposed_changes": pending,
                    "current_values": current_values,
                    "deeplink": "/notifications",
                },
            } for aid in approver_ids if aid != user["id"]]
            _create_notifications(db, notif_rows, pref_key="notify_update_request_submitted")
        except Exception as exc:
            logger.warning("profile_update_request_submitted notification failed (non-fatal): %s", exc)

    return {"ok": True, "pending_fields": pending_fields}


@router.patch("/profile-update-requests/{req_id}")
def review_profile_update_request(
    req_id: str,
    body: ReviewRequestIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    _require_manager(user)
    if body.status not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="סטטוס לא חוקי")

    # Phase 1: read + validate
    req = None
    for attempt in range(2):
        try:
            db = get_admin_client()
            if not _check_permission(db, user, "can_approve_update_requests"):
                raise HTTPException(status_code=403, detail="אין הרשאה לאשר בקשות עדכון")
            req_row = db.table("profile_update_requests").select("*").eq("id", req_id).execute()
            if not req_row.data:
                raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
            req = req_row.data[0]
            if req.get("org_id") and req["org_id"] != user.get("org_id"):
                raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
            if req["status"] != "pending":
                raise HTTPException(status_code=400, detail="הבקשה כבר טופלה")
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("review_profile_update_request attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("review_profile_update_request failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    target_user_id = req["user_id"]
    all_field_keys = list((req.get("proposed_changes") or {}).keys())

    # Phase 2: apply on approval (respecting approved_fields subset)
    if body.status == "approved" and req.get("proposed_changes"):
        changes = dict(req["proposed_changes"])
        if body.approved_fields is not None:
            changes = {k: v for k, v in changes.items() if k in body.approved_fields}
        if "work_phone" in changes:
            changes["work_phone"] = _validate_work_phone(changes["work_phone"])
        if "control_domains" in changes:
            changes["control_domains"] = _validate_control_domains(changes["control_domains"])
        if "control_domain_levels" in changes:
            changes["control_domain_levels"] = _validate_control_domain_levels(changes["control_domain_levels"])
        if changes:
            db = get_admin_client()
            db.table("profiles").update(changes).eq("id", target_user_id).execute()
            invalidate_profile_cache(target_user_id)

    # Phase 3: update request status
    from datetime import datetime, timezone
    # Per-field decision, persisted so the approvers' notification can show "אושר/נדחה ע"י X" per row.
    field_decisions = {
        k: ("approved" if body.status == "approved"
            and (body.approved_fields is None or k in body.approved_fields) else "rejected")
        for k in all_field_keys
    }
    status_saved = False
    for status_attempt in range(2):
        try:
            db = get_admin_client()
            db.table("profile_update_requests").update({
                "status": body.status,
                "reviewer_id": user["id"],
                "reviewer_note": body.reviewer_note,
                "resolved_at": datetime.now(timezone.utc).isoformat(),
                "field_decisions": field_decisions,
            }).eq("id", req_id).execute()
            status_saved = True
            break
        except Exception as exc:
            if status_attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("profile request status update failed after 2 attempts (non-fatal): %s", exc)

    # The request no longer needs action from anyone — mark every approver's copy read (non-fatal),
    # only once the status is saved (a still-pending request must stay highlighted).
    if status_saved:
        try:
            db = get_admin_client()
            db.table("notifications").update({"read_at": datetime.now(timezone.utc).isoformat()}) \
                .eq("type", "profile_update_request_submitted").eq("ref_id", req_id).is_("read_at", "null").execute()
        except Exception as exc:
            logger.warning("mark profile submitted notifications read failed (non-fatal): %s", exc)

    # Phase 4: notify the requester
    approved_fields_list = body.approved_fields
    is_partial = (
        approved_fields_list is not None
        and body.status == "approved"
        and len(approved_fields_list) < len(all_field_keys)
    )
    if is_partial:
        req_title = "בקשתך לעדכון הפרטים האישיים אושרה באופן חלקי"
    elif body.status == "approved":
        req_title = "בקשתך לעדכון הפרטים האישיים אושרה"
    else:
        req_title = "בקשתך לעדכון הפרטים האישיים נדחתה"
    try:
        db = get_admin_client()
        _create_notifications(db, [{
            "recipient_id": req["requester_id"],
            "type": f"update_request_{body.status}",
            "ref_id": req_id,
            "school_id": None,
            "data": {
                "title": req_title,
                "sender_name": user.get("full_name", ""),
                "reviewer_note": body.reviewer_note,
                "deeplink": "/profile?tab=personal",
                "proposed_changes": req.get("proposed_changes"),
                "approved_fields": approved_fields_list,
                "is_partial": is_partial,
            },
        }], pref_key="notify_update_request_reviewed")
    except Exception as exc:
        logger.warning("profile review requester notification failed (non-fatal): %s", exc)

    return {"ok": True}


# ---------------------------------------------------------------------------
# Profile picture (avatar)
# ---------------------------------------------------------------------------

# Magic-byte signatures → (mime, extension). Client always downscales to ~512px
# before upload, so the real payload is tiny; this cap is only an abuse ceiling.
_AVATAR_MAX_BYTES = 2_000_000


def _sniff_image(data: bytes) -> tuple[str, str] | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg", ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png", ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    return None


@router.post("/users/me/avatar")
async def upload_my_avatar(
    user: Annotated[dict, Depends(get_current_user)],
    file: UploadFile = File(...),
):
    import shutil
    import tempfile

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="קובץ ריק")
    if len(data) > _AVATAR_MAX_BYTES:
        raise HTTPException(status_code=400, detail="הקובץ גדול מדי")
    sniff = _sniff_image(data)
    if not sniff:
        raise HTTPException(status_code=400, detail="קובץ חייב להיות תמונה (JPG/PNG/WebP)")
    mime, ext = sniff

    # Object name *within* the "avatars" bucket — no bucket prefix.
    new_key = f"{user['id']}/{secrets.token_hex(8)}{ext}"
    db = get_admin_client()

    run_dir = Path(tempfile.mkdtemp(prefix=f"avatar_{user['id']}_"))
    try:
        dest = run_dir / f"avatar{ext}"
        dest.write_bytes(data)
        db.storage.from_(AVATAR_BUCKET).upload(
            new_key, dest.read_bytes(), {"content-type": mime, "upsert": "false"}
        )
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)

    old_key = user.get("avatar_storage_key")
    if old_key and old_key != new_key:
        try:
            db.storage.from_(AVATAR_BUCKET).remove([old_key])
        except Exception as exc:
            logger.warning("old avatar cleanup failed (non-fatal): %s", exc)

    db.table("profiles").update({
        "avatar_storage_key": new_key,
        "avatar_updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", user["id"]).execute()
    invalidate_profile_cache(user["id"])

    return {"avatar_url": _public_avatar_url(new_key)}


@router.delete("/users/me/avatar")
def delete_my_avatar(user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    old_key = user.get("avatar_storage_key")
    if old_key:
        try:
            db.storage.from_(AVATAR_BUCKET).remove([old_key])
        except Exception as exc:
            logger.warning("avatar delete from storage failed (non-fatal): %s", exc)
    db.table("profiles").update({
        "avatar_storage_key": None,
        "avatar_updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", user["id"]).execute()
    invalidate_profile_cache(user["id"])
    return {"ok": True}


@router.get("/users/mentionable")
def list_mentionable_users(user: Annotated[dict, Depends(get_current_user)]):
    """Lightweight org-wide name list for @-mention autocomplete in meeting notes — open to
    every role (unlike /users/all below, which is manager-gated and returns full profiles).
    Advisors need this too since they can tag colleagues from their own meetings view."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = db.table("profiles").select("id, full_name, role").eq("org_id", user["org_id"]).order("full_name").execute()
            return rows.data
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("list_mentionable_users failed after 2 attempts: %s", exc)
                return []


_TYPED_ADVISOR_COUNT_FIELDS = {
    "gefen": "gefen_support_count",
    "current": "current_support_count",
    "district": "district_support_count",
}


@router.get("/users/all")
def list_users(user: Annotated[dict, Depends(get_current_user)]):
    # Also the user list of ניהול → פגישות / שיחות / ביצועים for an advisor granted one of them.
    admin_access.require_any_admin_access(get_admin_client(), user,
                                          ["admin_tab_meetings", "admin_tab_calls", "admin_tab_performance",
                                           "admin_tab_tasks", "admin_tab_connections", "admin_tab_attendance",
                                           "admin_tab_users", "admin_tab_schools"])
    profiles = None
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = db.table("profiles").select("*").eq("org_id", user["org_id"]).order("full_name").execute()
            profiles = rows.data
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_users attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_users failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    for profile in profiles:
        for field in _TYPED_ADVISOR_COUNT_FIELDS.values():
            profile[field] = 0

    for service_type, table_name in _TYPED_ADVISOR_TABLES.items():
        field = _TYPED_ADVISOR_COUNT_FIELDS[service_type]
        try:
            db = get_admin_client()
            link_rows = (
                db.table(table_name)
                .select("advisor_id, schools!inner(status, org_id)")
                .eq("schools.org_id", user["org_id"])
                .eq("schools.status", "active")
                .execute()
            )
            counts: dict = {}
            for row in link_rows.data or []:
                advisor_id = row.get("advisor_id")
                if advisor_id:
                    counts[advisor_id] = counts.get(advisor_id, 0) + 1
            for profile in profiles:
                profile[field] = counts.get(profile["id"], 0)
        except Exception as exc:
            logger.warning("list_users ligui count enrichment failed for %s (non-fatal): %s", table_name, exc)

    # An advisor reaches this list only through "הרשאות ניהול" (meetings / calls / performance
    # pickers) — the work fields only, never birth dates, preferences, MFA or table prefs.
    if user["role"] == "advisor":
        keep = {"id", "email", "full_name", "role", "status", "org_id", "control_domains",
                "control_domain_levels", "work_phone", "gender", "avatar_storage_key",
                *_TYPED_ADVISOR_COUNT_FIELDS.values()}
        profiles = [{k: v for k, v in p.items() if k in keep} for p in profiles]
    return profiles


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_INVITE_LINK_FAILED = "לא ניתן היה ליצור את המשתמש כרגע — נסה שוב בעוד מספר שניות"


def _normalize_work_phone(phone: str | None) -> str | None:
    """Digits only, in the local form: "+972-50…" / "97250…" → "050…", and a mobile number whose
    leading 0 Excel dropped ("501234567") gets it back. Anything else is left for validation."""
    if phone is None:
        return None
    digits = re.sub(r"\D", "", str(phone))
    if digits.startswith("972") and len(digits) == 12:
        digits = "0" + digits[3:]
    if len(digits) == 9 and digits.startswith("5"):
        digits = "0" + digits
    return digits


def _require_may_invite(db, user: dict, role: str | None):
    """Who may invite whom (the invite and its import preview): a manager with can_invite_users
    (never an owner), an owner anyone, an advisor with admin_users_manage only advisors.
    `role` None = only the caller's right to invite at all."""
    if user["role"] == "advisor":
        # "הרשאות ניהול" → משתמשים → "הזמנת יועצים חדשים": advisors only.
        admin_access.require_admin_access(db, user, "admin_users_manage")
        if role is not None and role != "advisor":
            raise HTTPException(status_code=403, detail="ניתן להזמין יועצים בלבד")
    else:
        _require_manager(user)
        if not _check_permission(db, user, "can_invite_users"):
            raise HTTPException(status_code=403, detail="אין הרשאה להזמין משתמשים חדשים")
    # The role was never validated — a manager could invite someone straight in as "owner",
    # which update_role refuses. Same rules as update_role.
    if role is not None and role not in ("owner", "manager", "advisor"):
        raise HTTPException(status_code=400, detail="תפקיד לא חוקי")
    if role == "owner" and user["role"] != "owner":
        raise HTTPException(status_code=403, detail="מנהל לא יכול להעניק תפקיד בעלים")


def _profiles_by_email(db, emails: list[str]) -> dict:
    """{normalized email: profile} for the given addresses, case-insensitively."""
    wanted = {invite_emails.normalize_email(e) for e in emails if e}
    if not wanted:
        return {}

    def pattern(email: str) -> str:  # ilike matching exactly this address (_ and % literal)
        return email.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    # Stored emails aren't all lowercase (26 profiles in 2027-01), so never .in_() — ilike.
    # Several addresses: an or_ of ilike's, in small batches to keep each URL short.
    rows = []
    ordered = sorted(wanted)
    for i in range(0, len(ordered), 40):
        q = db.table("profiles").select("id, email, org_id, status, full_name")
        batch = ordered[i:i + 40]
        if len(batch) == 1:
            q = q.ilike("email", pattern(batch[0]))
        else:
            q = q.or_(",".join(f'email.ilike."{pattern(e).replace(chr(34), "")}"' for e in batch))
        rows.extend(q.execute().data or [])
    out: dict = {}
    for p in rows:
        key = invite_emails.normalize_email(p.get("email"))
        if key in wanted:
            out[key] = p
    return out


def _existing_user_message(profile: dict, org_id: str) -> str:
    if profile.get("org_id") == org_id:
        if profile.get("status") == "pending":
            return "המשתמש כבר הוזמן לארגון ועדיין לא בחר סיסמה — אפשר לשלוח לו הזמנה שוב מרשימת המשתמשים"
        return "המשתמש כבר קיים בארגון"
    return "כתובת המייל כבר רשומה במערכת בארגון אחר"


def _org_name(org_id: str) -> str | None:
    try:
        rows = get_admin_client().table("organizations").select("name").eq("id", org_id).execute().data or []
        return rows[0].get("name") if rows else None
    except Exception as exc:
        logger.warning("org name for invite email failed (non-fatal): %s", exc)
        return None


@router.post("/users/invite")
def invite_user(
    body: UserInviteIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    _require_may_invite(get_admin_client(), user, body.role)
    email = invite_emails.normalize_email(body.email)
    if not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="כתובת המייל אינה תקינה")
    work_phone = _validate_work_phone(_normalize_work_phone(body.work_phone))
    full_name = (body.full_name or "").strip()

    for attempt in range(2):
        try:
            db = get_admin_client()
            existing = _profiles_by_email(db, [email]).get(email)
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("invite_user lookup attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("invite_user lookup failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    if existing:
        raise HTTPException(status_code=409, detail=_existing_user_message(existing, user["org_id"]))

    # Safe to retry: a second attempt after a first that did create the auth user gets a
    # recovery link for that same user (invite_emails.create_link) — never a second user.
    link = None
    for attempt in range(2):
        try:
            link = invite_emails.create_link(get_admin_client(), email, full_name=full_name, role=body.role)
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("invite_user link attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("invite_user link failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail=_INVITE_LINK_FAILED)
    user_id = link["user_id"]

    for attempt in range(2):
        try:
            db = get_admin_client()
            if link["existed"]:
                # An auth user with no profile of this org (left by an old failed invite) is
                # taken over; one that belongs to another org never is.
                own = db.table("profiles").select("org_id").eq("id", user_id).execute().data or []
                if own and own[0].get("org_id") and own[0]["org_id"] != user["org_id"]:
                    raise HTTPException(status_code=409, detail="כתובת המייל כבר רשומה במערכת בארגון אחר")
            db.table("profiles").upsert({
                "id": user_id,
                "email": email,
                "full_name": full_name,
                "role": body.role,
                "org_id": user["org_id"],
                "status": "pending",
                "control_domains": body.control_domains,
                "control_domain_levels": _validate_control_domain_levels(body.control_domain_levels),
                "work_phone": work_phone,
            }).execute()
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("invite_user profile attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("invite_user profile failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    email_sent = invite_emails.send(email, full_name, "user_invite", link["url"], _org_name(user["org_id"]))
    return {"ok": True, "user_id": user_id, "email_sent": email_sent}


class UserImportRowIn(BaseModel):
    email: str = ""
    full_name: str = ""
    role: str = "advisor"
    work_phone: str | None = None


class UserImportPreviewIn(BaseModel):
    rows: list[UserImportRowIn]


@router.post("/users/import/preview")
def preview_user_import(
    body: UserImportPreviewIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Checks every row of a user Excel import BEFORE anything is sent — writes nothing. Per row:
    the normalized email / phone and its problems (missing / invalid email, a row repeated in the
    file, an existing user, an invalid phone, a role the caller can't give)."""
    _require_may_invite(get_admin_client(), user, None)
    if len(body.rows) > 2000:
        raise HTTPException(status_code=400, detail="הקובץ גדול מדי — עד 2,000 משתמשים בייבוא אחד")
    emails = [invite_emails.normalize_email(r.email) for r in body.rows]
    for attempt in range(2):
        try:
            existing = _profiles_by_email(get_admin_client(), [e for e in emails if _EMAIL_RE.match(e)])
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("preview_user_import failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    seen: dict = {}
    out = []
    for i, (row, email) in enumerate(zip(body.rows, emails)):
        problems = []
        phone = _normalize_work_phone(row.work_phone) or ""
        if not email or not (row.full_name or "").strip():
            problems.append({"code": "missing", "message": "חסר אימייל או שם מלא"})
        elif not _EMAIL_RE.match(email):
            problems.append({"code": "invalid_email", "message": "כתובת המייל אינה תקינה"})
        elif email in seen:
            problems.append({"code": "duplicate", "message": f"אותו מייל מופיע כבר בשורה {seen[email] + 2} בקובץ"})
        elif email in existing:
            problems.append({"code": "exists", "message": _existing_user_message(existing[email], user["org_id"])})
        if email and email not in seen:
            seen[email] = i
        if phone and not re.fullmatch(r"05\d{8}", phone):
            problems.append({"code": "invalid_phone", "message": "טלפון עבודה לא תקין — נדרשות 10 ספרות המתחילות ב-05"})
        if row.role not in ("owner", "manager", "advisor"):
            problems.append({"code": "role", "message": "תפקיד לא חוקי"})
        elif user["role"] == "advisor" and row.role != "advisor":
            problems.append({"code": "role", "message": "ניתן להזמין יועצים בלבד"})
        elif row.role == "owner" and user["role"] != "owner":
            problems.append({"code": "role", "message": "מנהל לא יכול להעניק תפקיד בעלים"})
        out.append({"index": i, "email": email, "work_phone": phone, "problems": problems})
    return {"rows": out}


@router.post("/users/{user_id}/resend-invite")
def resend_invite(
    user_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    admin_access.require_admin_access(get_admin_client(), user, "admin_users_manage")
    for attempt in range(2):
        try:
            db = get_admin_client()
            target = db.table("profiles").select("email, org_id, full_name, role, status").eq("id", user_id).execute()
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("resend_invite attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("resend_invite failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    if not target.data or target.data[0].get("org_id") != user["org_id"]:
        raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
    admin_access.require_may_act_on(user, {"id": user_id, "role": target.data[0].get("role")})
    profile = target.data[0]
    if profile.get("status") != "pending":
        raise HTTPException(status_code=400, detail="המשתמש כבר פעיל — לא ניתן לשלוח הזמנה מחדש")
    try:
        link = invite_emails.create_link(get_admin_client(), profile["email"],
                                         full_name=profile.get("full_name") or "", role=profile.get("role") or "advisor")
    except Exception as exc:
        logger.error("resend_invite link failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail=_INVITE_LINK_FAILED)
    if link["user_id"] != user_id:
        # The email now belongs to another auth user — never send that user's link.
        raise HTTPException(status_code=409, detail="כתובת המייל של המשתמש שייכת לחשבון אחר — פנה לתמיכה")
    if not invite_emails.send(profile["email"], profile.get("full_name") or "", "reinvite", link["url"],
                              _org_name(user["org_id"])):
        raise HTTPException(status_code=503, detail="מייל ההזמנה לא נשלח — נסה שוב בעוד כמה דקות")
    return {"ok": True}


@router.post("/users/me/setup-complete")
def setup_complete(user: Annotated[dict, Depends(get_current_user)]):
    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("profiles").update({"status": "active"}).eq("id", user["id"]).execute()
            invalidate_profile_cache(user["id"])
            return {"ok": True}
        except Exception as exc:
            if attempt == 0:
                logger.warning("setup_complete attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("setup_complete failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב")


@router.patch("/users/{user_id}/role")
def update_role(
    user_id: str,
    body: UserRoleIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    if user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="אין הרשאה")
    if body.role not in ("owner", "manager", "advisor"):
        raise HTTPException(status_code=400, detail="תפקיד לא חוקי")
    for attempt in range(2):
        try:
            db = get_admin_client()
            if user["role"] == "manager":
                if user_id == user["id"]:
                    raise HTTPException(status_code=403, detail="מנהל לא יכול לשנות את תפקיד עצמו")
                if not _check_permission(db, user, "can_change_user_role"):
                    raise HTTPException(status_code=403, detail="אין הרשאה לשנות תפקידים")
                if body.role == "owner":
                    raise HTTPException(status_code=403, detail="מנהל לא יכול להעניק תפקיד בעלים")
            target = db.table("profiles").select("id, org_id, role, full_name, email").eq("id", user_id).execute()
            if not target.data or target.data[0].get("org_id") != user["org_id"]:
                raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
            current_role = target.data[0].get("role")
            if current_role == "owner" and user["role"] == "manager":
                raise HTTPException(status_code=403, detail="מנהל לא יכול לשנות תפקיד של בעלים")
            if current_role == "owner" and body.role != "owner":
                owners = db.table("profiles").select("id").eq("org_id", user["org_id"]).eq("role", "owner").execute()
                if len(owners.data or []) <= 1:
                    raise HTTPException(
                        status_code=400,
                        detail="לא ניתן לשנות את תפקיד הבעלים היחיד. יש להגדיר בעלים אחר לפני שינוי תפקיד זה."
                    )
            db.table("profiles").update({"role": body.role}).eq("id", user_id).execute()
            # "הרשאות ניהול" belong to an advisor as one: a role change drops them, so a manager
            # demoted later never silently gets back tabs granted long ago.
            if body.role != current_role:
                try:
                    db.table("user_permission_overrides").delete().eq("user_id", user_id) \
                        .in_("permission", sorted(admin_access.ALL_KEYS)).execute()
                except Exception as exc:
                    logger.warning("update_role admin access cleanup failed (non-fatal): %s", exc)
            # A new owner can also change whose role defaults _get_owner_id reads.
            invalidate_permission_cache()
            # Update user_metadata in Auth so the next JWT refresh reflects the new role
            try:
                db.auth.admin.update_user_by_id(user_id, {"user_metadata": {"role": body.role}})
            except Exception as meta_exc:
                logger.warning("update_role user_metadata update failed (non-fatal): %s", meta_exc)
            # Notifications (non-fatal)
            try:
                role_labels = {"owner": "בעלים", "manager": "מנהל", "advisor": "יועץ"}
                target_name = target.data[0].get("full_name") or target.data[0].get("email", "משתמש")
                changer_name = user.get("full_name") or user.get("email", "")
                old_label = role_labels.get(current_role, current_role)
                new_label = role_labels.get(body.role, body.role)
                # Notify the user whose role changed
                _create_notifications(db, [{
                    "recipient_id": user_id,
                    "type": "role_changed",
                    "data": {
                        "title": f"התפקיד שלך שונה מ{old_label} ל{new_label}",
                        "changer_name": changer_name,
                        "old_role": current_role,
                        "new_role": body.role,
                    },
                }], pref_key="notify_role_changed")
                # Notify all owners + managers (except the changer)
                mgr_rows = db.table("profiles").select("id").eq("org_id", user["org_id"]).in_("role", ["owner", "manager"]).execute()
                recipient_ids = [r["id"] for r in (mgr_rows.data or []) if r["id"] != user["id"] and r["id"] != user_id]
                if recipient_ids:
                    _create_notifications(db, [{
                        "recipient_id": rid,
                        "type": "role_changed",
                        "data": {
                            "title": f"התפקיד של {target_name} שונה מ{old_label} ל{new_label}",
                            "changer_name": changer_name,
                            "target_name": target_name,
                            "old_role": current_role,
                            "new_role": body.role,
                        },
                    } for rid in recipient_ids], pref_key="notify_role_changed")
            except Exception as notif_exc:
                logger.warning("update_role notification failed (non-fatal): %s", notif_exc)
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("update_role attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("update_role failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    invalidate_profile_cache(user_id)
    invalidate_approver_ids_cache()
    return {"ok": True}


class UserProfileUpdateIn(BaseModel):
    full_name: str | None = None
    control_domains: list[str] | None = None
    control_domain_levels: dict[str, str] | None = None
    work_phone: str | None = None
    birth_date: str | None = None  # 'YYYY-MM-DD' or None (cleared)


@router.patch("/users/{user_id}")
def update_user_profile(
    user_id: str,
    body: UserProfileUpdateIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    # Also an advisor with "הרשאות ניהול" → משתמשים → "עריכת פרטי יועצים": other advisors only,
    # and never their birth date (personal data the users tab doesn't show them).
    admin_access.require_admin_access(get_admin_client(), user, "admin_users_manage")
    provided = body.model_dump(exclude_unset=True)
    if user["role"] == "advisor" and "birth_date" in provided:
        raise HTTPException(status_code=403, detail="אין הרשאה לעדכן תאריך לידה")
    if "work_phone" in provided:
        provided["work_phone"] = _validate_work_phone(provided["work_phone"])
    if "control_domain_levels" in provided:
        provided["control_domain_levels"] = _validate_control_domain_levels(provided["control_domain_levels"])
    # birth_date is nullable-clearable: keep it even when None, and validate the format.
    birth_date_cleared = "birth_date" in provided and provided.get("birth_date") in (None, "")
    if "birth_date" in provided:
        provided["birth_date"] = _validate_birth_date(provided["birth_date"])
    data = {k: v for k, v in provided.items() if v is not None}
    if birth_date_cleared:
        data["birth_date"] = None
    if not data:
        return {"ok": True}
    for attempt in range(2):
        try:
            db = get_admin_client()
            target = db.table("profiles").select("id, org_id, role").eq("id", user_id).execute()
            if not target.data or target.data[0].get("org_id") != user["org_id"]:
                raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
            admin_access.require_may_act_on(user, target.data[0])
            db.table("profiles").update(data).eq("id", user_id).execute()
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("update_user_profile attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("update_user_profile failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    invalidate_profile_cache(user_id)
    return {"ok": True}


@router.delete("/users/{user_id}")
def delete_user(
    user_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    if user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="אין הרשאה")
    if user_id == user["id"]:
        raise HTTPException(status_code=400, detail="לא ניתן למחוק את המשתמש הנוכחי")
    for attempt in range(2):
        try:
            db = get_admin_client()
            if user["role"] == "manager" and not _check_permission(db, user, "can_delete_users"):
                raise HTTPException(status_code=403, detail="אין הרשאה למחוק משתמשים")
            target = db.table("profiles").select("org_id").eq("id", user_id).execute()
            if not target.data or target.data[0].get("org_id") != user["org_id"]:
                raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
            db.auth.admin.delete_user(user_id)
            invalidate_permission_cache()
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("delete_user attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("delete_user failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    return {"ok": True}


# ---------------------------------------------------------------------------
# MFA (TOTP two-factor authentication) — optional per-user security feature.
# Enrollment/challenge/verify happen entirely client-side via supabase-js
# against Supabase Auth. These endpoints only: (1) confirm enrollment server-
# side once a factor is actually verified, (2) issue/track "trusted device"
# tokens for the 30-day remember-this-device bypass, and (3) let an owner
# reset a user's MFA when they lose their phone. See backend/auth.py for the
# actual AAL2-or-trusted-device enforcement in get_current_user().
# ---------------------------------------------------------------------------

def _supabase_admin_headers() -> dict:
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    return {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Content-Type": "application/json",
    }


def _list_verified_totp_factors(user_id: str) -> list:
    supabase_url = os.getenv("SUPABASE_URL", "")
    resp = httpx.get(
        f"{supabase_url}/auth/v1/admin/users/{user_id}",
        headers=_supabase_admin_headers(),
        timeout=10,
    )
    resp.raise_for_status()
    factors = resp.json().get("factors") or []
    return [f for f in factors if f.get("factor_type") == "totp" and f.get("status") == "verified"]


def _delete_all_mfa_factors(user_id: str) -> None:
    supabase_url = os.getenv("SUPABASE_URL", "")
    resp = httpx.get(
        f"{supabase_url}/auth/v1/admin/users/{user_id}",
        headers=_supabase_admin_headers(),
        timeout=10,
    )
    resp.raise_for_status()
    factors = resp.json().get("factors") or []
    for factor in factors:
        del_resp = httpx.delete(
            f"{supabase_url}/auth/v1/admin/users/{user_id}/factors/{factor['id']}",
            headers=_supabase_admin_headers(),
            timeout=10,
        )
        if del_resp.status_code not in (200, 204, 404):
            del_resp.raise_for_status()


@router.post("/users/me/mfa/confirm")
def confirm_mfa_enrollment(user: Annotated[dict, Depends(get_current_user)]):
    """Called by the frontend right after supabase.auth.mfa.verify() succeeds
    during initial enrollment. Flips profiles.mfa_enabled on, which is what
    actually activates AAL2 enforcement in get_current_user() going forward."""
    try:
        if not _list_verified_totp_factors(user["id"]):
            raise HTTPException(status_code=400, detail="לא נמצא פקטור אימות מאומת — נסה להגדיר שוב")
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("confirm_mfa_enrollment factor check failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("profiles").update({"mfa_enabled": True}).eq("id", user["id"]).execute()
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("confirm_mfa_enrollment attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("confirm_mfa_enrollment failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    invalidate_profile_cache(user["id"])
    return {"ok": True}


@router.post("/users/me/mfa/disable")
def disable_mfa(user: Annotated[dict, Depends(get_current_user)]):
    """Self-service disable — reachable only once get_current_user's AAL2-or-
    trusted-device gate has passed (enforced whenever mfa_enabled is true), so
    a stolen password alone cannot reach this without also controlling either
    a completed TOTP challenge or an already-trusted browser.

    Order matters: flip mfa_enabled off (the thing that actually controls
    access) FIRST, then best-effort delete the Supabase factors. If factor
    deletion is done first and fails partway (e.g. network blip after
    deleting factor 1 of 2), mfa_enabled would still be true with no usable
    factor left — a permanent lockout only an owner reset could fix. Deleting
    after is safe to fail: a leftover factor with mfa_enabled=false is inert."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("profiles").update({"mfa_enabled": False}).eq("id", user["id"]).execute()
            db.table("trusted_devices").delete().eq("user_id", user["id"]).execute()
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("disable_mfa attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("disable_mfa failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    invalidate_profile_cache(user["id"])

    try:
        _delete_all_mfa_factors(user["id"])
    except Exception as exc:
        logger.warning("disable_mfa factor deletion failed (non-fatal, mfa_enabled already cleared): %s", exc)

    return {"ok": True}


@router.post("/users/me/mfa/trust-device")
def trust_this_device(user: Annotated[dict, Depends(get_current_user)], request: Request):
    """Issues a 30-day 'remember this device' token. Reachable only once
    get_current_user's AAL2-or-trusted-device gate has passed (enforced
    whenever mfa_enabled is true) — in practice this is called right after a
    real TOTP challenge during login, since that's the only flow that offers
    the "remember this device" checkbox."""
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("trusted_devices").insert({
                "user_id": user["id"],
                "token_hash": token_hash,
                "expires_at": expires_at,
                "user_agent": (request.headers.get("User-Agent") or "")[:500],
            }).execute()
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("trust_this_device attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("trust_this_device failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    return {"token": raw_token, "expires_at": expires_at}


@router.post("/users/{user_id}/mfa/reset")
def reset_user_mfa(user_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Owner-only recovery path for a user who lost their phone: removes all
    TOTP factors + trusted devices for the target user so they can enroll
    again from scratch on next login."""
    if user["role"] != "owner":
        raise HTTPException(status_code=403, detail="אין הרשאה — רק בעלים יכול לאפס אימות דו-שלבי")

    for attempt in range(2):
        try:
            db = get_admin_client()
            target = db.table("profiles").select("org_id").eq("id", user_id).execute()
            if not target.data or target.data[0].get("org_id") != user["org_id"]:
                raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("reset_user_mfa lookup attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("reset_user_mfa lookup failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    # Order matters — see the identical comment in disable_mfa above: flip the
    # DB flag (and clear trusted devices) FIRST so the user is never left in a
    # mfa_enabled=true-but-no-usable-factor state if the admin API call below
    # fails partway; factor deletion is then a best-effort cleanup.
    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("profiles").update({"mfa_enabled": False}).eq("id", user_id).execute()
            db.table("trusted_devices").delete().eq("user_id", user_id).execute()
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("reset_user_mfa update attempt 1 failed: %s — resetting", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("reset_user_mfa update failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    invalidate_profile_cache(user_id)

    try:
        _delete_all_mfa_factors(user_id)
    except Exception as exc:
        logger.warning("reset_user_mfa factor deletion failed (non-fatal, mfa_enabled already cleared): %s", exc)

    return {"ok": True}


@router.get("/users/{user_id}/future-meetings")
def get_user_future_meetings(user_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Future scheduled meetings for this advisor — shown before deleting them, so the
    caller can decide whether to transfer or cancel before the user itself is removed."""
    if user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="אין הרשאה")
    from datetime import datetime, timezone
    db = get_admin_client()
    # user_id was never validated against the caller's org — a manager from org A could
    # enumerate org B's user_id and read their future meetings.
    target = db.table("profiles").select("id").eq("id", user_id).eq("org_id", user["org_id"]).execute()
    if not target.data:
        raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
    today = datetime.now(timezone.utc).date().isoformat()
    rows = (
        db.table("meetings")
        .select("id, meeting_date, start_time, end_time, school_id, schools!inner(org_id)")
        .gte("meeting_date", today)
        .eq("status", "scheduled")
        .eq("schools.org_id", user["org_id"])
        .filter("advisor_ids", "cs", json.dumps([user_id]))
        .order("meeting_date")
        .execute()
    )
    meetings = rows.data or []
    for m in meetings:
        m.pop("schools", None)
    school_ids = list({m["school_id"] for m in meetings if m.get("school_id")})
    schools_map = {}
    if school_ids:
        srows = db.table("schools").select("id, name, city").in_("id", school_ids).execute().data or []
        schools_map = {s["id"]: s for s in srows}
    for m in meetings:
        sch = schools_map.get(m.get("school_id"), {})
        m["school_name"] = sch.get("name")
        m["school_city"] = sch.get("city")
    return meetings


class TransferMeetingsIn(BaseModel):
    new_advisor_id: str


@router.post("/users/{user_id}/meetings/transfer")
def transfer_user_meetings(user_id: str, body: TransferMeetingsIn, user: Annotated[dict, Depends(get_current_user)]):
    """Moves this advisor's future meetings to another advisor, re-syncing Outlook
    (cancels the old advisor's event, creates one on the new advisor's calendar).
    Returns per-meeting results including whether the new advisor already had a
    conflicting commitment, so the caller can surface that in a summary."""
    if user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="אין הרשאה")
    from datetime import datetime, timezone
    db = get_admin_client()
    target = db.table("profiles").select("id").eq("id", user_id).eq("org_id", user["org_id"]).execute()
    if not target.data:
        raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
    today = datetime.now(timezone.utc).date().isoformat()
    rows = (
        db.table("meetings")
        .select("*, schools!inner(org_id)")
        .gte("meeting_date", today)
        .eq("status", "scheduled")
        .eq("schools.org_id", user["org_id"])
        .filter("advisor_ids", "cs", json.dumps([user_id]))
        .execute()
    )
    meetings = rows.data or []
    for m in meetings:
        m.pop("schools", None)
    school_ids = list({m["school_id"] for m in meetings if m.get("school_id")})
    schools_map = {}
    if school_ids:
        srows = db.table("schools").select("id, name").in_("id", school_ids).execute().data or []
        schools_map = {s["id"]: s["name"] for s in srows}

    results = []
    for m in meetings:
        # The new advisor may already be on a shared meeting.
        new_ids = list(dict.fromkeys(body.new_advisor_id if aid == user_id else aid for aid in (m.get("advisor_ids") or [])))
        conflict = False
        try:
            db.table("meetings").update({"advisor_ids": new_ids}).eq("id", m["id"]).execute()
            meeting_activity.log_meeting_activity(
                db, meeting_id=m["id"], school_id=m.get("school_id"), org_id=user["org_id"],
                actor_id=user["id"], actor_type="user", source="user_transfer", action="updated",
                before=m, after={"advisor_ids": new_ids},
            )
            with graph_client.calendar_sync_lock(db, m["id"]) as acquired:
                if acquired:
                    fresh = db.table("meetings").select("calendar_sync").eq("id", m["id"]).execute()
                    previous_sync = (fresh.data[0].get("calendar_sync") or {}) if fresh.data else {}
                    subject = _build_meeting_subject(db, m["school_id"], m.get("participants"), m.get("primary_contact_key"), m.get("meeting_service_type"))
                    sync_map = graph_client.sync_meeting_update(db, user["org_id"], {**m, "advisor_ids": new_ids}, previous_sync, subject)
                    graph_client.persist_calendar_sync(db, m["id"], sync_map)
                    conflict = bool(sync_map.get(body.new_advisor_id, {}).get("conflict"))
        except Exception as exc:
            logger.warning("transfer meeting %s failed (non-fatal): %s", m["id"], exc)
        results.append({
            "meeting_id": m["id"],
            "meeting_date": m["meeting_date"],
            "start_time": m.get("start_time"),
            "end_time": m.get("end_time"),
            "school_name": schools_map.get(m["school_id"]),
            "conflict": conflict,
        })
    return {"transferred": len(results), "results": results}


@router.post("/users/{user_id}/meetings/cancel-future")
def cancel_user_future_meetings(user_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Deletes this advisor's future meetings entirely — from the system and from Outlook. A
    meeting shared with another advisor stays with them; only this advisor is removed from it."""
    if user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="אין הרשאה")
    from datetime import datetime, timezone
    db = get_admin_client()
    target = db.table("profiles").select("id").eq("id", user_id).eq("org_id", user["org_id"]).execute()
    if not target.data:
        raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
    today = datetime.now(timezone.utc).date().isoformat()
    rows = (
        db.table("meetings")
        .select("*, schools!inner(org_id)")
        .gte("meeting_date", today)
        .eq("status", "scheduled")
        .eq("schools.org_id", user["org_id"])
        .filter("advisor_ids", "cs", json.dumps([user_id]))
        .execute()
    )
    meetings = rows.data or []
    for m in meetings:
        m.pop("schools", None)
    kept = []
    for m in meetings:
        others = [a["id"] for a in shared_meetings.org_advisors(db, user["org_id"], m) if a["id"] != user_id]
        if not others:
            continue
        kept.append(m["id"])
        new_ids = [aid for aid in m.get("advisor_ids") or [] if aid != user_id]
        db.table("meetings").update({"advisor_ids": new_ids}).eq("id", m["id"]).execute()
        meeting_activity.log_meeting_activity(
            db, meeting_id=m["id"], school_id=m.get("school_id"), org_id=user["org_id"],
            actor_id=user["id"], actor_type="user", source="user_transfer", action="updated",
            before=m, after={"advisor_ids": new_ids},
        )
        _resync_meeting_calendar(db, user["org_id"], m.get("school_id"), m["id"])
    meetings = [m for m in meetings if m["id"] not in kept]
    for m in meetings:
        try:
            if m.get("calendar_sync"):
                with graph_client.calendar_sync_lock(db, m["id"]) as acquired:
                    if acquired:
                        subject = _build_meeting_subject(db, m.get("school_id"), m.get("participants"), m.get("primary_contact_key"), m.get("meeting_service_type"))
                        subject = f"[{MEETING_STATUS_LABELS.get('cancelled', 'בוטלה')}] {subject}"
                        graph_client.sync_meeting_update(
                            db, user["org_id"], m, m["calendar_sync"], subject,
                            show_as="free", clear_attendees=True,
                        )
        except Exception as exc:
            logger.warning("cancel meeting %s failed (non-fatal): %s", m["id"], exc)
        try:
            db.table("calendar_event_index").delete().eq("meeting_id", m["id"]).execute()
        except Exception as exc:
            logger.warning("calendar_event_index cleanup failed for meeting %s (non-fatal): %s", m["id"], exc)
        # A booking request this meeting filled reopens once it's gone (see delete_meeting).
        try:
            filled_requests = booking_requests.requests_filled_by_meeting(db, m["id"])
        except Exception as exc:
            logger.warning("filled-requests lookup failed for meeting %s (non-fatal): %s", m["id"], exc)
            filled_requests = []
        db.table("meetings").delete().eq("id", m["id"]).execute()
        if filled_requests:
            booking_requests.reopen_for_deleted_meeting(db, user["org_id"], filled_requests)
        meeting_activity.log_meeting_activity(
            db, meeting_id=m["id"], school_id=m.get("school_id"), org_id=user["org_id"],
            actor_id=user["id"], actor_type="user", source="user_transfer", action="deleted", before=m,
            meta={"reason": "cancel_user_future_meetings", "advisor_id": user_id},
        )
    return {"cancelled": len(meetings), "kept_shared": len(kept)}


def _get_user_sole_schools(db, user_id: str) -> list[dict]:
    """Schools where user_id is the only row in advisor_schools — i.e. deleting this
    user would leave the school with no advisor at all."""
    assigned = db.table("advisor_schools").select("school_id").eq("advisor_id", user_id).execute()
    school_ids = [r["school_id"] for r in (assigned.data or [])]
    if not school_ids:
        return []
    all_rows = db.table("advisor_schools").select("school_id, advisor_id").in_("school_id", school_ids).execute().data or []
    counts: dict[str, int] = {}
    for r in all_rows:
        counts[r["school_id"]] = counts.get(r["school_id"], 0) + 1
    return [sid for sid in school_ids if counts.get(sid, 0) <= 1]


@router.get("/users/{user_id}/sole-schools")
def get_user_sole_schools(user_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Schools this advisor is the sole advisor of — shown before deleting them, so the
    caller can transfer these schools to another advisor first. A school can never be
    left without at least one advisor."""
    if user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="אין הרשאה")
    db = get_admin_client()
    target = db.table("profiles").select("id").eq("id", user_id).eq("org_id", user["org_id"]).execute()
    if not target.data:
        raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
    sole_ids = _get_user_sole_schools(db, user_id)
    if not sole_ids:
        return []
    rows = db.table("schools").select("id, name, city").eq("org_id", user["org_id"]).in_("id", sole_ids).execute().data or []
    return rows


class TransferSchoolsIn(BaseModel):
    new_advisor_id: str


@router.post("/users/{user_id}/schools/transfer")
def transfer_user_sole_schools(user_id: str, body: TransferSchoolsIn, user: Annotated[dict, Depends(get_current_user)]):
    """Reassigns this advisor's sole-advisor schools to another advisor, so the school is
    never left without at least one advisor once the user is deleted."""
    if user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="אין הרשאה")
    db = get_admin_client()
    target = db.table("profiles").select("id").eq("id", user_id).eq("org_id", user["org_id"]).execute()
    if not target.data:
        raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
    sole_ids = _get_user_sole_schools(db, user_id)
    if not sole_ids:
        return {"transferred": 0, "schools": []}
    srows = db.table("schools").select("id, name").eq("org_id", user["org_id"]).in_("id", sole_ids).execute().data or []
    names_map = {s["id"]: s["name"] for s in srows}
    for sid in sole_ids:
        db.table("advisor_schools").upsert({"advisor_id": body.new_advisor_id, "school_id": sid}).execute()
    db.table("advisor_schools").delete().eq("advisor_id", user_id).in_("school_id", sole_ids).execute()
    try:
        _create_notifications(db, [{
            "recipient_id": body.new_advisor_id,
            "type": "advisor_assigned",
            "school_id": sid,
            "data": {
                "title": f"שויכת לבית הספר {names_map.get(sid, '')}",
                "school_name": names_map.get(sid, ""),
                "sender_name": user.get("full_name", ""),
                "deeplink": f"/school/{sid}",
            }
        } for sid in sole_ids], pref_key="notify_advisor_assignment")
    except Exception as exc:
        logger.warning("advisor_assigned notification failed (non-fatal): %s", exc)
    return {"transferred": len(sole_ids), "schools": [{"id": sid, "name": names_map.get(sid)} for sid in sole_ids]}


# ---------------------------------------------------------------------------
# Check logs
# ---------------------------------------------------------------------------

@router.get("/{school_id}/logs")
def list_logs(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str | None = None,
):
    logs = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            _ensure_can_view_school_card(db, user)
            # Was gated only by the global permission flag, never by school ownership —
            # add the same org/assignment check used across the rest of the school card.
            _require_school_in_org(db, user, school_id)
            q = (
                db.table("check_logs")
                .select("*")
                .eq("school_id", school_id)
            )
            if academic_year:
                q = q.eq("academic_year", academic_year)
            rows = q.order("run_at", desc=True).execute()
            logs = rows.data or []
            break  # success
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_logs attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_logs failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    if not logs:
        return []
    # Pinned checks float to the top, most-recently-pinned first; unpinned checks
    # keep the run_at-desc order the query already returned.
    pinned = sorted((r for r in logs if r.get("pinned_at")), key=lambda r: r["pinned_at"], reverse=True)
    unpinned = [r for r in logs if not r.get("pinned_at")]
    logs = pinned + unpinned
    # Enrich with profile data (non-fatal — logs returned even if enrichment fails)
    user_ids = list(
        {r["run_by"] for r in logs if r.get("run_by")}
        | {e["user_id"] for r in logs for e in (r.get("activity") or []) if e.get("user_id")}
    )
    if user_ids:
        try:
            db = get_admin_client()
            p_rows = (
                db.table("profiles")
                .select("id, full_name, email")
                .in_("id", user_ids)
                .execute()
            )
            profiles_map = {p["id"]: p for p in (p_rows.data or [])}
            for row in logs:
                row["profiles"] = profiles_map.get(row.get("run_by"))
                row["activity_profiles"] = {
                    e["user_id"]: profiles_map[e["user_id"]]
                    for e in (row.get("activity") or [])
                    if e.get("user_id") in profiles_map
                }
        except Exception as exc:
            logger.warning("list_logs profile enrichment failed (non-fatal): %s", exc)
    return logs


@router.get("/{school_id}/logs/{log_id}")
def get_log(
    school_id: str,
    log_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    _ensure_can_view_school_card(db, user)
    _require_school_in_org(db, user, school_id)
    row = db.table("check_logs").select("*").eq("id", log_id).eq("school_id", school_id).execute()
    if not row.data:
        raise HTTPException(status_code=404, detail="הבדיקה לא נמצאה")
    return row.data[0]


def _can_delete_check_log(user: dict, db) -> bool:
    return _check_permission(db, user, "can_delete_own_meetings")


def _pseudo_run_from_summary(summary: dict | None) -> dict:
    """Rebuild the minimal run-shaped dict that _compute_check_metrics_rows needs, from a
    stored check_logs.summary JSON."""
    s = summary or {}
    return {
        "tikhnun": s.get("tikhnun_result"),
        "tikhnun_tikkon": s.get("tikhnun_tikkon_result"),
        "tikhnun_beinayim": s.get("tikhnun_beinayim_result"),
        "per_combo_results": s.get("per_combo_results"),
        "division_type": None,
        "summary": {"division": s.get("division")},
    }


def _recompute_goals_after_log_delete(db, school_id: str, deleted_row: dict) -> None:
    """After a check is deleted, re-point every (division, budget) it touched at the latest
    remaining check for that combo — or reset the automation-set goals if none remains.
    Also keeps check_metrics (the dashboard's per-combo cache table) in sync: upserts it to
    the remaining check's values, or deletes the row entirely when nothing remains for that
    combo+year — otherwise a stale row keeps showing the deleted check's numbers forever.
    The check_metrics sync always runs; only the goal-automation part is gated by
    organizations.goal_auto_update_enabled. Non-fatal."""
    try:
        from routers.analyze_router import _compute_check_metrics_rows
        from goals_logic import apply_goal_automation, reset_auto_goals_for_combo, normalize_metric_rows

        ay = deleted_row.get("academic_year") or DEFAULT_ACADEMIC_YEAR

        # Raw (non-normalized) rows — budget_name here matches what's actually stored in
        # check_metrics ("כללי" for a non-split school), unlike the "גפן"-renamed names
        # normalize_metric_rows produces for the goals/UI side below.
        deleted_rows_raw = _compute_check_metrics_rows(
            school_id, deleted_row.get("gefen_account_id"), ay, _pseudo_run_from_summary(deleted_row.get("summary")), db=db
        )
        affected = sorted({(r["division_type"], r["budget_name"]) for r in deleted_rows_raw})
        if not affected:
            return

        remaining = (
            db.table("check_logs")
            .select("run_at, gefen_account_id, summary")
            .eq("school_id", school_id)
            .eq("academic_year", ay)
            .order("run_at", desc=True)
            .execute()
            .data
        ) or []
        computed_cache: dict[int, list] = {}

        org_flag_on = True
        try:
            sch = db.table("schools").select("org_id").eq("id", school_id).single().execute().data or {}
            if sch.get("org_id"):
                org = db.table("organizations").select("goal_auto_update_enabled").eq("id", sch["org_id"]).single().execute().data or {}
                org_flag_on = org.get("goal_auto_update_enabled", True)
        except Exception:
            pass

        for division_type, budget_name in affected:
            matched = None
            for idx, log in enumerate(remaining):
                rows = computed_cache.get(idx)
                if rows is None:
                    rows = _compute_check_metrics_rows(
                        school_id, log.get("gefen_account_id"), ay, _pseudo_run_from_summary(log.get("summary")), db=db
                    )
                    computed_cache[idx] = rows
                hit = next((r for r in rows if r["division_type"] == division_type and r["budget_name"] == budget_name), None)
                if hit is not None:
                    matched = (log.get("run_at"), hit)
                    break

            try:
                if matched is not None:
                    db.table("check_metrics").upsert(
                        matched[1], on_conflict="school_id,division_type,budget_name,academic_year"
                    ).execute()
                else:
                    db.table("check_metrics").delete().eq("school_id", school_id).eq(
                        "division_type", division_type
                    ).eq("budget_name", budget_name).eq("academic_year", ay).execute()
            except Exception as exc:
                logger.warning(
                    "check_metrics sync failed (non-fatal) for school %s combo %s/%s: %s",
                    school_id, division_type, budget_name, exc,
                )

            if not org_flag_on:
                continue
            if matched is not None:
                goal_row = normalize_metric_rows([dict(matched[1])])[0]
                apply_goal_automation(
                    db, school_id=school_id, metric_rows=[goal_row], check_run_at=matched[0],
                    academic_year=ay, org_flag_on=True,
                )
            else:
                goal_budget_name = normalize_metric_rows([{"budget_name": budget_name}])[0]["budget_name"]
                reset_auto_goals_for_combo(db, school_id, division_type, goal_budget_name, ay)
    except Exception as exc:
        logger.warning("_recompute_goals_after_log_delete failed (non-fatal) for school %s: %s", school_id, exc)


@router.delete("/{school_id}/logs/{log_id}")
def delete_log(
    school_id: str,
    log_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    if not _can_delete_check_log(user, db):
        raise HTTPException(status_code=403, detail="אין הרשאה למחיקת בדיקות")
    # Was gated only by the global permission flag — add the school ownership/org check.
    _require_school_in_org(db, user, school_id)
    # Delete stored files from Supabase Storage before removing the DB record
    log_row = db.table("check_logs").select("summary, gefen_account_id, academic_year").eq("id", log_id).eq("school_id", school_id).execute()
    deleted_row = log_row.data[0] if log_row.data else None
    if deleted_row:
        stored_paths = (deleted_row.get("summary") or {}).get("stored_file_paths") or []
        if stored_paths:
            try:
                keys = [sp["path"] if isinstance(sp, dict) else sp for sp in stored_paths]
                db.storage.from_("check-files").remove(keys)
            except Exception as exc:
                logger.warning("Storage cleanup failed for log %s: %s", log_id, exc)
    db.table("check_logs").delete().eq("id", log_id).eq("school_id", school_id).execute()
    if deleted_row:
        _recompute_goals_after_log_delete(db, school_id, deleted_row)
    return {"ok": True}


class LogNameIn(BaseModel):
    custom_name: str


@router.patch("/{school_id}/logs/{log_id}/name")
def update_log_name(
    school_id: str,
    log_id: str,
    body: LogNameIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    if not _can_delete_check_log(user, db):
        raise HTTPException(status_code=403, detail="אין הרשאה לערוך שם בדיקה")
    _require_school_in_org(db, user, school_id)
    name = body.custom_name.strip()
    db.table("check_logs").update({"custom_name": name or None}).eq("id", log_id).eq("school_id", school_id).execute()
    return {"ok": True}


class LogPinIn(BaseModel):
    pinned: bool


@router.patch("/{school_id}/logs/{log_id}/pin")
def update_log_pin(
    school_id: str,
    log_id: str,
    body: LogPinIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    from datetime import datetime, timezone

    db = get_admin_client()
    if not _can_delete_check_log(user, db):
        raise HTTPException(status_code=403, detail="אין הרשאה לנעוץ בדיקה")
    _require_school_in_org(db, user, school_id)
    pinned_at = datetime.now(timezone.utc).isoformat() if body.pinned else None
    db.table("check_logs").update({"pinned_at": pinned_at}).eq("id", log_id).eq("school_id", school_id).execute()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Partial-report row updates ("דיווח חסר" — per-plan comment threads)
#
# Notes follow the plan (row_key) itself, not a specific check run, so they
# stay visible across future checks on the same division/budget/plan.
# ---------------------------------------------------------------------------

class PartialUpdatesBatchIn(BaseModel):
    division: str = "main"
    budget_name: str | None = None
    row_keys: list[str]


@router.post("/{school_id}/partial-updates/batch")
def batch_get_partial_updates(
    school_id: str,
    body: PartialUpdatesBatchIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    if not body.row_keys:
        return {}
    rows = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            _require_school_in_org(db, user, school_id)
            q = (
                db.table("partial_row_updates")
                .select("*")
                .eq("school_id", school_id)
                .eq("division", body.division)
                .in_("row_key", body.row_keys)
            )
            q = q.eq("budget_name", body.budget_name) if body.budget_name else q.is_("budget_name", "null")
            rows = q.order("created_at").execute().data or []
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("batch_get_partial_updates attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("batch_get_partial_updates failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    # Enrich with author names + roles (non-fatal) — role is needed by the frontend
    # to decide edit/delete permissions per segment (role-hierarchy rules)
    author_ids = list({r["author_id"] for r in rows if r.get("author_id")})
    profiles_map = {}
    if author_ids:
        try:
            db = get_admin_client()
            p_rows = db.table("profiles").select("id, full_name, role").in_("id", author_ids).execute()
            profiles_map = {p["id"]: p for p in (p_rows.data or [])}
        except Exception as exc:
            logger.warning("batch_get_partial_updates profile enrichment failed (non-fatal): %s", exc)

    # Group segments by row_key, then by group_id (visual "record")
    by_row_key: dict = {}
    for r in rows:
        author_profile = profiles_map.get(r["author_id"]) or {}
        segment = {
            "id": r["id"],
            "author_id": r["author_id"],
            "author_name": author_profile.get("full_name") if r["author_id"] else support_mode.SYSTEM_NAME,
            "author_role": author_profile.get("role"),
            "content": r["content"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }
        by_row_key.setdefault(r["row_key"], {}).setdefault(r["group_id"], []).append(segment)

    result = {}
    for row_key, groups in by_row_key.items():
        group_list = []
        for group_id, segments in groups.items():
            segments.sort(key=lambda s: s["created_at"])  # oldest segment first within a record
            group_list.append({"group_id": group_id, "segments": segments})
        group_list.sort(key=lambda g: g["segments"][0]["created_at"], reverse=True)  # newest record first
        result[row_key] = group_list
    return result


class PartialUpdateCreateIn(BaseModel):
    division: str = "main"
    budget_name: str | None = None
    row_key: str
    content: str


@router.post("/{school_id}/partial-updates")
def create_partial_update(
    school_id: str,
    body: PartialUpdateCreateIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    import uuid

    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="לא ניתן לשמור עדכון ריק")
    db = get_admin_client()
    # Was missing entirely (no access check at all) — any authenticated user, including a
    # cross-org advisor/manager, could write a "partial update" row onto any school_id.
    _require_school_in_org(db, user, school_id)
    row = db.table("partial_row_updates").insert({
        "school_id": school_id,
        "division": body.division,
        "budget_name": body.budget_name,
        "row_key": body.row_key,
        "group_id": str(uuid.uuid4()),
        "author_id": user["id"],
        "content": content,
    }).execute()
    return row.data[0]


class PartialUpdateSegmentIn(BaseModel):
    content: str


# Role hierarchy for cross-user edit/delete of another author's segment: a user
# may only act on a segment written by someone with a STRICTLY lower rank than
# their own (e.g. manager can act on advisor's segments but not on owner's).
# Acting on your own segment is always allowed regardless of rank.
_PARTIAL_UPDATE_ROLE_RANK = {"owner": 3, "manager": 2, "advisor": 1}


def _get_partial_segment_author(db, school_id: str, segment_id: str) -> tuple[str, str | None]:
    existing = db.table("partial_row_updates").select("author_id").eq("id", segment_id).eq("school_id", school_id).execute()
    if not existing.data:
        raise HTTPException(status_code=404, detail="העדכון לא נמצא")
    author_id = existing.data[0]["author_id"]
    author_role = None
    try:
        prof = db.table("profiles").select("role").eq("id", author_id).execute() if author_id else None
        if prof and prof.data:
            author_role = prof.data[0].get("role")
    except Exception as exc:
        logger.warning("partial-updates author role lookup failed (fails closed on cross-user actions): %s", exc)
    return author_id, author_role


def _can_edit_partial_segment(user: dict, author_id: str, author_role: str | None) -> bool:
    if author_id is None:
        return user["role"] == "owner"  # written by "מערכת" (support mode) — owner only
    if user["id"] == author_id:
        return True
    if not author_role:
        return False  # unknown role — fail closed, only self-edit allowed
    return _PARTIAL_UPDATE_ROLE_RANK.get(user["role"], 0) > _PARTIAL_UPDATE_ROLE_RANK.get(author_role, 0)


def _can_delete_partial_segment(user: dict, author_id: str, author_role: str | None) -> bool:
    if user["role"] not in ("owner", "manager"):
        return False
    if author_id is None:
        return user["role"] == "owner"  # written by "מערכת" (support mode) — owner only
    if user["id"] == author_id:
        return True
    if not author_role:
        return False
    return _PARTIAL_UPDATE_ROLE_RANK.get(user["role"], 0) > _PARTIAL_UPDATE_ROLE_RANK.get(author_role, 0)


@router.patch("/{school_id}/partial-updates/segments/{segment_id}")
def edit_partial_update_segment(
    school_id: str,
    segment_id: str,
    body: PartialUpdateSegmentIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="לא ניתן לשמור עדכון ריק")
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    author_id, author_role = _get_partial_segment_author(db, school_id, segment_id)
    if not _can_edit_partial_segment(user, author_id, author_role):
        raise HTTPException(status_code=403, detail="אין הרשאה לערוך עדכון זה")
    from datetime import datetime, timezone

    db.table("partial_row_updates").update({
        "content": content,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", segment_id).execute()
    return {"ok": True}


@router.delete("/{school_id}/partial-updates/segments/{segment_id}")
def delete_partial_update_segment(
    school_id: str,
    segment_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    author_id, author_role = _get_partial_segment_author(db, school_id, segment_id)
    if not _can_delete_partial_segment(user, author_id, author_role):
        raise HTTPException(status_code=403, detail="אין הרשאה למחוק עדכון זה")
    db.table("partial_row_updates").delete().eq("id", segment_id).eq("school_id", school_id).execute()
    return {"ok": True}


# ---------------------------------------------------------------------------
# School notes ("הערות" + "הערות רבעוניות" — accessed from the school card's
# "הערות" button, and quarterly notes additionally surfaced as columns in
# "ניהול בתי ספר"). Modeled directly on the partial_row_updates pattern above,
# with note_type/quarter as the discriminator instead of division/row_key.
# Quarterly notes are hidden entirely from advisors (server-side, not just UI).
# ---------------------------------------------------------------------------

def _group_school_note_rows(rows: list[dict], profiles_map: dict) -> list[dict]:
    by_group: dict = {}
    for r in rows:
        author_profile = profiles_map.get(r["author_id"]) or {}
        segment = {
            "id": r["id"],
            "author_id": r["author_id"],
            "author_name": "מיובא מאקסל" if r.get("imported_from_excel") else (author_profile.get("full_name") if r["author_id"] else support_mode.SYSTEM_NAME),
            "author_role": author_profile.get("role"),
            "content": r["content"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }
        by_group.setdefault(r["group_id"], []).append(segment)
    group_list = []
    for group_id, segments in by_group.items():
        segments.sort(key=lambda s: s["created_at"])  # oldest segment first within a record
        group_list.append({"group_id": group_id, "segments": segments})
    group_list.sort(key=lambda g: g["segments"][0]["created_at"], reverse=True)  # newest record first
    return group_list


@router.get("/{school_id}/notes")
def get_school_notes(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    rows = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            _ensure_can_view_school_card(db, user)
            _require_school_in_org(db, user, school_id)
            rows = db.table("school_notes").select("*").eq("school_id", school_id).order("created_at").execute().data or []
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_school_notes attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_school_notes failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    author_ids = list({r["author_id"] for r in rows if r.get("author_id")})
    profiles_map = {}
    if author_ids:
        try:
            db = get_admin_client()
            p_rows = db.table("profiles").select("id, full_name, role").in_("id", author_ids).execute()
            profiles_map = {p["id"]: p for p in (p_rows.data or [])}
        except Exception as exc:
            logger.warning("get_school_notes profile enrichment failed (non-fatal): %s", exc)

    general_rows = [r for r in rows if r["note_type"] == "general"]
    result = {"general": _group_school_note_rows(general_rows, profiles_map), "quarterly": {"1": [], "2": [], "3": [], "4": []}}

    # Quarterly notes are entirely inaccessible to advisors — enforced server-side, not just UI
    if user["role"] != "advisor":
        for q in (1, 2, 3, 4):
            q_rows = [r for r in rows if r["note_type"] == "quarterly" and r["quarter"] == q]
            result["quarterly"][str(q)] = _group_school_note_rows(q_rows, profiles_map)

    return result


class SchoolNoteCreateIn(BaseModel):
    note_type: str
    quarter: int | None = None
    content: str
    # Set only by the schools Excel import — the note is shown as authored by
    # "מיובא מאקסל" instead of the uploading user's name.
    imported_from_excel: bool = False


@router.post("/{school_id}/notes")
def create_school_note(
    school_id: str,
    body: SchoolNoteCreateIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    import uuid

    if body.note_type not in ("general", "quarterly"):
        raise HTTPException(status_code=400, detail="סוג הערה לא תקין")
    if body.note_type == "quarterly":
        if body.quarter not in (1, 2, 3, 4):
            raise HTTPException(status_code=400, detail="יש לבחור רבעון בין 1 ל-4")
        if user["role"] == "advisor":
            raise HTTPException(status_code=403, detail="אין הרשאה להוסיף הערה רבעונית")
    elif body.quarter is not None:
        raise HTTPException(status_code=400, detail="הערה כללית לא יכולה להיות משויכת לרבעון")

    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="לא ניתן לשמור הערה ריקה")
    imported_from_excel = bool(body.imported_from_excel) and body.note_type == "general"
    db = get_admin_client()
    # Was missing entirely (no access check at all) — any authenticated user, including a
    # cross-org advisor/manager, could write a note onto any school_id.
    _require_school_in_org(db, user, school_id)
    row = db.table("school_notes").insert({
        "school_id": school_id,
        "note_type": body.note_type,
        "quarter": body.quarter,
        "group_id": str(uuid.uuid4()),
        "author_id": user["id"],
        "content": content,
        "imported_from_excel": imported_from_excel,
    }).execute()
    return row.data[0]


class SchoolNoteSegmentIn(BaseModel):
    content: str


def _get_school_note_author(db, school_id: str, segment_id: str) -> tuple[str, str | None, str]:
    existing = db.table("school_notes").select("author_id, note_type").eq("id", segment_id).eq("school_id", school_id).execute()
    if not existing.data:
        raise HTTPException(status_code=404, detail="ההערה לא נמצאה")
    author_id = existing.data[0]["author_id"]
    note_type = existing.data[0]["note_type"]
    author_role = None
    try:
        prof = db.table("profiles").select("role").eq("id", author_id).execute() if author_id else None
        if prof and prof.data:
            author_role = prof.data[0].get("role")
    except Exception as exc:
        logger.warning("school-notes author role lookup failed (fails closed on cross-user actions): %s", exc)
    return author_id, author_role, note_type


def _can_edit_school_note(user: dict, author_id: str, author_role: str | None) -> bool:
    if author_id is None:
        return user["role"] == "owner"  # written by "מערכת" (support mode) — owner only
    if user["id"] == author_id:
        return True
    if not author_role:
        return False
    return _PARTIAL_UPDATE_ROLE_RANK.get(user["role"], 0) > _PARTIAL_UPDATE_ROLE_RANK.get(author_role, 0)


def _can_delete_school_note(user: dict, author_id: str, author_role: str | None) -> bool:
    if user["role"] not in ("owner", "manager"):
        return False
    if author_id is None:
        return user["role"] == "owner"  # written by "מערכת" (support mode) — owner only
    if user["id"] == author_id:
        return True
    if not author_role:
        return False
    return _PARTIAL_UPDATE_ROLE_RANK.get(user["role"], 0) > _PARTIAL_UPDATE_ROLE_RANK.get(author_role, 0)


@router.patch("/{school_id}/notes/segments/{segment_id}")
def edit_school_note_segment(
    school_id: str,
    segment_id: str,
    body: SchoolNoteSegmentIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="לא ניתן לשמור הערה ריקה")
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    author_id, author_role, note_type = _get_school_note_author(db, school_id, segment_id)
    if note_type == "quarterly" and user["role"] == "advisor":
        raise HTTPException(status_code=403, detail="אין הרשאה לערוך הערה רבעונית")
    if not _can_edit_school_note(user, author_id, author_role):
        raise HTTPException(status_code=403, detail="אין הרשאה לערוך הערה זו")
    from datetime import datetime, timezone

    db.table("school_notes").update({
        "content": content,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", segment_id).execute()
    return {"ok": True}


@router.delete("/{school_id}/notes/segments/{segment_id}")
def delete_school_note_segment(
    school_id: str,
    segment_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    author_id, author_role, note_type = _get_school_note_author(db, school_id, segment_id)
    if note_type == "quarterly" and user["role"] == "advisor":
        raise HTTPException(status_code=403, detail="אין הרשאה למחוק הערה רבעונית")
    if not _can_delete_school_note(user, author_id, author_role):
        raise HTTPException(status_code=403, detail="אין הרשאה למחוק הערה זו")
    db.table("school_notes").delete().eq("id", segment_id).eq("school_id", school_id).execute()
    return {"ok": True}


class QuarterlyNotesSummaryBatchIn(BaseModel):
    school_ids: list[str]


@router.post("/notes/quarterly-summary/batch")
def batch_get_quarterly_notes_summary(
    body: QuarterlyNotesSummaryBatchIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    if not body.school_ids or user["role"] == "advisor":
        return {}
    rows = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            org_schools = db.table("schools").select("id").eq("org_id", user["org_id"]).in_("id", body.school_ids).execute()
            org_school_ids = [r["id"] for r in (org_schools.data or [])]
            if not org_school_ids:
                return {}
            rows = (
                db.table("school_notes")
                .select("*")
                .eq("note_type", "quarterly")
                .in_("school_id", org_school_ids)
                .order("created_at")
                .execute()
                .data or []
            )
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("batch_get_quarterly_notes_summary attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("batch_get_quarterly_notes_summary failed after 2 attempts: %s", exc, exc_info=True)
                return {}

    author_ids = list({r["author_id"] for r in rows if r.get("author_id")})
    profiles_map = {}
    if author_ids:
        try:
            db = get_admin_client()
            p_rows = db.table("profiles").select("id, full_name, role").in_("id", author_ids).execute()
            profiles_map = {p["id"]: p for p in (p_rows.data or [])}
        except Exception as exc:
            logger.warning("batch_get_quarterly_notes_summary profile enrichment failed (non-fatal): %s", exc)

    # Group by school_id -> quarter -> group_id (a "record"), so the count reflects
    # distinct notes rather than raw segments.
    by_school: dict = {}
    for r in rows:
        by_school.setdefault(r["school_id"], {}).setdefault(r["quarter"], {}).setdefault(r["group_id"], []).append(r)

    result = {}
    for school_id, quarters in by_school.items():
        result[school_id] = {}
        for q, groups in quarters.items():
            group_ids = list(groups.keys())
            count = len(group_ids)
            latest_segment = None
            if count == 1:
                only_group_rows = groups[group_ids[0]]
                latest_row = max(only_group_rows, key=lambda r: r["created_at"])
                author_profile = profiles_map.get(latest_row["author_id"]) or {}
                latest_segment = {
                    "id": latest_row["id"],
                    "author_id": latest_row["author_id"],
                    "author_name": author_profile.get("full_name") if latest_row["author_id"] else support_mode.SYSTEM_NAME,
                    "author_role": author_profile.get("role"),
                    "content": latest_row["content"],
                    "created_at": latest_row["created_at"],
                    "updated_at": latest_row["updated_at"],
                }
            result[school_id][str(q)] = {"count": count, "latest_segment": latest_segment}
    return result


# ---------------------------------------------------------------------------
# School files ("קבצים" — file attachments with a description, shown right
# below "הערות" on the school card). One row = one file; unlike school_notes
# there's no group/segment threading since a file is replaced only via
# delete+re-upload, not edited in place. Visible to everyone (no advisor
# restriction), matching "הערות".
# ---------------------------------------------------------------------------

def _enrich_school_files_authors(db, rows: list[dict]) -> list[dict]:
    author_ids = list({r["author_id"] for r in rows if r.get("author_id")})
    profiles_map = {}
    if author_ids:
        try:
            p_rows = db.table("profiles").select("id, full_name, role").in_("id", author_ids).execute()
            profiles_map = {p["id"]: p for p in (p_rows.data or [])}
        except Exception as exc:
            logger.warning("school-files profile enrichment failed (non-fatal): %s", exc)
    for r in rows:
        author_profile = profiles_map.get(r["author_id"]) or {}
        r["author_name"] = author_profile.get("full_name") if r["author_id"] else support_mode.SYSTEM_NAME
        r["author_role"] = author_profile.get("role")
    return rows


@router.get("/{school_id}/files")
def get_school_files(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    rows = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            _ensure_can_view_school_card(db, user)
            _require_school_in_org(db, user, school_id)
            rows = (
                db.table("school_files")
                .select("*")
                .eq("school_id", school_id)
                .order("created_at", desc=True)
                .execute()
                .data or []
            )
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_school_files attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_school_files failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    db = get_admin_client()
    return _enrich_school_files_authors(db, rows)


@router.post("/{school_id}/files")
async def upload_school_file(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    file: UploadFile = File(...),
    description: str = Form(""),
    x_client_surface: Annotated[str | None, Header()] = None,
):
    import secrets
    import shutil
    import tempfile

    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    run_dir = Path(tempfile.mkdtemp(prefix=f"school_file_{school_id}_"))
    try:
        suffix = Path(file.filename or "").suffix
        dest = run_dir / f"upload{suffix}"
        dest.write_bytes(await file.read())
        storage_key = f"school-files/{school_id}/{secrets.token_hex(8)}{suffix}"
        db.storage.from_("check-files").upload(storage_key, dest.read_bytes())
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)

    row = db.table("school_files").insert({
        "school_id": school_id,
        "author_id": user["id"],
        "description": description.strip() or None,
        "storage_key": storage_key,
        "file_name": file.filename or "file",
    }).execute()
    created = row.data[0]
    created["author_name"] = user.get("full_name")
    created["author_role"] = user.get("role")
    school_activity.log_school_activity(
        db, school_id=school_id, org_id=user["org_id"], actor_id=user["id"],
        source=school_activity.client_surface(x_client_surface), action="file_uploaded",
        changes={"file": {"from": None, "to": {
            "file_name": created.get("file_name"), "description": created.get("description"),
        }}},
    )
    return created


class SchoolFileUpdateIn(BaseModel):
    description: str


def _get_school_file(db, school_id: str, file_id: str) -> tuple[str, str | None, dict]:
    """(author_id, author_role, row). author_role is None when the author's profile is gone or
    the lookup failed — every cross-user action treats that as "not allowed"."""
    existing = (db.table("school_files")
                .select("author_id, storage_key, file_name, description, created_at")
                .eq("id", file_id).eq("school_id", school_id).execute())
    if not existing.data:
        raise HTTPException(status_code=404, detail="הקובץ לא נמצא")
    row = existing.data[0]
    author_id = row["author_id"]
    author_role = None
    try:
        prof = db.table("profiles").select("role, full_name").eq("id", author_id).execute() if author_id else None
        if prof and prof.data:
            author_role = prof.data[0].get("role")
            row["author_name"] = prof.data[0].get("full_name")
    except Exception as exc:
        logger.warning("school-files author role lookup failed (fails closed on cross-user actions): %s", exc)
    return author_id, author_role, row


def _can_edit_school_file(user: dict, author_id: str, author_role: str | None) -> bool:
    if author_id is None:
        return user["role"] == "owner"  # written by "מערכת" (support mode) — owner only
    if user["id"] == author_id:
        return True
    if not author_role:
        return False
    return _PARTIAL_UPDATE_ROLE_RANK.get(user["role"], 0) > _PARTIAL_UPDATE_ROLE_RANK.get(author_role, 0)


def _school_file_delete_refusal(db, user: dict, author_id: str, author_role: str | None) -> str | None:
    """None when the user may delete the file, else the reason (shown to the user).
    Owner: any file. Otherwise only with can_delete_school_files — a manager deletes files
    uploaded by managers/advisors (never the owner's; an unknown uploader may have been the
    owner, so it is refused too), an advisor only their own."""
    role = user.get("role")
    if role == "owner":
        return None
    if role not in ("manager", "advisor") or not _check_permission(db, user, "can_delete_school_files"):
        return "אין לך הרשאה למחוק קבצים"
    if role == "advisor":
        return None if user["id"] == author_id else "יועץ יכול למחוק רק קבצים שהוא העלה"
    if user["id"] == author_id or author_role in ("manager", "advisor"):
        return None
    if author_role == "owner":
        return "מנהל לא יכול למחוק קובץ שהבעלים העלה"
    return "לא ניתן לזהות מי העלה את הקובץ — רק הבעלים יכול למחוק אותו"


@router.patch("/{school_id}/files/{file_id}")
def edit_school_file(
    school_id: str,
    file_id: str,
    body: SchoolFileUpdateIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    author_id, author_role, _row = _get_school_file(db, school_id, file_id)
    if not _can_edit_school_file(user, author_id, author_role):
        raise HTTPException(status_code=403, detail="אין הרשאה לערוך קובץ זה")
    from datetime import datetime, timezone

    db.table("school_files").update({
        "description": body.description.strip() or None,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", file_id).execute()
    return {"ok": True}


@router.delete("/{school_id}/files/{file_id}")
def delete_school_file(
    school_id: str,
    file_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    x_client_surface: Annotated[str | None, Header()] = None,
):
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    author_id, author_role, file_row = _get_school_file(db, school_id, file_id)
    refusal = _school_file_delete_refusal(db, user, author_id, author_role)
    if refusal:
        raise HTTPException(status_code=403, detail=refusal)
    deleted = db.table("school_files").delete().eq("id", file_id).eq("school_id", school_id).execute()
    if not deleted.data:
        raise HTTPException(status_code=404, detail="הקובץ כבר נמחק")
    try:
        db.storage.from_("check-files").remove([file_row["storage_key"]])
    except Exception as exc:
        logger.warning("school-files storage cleanup failed (non-fatal, DB row already removed): %s", exc)
    school_activity.log_school_activity(
        db, school_id=school_id, org_id=user["org_id"], actor_id=user["id"],
        source=school_activity.client_surface(x_client_surface), action="file_deleted",
        changes={"file": {"from": {
            "file_name": file_row.get("file_name"),
            "description": file_row.get("description"),
            "uploaded_by_id": author_id,
            "uploaded_by_name": file_row.get("author_name"),
            "uploaded_at": file_row.get("created_at"),
        }, "to": None}},
    )
    return {"ok": True}


@router.get("/{school_id}/files/{file_id}/download")
def download_school_file(
    school_id: str,
    file_id: str,
    user: Annotated[dict, Depends(get_current_user)],
):
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    row = db.table("school_files").select("storage_key, file_name").eq("id", file_id).eq("school_id", school_id).execute()
    if not row.data:
        raise HTTPException(status_code=404, detail="הקובץ לא נמצא")
    storage_key = row.data[0]["storage_key"]
    file_name = row.data[0]["file_name"] or "file"
    content = db.storage.from_("check-files").download(storage_key)

    # RFC 5987 filename* — Hebrew filenames render as gibberish or get dropped
    # entirely if embedded raw in a plain filename= parameter.
    import urllib.parse

    ext = Path(file_name).suffix or ""
    ascii_fallback = f"file{ext}"
    encoded_name = urllib.parse.quote(file_name)
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_name}"},
    )


# ---------------------------------------------------------------------------
# Meetings
# ---------------------------------------------------------------------------

def _build_meeting_subject(db, school_id: str, participants: list[dict] | None, primary_contact_key: str | None,
                            meeting_service_type: str | None = None) -> str:
    """Outlook event subject: "<service type> - <school> - <symbol> - <city> - <contact name> - <contact phone>".
    The event is shared with the school's invited contacts, so <school> is the official directory
    name (school_directory.official_name), never the org's internal nickname; any empty part is left out.
    The service-type prefix is omitted entirely when the meeting has none set — never shows
    an empty leading " - ".

    The contact is resolved from `participants` (selected in the meeting row): if exactly
    one principal-like contact (principal / principal_chativa) is among them, it wins;
    otherwise `primary_contact_key` (explicitly chosen by the user via a disambiguation
    dialog on the frontend — e.g. multiple participants with no single principal, or both
    principals selected together for a six-year school) picks which one. Falls back to
    just "<school> - <symbol> - <city>" if there's no participant to resolve.
    """
    try:
        row = (
            db.table("schools")
            .select("id, org_id, name, symbol, city, principal_name, principal_phone, principal_chativa_name, "
                     "principal_chativa_phone, secretary_name, secretary_phone, "
                     "secretary_chativa_name, secretary_chativa_phone, "
                     "finance_contact_name, finance_contact_phone, "
                     "finance_contact_chativa_name, finance_contact_chativa_phone, extra_contacts")
            .eq("id", school_id)
            .execute()
        )
        school = row.data[0] if row.data else {}
    except Exception:
        school = {}

    school_name = school_directory.official_name(db, school.get("org_id"), school) if school else ""
    base = " - ".join(p for p in (school_name, (school.get("symbol") or "").strip(), (school.get("city") or "").strip()) if p)

    contact_map = {
        "principal": (school.get("principal_name"), school.get("principal_phone")),
        "principal_chativa": (school.get("principal_chativa_name"), school.get("principal_chativa_phone")),
        "secretary": (school.get("secretary_name"), school.get("secretary_phone")),
        "finance": (school.get("finance_contact_name"), school.get("finance_contact_phone")),
        # Tasks-domain participant keys (tasks_router._build_school_contacts).
        "finance_contact": (school.get("finance_contact_name"), school.get("finance_contact_phone")),
        "secretary_chativa": (school.get("secretary_chativa_name"), school.get("secretary_chativa_phone")),
        "finance_contact_chativa": (school.get("finance_contact_chativa_name"), school.get("finance_contact_chativa_phone")),
    }
    for i, ec in enumerate(school.get("extra_contacts") or []):
        contact_map[f"extra_{i}"] = (ec.get("name"), ec.get("phone"))

    participants = participants or []
    key = primary_contact_key
    if not key:
        principal_matches = [p.get("key") for p in participants if p.get("key") in ("principal", "principal_chativa")]
        if len(principal_matches) == 1:
            key = principal_matches[0]
        elif len(participants) == 1:
            key = participants[0].get("key")

    name, phone = contact_map.get(key, (None, None)) if key else (None, None)
    # Prefer the participant snapshot frozen on the meeting over the school's CURRENT
    # contact for that role — contacts get replaced over time (a principal leaves), and
    # a past meeting's Outlook event must keep showing whoever actually took part. The
    # current card's phone is used only when it still belongs to the same person.
    snap = next((p for p in participants if p.get("key") == key), None) if key else None
    if snap and (snap.get("name") or "").strip():
        snap_name = snap["name"].strip()
        same_person = " ".join((name or "").split()) == " ".join(snap_name.split())
        phone = (snap.get("phone") or "").strip() or (phone if same_person else None)
        name = snap_name
    if name:
        base = f"{base} - {name} - {phone or ''}".rstrip(" -")

    service_label = MEETING_SERVICE_TYPE_LABELS.get(meeting_service_type)
    if service_label:
        return f"{service_label} - {base}"
    return base


class MeetingSubjectPreviewIn(BaseModel):
    participants: list[dict] | None = None
    primary_contact_key: str | None = None
    meeting_service_type: str | None = None


@router.post("/{school_id}/meeting-subject-preview")
def preview_meeting_subject(school_id: str, body: MeetingSubjectPreviewIn, user: Annotated[dict, Depends(get_current_user)]):
    """What the Outlook event subject will look like for this school + participant
    selection — used by the frontend's conflict-warning dialog so it shows the same
    text that will actually be sent to Outlook, not a stale hardcoded guess."""
    db = get_admin_client()
    _require_school_in_org(db, user, school_id)
    subject = _build_meeting_subject(db, school_id, body.participants, body.primary_contact_key, body.meeting_service_type)
    return {"subject": subject}


@router.get("/{school_id}/calls")
def list_school_calls(
    school_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    academic_year: str | None = None,
):
    """Calls (from Voicenter) matched to this school's contacts — same visibility as the
    rest of the school card (advisor assigned / restrict_access_to / manager+)."""
    from academic_years import get_academic_year_date_range
    from routers.calls_router import _pull_school_calls, collapse_school_calls, mark_school_unlinkable

    for attempt in range(2):
        try:
            db = get_admin_client()
            school_row = db.table("schools").select("id, restrict_access_to").eq("id", school_id).eq("org_id", user["org_id"]).execute()
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_school_calls attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_school_calls failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    if not school_row.data:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
    _ensure_can_view_school_card(db, user)
    if not _caller_has_school_access(db, user, school_row.data[0]):
        raise HTTPException(status_code=403, detail="אין הרשאה לצפות בבית ספר זה")

    start_date, end_date = get_academic_year_date_range(academic_year or DEFAULT_ACADEMIC_YEAR)
    date_from = f"{start_date.isoformat()}T00:00:00"
    date_to = f"{end_date.isoformat()}T23:59:59"

    try:
        school_calls = _pull_school_calls(user["org_id"], school_id, date_from, date_to)
        calls = mark_school_unlinkable(collapse_school_calls(school_calls), school_calls, user, school_id)
        calls = _hide_granted_call_content(db, user, school_row.data[0], calls)
    except HTTPException as exc:
        if exc.status_code == 400:
            # Calls integration not configured/enabled for this org — friendly empty state, not an error
            return {"calls": [], "calls_enabled": False}
        raise
    return {"calls": calls, "calls_enabled": True}


# ---------------------------------------------------------------------------
# Meeting "בפועל" activity — calls attributed to a specific meeting + manually
# logged offline work, feeding both display and (opt-in) auto-completion.
# ---------------------------------------------------------------------------

def _call_time_to_israel_hm(call_time_iso: str | None) -> str | None:
    """Voicenter's `date`/call_time field is a UTC ISO timestamp (e.g. "...T07:12:43Z").
    Naively slicing characters [11:16] grabs the raw UTC wall-clock time, not Israel local
    time — off by 2-3 hours depending on DST. Every other place that shows this same data
    (שיחות tab, ביצועים tab) converts via a JS `Date` object, which localizes correctly to
    the browser's Israel timezone; this does the equivalent conversion on the backend for
    values that get stored/compared as plain "HH:MM" (meeting.calls_start_time, and the
    time-bucket attribution fallback below)."""
    if not call_time_iso:
        return None
    from zoneinfo import ZoneInfo
    try:
        dt = datetime.fromisoformat(call_time_iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(ZoneInfo("Asia/Jerusalem")).strftime("%H:%M")
    except Exception:
        return call_time_iso[11:16] if len(call_time_iso) >= 16 else None


def _attribute_calls_to_meetings(calls: list[dict], meetings_for_day: list[dict], current: dict | None = None) -> dict:
    """Which of a school's same-day meetings each call belongs to. Among the meetings that aren't
    cancelled/postponed (all of them, if every one is):
    1) those where one of the call's sides is a performing advisor, if any (a cancelled one of
       theirs comes before another advisor's live meeting);
    2) role/stage match (מנהל/ת -> tichon, מנהל/ת חט"ב -> chativa) IF it uniquely matches one;
    3) time — the earliest meeting whose end_time >= the call's time, else the last one. When the
       hours can't decide (a meeting without hours, or both contain the call) a call already on
       one of them (`current`: call_id -> meeting_id) stays there: it must not wander because a
       colleague logged another meeting later (2026-11-23).
    Returns {call_id: meeting_id}."""
    if not meetings_for_day:
        return {}
    live = [m for m in meetings_for_day if m.get("status") != "postponed" and not is_cancelled_like(m.get("status"))]

    def _by_end(meetings):
        return sorted(meetings, key=lambda m: m.get("end_time") or "23:59")

    current = current or {}
    assignments: dict = {}
    for call in calls:
        people = {call.get("advisor_id"), call.get("counterpart_user_id"), *(call.get("handler_ids") or [])} - {None}

        def _theirs(meetings):
            return [m for m in meetings if people.intersection(meeting_overlaps.advisor_ids(m))]

        candidates = _by_end(_theirs(live) or _theirs(meetings_for_day) or live or meetings_for_day)
        role = call.get("contact_role")
        stage_signal = "tichon" if role == "מנהל/ת" else ("chativa" if role == "מנהל/ת חט\"ב" else None)
        target = None
        if stage_signal:
            matches = [m for m in candidates if m.get("stage_scope") in (stage_signal, "both")]
            if len(matches) == 1:
                target = matches[0]
        if target is None:
            hm = _call_time_to_israel_hm(call.get("start_time")) or ""
            in_time = [m for m in candidates if m.get("end_time") and m["end_time"] >= hm]
            target = in_time[0] if in_time else candidates[-1]
            prev = next((m for m in candidates if m["id"] == current.get(call["call_id"])), None)
            if prev and not (prev.get("end_time") and target.get("end_time")):
                target = prev
            elif prev and all((m.get("start_time") or "99") <= hm <= m["end_time"] for m in (prev, target)):
                target = prev
        assignments[call["call_id"]] = target["id"]
    return assignments


_CALL_LINK_COUNT_SELECT = (
    "call_id, meeting_id, source, call_time, duration_seconds, counterpart_phone, "
    "advisor_id, counterpart_user_id, own_key, direction"
)
_ATTRIBUTION_MEETING_SELECT = "id, stage_scope, start_time, end_time, status, advisor_ids, advisor_id"


def _links_as_calls(rows: list[dict]) -> list[dict]:
    from routers.calls_router import _phone_suffix
    return [call_conversations.link_as_call(r, _phone_suffix) for r in rows]


def _recompute_meeting_aggregates(db, meeting_id: str) -> None:
    """Recomputes calls_start_time/calls_duration_seconds from whatever meeting_call_links
    rows currently point at this meeting (both auto and manual) — no Voicenter call, cheap.
    A conversation logged on several lines is counted once (call_conversations)."""
    rows = db.table("meeting_call_links").select(_CALL_LINK_COUNT_SELECT).eq("meeting_id", meeting_id).execute().data or []
    if rows:
        earliest = min(rows, key=lambda r: r.get("call_time") or "")
        calls_start_time = _call_time_to_israel_hm(earliest.get("call_time"))
        calls_duration_seconds = sum(call_conversations.counted_seconds(_links_as_calls(rows)).values())
    else:
        calls_start_time = None
        calls_duration_seconds = 0
    activity_before = meeting_activity.fetch_tracked(db, meeting_id)
    updated = db.table("meetings").update({
        "calls_start_time": calls_start_time,
        "calls_duration_seconds": calls_duration_seconds,
        "calls_synced_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", meeting_id).execute().data or []
    # Logged only when the call times really changed (no-op recomputes are dropped).
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=(activity_before or {}).get("school_id"), org_id=None,
        actor_id=None, actor_type="system", source="calls_sync", action="updated",
        before=activity_before,
        after={"calls_start_time": calls_start_time, "calls_duration_seconds": calls_duration_seconds},
    )
    # Every change to a meeting's calls passes here, so offline work reported as one span is
    # re-split around them (offline_work_split). Non-fatal: the call totals are already saved.
    # The update returned the row, so a meeting without reported spans costs no extra request.
    try:
        if not updated or updated[0].get("offline_work_blocks"):
            _resplit_offline_work(db, meeting_id)
    except Exception as exc:
        logger.warning("offline work re-split failed for meeting %s (non-fatal): %s", meeting_id, exc)
    if rows and (not updated or updated[0].get("status") == "scheduled"):
        _complete_meetings_waiting_for_calls(db, meeting_id, rows)


def _complete_meetings_waiting_for_calls(db, meeting_id: str, links: list[dict]) -> None:
    """An advisor answered the end-of-meeting popup "רק השיחות שזוהו" before any call of theirs
    was linked (meeting_end_prompts.CALLS_PENDING): the first such call completes the meeting —
    whatever the org's auto-completion setting or the call's length, since the advisor already
    said the meeting was these calls. Non-fatal."""
    try:
        waiting = meeting_end_prompts.waiting_users(db, meeting_id, links)
        if not waiting:
            return
        m = (db.table("meetings").select("school_id, status, auto_complete_blocked")
             .eq("id", meeting_id).execute().data or [{}])[0]
        if m.get("status") == "scheduled" and not m.get("auto_complete_blocked"):
            _apply_meeting_patch(db, waiting[0]["org_id"], m["school_id"], meeting_id, {"status": "completed"},
                                 actor_type="system", source="auto_complete")
        for row in waiting:
            db.table("meeting_end_prompts").update({"answer": "calls_only"}).eq("id", row["id"]).execute()
    except Exception as exc:
        logger.warning("completing a meeting waiting for its calls failed (non-fatal) %s: %s", meeting_id, exc)


_OFFLINE_MEETING_SELECT = "id, school_id, meeting_date, offline_work_entries, offline_work_blocks"


def _offline_lock_key(meeting_id: str) -> str:
    return f"offline:{meeting_id}"


def _meeting_call_link_rows(db, meeting_id: str) -> list[dict]:
    return db.table("meeting_call_links").select(_CALL_LINK_COUNT_SELECT).eq("meeting_id", meeting_id).execute().data or []


def _offline_parts_by_block(entries: list[dict]) -> dict:
    out: dict = {}
    for e in entries or []:
        if e.get("block_id"):
            out.setdefault(e["block_id"], []).append([e.get("start_time"), e.get("end_time")])
    return out


def _write_offline_work(db, meeting: dict, blocks: list[dict], links: list[dict] | None = None) -> list[dict]:
    """Saves the meeting's blocks + the entries rebuilt from them. Call under the offline lock."""
    if links is None:
        links = _meeting_call_link_rows(db, meeting["id"])
    entries = offline_work_split.rebuild_entries(
        meeting.get("offline_work_entries"), blocks, links, meeting.get("meeting_date"))
    db.table("meetings").update({"offline_work_entries": entries, "offline_work_blocks": blocks or None}).eq("id", meeting["id"]).execute()
    return entries


def _resplit_offline_work(db, meeting_id: str) -> None:
    """Re-splits the meeting's reported offline spans around its current calls; writes and logs
    only when a part really changed. A meeting without blocks costs one small read (callers that
    already know it has none skip the call)."""
    rows = db.table("meetings").select("offline_work_blocks").eq("id", meeting_id).execute().data or []
    if not rows or not rows[0].get("offline_work_blocks"):
        return
    with booking_lock.booking_locks([_offline_lock_key(meeting_id)]):
        m_rows = db.table("meetings").select(_OFFLINE_MEETING_SELECT).eq("id", meeting_id).execute().data or []
        if not m_rows:
            return
        meeting = m_rows[0]
        blocks = meeting.get("offline_work_blocks") or []
        # Read under the lock: two syncs of one meeting at once must not split by a stale list.
        links = _meeting_call_link_rows(db, meeting_id)
        before = meeting.get("offline_work_entries") or []
        after = offline_work_split.rebuild_entries(before, blocks, links, meeting.get("meeting_date"))
        if after == before:
            return
        db.table("meetings").update({"offline_work_entries": after}).eq("id", meeting_id).execute()
    before_parts, after_parts = _offline_parts_by_block(before), _offline_parts_by_block(after)
    for block in blocks:
        old, new = before_parts.get(block["id"], []), after_parts.get(block["id"], [])
        if old == new:
            continue
        meeting_activity.log_meeting_activity(
            db, meeting_id=meeting_id, school_id=meeting.get("school_id"), org_id=None,
            actor_id=None, actor_type="system", source="calls_sync", action="offline_split",
            meta={"entry": _offline_meta(block), "before_parts": old, "parts": new},
        )


def _offline_meta(entry: dict | None) -> dict:
    entry = entry or {}
    return {"start_time": entry.get("start_time"), "end_time": entry.get("end_time"), "notes": entry.get("notes"),
            "kind": entry.get("kind")}


def _recompute_meeting_call_activity(db, org_id: str, school_id: str, meeting_date: str, calls_for_school: list[dict]) -> list[str]:
    """Attributes calls_for_school (already filtered to this school for this date, from
    _pull_org_calls) to the day's meetings for this school, upserts meeting_call_links
    (never overwriting source='manual' rows), and refreshes each meeting's cached aggregate
    columns. Returns the affected meeting ids (all of that day's meetings for this school,
    even ones with zero calls — marks them as synced)."""
    meetings_for_day = (
        db.table("meetings").select(_ATTRIBUTION_MEETING_SELECT)
        .eq("school_id", school_id).eq("meeting_date", meeting_date).execute()
    ).data or []
    if not meetings_for_day:
        return []

    call_ids = [c["call_id"] for c in calls_for_school]
    day_links = (
        db.table("meeting_call_links").select(_CALL_LINK_COUNT_SELECT)
        .in_("meeting_id", [m["id"] for m in meetings_for_day]).execute()
    ).data or []
    existing = []
    if call_ids:
        existing = (
            db.table("meeting_call_links").select("call_id, source, meeting_id")
            .eq("org_id", org_id).in_("call_id", call_ids).execute()
        ).data or []
    manual_call_ids = {r["call_id"] for r in existing if r.get("source") == "manual"}
    current = {r["call_id"]: r["meeting_id"] for r in day_links}

    attributable = [
        c for c in calls_for_school
        if c["call_id"] not in manual_call_ids and not c.get("pending_school_resolution")
    ]
    # The other side's record of a conversation already on one of these meetings isn't added.
    # (Known from this pull as well: a link saved before side keys were recorded has none.)
    linked_calls = _links_as_calls(day_links) + [c for c in calls_for_school if c["call_id"] in current]
    attributable = [c for c in attributable if c["call_id"] in current or not call_conversations.find_mirror(c, linked_calls)]
    attributable, _ = call_conversations.collapse_mirrors(attributable, preferred_ids=set(current))
    # A call of someone who performs none of the day's meetings waits for their answer
    # (meeting_call_questions) instead of joining another advisor's meeting.
    regular, legacy, legacy_meetings, questions, kept = meeting_call_questions.split_calls(
        attributable, meetings_for_day, current)
    assignments = _attribute_calls_to_meetings(regular, meetings_for_day, current)
    assignments.update(_attribute_calls_to_meetings(legacy, legacy_meetings, current))
    assignments.update(kept)
    try:
        # Nothing to ask and no call that could close a question: no extra query (most syncs).
        if questions or regular or legacy or kept:
            meeting_call_questions.sync_questions(
                db, org_id, school_id, meeting_date, {c["call_id"]: c for c in attributable}, questions,
                {c["call_id"] for c in regular + legacy} | set(kept),
                meeting_call_questions.existing_for_day(db, school_id, meeting_date), meetings_for_day)
    except Exception as exc:
        logger.warning("meeting call questions sync failed (non-fatal) school=%s day=%s: %s", school_id, meeting_date, exc)

    rows = []
    for c in attributable:
        meeting_id = assignments.get(c["call_id"])
        if not meeting_id:
            continue
        rows.append({
            "org_id": org_id,
            "meeting_id": meeting_id,
            "school_id": school_id,
            "call_id": c["call_id"],
            "call_time": c.get("start_time"),
            "duration_seconds": c.get("duration_seconds") or 0,
            "contact_name": c.get("contact_name"),
            "contact_role": c.get("contact_role"),
            "counterpart_phone": c.get("counterpart_phone"),
            "advisor_id": c.get("advisor_id"),
            "counterpart_user_id": c.get("counterpart_user_id"),
            "own_key": c.get("own_key"),
            "direction": c.get("direction"),
            "source": "auto",
        })
    if rows:
        db.table("meeting_call_links").upsert(rows, on_conflict="org_id,call_id").execute()

    meeting_ids = [m["id"] for m in meetings_for_day]
    # A call is in one meeting only: one linked to another card too (e.g. a district and a
    # school) moves here, and the meeting it left must drop it from its totals as well.
    moved_ids = {r["call_id"] for r in rows}
    left_meetings = {
        r["meeting_id"] for r in existing
        if r["call_id"] in moved_ids and r.get("meeting_id") and r["meeting_id"] not in meeting_ids
    }
    for mid in [*meeting_ids, *sorted(left_meetings)]:
        _recompute_meeting_aggregates(db, mid)
    return meeting_ids


def _rehome_call_links(db, meeting_id: str, school_id: str, meeting_date) -> list[str]:
    """Before a meeting is deleted: its calls move to the school's other live meeting(s) of that
    day — the delete cascades to its links, and for a past day nothing would re-attribute them.
    Returns the meetings that received calls (their totals are refreshed by the caller)."""
    if not meeting_date:
        return []
    day = str(meeting_date)[:10]
    others = [
        m for m in (
            db.table("meetings").select(_ATTRIBUTION_MEETING_SELECT)
            .eq("school_id", school_id).eq("meeting_date", day).neq("id", meeting_id).execute()
        ).data or [] if m.get("status") in meeting_overlaps.LIVE_STATUSES
    ]
    if not others:
        return []
    from routers.calls_router import _call_date_il
    links = [
        {**r, "start_time": r.get("call_time")}
        for r in db.table("meeting_call_links").select("*").eq("meeting_id", meeting_id).execute().data or []
        if _call_date_il(r.get("call_time")) == day
    ]
    # Same rule as a new call: one of nobody's meetings among `others` becomes a question to the
    # person on it, never a link to another advisor's meeting.
    regular, legacy, legacy_meetings, questions, _kept = meeting_call_questions.split_calls(links, others)
    assignments = _attribute_calls_to_meetings(regular, others)
    assignments.update(_attribute_calls_to_meetings(legacy, legacy_meetings))
    if questions and links:
        try:
            meeting_call_questions.sync_questions(
                db, links[0]["org_id"], school_id, day, {c["call_id"]: c for c in links}, questions,
                {c["call_id"] for c in regular + legacy},
                meeting_call_questions.existing_for_day(db, school_id, day), others)
        except Exception as exc:
            logger.warning("meeting call questions on rehome failed (non-fatal) school=%s day=%s: %s", school_id, day, exc)
    for call_id, target_id in assignments.items():
        db.table("meeting_call_links").update({"meeting_id": target_id, "source": "auto"}) \
            .eq("meeting_id", meeting_id).eq("call_id", call_id).execute()
    return list(set(assignments.values()))


_AUTO_COMPLETE_MIN_SECONDS = 300


def _sum_offline_seconds(entries: list[dict] | None) -> int:
    total = 0
    for e in (entries or []):
        st, et = e.get("start_time"), e.get("end_time")
        if not st or not et:
            continue
        try:
            sh, sm = (int(x) for x in st.split(":")[:2])
            eh, em = (int(x) for x in et.split(":")[:2])
            total += max(0, (eh * 60 + em) - (sh * 60 + sm)) * 60
        except Exception:
            continue
    return total


def _maybe_auto_complete_meeting(db, org_id: str, meeting_id: str) -> None:
    """Auto-flips a meeting to 'completed' when: the org's automation toggle is on, the
    meeting is still 'scheduled', its scheduled start_time has already passed, and its total
    invested time (calls + offline work) reaches 5 minutes. Never touches cancelled/postponed
    meetings, never reverses a completion that already happened, and never re-closes a
    meeting a user deliberately moved back to 'scheduled' (auto_complete_blocked)."""
    try:
        org_res = db.table("organizations").select("auto_complete_meetings_from_activity_enabled").eq("id", org_id).execute()
        org = org_res.data[0] if org_res.data else None
        if not org or not org.get("auto_complete_meetings_from_activity_enabled"):
            return
        m_res = db.table("meetings").select(
            "id, school_id, status, meeting_date, start_time, calls_duration_seconds, offline_work_entries, auto_complete_blocked"
        ).eq("id", meeting_id).execute()
        m = m_res.data[0] if m_res.data else None
        if not m or m.get("status") != "scheduled" or not m.get("meeting_date") or not m.get("start_time"):
            return
        if m.get("auto_complete_blocked"):
            return
        from zoneinfo import ZoneInfo
        now_il = datetime.now(ZoneInfo("Asia/Jerusalem"))
        try:
            meeting_start = datetime.fromisoformat(f"{m['meeting_date']}T{m['start_time']}:00").replace(tzinfo=ZoneInfo("Asia/Jerusalem"))
        except ValueError:
            return
        if now_il < meeting_start:
            return
        total = (m.get("calls_duration_seconds") or 0) + _sum_offline_seconds(m.get("offline_work_entries"))
        if total < _AUTO_COMPLETE_MIN_SECONDS:
            return
        _apply_meeting_patch(db, org_id, m["school_id"], meeting_id, {"status": "completed"},
                             actor_type="system", source="auto_complete")
    except Exception as exc:
        logger.warning("_maybe_auto_complete_meeting failed (non-fatal) for meeting %s: %s", meeting_id, exc)


def _apply_auto_complete_block(db, school_id: str, meeting_id: str, data: dict, status_is_deliberate: bool = True) -> None:
    """Adjusts a user's meeting edit in place: moving a meeting from 'completed' back to
    'scheduled' blocks auto-completion from re-closing it; moving it to another date makes it
    a new occurrence, which clears the block. A PUT that sends status without status_changed
    comes from a browser tab loaded before this rule existed (those send the row's possibly
    stale status on every save), so 'completed' -> 'scheduled' from it is dropped rather than
    reopening and permanently blocking the meeting. Non-fatal — on a failed read the edit
    itself still goes through."""
    if "status" not in data and "meeting_date" not in data:
        return
    try:
        rows = db.table("meetings").select("status, meeting_date") \
            .eq("id", meeting_id).eq("school_id", school_id).execute().data
    except Exception as exc:
        logger.warning("auto-complete block check failed (non-fatal) for meeting %s: %s", meeting_id, exc)
        return
    if not rows:
        return
    reverted = rows[0].get("status") == "completed" and data.get("status") == "scheduled"
    if reverted and not status_is_deliberate:
        del data["status"]
        reverted = False
    if data.get("meeting_date") and data["meeting_date"] != rows[0].get("meeting_date"):
        data["auto_complete_blocked"] = False
    elif reverted:
        data["auto_complete_blocked"] = True


def _attribute_new_calls_to_meetings(db, org_id: str, calls: list[dict]) -> set[str]:
    """Called by the process-new-calls scan with the calls it hasn't handled yet: attributes
    them to their school's same-day meetings and runs the auto-completion check, so a call is
    reflected within one scan with no extra provider request. _recompute_meeting_call_activity
    re-aggregates from every stored link, so passing only the new calls is enough. Returns the
    call ids whose attribution failed, for the scan to retry on its next run."""
    from routers.calls_router import _israel_naive

    groups: dict = {}
    for c in calls:
        date_str = _israel_naive(c.get("start_time"))[:10]
        if not date_str:
            continue
        school_ids = {c.get("school_id"), *(c.get("linked_school_ids") or [])}
        school_ids -= {None, *(c.get("excluded_school_ids") or [])}
        for school_id in school_ids:
            groups.setdefault((school_id, date_str), []).append(c)

    failed: set[str] = set()
    for (school_id, date_str), group in groups.items():
        try:
            db = get_admin_client()
            affected = _recompute_meeting_call_activity(db, org_id, school_id, date_str, group)
        except Exception as exc:
            logger.warning("new-call attribution failed org=%s school=%s date=%s: %s", org_id, school_id, date_str, exc)
            failed.update(c["call_id"] for c in group)
            continue
        for mid in affected:
            _maybe_auto_complete_meeting(db, org_id, mid)
    return failed


def _sweep_auto_complete_meetings(db, org_id: str) -> None:
    """DB-only pass over today's + yesterday's 'scheduled' meetings that already reached the
    5-minute threshold, for those no new call will trigger — e.g. the threshold was reached
    before the scheduled start time, which has only now passed. Fully non-fatal."""
    from zoneinfo import ZoneInfo

    today_il = datetime.now(ZoneInfo("Asia/Jerusalem")).date()
    dates = [today_il.isoformat(), (today_il - timedelta(days=1)).isoformat()]
    try:
        db = get_admin_client()
        org_rows = db.table("organizations").select("auto_complete_meetings_from_activity_enabled").eq("id", org_id).execute().data
        if not org_rows or not org_rows[0].get("auto_complete_meetings_from_activity_enabled"):
            return
        rows = (
            db.table("meetings").select("id, calls_duration_seconds, offline_work_entries, schools!inner(org_id)")
            .eq("status", "scheduled").eq("auto_complete_blocked", False)
            .in_("meeting_date", dates).eq("schools.org_id", org_id).execute()
        ).data or []
    except Exception as exc:
        logger.warning("auto-complete sweep failed (non-fatal) org=%s: %s", org_id, exc)
        return
    for m in rows:
        total = (m.get("calls_duration_seconds") or 0) + _sum_offline_seconds(m.get("offline_work_entries"))
        if total >= _AUTO_COMPLETE_MIN_SECONDS:
            _maybe_auto_complete_meeting(db, org_id, m["id"])


_CONTACT_PHONE_FIELDS = ("school_phone", "principal_phone", "principal_chativa_phone", "secretary_phone",
                         "secretary_chativa_phone", "finance_contact_phone", "finance_contact_chativa_phone")
# What decides whether a חט"ב row is on the card (calls_router._visible_contact_rows).
_CONTACT_VISIBILITY_FIELDS = ("stage", "principal_same_person", "secretary_same_person", "finance_same_person")
_CONTACT_PHONES_SELECT = ", ".join(_CONTACT_PHONE_FIELDS + _CONTACT_VISIBILITY_FIELDS) + ", extra_contacts"


def _school_phone_suffixes(school_row: dict | None) -> set:
    """Normalized set of every phone number that resolves calls to this school (the same
    fields calls_router._build_contact_map reads) — used to detect a contact-phone change."""
    from routers.calls_router import _phone_suffix, _visible_contact_rows
    if not school_row:
        return set()
    phones = [school_row.get("school_phone")] + [school_row.get(p) for _n, p, _r in _visible_contact_rows(school_row)]
    phones += [ec.get("phone") for ec in (school_row.get("extra_contacts") or []) if isinstance(ec, dict)]
    return {s for s in (_phone_suffix(p) for p in phones) if s}


def _meeting_day_came(meeting_date) -> bool:
    """The meeting's day is today or earlier (Israel) — its calls can already exist."""
    from zoneinfo import ZoneInfo
    return bool(meeting_date) and str(meeting_date)[:10] <= datetime.now(ZoneInfo("Asia/Jerusalem")).date().isoformat()


def _calls_of_school(calls: list[dict], school_id: str) -> list[dict]:
    """The calls of an org-wide pull that belong to one school (contact match or manual link,
    minus manual exclusions) — the same filter as _pull_school_calls."""
    return [
        c for c in calls
        if school_id not in (c.get("excluded_school_ids") or [])
        and (c.get("school_id") == school_id or school_id in (c.get("linked_school_ids") or []))
    ]


def _sync_school_days_calls(org_id: str, pairs) -> int:
    """Attributes the calls of each (school_id, date) day to that school's meetings of the day
    and runs the opt-in auto-completion check — what opening the row's 'בפועל' panel does, for
    days no scan will look at again (the scan only sees new calls, the cron only today and
    yesterday). Future dates are skipped. EXM is asked per school (by its numbers); any other
    provider is pulled once per date for all its schools. Sequential, fully non-fatal.
    Returns the number of school-days synced."""
    from zoneinfo import ZoneInfo
    from routers.calls_router import _get_integration_config, _pull_org_calls, _pull_school_calls

    today = datetime.now(ZoneInfo("Asia/Jerusalem")).date().isoformat()
    by_date: dict = {}
    for school_id, day in pairs:
        day = str(day)[:10] if day else None
        if school_id and day and day <= today:
            by_date.setdefault(day, set()).add(school_id)
    if not by_date:
        return 0
    try:
        cfg = _get_integration_config(org_id)
    except Exception as exc:
        logger.warning("day call sync: integration lookup failed org=%s: %s", org_id, exc)
        return 0
    if not cfg or not cfg.get("enabled"):
        return 0
    org_wide = cfg.get("provider") != "exm"

    synced = 0
    for day in sorted(by_date):
        day_from, day_to = f"{day}T00:00:00", f"{day}T23:59:59"
        day_calls = None
        if org_wide:
            try:
                day_calls = _pull_org_calls(org_id, day_from, day_to)["calls"]
            except Exception as exc:
                logger.warning("day call sync: pull failed org=%s date=%s: %s", org_id, day, getattr(exc, "detail", exc))
                for school_id in by_date[day]:
                    _queue_day_sync_retry(org_id, school_id, day, exc)
                continue
        for school_id in sorted(by_date[day]):
            try:
                if day_calls is None:
                    calls_for_school = _pull_school_calls(org_id, school_id, day_from, day_to)
                else:
                    calls_for_school = _calls_of_school(day_calls, school_id)
                db = get_admin_client()
                affected = _recompute_meeting_call_activity(db, org_id, school_id, day, calls_for_school)
            except Exception as exc:
                logger.warning("day call sync: failed school=%s date=%s: %s", school_id, day, getattr(exc, "detail", exc))
                _queue_day_sync_retry(org_id, school_id, day, exc)
                continue
            for mid in affected:
                _maybe_auto_complete_meeting(db, org_id, mid)
            synced += 1
    return synced


# A failed day sync (e.g. the provider answered 429) is retried by the calls scan
# (process-new-calls, every 5 min) after these delays, then given up. Before this queue a
# failure was only logged, and a meeting logged for a past day never got its calls
# (districts, 2026-11-30/12-01).
_DAY_SYNC_RETRY_DELAYS_MINUTES = (5, 10, 20, 40, 80, 160)
_DAY_SYNC_RETRIES_PER_SCAN = 5


def _queue_day_sync_retry(org_id: str, school_id: str, day: str, error) -> None:
    """Records (or re-schedules) a failed (school, day) sync; drops it after the last retry."""
    try:
        db = get_admin_client()
        rows = (
            db.table("calls_day_sync_retry").select("id, attempts")
            .eq("org_id", org_id).eq("school_id", school_id).eq("day", day).limit(1).execute()
        ).data or []
        attempts = rows[0]["attempts"] if rows else 0
        if attempts >= len(_DAY_SYNC_RETRY_DELAYS_MINUTES):
            logger.error("day call sync: giving up school=%s date=%s after %d retries: %s",
                         school_id, day, attempts, getattr(error, "detail", error))
            db.table("calls_day_sync_retry").delete().eq("id", rows[0]["id"]).execute()
            return
        next_try = datetime.now(timezone.utc) + timedelta(minutes=_DAY_SYNC_RETRY_DELAYS_MINUTES[attempts])
        db.table("calls_day_sync_retry").upsert({
            "org_id": org_id, "school_id": school_id, "day": day, "attempts": attempts + 1,
            "next_try_at": next_try.isoformat(), "last_error": str(getattr(error, "detail", error))[:500],
        }, on_conflict="org_id,school_id,day").execute()
    except Exception as exc:
        logger.warning("day call sync: queueing a retry failed school=%s date=%s: %s", school_id, day, exc)


def _clear_day_sync_retry(db, org_id: str, school_id: str, day: str) -> None:
    try:
        db.table("calls_day_sync_retry").delete() \
            .eq("org_id", org_id).eq("school_id", school_id).eq("day", day).execute()
    except Exception as exc:
        logger.warning("day call sync: clearing a retry failed school=%s date=%s: %s", school_id, day, exc)


def retry_failed_day_syncs(org_id: str) -> int:
    """Called by the calls scan: re-runs the org's due failed day syncs, a few per scan.
    Returns how many were attempted. Non-fatal."""
    try:
        db = get_admin_client()
        due = (
            db.table("calls_day_sync_retry").select("school_id, day")
            .eq("org_id", org_id).lte("next_try_at", datetime.now(timezone.utc).isoformat())
            .order("next_try_at").limit(_DAY_SYNC_RETRIES_PER_SCAN).execute()
        ).data or []
    except Exception as exc:
        logger.warning("day call sync: loading retries failed org=%s: %s", org_id, exc)
        return 0
    for r in due:
        # Synced (or a day no longer needing it) → done; a new failure re-queued itself.
        if _sync_school_days_calls(org_id, [(r["school_id"], r["day"])]) == 1:
            _clear_day_sync_retry(get_admin_client(), org_id, r["school_id"], r["day"])
    return len(due)


def _detach_other_day_links(db, meeting_id: str, school_id: str, meeting_date) -> list[tuple]:
    """A meeting moved to another date or school keeps no automatic call link of its old day
    (those calls would still count for it). Manual links stay — someone chose them. Returns the
    (school_id, date) days the detached calls came from, so they can be attributed there again."""
    from routers.calls_router import _call_date_il

    day = str(meeting_date)[:10] if meeting_date else None
    rows = db.table("meeting_call_links").select("id, school_id, call_time, source").eq("meeting_id", meeting_id).execute().data or []
    stale = [
        r for r in rows
        if r.get("source") != "manual"
        and ((r.get("school_id") or school_id) != school_id or _call_date_il(r.get("call_time")) != day)
    ]
    if not stale:
        return []
    db.table("meeting_call_links").delete().in_("id", [r["id"] for r in stale]).execute()
    return list({
        (r.get("school_id") or school_id, _call_date_il(r.get("call_time")))
        for r in stale if _call_date_il(r.get("call_time"))
    })


def _resync_meeting_calls_after_move(org_id: str, meeting_id: str) -> None:
    """Background job after a meeting got a date, a new date/hours or a new school: drops the
    calls of its old day and attributes the calls of its (past) day to it — so a meeting logged
    for a date that already passed gets its calls with nobody opening its row. Reads the
    meeting's date/school as they are NOW: two quick edits queue two jobs, and the first must
    not detach what belongs to the second's date. Non-fatal."""
    try:
        db = get_admin_client()
        rows = db.table("meetings").select("school_id, meeting_date").eq("id", meeting_id).execute().data
        if not rows or not rows[0].get("meeting_date"):
            return
        school_id, meeting_date = rows[0]["school_id"], str(rows[0]["meeting_date"])[:10]
        pairs = _detach_other_day_links(db, meeting_id, school_id, meeting_date)
        if pairs:
            _recompute_meeting_aggregates(db, meeting_id)
    except Exception as exc:
        logger.warning("meeting move call resync: failed meeting=%s: %s", meeting_id, exc)
        return
    _sync_school_days_calls(org_id, [*pairs, (school_id, meeting_date)])


def _resync_school_meetings_after_contact_change(org_id: str, school_id: str) -> int:
    """Background job run after a school's contact phones change: re-attributes calls to the
    school's meetings of the current academic year (up to today), exactly as if the number had
    been known at call time — then runs the same opt-in auto-completion check. Without this a
    number added retroactively never reaches older meetings. Manual links are never
    overwritten (_recompute_meeting_call_activity). Returns the number of meeting dates re-synced."""
    from zoneinfo import ZoneInfo

    today_il = datetime.now(ZoneInfo("Asia/Jerusalem")).date().isoformat()
    year_start, _ = get_academic_year_date_range(DEFAULT_ACADEMIC_YEAR)
    try:
        db = get_admin_client()
        rows = (
            db.table("meetings").select("meeting_date")
            .eq("school_id", school_id).gte("meeting_date", year_start.isoformat()).lte("meeting_date", today_il)
            .execute()
        ).data or []
    except Exception as exc:
        logger.warning("contact-change meeting resync: failed to load meetings school=%s: %s", school_id, exc)
        return 0

    synced = _sync_school_days_calls(org_id, {(school_id, r["meeting_date"]) for r in rows if r.get("meeting_date")})
    logger.info("contact-change meeting resync: school=%s re-synced %d meeting date(s)", school_id, synced)
    return synced


def _require_school_access_for_meeting_activity(db, user: dict, school_id: str) -> dict:
    school_row = db.table("schools").select("id, restrict_access_to, client_type").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_row.data:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
    if not _caller_has_school_access(db, user, school_row.data[0]):
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")
    return school_row.data[0]


@router.get("/{school_id}/users-with-access")
def list_users_with_access(school_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """All users (any role) who currently have access to this school — owners/managers
    (implicit org-wide access) plus advisors covered by restrict_access_to / advisor_schools.
    Used to populate the offline-work user multi-select in MeetingActualDetail."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            school = _require_school_access_for_meeting_activity(db, user, school_id)

            profiles = db.table("profiles").select("id, full_name, role").eq("org_id", user["org_id"]).execute().data or []
            adv_rows = db.table("advisor_schools").select("advisor_id").eq("school_id", school_id).execute().data or []
            explicit_ids = {r["advisor_id"] for r in adv_rows}
            rat = school.get("restrict_access_to")

            result = []
            for p in profiles:
                if p["role"] in ("owner", "manager") or rat is None or p["id"] in (rat or []) or p["id"] in explicit_ids:
                    result.append({"id": p["id"], "full_name": p["full_name"], "role": p["role"]})
            return result
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_users_with_access attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("list_users_with_access failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.get("/{school_id}/meetings/{meeting_id}/actual-detail")
def get_meeting_actual_detail(school_id: str, meeting_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Powers the meeting row's expanded 'בפועל' panel: calls attributed to this meeting +
    manually logged offline-work entries.

    For today's/yesterday's meetings, ALWAYS re-syncs from the calls provider before returning
    — same "pull fresh on open" behavior as the שיחות and ביצועים tabs, so a call placed
    minutes ago shows up immediately instead of waiting for the next process-new-calls scan.
    Older meetings only bootstrap once (first-ever open) since their calls are long settled
    and re-pulling them on every view would be pure waste. Also runs the opt-in auto-completion
    check and returns the row's refreshed columns (meeting_patch) so the row updates at once."""
    from zoneinfo import ZoneInfo

    db = get_admin_client()
    detail_school = _require_school_access_for_meeting_activity(db, user, school_id)

    m_res = db.table("meetings").select("*").eq("id", meeting_id).eq("school_id", school_id).execute()
    if not m_res.data:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    meeting = m_res.data[0]

    today_il_date = datetime.now(ZoneInfo("Asia/Jerusalem")).date()
    today_il = today_il_date.isoformat()
    yesterday_il = (today_il_date - timedelta(days=1)).isoformat()
    meeting_date = meeting.get("meeting_date")
    is_recent = meeting_date in (today_il, yesterday_il)
    should_sync = meeting_date and meeting_date <= today_il and (is_recent or not meeting.get("calls_synced_at"))
    affected = [meeting_id]
    if should_sync:
        try:
            from routers.calls_router import _pull_school_calls
            d = meeting["meeting_date"]
            calls_for_school = _pull_school_calls(user["org_id"], school_id, f"{d}T00:00:00", f"{d}T23:59:59")
            affected = _recompute_meeting_call_activity(db, user["org_id"], school_id, d, calls_for_school)
        except Exception as exc:
            logger.warning("actual-detail on-demand recompute failed (non-fatal) for meeting %s: %s", meeting_id, exc)
    for mid in affected:
        _maybe_auto_complete_meeting(db, user["org_id"], mid)
    try:
        refreshed = db.table("meetings").select("*").eq("id", meeting_id).execute()
        if refreshed.data:
            meeting = refreshed.data[0]
    except Exception as exc:
        logger.warning("actual-detail refresh failed (non-fatal) for meeting %s: %s", meeting_id, exc)

    link_rows = db.table("meeting_call_links").select("*").eq("meeting_id", meeting_id).order("call_time").execute().data or []
    link_rows, _ = call_conversations.collapse_mirrors(_links_as_calls(link_rows))
    counted = call_conversations.counted_seconds(link_rows)

    # AI summary/transcript-availability are always looked up fresh here (never cached on
    # meeting_call_links) so late-arriving transcripts show up the moment a user opens the row.
    ai_by_call_id: dict = {}
    call_ids = [r["call_id"] for r in link_rows]
    if call_ids:
        try:
            ai_rows = (
                db.table("voicenter_call_ai").select("call_id, summary, transcript_path")
                .eq("org_id", user["org_id"]).in_("call_id", call_ids).execute()
            ).data or []
            ai_by_call_id = {r["call_id"]: r for r in ai_rows}
        except Exception as exc:
            logger.warning("actual-detail AI enrichment failed (non-fatal): %s", exc)

    offline_entries = meeting.get("offline_work_entries") or []
    # The reported spans the entries were split from (offline_work_split); a span fully covered
    # by calls has no entry and is shown from here.
    offline_blocks = meeting.get("offline_work_blocks") or []

    # Non-fatal enrichment: resolve advisor_id (calls) and user_ids/created_by (offline entries)
    # to display names in one batched profiles query.
    names_by_id: dict = {}
    try:
        needed_ids = {r["advisor_id"] for r in link_rows if r.get("advisor_id")}
        for e in offline_entries + offline_blocks:
            for uid in (e.get("user_ids") or ([e["created_by"]] if e.get("created_by") else [])):
                needed_ids.add(uid)
        if needed_ids:
            p_rows = db.table("profiles").select("id, full_name").in_("id", list(needed_ids)).execute().data or []
            names_by_id = {p["id"]: p["full_name"] for p in p_rows}
    except Exception as exc:
        logger.warning("actual-detail user-name enrichment failed (non-fatal): %s", exc)

    calls_out = []
    for r in link_rows:
        ai = ai_by_call_id.get(r["call_id"])
        calls_out.append({
            "call_id": r["call_id"],
            "call_time": r["call_time"],
            "duration_seconds": r["duration_seconds"],
            "counted_seconds": counted[r["call_id"]],
            "contact_name": r["contact_name"],
            "contact_role": r["contact_role"],
            "counterpart_phone": r.get("counterpart_phone"),
            "notes": r.get("notes"),
            "source": r["source"],
            "advisor_id": r.get("advisor_id"),
            "advisor_name": names_by_id.get(r.get("advisor_id")),
            "ai_summary": ai["summary"] if ai else None,
            "ai_transcript_available": bool(ai and ai.get("transcript_path")),
        })

    for e in offline_entries + offline_blocks:
        user_ids = e.get("user_ids") or ([e["created_by"]] if e.get("created_by") else [])
        e["users"] = [{"id": uid, "full_name": names_by_id.get(uid)} for uid in user_ids]

    # Calls of people who don't perform the meeting (meeting_call_questions): waiting for an
    # answer / answered "no" are listed apart (not counted); one attached by an answer can be
    # taken out again. Non-fatal.
    other_users_calls = []
    can_answer_others = False
    if meeting.get("meeting_date"):
        try:
            q_rows = (db.table(meeting_call_questions.TABLE).select("*")
                      .eq("school_id", school_id).eq("meeting_date", meeting["meeting_date"]).execute().data or [])
            linked_q = {r["call_id"]: r["id"] for r in q_rows
                        if r.get("status") == "linked" and r.get("linked_meeting_id") == meeting_id}
            for c in calls_out:
                c["question_id"] = linked_q.get(c["call_id"])
            other_users_calls = meeting_call_questions.describe(db, [
                r for r in q_rows if r.get("status") in ("pending", "not_related")
                and meeting_id in (r.get("candidate_meeting_ids") or [])])
            can_answer_others = (user["id"] in meeting_overlaps.advisor_ids(meeting)
                                 or _manages_others_meetings(db, user))
            for q in other_users_calls:
                q["can_answer"] = can_answer_others or user["id"] in q["asked_user_ids"]
        except Exception as exc:
            logger.warning("actual-detail call questions failed (non-fatal) for meeting %s: %s", meeting_id, exc)

    other_meetings_same_day = []
    if meeting.get("meeting_date"):
        other_meetings_same_day = (
            db.table("meetings").select("id, start_time, end_time, stage_scope")
            .eq("school_id", school_id).eq("meeting_date", meeting["meeting_date"])
            .neq("id", meeting_id).execute()
        ).data or []

    offline_seconds = _sum_offline_seconds(offline_entries)
    calls_seconds = meeting.get("calls_duration_seconds") or 0

    return {
        "calls_start_time": meeting.get("calls_start_time"),
        "calls_duration_seconds": calls_seconds,
        "offline_duration_seconds": offline_seconds,
        "total_seconds": calls_seconds + offline_seconds,
        "calls": _hide_granted_call_content(db, user, detail_school, calls_out),
        "offline_entries": offline_entries,
        "offline_blocks": offline_blocks,
        "other_meetings_same_day": other_meetings_same_day,
        "other_users_calls": other_users_calls,
        "can_detach_answered_calls": can_answer_others,
        "meeting_patch": {
            "status": meeting.get("status"),
            "calls_start_time": meeting.get("calls_start_time"),
            "calls_duration_seconds": calls_seconds,
            "calls_synced_at": meeting.get("calls_synced_at"),
            "offline_work_entries": offline_entries,
            "offline_work_blocks": offline_blocks,
        },
    }


class CallLinkNotesIn(BaseModel):
    notes: str | None = None


@router.patch("/meetings/{meeting_id}/call-links/{call_id}/notes")
def update_call_link_notes(meeting_id: str, call_id: str, body: CallLinkNotesIn, user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    link_res = db.table("meeting_call_links").select("id, school_id").eq("meeting_id", meeting_id).eq("call_id", call_id).eq("org_id", user["org_id"]).execute()
    if not link_res.data:
        raise HTTPException(status_code=404, detail="שיחה לא נמצאה עבור פגישה זו")
    link = link_res.data[0]
    _require_school_access_for_meeting_activity(db, user, link["school_id"])
    db.table("meeting_call_links").update({"notes": body.notes}).eq("id", link["id"]).execute()
    return {"ok": True}


class ReassignCallIn(BaseModel):
    target_meeting_id: str


@router.patch("/meetings/{meeting_id}/call-links/{call_id}/reassign")
def reassign_call_link(meeting_id: str, call_id: str, body: ReassignCallIn, user: Annotated[dict, Depends(get_current_user)]):
    """Moves a call from one meeting to another — must be the same school, same day. Marks
    the link source='manual' so future recomputes never move it back automatically. Updates
    both meetings' cached aggregates immediately and re-checks auto-completion for the
    DESTINATION only — never un-completes the source meeting."""
    db = get_admin_client()
    link_res = db.table("meeting_call_links").select("*").eq("meeting_id", meeting_id).eq("call_id", call_id).eq("org_id", user["org_id"]).execute()
    if not link_res.data:
        raise HTTPException(status_code=404, detail="שיחה לא נמצאה עבור פגישה זו")
    link = link_res.data[0]
    _require_school_access_for_meeting_activity(db, user, link["school_id"])

    source_res = db.table("meetings").select("id, school_id, meeting_date").eq("id", meeting_id).execute()
    target_res = db.table("meetings").select("id, school_id, meeting_date").eq("id", body.target_meeting_id).execute()
    if not source_res.data or not target_res.data:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    sm, tm = source_res.data[0], target_res.data[0]
    if sm["school_id"] != tm["school_id"] or sm["meeting_date"] != tm["meeting_date"]:
        raise HTTPException(status_code=400, detail="ניתן להעביר שיחה רק לפגישה אחרת של אותו בית ספר באותו יום")

    db.table("meeting_call_links").update({
        "meeting_id": body.target_meeting_id,
        "source": "manual",
        "linked_by": user["id"],
        "linked_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", link["id"]).execute()

    # A call attached by an answer ("is it related?") follows the move, so taking it out later
    # still finds it.
    try:
        db.table(meeting_call_questions.TABLE).update({"linked_meeting_id": body.target_meeting_id})             .eq("org_id", user["org_id"]).eq("call_id", call_id).eq("status", "linked").execute()
    except Exception as exc:
        logger.warning("call question follow-up of a reassign failed (non-fatal) %s: %s", call_id, exc)

    _recompute_meeting_aggregates(db, meeting_id)
    _recompute_meeting_aggregates(db, body.target_meeting_id)
    _maybe_auto_complete_meeting(db, user["org_id"], body.target_meeting_id)
    return {"ok": True}


class MeetingCallQuestionAnswerIn(BaseModel):
    # The meeting the call belongs to ("כן"); null = not related to any of them ("לא" / "הסר מהפגישה").
    meeting_id: str | None = None
    # With "no": also every other call of the person with this school that day (waiting ones and
    # later ones). Only the person on the call can give it.
    apply_to_day: bool = False


@router.get("/meetings/call-questions/{question_id}")
def get_meeting_call_question(question_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """One question, for the bell row — the person on the call, or anyone with the card."""
    db = get_admin_client()
    rows = (db.table(meeting_call_questions.TABLE).select("*").eq("id", question_id)
            .eq("org_id", user["org_id"]).execute().data or [])
    if not rows:
        raise HTTPException(status_code=404, detail="השאלה לא נמצאה")
    if user["id"] not in (rows[0].get("asked_user_ids") or []):
        _require_school_access_for_meeting_activity(db, user, rows[0]["school_id"])
    return {"question": meeting_call_questions.describe(db, rows)[0]}


@router.post("/meetings/call-questions/{question_id}/answer")
def answer_meeting_call_question(question_id: str, body: MeetingCallQuestionAnswerIn,
                                 user: Annotated[dict, Depends(get_current_user)]):
    """Answers "is your call related to this meeting?" (meeting_call_questions). Allowed: the
    person on the call, a performing advisor of one of the day's meetings it may belong to, or
    whoever manages others' meetings. "yes" = a manual link (never moved by a recompute); "no" =
    out of the meeting, and a call attached earlier this way is taken out again."""
    db = get_admin_client()
    rows = (db.table(meeting_call_questions.TABLE).select("*").eq("id", question_id)
            .eq("org_id", user["org_id"]).execute().data or [])
    if not rows:
        raise HTTPException(status_code=404, detail="השאלה לא נמצאה")
    q = rows[0]
    day_meetings = (db.table("meetings").select(_ATTRIBUTION_MEETING_SELECT + ", school_id, meeting_date")
                    .eq("school_id", q["school_id"]).eq("meeting_date", q["meeting_date"]).execute().data or [])
    by_id = {m["id"]: m for m in day_meetings}
    asked = user["id"] in (q.get("asked_user_ids") or [])
    performs = any(user["id"] in meeting_overlaps.advisor_ids(by_id[i])
                   for i in (q.get("candidate_meeting_ids") or []) + [q.get("linked_meeting_id")] if i in by_id)
    if not asked:
        # Anyone but the person on the call must be able to open the card.
        _require_school_access_for_meeting_activity(db, user, q["school_id"])
        if not (performs or _manages_others_meetings(db, user)):
            raise HTTPException(status_code=403, detail="רק מי שביצע את השיחה, יועץ מבצע של הפגישה או מנהל יכולים לענות")

    target = None
    if body.meeting_id:
        target = by_id.get(body.meeting_id)
        if not target or target.get("status") not in meeting_overlaps.LIVE_STATUSES:
            raise HTTPException(status_code=400, detail="אפשר לצרף את השיחה רק לפגישה פעילה של המוסד מאותו יום")

    now_iso = datetime.now(timezone.utc).isoformat()
    day_wide = bool(body.apply_to_day and not target and asked)
    previous = None
    with booking_lock.booking_locks([f"callq:{question_id}"]):
        link = (db.table("meeting_call_links").select("id, meeting_id")
                .eq("org_id", user["org_id"]).eq("call_id", q["call_id"]).execute().data or [])
        previous = link[0]["meeting_id"] if link else None
        if target:
            db.table("meeting_call_links").upsert({
                "org_id": user["org_id"], "meeting_id": target["id"], "school_id": q["school_id"],
                "call_id": q["call_id"], "call_time": q.get("call_time"),
                "duration_seconds": q.get("duration_seconds") or 0,
                **{k: q.get(k) for k in ("contact_name", "contact_role", "counterpart_phone", "advisor_id",
                                         "counterpart_user_id", "own_key", "direction")},
                "source": "manual", "linked_by": user["id"], "linked_at": now_iso,
            }, on_conflict="org_id,call_id").execute()
        elif previous and q.get("status") == "linked" and previous == q.get("linked_meeting_id"):
            db.table("meeting_call_links").delete().eq("id", link[0]["id"]).execute()
        else:
            previous = None
        db.table(meeting_call_questions.TABLE).update({
            "status": "linked" if target else "not_related", "answered_by": user["id"], "answered_at": now_iso,
            "linked_meeting_id": target["id"] if target else None,
            **({"applies_to_day": True} if day_wide else {}),
        }).eq("id", question_id).execute()

    changed = [mid for mid in {previous, target["id"] if target else None} if mid]
    for mid in changed:
        _recompute_meeting_aggregates(db, mid)
    if target:
        _maybe_auto_complete_meeting(db, user["org_id"], target["id"])
    meta = {"call_id": q["call_id"], "call_time": q.get("call_time"), "contact_name": q.get("contact_name"),
            "caller_id": q.get("advisor_id")}
    for mid, action in ([(target["id"], "call_attached")] if target else []) + \
            ([(previous, "call_detached")] if previous and previous != (target or {}).get("id") else []):
        meeting_activity.log_meeting_activity(
            db, meeting_id=mid, school_id=q["school_id"], org_id=user["org_id"], actor_id=user["id"],
            actor_type="user", source=None, action=action, meta=meta)
    closed = []
    if day_wide:
        # The person's other calls of the day still waiting get the same answer.
        try:
            closed = (db.table(meeting_call_questions.TABLE).update({
                "status": "not_related", "answered_by": user["id"], "answered_at": now_iso, "applies_to_day": True,
            }).eq("org_id", user["org_id"]).eq("school_id", q["school_id"]).eq("meeting_date", q["meeting_date"])
                .eq("status", "pending").contains("asked_user_ids", [user["id"]]).execute().data or [])
        except Exception as exc:
            logger.warning("day-wide call question answer failed (non-fatal) %s: %s", question_id, exc)
    meeting_call_questions.mark_notifications_read(db, [q["call_id"], *(r["call_id"] for r in closed)], now_iso)
    fresh = db.table(meeting_call_questions.TABLE).select("*").eq("id", question_id).execute().data or []
    return {"question": (meeting_call_questions.describe(db, fresh) or [None])[0],
            "closed_question_ids": [r["id"] for r in closed]}


class OfflineWorkIn(BaseModel):
    start_time: str
    end_time: str
    notes: str
    # offline_work_split.KINDS; optional only for tabs loaded before it (= "offline").
    kind: str | None = None


class OfflineWorkPatchIn(BaseModel):
    start_time: str | None = None
    end_time: str | None = None
    notes: str | None = None
    user_ids: list[str] | None = None
    # "part" = only the one row of a split span ("רק השורה הזו"); "block" (default, also every tab
    # loaded before this) = the whole reported span.
    scope: str = "block"


def _offline_part(entry_id: str, entries: list[dict]) -> dict | None:
    """A part (one row of a split span) by its id, or None for a block id / legacy entry."""
    return next((e for e in entries if e.get("id") == entry_id and e.get("block_id")), None)


def _cut_keeps_rows(cut: dict, links: list[dict], meeting_date) -> bool:
    """After one row was cut out of a span: keep the span only while it still shows a row. A span
    left with only its calls' time would show as "covered by calls" though the user removed
    every row of it — it is removed instead."""
    intervals = offline_work_split.call_intervals_for_block(links, cut.get("user_ids"), meeting_date)
    return bool(offline_work_split.split_block(cut, intervals))


def _validate_offline_span(start_time: str | None, end_time: str | None) -> None:
    start, end = offline_work_split.hm_to_seconds(start_time), offline_work_split.hm_to_seconds(end_time)
    if start is None or end is None:
        raise HTTPException(status_code=400, detail="יש להזין שעת התחלה ושעת סיום בפורמט HH:MM")
    if end <= start:
        raise HTTPException(status_code=400, detail="שעת הסיום חייבת להיות אחרי שעת ההתחלה")


def _load_offline_meeting(db, school_id: str, meeting_id: str) -> dict:
    rows = db.table("meetings").select(_OFFLINE_MEETING_SELECT).eq("id", meeting_id).eq("school_id", school_id).execute().data
    if not rows:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    return rows[0]


def _offline_work_response(entries: list[dict], blocks: list[dict]) -> dict:
    return {"ok": True, "offline_work_entries": entries, "offline_work_blocks": blocks}


def _day_offline_reports(db, org_id: str, meeting_date: str, exclude_meeting_id: str) -> list[dict]:
    """The org's other meetings of that day that hold offline work: {id, school_id, school_name, items}."""
    rows = (db.table("meetings").select("id, school_id, offline_work_entries, offline_work_blocks, schools!inner(org_id, name)")
            .eq("meeting_date", meeting_date).eq("schools.org_id", org_id).neq("id", exclude_meeting_id)
            .execute().data) or []
    out = []
    for r in rows:
        items = offline_work_split.reported_items(r.get("offline_work_entries"), r.get("offline_work_blocks"))
        if items:
            out.append({"id": r["id"], "school_id": r.get("school_id"),
                        "school_name": (r.get("schools") or {}).get("name") or "", "items": items})
    return out


def _require_no_offline_overlap(db, user: dict, meeting: dict, item: dict, here_items: list[dict]) -> None:
    """A user reports any minute of offline work once — in this meeting or any other meeting of
    that day (any school / district / ownership). 409 `offline_overlap` naming the report it
    overlaps; calls don't count here (they are cut from offline work on their own)."""
    others = [{**i, "_meeting": None} for i in here_items]
    if meeting.get("meeting_date"):
        for m in _day_offline_reports(db, user["org_id"], meeting["meeting_date"], meeting["id"]):
            others.extend({**i, "_meeting": m} for i in m["items"])
    hit = offline_work_split.first_overlap(item, others, prefer_user=user["id"])
    if not hit:
        return
    where = hit["other"].get("_meeting")
    school_name = where["school_name"] if where else None
    own = hit["user_id"] == user["id"]
    user_name = None
    if not own:
        try:
            p = db.table("profiles").select("full_name").eq("id", hit["user_id"]).execute().data or []
            user_name = (p[0].get("full_name") if p else None) or None
        except Exception as exc:
            logger.warning("offline overlap: profile name failed (non-fatal): %s", exc)
    place = f"בפגישה עם {school_name}" if where else "בפגישה הזו"
    who = "כבר דיווחת" if own else f"{user_name or 'משתמש אחר'} כבר דיווח/ה"
    raise HTTPException(status_code=409, detail={
        "code": "offline_overlap",
        "message": f"{who} עבודה עצמאית {place} בין {hit['start_time']} ל-{hit['end_time']}. "
                   "אי אפשר לדווח על אותו זמן פעמיים, לכן יש לבחור שעות שלא חופפות לטווח הזה.",
        "own": own, "user_name": user_name, "school_name": school_name,
        "same_meeting": where is None, "start_time": hit["start_time"], "end_time": hit["end_time"],
    })


def _span_or_users_changed(before: dict, after: dict) -> bool:
    return ((before.get("start_time"), before.get("end_time")) != (after.get("start_time"), after.get("end_time"))
            or offline_work_split.users_of(before) != offline_work_split.users_of(after))


@router.post("/{school_id}/meetings/{meeting_id}/offline-work")
def add_offline_work(school_id: str, meeting_id: str, body: OfflineWorkIn, user: Annotated[dict, Depends(get_current_user)]):
    """One reported span (a block); what counts is its parts outside the meeting's calls."""
    if len(body.notes.strip()) < 10:
        raise HTTPException(status_code=400, detail="יש להוסיף הערה של לפחות 10 תווים")
    _validate_offline_span(body.start_time, body.end_time)
    if body.kind is not None and body.kind not in offline_work_split.KINDS:
        raise HTTPException(status_code=400, detail="סוג העדכון לא תקין")
    db = get_admin_client()
    _require_school_access_for_meeting_activity(db, user, school_id)
    entries, blocks, block = _add_offline_block(db, user, school_id, meeting_id, body.start_time, body.end_time, body.notes,
                                                kind=body.kind or "offline")
    return {**_offline_work_response(entries, blocks), "entry": block}


def _add_offline_block(db, user: dict, school_id: str, meeting_id: str, start_time: str, end_time: str,
                       notes: str, source: str | None = None,
                       skip_own_reported: bool = False, kind: str = "offline") -> tuple[list[dict], list[dict], dict]:
    """Adds one reported span of the caller (split around the meeting's calls), logs it and runs
    auto-completion. The caller validated the span and the school access. skip_own_reported (the
    end-of-meeting popup's "כן" / "זמן שונה"): time the caller already reported on this meeting
    is left out of the new span, so answering after a manual report never counts it twice."""
    import uuid
    block = {
        "id": str(uuid.uuid4()),
        "start_time": offline_work_split.normalize_hm(start_time),
        "end_time": offline_work_split.normalize_hm(end_time),
        "notes": notes,
        "kind": kind,
        "created_by": user["id"],
        "user_ids": [user["id"]],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    with booking_lock.booking_locks([_offline_lock_key(meeting_id)]):
        meeting = _load_offline_meeting(db, school_id, meeting_id)
        here = offline_work_split.reported_items(meeting.get("offline_work_entries"), meeting.get("offline_work_blocks"))
        if skip_own_reported:
            for item in here:
                if user["id"] in offline_work_split.users_of(item):
                    for s, e in offline_work_split.reported_spans(item):
                        block = offline_work_split.with_hole(
                            block, offline_work_split._seconds_to_hm(s), offline_work_split._seconds_to_hm(e))
            if not offline_work_split.split_block(block, []):
                # Everything was already reported — nothing to add (never an empty "covered" row).
                return meeting.get("offline_work_entries") or [], meeting.get("offline_work_blocks") or [], block
        _require_no_offline_overlap(db, user, meeting, block, here)
        blocks = (meeting.get("offline_work_blocks") or []) + [block]
        entries = _write_offline_work(db, meeting, blocks)
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=source, action="offline_added",
        meta={"entry": _offline_meta(block)},
    )
    _maybe_auto_complete_meeting(db, user["org_id"], meeting_id)
    return entries, blocks, block


@router.patch("/{school_id}/meetings/{meeting_id}/offline-work/{entry_id}")
def update_offline_work(school_id: str, meeting_id: str, entry_id: str, body: OfflineWorkPatchIn, user: Annotated[dict, Depends(get_current_user)]):
    """Edits the whole reported span — entry_id may name the block or one of its parts. A legacy
    entry (no block) becomes a block on its first edit, so from then on it is split too.
    scope="part" edits one row of a split span only: the row leaves the span as a hole and
    becomes a span of its own with the new values."""
    import uuid
    db = get_admin_client()
    _require_school_access_for_meeting_activity(db, user, school_id)
    if body.user_ids is not None and len(body.user_ids) == 0:
        raise HTTPException(status_code=400, detail="חייב להישאר לפחות משתמש אחד ברשומת עבודה עצמאית")
    if body.scope not in ("part", "block"):
        raise HTTPException(status_code=400, detail="היקף עריכה לא תקין")
    with booking_lock.booking_locks([_offline_lock_key(meeting_id)]):
        meeting = _load_offline_meeting(db, school_id, meeting_id)
        entries = meeting.get("offline_work_entries") or []
        blocks = [dict(b) for b in (meeting.get("offline_work_blocks") or [])]
        block = offline_work_split.block_of_entry(entry_id, entries, blocks)
        if body.scope == "part":
            part = _offline_part(entry_id, entries)
            if part is None or block is None:
                raise HTTPException(status_code=409, detail="השורה השתנתה בינתיים — רענן ונסה שוב")
            previous = {**block, "start_time": part["start_time"], "end_time": part["end_time"]}
            new_block = {
                "id": str(uuid.uuid4()),
                "start_time": offline_work_split.normalize_hm(body.start_time) if body.start_time is not None else part["start_time"],
                "end_time": offline_work_split.normalize_hm(body.end_time) if body.end_time is not None else part["end_time"],
                "notes": body.notes if body.notes is not None else block.get("notes"),
                "user_ids": body.user_ids if body.user_ids is not None else block.get("user_ids"),
                "created_by": block.get("created_by"),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            if block.get("kind"):
                new_block["kind"] = block["kind"]
            _validate_offline_span(new_block["start_time"], new_block["end_time"])
            cut = offline_work_split.with_hole(block, part["start_time"], part["end_time"])
            # New hours over another row of the same span: that time is now this row's, never both.
            cut = offline_work_split.with_hole(cut, new_block["start_time"], new_block["end_time"])
            links = _meeting_call_link_rows(db, meeting_id)
            blocks = [b for b in blocks if b.get("id") != block["id"]]
            if _cut_keeps_rows(cut, links, meeting.get("meeting_date")):
                blocks.append(cut)
            blocks.append(new_block)
            block = new_block
        else:
            if block is None:
                legacy = next((e for e in entries if e.get("id") == entry_id and not e.get("block_id")), None)
                if legacy is None:
                    raise HTTPException(status_code=404, detail="רשומת עבודה עצמאית לא נמצאה")
                block = {k: v for k, v in legacy.items() if k != "users"}
                blocks.append(block)
                meeting["offline_work_entries"] = [e for e in entries if e.get("id") != entry_id]
            previous = dict(block)
            # A time sent for a part (a tab loaded before parts existed, which edits a part's hours
            # inline) moves the span only at its own edge: the first part's start, the last part's end.
            first, last = offline_work_split.part_position(entry_id, entries) or (True, True)
            if body.start_time is not None and first:
                block["start_time"] = offline_work_split.normalize_hm(body.start_time) or body.start_time
            if body.end_time is not None and last:
                block["end_time"] = offline_work_split.normalize_hm(body.end_time) or body.end_time
            if body.notes is not None: block["notes"] = body.notes
            if body.user_ids is not None: block["user_ids"] = body.user_ids
            _validate_offline_span(block.get("start_time"), block.get("end_time"))
        # Only a change of hours / users is checked: editing the notes of a report that already
        # overlaps another (saved before this rule) is never refused.
        if _span_or_users_changed(previous, block):
            here = offline_work_split.reported_items(
                meeting.get("offline_work_entries"), [b for b in blocks if b.get("id") != block["id"]])
            _require_no_offline_overlap(db, user, meeting, block, here)
        new_entries = _write_offline_work(db, meeting, blocks)
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=None, action="offline_edited",
        meta={"entry": _offline_meta(block), "previous": _offline_meta(previous)},
    )
    _maybe_auto_complete_meeting(db, user["org_id"], meeting_id)
    return _offline_work_response(new_entries, blocks)


@router.delete("/{school_id}/meetings/{meeting_id}/offline-work/{entry_id}")
def delete_offline_work(school_id: str, meeting_id: str, entry_id: str, user: Annotated[dict, Depends(get_current_user)],
                        scope: str = "block"):
    """Deletes the whole reported span (all its parts) — or a legacy entry, as before.
    scope="part" deletes one row of a split span only (a hole in the span)."""
    if scope not in ("part", "block"):
        raise HTTPException(status_code=400, detail="היקף מחיקה לא תקין")
    db = get_admin_client()
    _require_school_access_for_meeting_activity(db, user, school_id)
    with booking_lock.booking_locks([_offline_lock_key(meeting_id)]):
        meeting = _load_offline_meeting(db, school_id, meeting_id)
        entries = meeting.get("offline_work_entries") or []
        blocks = meeting.get("offline_work_blocks") or []
        deleted = offline_work_split.block_of_entry(entry_id, entries, blocks)
        if scope == "part":
            part = _offline_part(entry_id, entries)
            if part is None or deleted is None:
                raise HTTPException(status_code=409, detail="השורה השתנתה בינתיים — רענן ונסה שוב")
            cut = offline_work_split.with_hole(deleted, part["start_time"], part["end_time"])
            links = _meeting_call_link_rows(db, meeting_id)
            blocks = [b for b in blocks if b.get("id") != deleted["id"]]
            if _cut_keeps_rows(cut, links, meeting.get("meeting_date")):
                blocks.append(cut)
            deleted = {**deleted, "start_time": part["start_time"], "end_time": part["end_time"]}
        elif deleted is not None:
            blocks = [b for b in blocks if b.get("id") != deleted["id"]]
        else:
            deleted = next((e for e in entries if e.get("id") == entry_id and not e.get("block_id")), None)
            meeting["offline_work_entries"] = [e for e in entries if e.get("id") != entry_id]
        new_entries = _write_offline_work(db, meeting, blocks)
    if deleted:
        meeting_activity.log_meeting_activity(
            db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
            actor_id=user["id"], actor_type="user", source=None, action="offline_deleted",
            meta={"entry": _offline_meta(deleted)},
        )
    _maybe_auto_complete_meeting(db, user["org_id"], meeting_id)
    return _offline_work_response(new_entries, blocks)


@router.post("/meetings/recompute-call-activity")
def recompute_meeting_call_activity(request: Request):
    """Scheduled safety net, triggered only by .github/workflows/meeting-call-activity-recompute.yml
    (no pg_cron job, by decision). New calls are attributed by the process-new-calls scan; this catches
    what that can't, e.g. a meeting created after the call. For every org, refreshes today's +
    yesterday's meetings' 'בפועל' call data (one provider pull per org per day — cheap
    regardless of how many schools/meetings that covers) and runs the opt-in auto-completion
    check. Sequential — no ThreadPoolExecutor on the shared Supabase client."""
    if not CRON_SECRET or request.headers.get("X-Cron-Secret") != CRON_SECRET:
        raise HTTPException(status_code=403, detail="אין הרשאה")

    from zoneinfo import ZoneInfo
    from routers.calls_router import _pull_org_calls

    today_il = datetime.now(ZoneInfo("Asia/Jerusalem")).date()
    dates = [today_il.isoformat(), (today_il - timedelta(days=1)).isoformat()]

    for attempt in range(2):
        try:
            db = get_admin_client()
            orgs = db.table("organizations").select("id").execute().data or []
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("recompute_meeting_call_activity: failed to load orgs: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת")

    processed = 0
    for org in orgs:
        org_id = org["id"]
        try:
            db = get_admin_client()
            school_ids = [s["id"] for s in (db.table("schools").select("id").eq("org_id", org_id).execute().data or [])]
        except Exception as exc:
            logger.warning("recompute_meeting_call_activity: failed to load schools for org %s: %s", org_id, exc)
            continue
        if not school_ids:
            continue

        for date_str in dates:
            # school_ids is chunked to stay under PostgREST/proxy URL-length limits — a
            # single .in_() call with a large org's full school list (confirmed with a
            # 644-school org: fails with a 400 "JSON could not be generated" / Bad Request,
            # since the generated query string is too long) silently broke this whole cron
            # step for that org, which in turn meant auto-completion never ran for it.
            # Chunk size matches the existing precedent in main.py's run_states cleanup
            # (also chunked .in_() over UUIDs against the same Supabase/Cloudflare stack).
            try:
                db = get_admin_client()
                meeting_rows = []
                for i in range(0, len(school_ids), 100):
                    chunk = school_ids[i:i + 100]
                    meeting_rows.extend(
                        db.table("meetings").select("school_id")
                        .eq("meeting_date", date_str).in_("school_id", chunk).execute().data or []
                    )
            except Exception as exc:
                logger.warning("recompute_meeting_call_activity: failed to load meetings org=%s date=%s: %s", org_id, date_str, exc)
                continue
            schools_with_meetings = list({m["school_id"] for m in meeting_rows})
            if not schools_with_meetings:
                continue

            try:
                result = _pull_org_calls(org_id, f"{date_str}T00:00:00", f"{date_str}T23:59:59")
            except HTTPException as exc:
                if exc.status_code != 400:
                    logger.warning("recompute_meeting_call_activity: pull failed org=%s date=%s: %s", org_id, date_str, exc.detail)
                continue
            except Exception as exc:
                logger.warning("recompute_meeting_call_activity: pull failed org=%s date=%s: %s", org_id, date_str, exc)
                continue

            calls = result["calls"]
            for school_id in schools_with_meetings:
                calls_for_school = [
                    c for c in calls
                    if school_id not in (c.get("excluded_school_ids") or [])
                    and (c.get("school_id") == school_id or school_id in (c.get("linked_school_ids") or []))
                ]
                try:
                    db = get_admin_client()
                    affected = _recompute_meeting_call_activity(db, org_id, school_id, date_str, calls_for_school)
                except Exception as exc:
                    logger.warning("recompute_meeting_call_activity: recompute failed org=%s school=%s date=%s: %s", org_id, school_id, date_str, exc)
                    continue
                for mid in affected:
                    _maybe_auto_complete_meeting(db, org_id, mid)
                processed += 1

        # Here too, not only in the process-new-calls scan: that scan skips orgs without a
        # calls integration and runs that fail to pull from the provider, and offline work
        # alone must still close a meeting once its start time passes.
        _sweep_auto_complete_meetings(db, org_id)

    return {"ok": True, "processed_school_days": processed}


@router.get("/{school_id}/meetings")
def list_meetings(school_id: str, user: Annotated[dict, Depends(get_current_user)], academic_year: str | None = None):
    meetings = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            _require_school_in_org(db, user, school_id)
            q = db.table("meetings").select("*").eq("school_id", school_id)
            if academic_year:
                q = q.eq("academic_year", academic_year)
            meetings = _fetch_all_rows(q, order_col="created_at", order_desc=True)
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_meetings attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_meetings failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    # Collect all referenced advisor IDs (new array field + legacy single field)
    all_ids: set[str] = set()
    for m in meetings:
        for uid in (m.get("advisor_ids") or []):
            all_ids.add(uid)
        if m.get("advisor_id"):
            all_ids.add(m["advisor_id"])

    if all_ids:
        try:
            db = get_admin_client()
            profiles = db.table("profiles").select("id, full_name, email").in_("id", list(all_ids)).execute().data or []
            profiles_map = {p["id"]: p for p in profiles}
            for m in meetings:
                ids = m.get("advisor_ids") or []
                if not ids and m.get("advisor_id"):  # backward compat: single advisor
                    ids = [m["advisor_id"]]
                m["advisor_profiles"] = [profiles_map[uid] for uid in ids if uid in profiles_map]
        except Exception as exc:
            logger.warning("list_meetings profile enrichment failed (non-fatal): %s", exc)
            for m in meetings:
                m["advisor_profiles"] = []
    else:
        for m in meetings:
            m["advisor_profiles"] = []

    note_counts = _count_meeting_notes([m["id"] for m in meetings])
    for m in meetings:
        m["notes_count"] = note_counts.get(m["id"], 0)

    return meetings


def _manages_others_meetings(db, user: dict) -> bool:
    """Owner/manager, or an advisor granted פגישות → "קביעה, עריכה ומחיקה של פגישות של יועצים
    אחרים" (admin_access). The one rule for every meeting write that an advisor may otherwise
    do only on meetings they perform."""
    if user["role"] in ("owner", "manager"):
        return True
    return admin_access.has_admin_access(db, user, "admin_meetings_manage_others")


def _enforce_advisor_ids_for_role(db, user: dict, requested_ids: list[str] | None, context: str) -> list[str]:
    """An advisor-role user may never be assigned as anyone but themselves on a meeting —
    only owner/manager may set advisor_ids to someone else. Coerces silently (defense-in-depth;
    the frontend already locks this field for advisor-role users) and logs when a mismatch
    was actually sent, since that should never happen in normal operation.

    For owner/manager, also drops any requested id that isn't a profile in the caller's own
    org — without this, an owner/manager could assign a cross-org user_id as the meeting's
    advisor, which later lets graph_client resolve that other org's advisor's mailbox for
    the Outlook sync (same missing-org-check bug class as the rest of this audit).

    An advisor granted "הרשאות ניהול" → פגישות → "קביעה, עריכה ומחיקה של פגישות של יועצים
    אחרים" is treated like a manager here (`_manages_others_meetings`)."""
    if _manages_others_meetings(db, user):
        ids = requested_ids if requested_ids is not None else []
        if not ids:
            return ids
        valid = db.table("profiles").select("id").in_("id", ids).eq("org_id", user["org_id"]).execute()
        valid_ids = {row["id"] for row in (valid.data or [])}
        dropped = [i for i in ids if i not in valid_ids]
        if dropped:
            logger.warning(
                "%s attempted to set advisor_ids=%s on %s — dropped cross-org ids %s",
                user["id"], ids, context, dropped,
            )
        return [i for i in ids if i in valid_ids]
    self_id = user["id"]
    # Only warn on a genuine mismatch — an empty/omitted list is the normal "not set yet" case,
    # not an attempted override, and would otherwise log noise on every advisor-created meeting.
    if requested_ids and requested_ids != [self_id]:
        logger.warning(
            "advisor %s attempted to set advisor_ids=%s on %s — coerced to self",
            self_id, requested_ids, context,
        )
    return [self_id]


@router.post("/{school_id}/meetings")
def create_meeting(school_id: str, body: MeetingIn, user: Annotated[dict, Depends(get_current_user)],
                   background_tasks: BackgroundTasks,
                   x_client_surface: Annotated[str | None, Header()] = None):
    db = get_admin_client()
    # Was missing entirely (no role or org check at all) — any authenticated user, including
    # a cross-org advisor, could create a meeting under any school_id.
    school_row = _require_school_access_for_meeting_activity(db, user, school_id)
    is_entity = client_entities.is_entity(school_row)
    if is_entity:
        client_entities.check_meeting_service_type(body.meeting_service_type)
    data = {
        "school_id": school_id,
        "created_by": user["id"],
        "status": body.status or "scheduled",
        "participants": body.participants if body.participants is not None else [],
        "academic_year": body.academic_year or DEFAULT_ACADEMIC_YEAR,
    }
    if body.meeting_date: data["meeting_date"] = body.meeting_date
    if body.start_time: data["start_time"] = body.start_time
    if body.end_time: data["end_time"] = body.end_time
    # Defaults to "remote" ("מרחוק") when not explicitly chosen — server-side safety net so
    # every meeting-creation path lands on the same default, not just whichever ones the
    # frontend happens to hardcode it for.
    data["meeting_type"] = body.meeting_type or "remote"
    if body.meeting_service_type is not None: data["meeting_service_type"] = body.meeting_service_type
    if body.actual_duration: data["actual_duration"] = body.actual_duration
    if body.notes: data["notes"] = body.notes
    if body.primary_contact_key is not None: data["primary_contact_key"] = body.primary_contact_key
    if body.stage_scope is not None: data["stage_scope"] = body.stage_scope
    # Left NULL unless explicitly provided (e.g. a DirectCoordinationModal/TaskCreateWizard
    # booking that already asked) — deliberately NOT defaulted here. See
    # academic_years.resolve_requested_upload_years: the one-click "add meeting" paths create
    # a meeting with no date at all, so any default baked in now would go stale the moment a
    # real date is picked later via inline edit.
    if body.requested_upload_years is not None:
        data["requested_upload_years"] = body.requested_upload_years
    # advisor_ids takes precedence; fall back to legacy advisor_id
    if body.advisor_ids is not None:
        data["advisor_ids"] = _enforce_advisor_ids_for_role(db, user, body.advisor_ids, "create_meeting")
    elif body.advisor_id:
        data["advisor_ids"] = _enforce_advisor_ids_for_role(db, user, [body.advisor_id], "create_meeting")
    else:
        data["advisor_ids"] = _enforce_advisor_ids_for_role(db, user, [], "create_meeting")
    # Reminder toggle: honour an explicit value (meeting_booking_router sends True); otherwise
    # default it from automation 1 — ON only for a future-dated meeting that already has a
    # participant. update_meeting flips it on later if the meeting becomes eligible.
    if is_entity:
        data["reminder_enabled"] = False
    elif body.reminder_enabled is not None:
        data["reminder_enabled"] = body.reminder_enabled
    else:
        org_on = _org_reminders_default_on(db, school_id)
        data["reminder_enabled"] = _reminder_eligible(data.get("meeting_date"), data.get("participants"), org_on)
    try:
        res = db.table("meetings").insert(data).execute()
        meeting = res.data[0]
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"שגיאת DB: {str(e)}")

    _sync_new_meeting_calendar(db, user["org_id"], school_id, meeting, user["id"])

    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting["id"], school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=meeting_activity.client_surface(x_client_surface),
        action="created", after=meeting,
    )
    # A meeting logged for a day that already came: its calls of that day are attributed now,
    # in the background (no scan or cron looks at an older day again).
    if meeting.get("meeting_date"):
        background_tasks.add_task(_resync_meeting_calls_after_move, user["org_id"], meeting["id"])
    # "מחליפה או נוספת?" — open booking requests of the school this meeting's date falls in
    # (MeetingRow asks about each one; see booking_requests.py).
    meeting["open_booking_requests"] = booking_requests.open_requests_for_meeting(db, user["org_id"], meeting)
    # "זו אותה פגישה?" — another meeting of the school at that time (see meeting_overlaps.py).
    meeting["overlapping_meetings"] = meeting_overlaps.overlapping_meetings(db, meeting, None)
    return meeting


def _do_sync_new_meeting_calendar(db, org_id: str, school_id: str, meeting: dict) -> tuple[bool, str | None, bool]:
    """Does the actual Outlook sync for a just-inserted meeting. Returns (synced, error,
    retryable) so callers that need to know the outcome (the calendar-sync queue processor)
    can report it and decide whether to re-queue, while callers that don't (the inline
    single-meeting path) can ignore it. `retryable` reflects graph_client's classification
    of the underlying failure (throttling/5xx/network vs. a permanent error) when available;
    defaults to True (worth another attempt) for failure modes with no such signal, e.g. the
    sync-lock already held by a concurrent call.

    Idempotency: checks the meeting's already-persisted calendar_sync map before calling Graph
    at all — if every current advisor already has a 'synced'/'soft_cancelled' entry, this is a
    no-op that just returns success. This matters because the calendar-sync QUEUE can call this
    more than once for the same meeting (e.g. a worker crash between a successful Graph POST
    and the queue row's own status write, recovered by process_calendar_sync_queue's stuck-row
    self-heal) — sync_meeting_create itself has no such check and would otherwise create a
    second, genuinely duplicate Outlook event."""
    advisor_ids = meeting.get("advisor_ids") or []
    existing_sync = meeting.get("calendar_sync") or {}
    if advisor_ids and all(
        isinstance(existing_sync.get(aid), dict) and existing_sync[aid].get("status") in ("synced", "soft_cancelled")
        for aid in advisor_ids
    ):
        return True, None, False
    try:
        with graph_client.calendar_sync_lock(db, meeting["id"]) as acquired:
            if not acquired:
                return False, "סנכרון כבר מתבצע עבור פגישה זו", True
            subject = _build_meeting_subject(db, school_id, meeting.get("participants"), meeting.get("primary_contact_key"), meeting.get("meeting_service_type"))
            sync_map = graph_client.sync_meeting_create(db, org_id, meeting, subject)
            if not sync_map:
                return False, "לא נמצא יועץ מחובר ליומן Outlook", True
            graph_client.persist_calendar_sync(db, meeting["id"], sync_map)
            meeting["calendar_sync"] = sync_map
            failed_entries = [
                entry for entry in sync_map.values()
                if isinstance(entry, dict) and entry.get("status") not in ("synced", "soft_cancelled")
            ]
            if failed_entries:
                errors = [e.get("error") or f"סטטוס {e.get('status')}" for e in failed_entries]
                # not_connected has no "retryable" key (it's not a Graph HTTP failure at all —
                # the advisor just isn't connected) and won't fix itself by waiting, unlike an
                # "error" entry, which graph_client already classified via _is_retryable_graph_error.
                retryable = any(e.get("retryable", e.get("status") != "not_connected") for e in failed_entries)
                return False, "; ".join(str(e) for e in errors), retryable
            return True, None, False
    except Exception as exc:
        # Only a Graph/network-shaped failure is worth retrying automatically — a bug in our own
        # code (e.g. a malformed meeting dict reaching _build_meeting_subject) should surface as
        # 'failed' immediately rather than silently retrying for up to MAX_ROW_ATTEMPTS cron
        # ticks (~16 minutes), which would just delay noticing a real defect.
        return False, str(exc), isinstance(exc, httpx.HTTPError)


def _sync_new_meeting_calendar(db, org_id: str, school_id: str, meeting: dict, user_id: str) -> None:
    """Shared Outlook-sync block for a just-inserted meeting row — used by create_meeting().
    Non-fatal: any failure here must never fail the caller's request. The future-mode
    meeting-import commit path does NOT call this directly (see commit_meeting_import) — it
    queues a meeting_calendar_sync_queue row instead, drained by process_calendar_sync_queue()
    at a safe, throttling-aware pace, since a bulk import can contain hundreds/thousands of
    meetings and calling Graph once per row inline would risk 429s and request timeouts."""
    try:
        _do_sync_new_meeting_calendar(db, org_id, school_id, meeting)
    except Exception as exc:
        logger.warning("calendar sync failed for new meeting %s (non-fatal): %s", meeting.get("id"), exc)


# ---------------------------------------------------------------------------
# Meeting import (bulk Excel import of past/future meetings)
# ---------------------------------------------------------------------------

def _normalize_match_str(s: str | None) -> str:
    return " ".join((s or "").split()).lower()


def _suggest_advisor_match(profiles: list[dict], query: str | None) -> str | None:
    """A likely (NOT certain) user for an import's advisor text that had no exact match: the
    full name with its words in another order ("כהן רינה"), or the text equal to an email's
    local part. Only offered in the problems screen as "אולי: X" — never applied by itself."""
    q = _normalize_match_str(query)
    if not q:
        return None
    words = sorted(q.split())
    hits = []
    for p in profiles:
        name = _normalize_match_str(p.get("full_name"))
        local = _normalize_match_str(p.get("email")).split("@")[0]
        if (name and sorted(name.split()) == words) or (local and local == q):
            hits.append(p["id"])
    return hits[0] if len(hits) == 1 else None


def _resolve_advisor_match(profiles_by_email: dict, profiles_by_name: dict, query: str | None) -> str | None:
    q = _normalize_match_str(query)
    if not q:
        return None
    if q in profiles_by_email:
        return profiles_by_email[q]
    ids = profiles_by_name.get(q)
    if ids and len(ids) == 1:
        return ids[0]
    return None


def _normalize_stage_scope(raw: str | None) -> str | None:
    t = (raw or "").strip()
    if t in ("tichon", "chativa", "both"):
        return t
    if "שתי" in t:
        return "both"
    if "תיכון" in t or "עליונה" in t:
        return "tichon"
    if "ביניים" in t or "חטיבה" in t:
        return "chativa"
    return None


# Sentinel an "unrecognized value" mapping step writes into <field>_override when the user
# chooses to keep the raw free text as-is instead of mapping it to a canonical value.
_KEEP_RAW = "__keep__"


def _resolve_import_label(raw, override, normalizer):
    """Decide the final stored value for a free-text meeting field on import:
    an explicit user mapping wins; else the synonym table; else the raw text as-is."""
    if override and override != _KEEP_RAW:
        return override
    if override == _KEEP_RAW:
        return (raw or None)
    return normalizer(raw) or (raw or None)


_IMPORT_DATE_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d",   # ISO-ish, year-first
    "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y",   # day-first, 4-digit year (Israeli convention)
    "%d/%m/%y", "%d-%m-%y", "%d.%m.%y",   # day-first, 2-digit year — %y applies Python's
                                            # standard pivot (00-68 -> 20xx, 69-99 -> 19xx)
)


def _parse_import_date(raw: str | None) -> date | None:
    """Tolerant date parser for the meetings-import file. Handles the two failure modes seen
    in practice: (1) a genuine text cell in any of the common separator/year-length variants
    orgs use (dots/slashes/dashes, 2- or 4-digit year), and (2) an Excel *date-typed* cell
    whose underlying value is a serial day-count number (e.g. "46027") — this happens when a
    cell was formatted as a date in Excel; the frontend now reads those via cellDates, but this
    is a defensive fallback in case a raw serial slips through some other reading path.
    Deliberately day-first only (no month-first fallback): this app's orgs are Israeli, so
    "05/04" always means April 5th, never May 4th — guessing month-first for ambiguous values
    would silently misfile real rows rather than surface them as a problem."""
    t = (raw or "").strip()
    if not t:
        return None

    if re.fullmatch(r"\d+(\.0+)?", t):
        try:
            serial = int(float(t))
            if 1 <= serial <= 80000:  # plausible Excel serial range (~1900 to ~2119)
                return date(1899, 12, 30) + timedelta(days=serial)
        except (ValueError, OverflowError):
            pass

    for fmt in _IMPORT_DATE_FORMATS:
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


_IMPORT_TIME_FORMATS = ("%H:%M", "%H:%M:%S")
_IMPORT_TIME_AMPM_FORMATS = ("%I:%M %p", "%I:%M%p", "%I:%M:%S %p", "%I:%M:%S%p")


def _parse_import_time(raw: str | None) -> str | None:
    """Tolerant time-of-day parser for the meetings-import file — returns 24-hour "HH:MM" or
    None (empty is not an error; callers must not raise a problem for it, only for a genuinely
    unparseable non-empty value). Handles plain 24-hour "HH:MM"/"H:MM"/"HH:MM:SS" (seconds
    dropped) and 12-hour "HH:MM AM/PM" as exported by tools like Monday.com — case-insensitive,
    with or without a space, with or without periods ("11:00AM", "11:00 A.M.", "2:30 pm")."""
    t = (raw or "").strip()
    if not t:
        return None

    for fmt in _IMPORT_TIME_FORMATS:
        try:
            return datetime.strptime(t, fmt).strftime("%H:%M")
        except ValueError:
            continue

    # Normalize "A.M."/"P.M."/"am"/"AM" variants (with/without periods/space) to " AM"/" PM"
    # before matching against strptime's %p, which needs a literal space + AM/PM.
    ampm_norm = re.sub(r"\s*([AaPp])\.?[Mm]\.?\s*$", lambda m: f" {m.group(1).upper()}M", t)
    for fmt in _IMPORT_TIME_AMPM_FORMATS:
        try:
            return datetime.strptime(ampm_norm, fmt).strftime("%H:%M")
        except ValueError:
            continue
    return None


def _compute_end_time_from_duration(start_hhmm: str, hours: float) -> str | None:
    """Adds `hours` (decimal, e.g. 0.25 = 15 minutes) to a 24-hour "HH:MM" start time, wrapping
    past midnight via modulo rather than raising — meetings-import duration values are always
    small (well under a day), so wraparound here just means "don't crash on unusual input"."""
    try:
        h, m = (int(x) for x in start_hhmm.split(":"))
    except (ValueError, AttributeError):
        return None
    total_minutes = (h * 60 + m + round(hours * 60)) % 1440
    return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"


def _resolve_import_duration_hours(raw: str | None) -> float | None:
    """Parses a duration-hours cell (e.g. "0.25" or the European "0,25") defensively — returns
    None for empty/unparseable rather than raising, matching this file's other import parsers."""
    t = (raw or "").strip().replace(",", ".")
    if not t:
        return None
    try:
        return float(t)
    except ValueError:
        return None


_PARTICIPANT_ROLE_LABELS = {"principal": "מנהל/ת", "secretary": "מנהלנ/ית", "finance": "אחראי/ת כספים"}


def _school_contact_options(school: dict) -> list[dict]:
    """Builds the same {key, label, name, phone, email} shape ParticipantsSelector.jsx's
    buildSchoolContacts() produces client-side for manual participant picking — the
    server-side equivalent, used both to resolve import rows and to tell the frontend what
    options to offer for an unrecognized participant-role value specific to this school."""
    options = []
    for key, label in _PARTICIPANT_ROLE_LABELS.items():
        name = school.get(f"{key if key != 'finance' else 'finance_contact'}_name")
        if name:
            options.append({
                "key": key, "label": label, "name": name,
                "phone": school.get(f"{key if key != 'finance' else 'finance_contact'}_phone") or "",
                "email": school.get(f"{key if key != 'finance' else 'finance_contact'}_email") or "",
            })
    for i, ec in enumerate(school.get("extra_contacts") or []):
        if isinstance(ec, dict) and ec.get("name"):
            options.append({
                "key": f"extra_{i}", "label": ec.get("role") or "איש קשר נוסף",
                "name": ec.get("name"), "phone": ec.get("phone") or "", "email": ec.get("email") or "",
            })
    return options


def _participant_from_role_key(school: dict, role_key: str) -> dict | None:
    for opt in _school_contact_options(school):
        if opt["key"] == role_key:
            return opt
    return None


def _run_meeting_import_validation(db, org_id: str, mode: str, rows: list, duration_priority: str | None = None,
                                   advisor_link_mode: str | None = None) -> tuple[list[dict], dict]:
    """Shared row-by-row validation used by both /meetings/import/validate (first pass) and
    /meetings/import/commit (mandatory server-side re-check before committing). Batch-fetches
    schools/profiles/existing-meetings once (CLAUDE.md rule 7 — no per-row queries).

    Returns (results, schools_contacts) — schools_contacts is {school_id: {symbol, name,
    options}} for every school that has at least one 'unrecognized_participant_role' problem
    in this batch (kept small/only-as-needed rather than every school), so the frontend's
    problems screen can offer that specific school's actual contacts as resolution choices."""
    today = date.today()

    schools_res = db.table("schools").select(
        "id, symbol, name, stage, "
        "principal_name, principal_phone, principal_email, "
        "secretary_name, secretary_phone, secretary_email, "
        "finance_contact_name, finance_contact_phone, finance_contact_email, "
        "extra_contacts"
    ).eq("org_id", org_id).execute()
    schools = schools_res.data or []
    schools_by_symbol = {}
    schools_by_id = {}
    for s in schools:
        schools_by_id[s["id"]] = s
        sym = str(s.get("symbol") or "").strip()
        if sym:
            schools_by_symbol[sym] = s

    profiles_res = db.table("profiles").select("id, full_name, email").eq("org_id", org_id).execute()
    profiles = profiles_res.data or []
    profiles_by_email, profiles_by_name, profiles_by_id = {}, {}, {}
    for p in profiles:
        profiles_by_id[p["id"]] = p
        e = _normalize_match_str(p.get("email"))
        n = _normalize_match_str(p.get("full_name"))
        if e:
            profiles_by_email[e] = p["id"]
        if n:
            profiles_by_name.setdefault(n, []).append(p["id"])

    candidate_school_ids = set()
    for row in rows:
        if row.school_id and row.school_id in schools_by_id:
            candidate_school_ids.add(row.school_id)
        else:
            sym = str(row.school_symbol or "").strip()
            s = schools_by_symbol.get(sym)
            if s:
                candidate_school_ids.add(s["id"])

    existing_keys = set()
    if candidate_school_ids:
        try:
            # _fetch_all_rows — a large org's candidate schools can easily hold 1,000+ existing
            # meetings between them; a plain .execute() would silently truncate at PostgREST's
            # 1,000-row cap and miss real duplicates past that point.
            for m in _fetch_all_rows(db.table("meetings").select("school_id, meeting_date, start_time").in_("school_id", list(candidate_school_ids))):
                if m.get("meeting_date") and m.get("start_time"):
                    existing_keys.add((m["school_id"], m["meeting_date"], m["start_time"]))
        except Exception as exc:
            logger.warning("meeting import duplicate lookup failed (non-fatal): %s", exc)

    # Batch-fetch each advisor's Outlook freebusy ONCE for their whole date range in this batch,
    # instead of once per row inside the main loop below. A bulk import can have hundreds of
    # future-mode rows; _check_meeting_conflict's live Graph call per row (the only per-row
    # remote call anywhere in this function, unlike everything else here which is batch-fetched
    # per CLAUDE.md rule 7) was measured to blow a chunk's request timeout on a real ~550-row
    # file. This mirrors the same resolution the main loop does below for school/advisor_id/
    # true_date — a mismatch here only costs a cache miss (falls back to the main loop's own
    # live per-row fetch via prefetched_blocks=None), never an incorrect result.
    advisor_date_range: dict[str, list[date]] = {}
    for row in rows:
        # Any future-dated row is checked in the main loop — also a past file's (accepted mode
        # mismatch), whose advisor comes from advisor_name_text (same query as the main loop).
        s = schools_by_id.get(row.school_id) if row.school_id else schools_by_symbol.get(str(row.school_symbol or "").strip())
        if not s:
            continue
        d = _parse_import_date(row.meeting_date_override) or _parse_import_date(row.meeting_date)
        if not d or d < today:
            continue
        advisor_query = row.advisor_name_or_email if mode == "future" else row.advisor_name_text
        aid = row.resolved_advisor_id if (row.resolved_advisor_id and row.resolved_advisor_id in profiles_by_id) else _resolve_advisor_match(profiles_by_email, profiles_by_name, advisor_query)
        if not aid:
            continue
        advisor_date_range.setdefault(aid, [d, d])
        rng = advisor_date_range[aid]
        if d < rng[0]:
            rng[0] = d
        if d > rng[1]:
            rng[1] = d

    advisor_blocks_cache: dict[str, list[dict]] = {}
    # Advisors whose prefetch itself returned "couldn't check" (not connected, token/network
    # error, etc.) — tracked separately from a cache MISS. A miss falls back to the main loop's
    # own live per-row call; but for an advisor the prefetch already confirmed is uncheckable,
    # every one of their rows would independently repeat that exact same failing live call
    # (same advisor, same reason), turning what should be a single fast "can't check" into N
    # slow ones. Known-unavailable advisors skip the live retry entirely in the main loop below.
    advisor_prefetch_unavailable: set[str] = set()
    for aid, (min_d, max_d) in advisor_date_range.items():
        start_iso = min_d.strftime("%Y-%m-%dT00:00:00.000Z")
        end_iso = (max_d + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00.000Z")
        try:
            blocks = graph_client.get_freebusy(db, org_id, aid, start_iso, end_iso)
            if blocks is not None:
                advisor_blocks_cache[aid] = graph_client.reconcile_busy_blocks(db, blocks)
            else:
                advisor_prefetch_unavailable.add(aid)
        except Exception as exc:
            logger.warning("meeting import conflict pre-fetch failed for advisor %s (non-fatal, treated as un-checkable): %s", aid, exc)
            advisor_prefetch_unavailable.add(aid)

    results = []
    for row in rows:
        problems = []

        school = None
        if row.school_id and row.school_id in schools_by_id:
            school = schools_by_id[row.school_id]
        else:
            sym = str(row.school_symbol or "").strip()
            school = schools_by_symbol.get(sym)
        if not school:
            problems.append({"type": "school_not_found", "detail": f"סמל מוסד '{row.school_symbol or ''}' לא נמצא במערכת"})

        true_date = _parse_import_date(row.meeting_date_override) or _parse_import_date(row.meeting_date)
        academic_year = None
        effective_mode = mode
        if true_date is None:
            # Distinct from academic_year_out_of_range: here we have no valid date at all to
            # reason about (couldn't parse the cell), so "force-assign an academic year" is
            # meaningless — the ONLY resolution is entering a corrected date, never a silent
            # fallback that could send an unparsed string straight into a DATE column.
            problems.append({"type": "invalid_date", "detail": f"לא ניתן לפענח את התאריך '{row.meeting_date or ''}' — יש להזין תאריך תקין"})
        else:
            academic_year = get_academic_year_for_date(true_date)
            if academic_year is None:
                if row.academic_year_override and row.academic_year_override in ACADEMIC_YEARS:
                    academic_year = row.academic_year_override
                else:
                    problems.append({"type": "academic_year_out_of_range", "detail": f"התאריך {true_date.isoformat()} קודם לתחילת שנת הלימודים המוכרת הראשונה במערכת"})
            effective_mode = "future" if true_date >= today else "past"
            if effective_mode != mode and not row.accept_mode_mismatch:
                mode_label = "פגישות עתידיות" if mode == "future" else "תיעוד פגישות עבר"
                problems.append({"type": "mode_date_mismatch", "detail": f"התאריך {true_date.isoformat()} הוא {'עתידי' if effective_mode == 'future' else 'עבר'}, בעוד שנבחר מצב ייבוא '{mode_label}'"})

        advisor_id = None
        if effective_mode == "future":
            # A past file's future-dated row (accepted mode mismatch) only has advisor_name_text.
            advisor_query = row.advisor_name_or_email if mode == "future" else row.advisor_name_text
            if row.resolved_advisor_id and row.resolved_advisor_id in profiles_by_id:
                advisor_id = row.resolved_advisor_id
            else:
                advisor_id = _resolve_advisor_match(profiles_by_email, profiles_by_name, advisor_query)
            if not advisor_id:
                problems.append({"type": "advisor_unresolved", "detail": f"לא נמצא יועץ תואם ל-'{advisor_query or ''}'",
                                 "raw_value": (advisor_query or "").strip(),
                                 "suggested_advisor_id": _suggest_advisor_match(profiles, advisor_query)})
        elif mode == "past" and advisor_link_mode == "link":
            # The past file's advisor column is advisor_name_text (a row of a past file can be
            # future-dated — effective_mode — and then still carries only this column).
            if row.resolved_advisor_id and row.resolved_advisor_id in profiles_by_id:
                advisor_id = row.resolved_advisor_id
            elif not row.advisor_keep_text and (row.advisor_name_text or "").strip():
                advisor_id = _resolve_advisor_match(profiles_by_email, profiles_by_name, row.advisor_name_text)
                if not advisor_id:
                    problems.append({"type": "advisor_unmatched_past",
                                     "detail": f"לא נמצא משתמש תואם ל-'{row.advisor_name_text.strip()}' — יש לבחור משתמש או לשמור כטקסט חופשי",
                                     "raw_value": row.advisor_name_text.strip(),
                                     "suggested_advisor_id": _suggest_advisor_match(profiles, row.advisor_name_text)})

        stage_scope = _normalize_stage_scope(row.stage_scope)
        # Only required for future meetings — a past-documentation row doesn't need this
        # structure forced onto it, same philosophy as the free-copy status/service/location
        # fields (past = pure record-keeping, future = needs real structure for automations).
        if school and school.get("stage") == "sheshshnati" and not stage_scope and effective_mode == "future":
            problems.append({"type": "stage_scope_ambiguous", "detail": 'בית ספר שש-שנתי — יש לבחור היקף פגישה (תיכון/חט"ב/שתיהן)'})

        # Time resolution: start_time always goes through the tolerant parser (AM/PM etc.).
        # end_time either comes directly from the file, or — when the batch used the
        # duration-based mapping instead — is computed from start_time + a duration-hours
        # value. Either way, an empty result is fine (a meeting can be saved without an end
        # time); only a genuinely unparseable *non-empty* value is a blocking problem, mirroring
        # invalid_date but never blocking on absence the way invalid_date does (meeting_date is
        # foundational to academic-year/past-future classification, times are not).
        resolved_start_time = _parse_import_time(row.resolved_start_time_override) or _parse_import_time(row.start_time)
        if not resolved_start_time and (row.resolved_start_time_override or row.start_time):
            problems.append({"type": "invalid_time_start", "detail": f"לא ניתן לפענח את שעת ההתחלה '{row.start_time or ''}' — יש להזין שעה תקינה"})

        resolved_end_time = None
        if row.end_time or row.resolved_end_time_override:
            resolved_end_time = _parse_import_time(row.resolved_end_time_override) or _parse_import_time(row.end_time)
            if not resolved_end_time:
                problems.append({"type": "invalid_time_end", "detail": f"לא ניתן לפענח את שעת הסיום '{row.end_time or ''}' — יש להזין שעה תקינה"})
        elif resolved_start_time:
            planned_h = _resolve_import_duration_hours(row.planned_duration_hours)
            actual_h = _resolve_import_duration_hours(row.actual_duration_hours)
            primary_h, fallback_h = (actual_h, planned_h) if duration_priority == "actual_first" else (planned_h, actual_h)
            chosen_h = primary_h if primary_h is not None else fallback_h
            if chosen_h is not None:
                resolved_end_time = _compute_end_time_from_duration(resolved_start_time, chosen_h)

        if effective_mode == "future" and advisor_id and true_date and resolved_start_time and resolved_end_time:
            if advisor_id in advisor_prefetch_unavailable:
                # Already confirmed un-checkable for this advisor during the batch pre-fetch —
                # retrying live here would just repeat the identical failure for every one of
                # this advisor's rows. Same "can't check -> don't claim a conflict" semantics
                # _check_meeting_conflict itself falls back to when get_freebusy returns None.
                has_conflict = False
            else:
                try:
                    has_conflict = graph_client._check_meeting_conflict(
                        db, org_id, advisor_id,
                        {"meeting_date": true_date.isoformat(), "start_time": resolved_start_time, "end_time": resolved_end_time},
                        None,
                        prefetched_blocks=advisor_blocks_cache.get(advisor_id),
                    )
                except Exception as exc:
                    logger.warning("meeting import conflict check failed (non-fatal): %s", exc)
                    has_conflict = False
            if has_conflict and not row.accept_conflict:
                problems.append({"type": "calendar_conflict", "detail": "קיימת התנגשות ביומן ה-Outlook של היועץ בטווח השעות שצוין"})

        if school and true_date and resolved_start_time:
            key = (school["id"], true_date.isoformat(), resolved_start_time)
            if key in existing_keys and not row.accept_duplicate:
                problems.append({"type": "possible_duplicate", "detail": "קיימת כבר פגישה עם אותו בית ספר, תאריך ושעת התחלה"})

        # Free-text status / meeting_type / meeting_service_type that neither the synonym table
        # nor a user mapping (override) can turn into a canonical value → surface it so the org
        # maps it once in the "unrecognized values" step. "__keep__" = the user chose to keep
        # the raw text as-is (still counts as resolved).
        for raw_val, prob_type, field_label, override_val, normalizer in (
            (row.status, "unrecognized_status", "סטטוס", row.status_override, normalize_meeting_status),
            (row.meeting_type, "unrecognized_meeting_type", "מיקום", row.meeting_type_override, normalize_meeting_type),
            (row.meeting_service_type, "unrecognized_service_type", "סוג", row.meeting_service_type_override, normalize_meeting_service_type),
        ):
            if not (raw_val or "").strip():
                continue
            if override_val:  # user already mapped it or chose to keep it
                continue
            if normalizer(raw_val) is not None:
                continue
            problems.append({
                "type": prob_type,
                "detail": f"הערך '{raw_val}' בעמודת '{field_label}' אינו מזוהה — יש למפות אותו לקטגוריה מוכרת",
                "raw_value": str(raw_val).strip(),
            })

        # Participant-role column ("מנהל", "מנהלנית, אחראי כספים", ...) — each comma-separated
        # token resolves to a contact key (principal/secretary/finance/extra_N) specific to THIS
        # row's school, via a user override (set in the problems screen) or the synonym table.
        # Unmatched tokens become 'unrecognized_participant_role' problems carrying school_id,
        # since the same raw text can mean different things (or nothing) at different schools —
        # see MeetingImportProblemsModal.jsx's per-school grouping for why that's necessary.
        resolved_participants = []
        if school and (row.participant_roles or "").strip():
            overrides = row.participant_role_overrides or {}
            for raw_token in str(row.participant_roles).split(","):
                token = raw_token.strip()
                if not token:
                    continue
                role_key = overrides.get(token) or resolve_participant_role_token(token, school)
                if role_key == "__ignore__":
                    continue
                contact = _participant_from_role_key(school, role_key) if role_key else None
                if not contact:
                    # Either the token matched nothing, or it matched a role that has no
                    # contact info on file for THIS school (e.g. "מנהל" recognized, but
                    # principal_name is empty on the school card) — either way, nothing can be
                    # added automatically, so surface it the same way for the user to resolve.
                    detail = (
                        f"התפקיד '{token}' זוהה אך לא נמצאו פרטי קשר עבורו בכרטיס בית הספר {school.get('name') or ''}"
                        if role_key else
                        f"התפקיד '{token}' אינו מזוהה עבור בית הספר {school.get('name') or ''} — יש למפות אותו לאיש קשר מוכר"
                    )
                    problems.append({
                        "type": "unrecognized_participant_role",
                        "detail": detail,
                        "raw_value": token,
                        "school_id": school["id"],
                    })
                    continue
                resolved_participants.append(contact)

        results.append({
            "row_index": row.row_index,
            "data": {
                **row.model_dump(),
                "resolved_school_id": school["id"] if school else None,
                "resolved_school_name": school.get("name") if school else None,
                "resolved_advisor_id": advisor_id,
                "resolved_advisor_name": profiles_by_id.get(advisor_id, {}).get("full_name") if advisor_id else None,
                "effective_mode": effective_mode,
                "academic_year": academic_year,
                "true_date": true_date.isoformat() if true_date else None,
                "stage_scope_normalized": stage_scope,
                "resolved_participants": resolved_participants,
                "resolved_start_time": resolved_start_time,
                "resolved_end_time": resolved_end_time,
            },
            "problems": problems,
        })

    schools_contacts = {}
    for r in results:
        for p in r["problems"]:
            if p["type"] != "unrecognized_participant_role":
                continue
            sid = p["school_id"]
            if sid in schools_contacts:
                continue
            s = schools_by_id.get(sid)
            if s:
                schools_contacts[sid] = {"symbol": s.get("symbol"), "name": s.get("name"), "options": _school_contact_options(s)}

    return results, schools_contacts


@router.post("/meetings/import/validate")
def validate_meeting_import(body: MeetingImportValidateIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_manager(user)
    results, schools_contacts = None, {}
    for attempt in range(2):
        try:
            db = get_admin_client()
            results, schools_contacts = _run_meeting_import_validation(db, user["org_id"], body.mode, body.rows, body.duration_priority,
                                                                        body.advisor_link_mode)
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("validate_meeting_import attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("validate_meeting_import failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    ok_count = sum(1 for r in results if not r["problems"])
    problem_count = len(results) - ok_count
    return {"rows": results, "ok_count": ok_count, "problem_count": problem_count, "schools_contacts": schools_contacts}


def _import_meeting_notes(db, notes: list[dict], user: dict, import_batch_id: str) -> list[dict]:
    """Adds each imported row's "הערות" as a note in the meeting's notes window (meeting_notes) —
    meetings.notes, still written for the Excel export, is shown nowhere. No author: the text came
    from the org's file, not from a user (same as the 2026-09-10 backfill). Non-fatal: on failure
    the text is still in meetings.notes. Returns the note_added activity events to log."""
    events: list[dict] = []
    for i in range(0, len(notes), 500):
        chunk = [{**n, "group_id": str(uuid4()), "author_id": None} for n in notes[i:i + 500]]
        try:
            rows = db.table("meeting_notes").insert(chunk).execute().data or []
        except Exception as exc:
            logger.warning("meeting import: adding %d notes to the notes window failed (non-fatal): %s", len(chunk), exc)
            continue
        events.extend(dict(
            meeting_id=r["meeting_id"], school_id=r["school_id"], org_id=user["org_id"],
            actor_id=user["id"], actor_type="user", source="import", action="note_added",
            meta={"content": r["content"], "note_id": r["id"], "import_batch_id": import_batch_id},
        ) for r in rows)
    return events


@router.post("/meetings/import/commit")
def commit_meeting_import(body: MeetingImportCommitIn, user: Annotated[dict, Depends(get_current_user)],
                          background_tasks: BackgroundTasks):
    _require_manager(user)
    db = get_admin_client()
    active_rows = [r for r in body.rows if not r.excluded]
    revalidated, _schools_contacts = _run_meeting_import_validation(db, user["org_id"], body.mode, active_rows, body.duration_priority,
                                                                    body.advisor_link_mode)

    unresolved_row_indexes = []
    for row, val in zip(active_rows, revalidated):
        remaining = []
        for p in val["problems"]:
            t = p["type"]
            if t == "school_not_found" and row.school_id:
                continue
            if t == "invalid_time_start" and row.resolved_start_time_override:
                continue
            if t == "invalid_time_end" and row.resolved_end_time_override:
                continue
            if t == "academic_year_out_of_range" and row.academic_year_override in ACADEMIC_YEARS:
                continue
            if t == "mode_date_mismatch" and row.accept_mode_mismatch:
                continue
            if t == "advisor_unresolved" and row.resolved_advisor_id:
                continue
            if t == "advisor_unmatched_past" and (row.resolved_advisor_id or row.advisor_keep_text):
                continue
            if t == "stage_scope_ambiguous" and row.stage_scope:
                continue
            if t == "calendar_conflict" and row.accept_conflict:
                continue
            if t == "possible_duplicate" and row.accept_duplicate:
                continue
            if t == "unrecognized_status" and row.status_override:
                continue
            if t == "unrecognized_meeting_type" and row.meeting_type_override:
                continue
            if t == "unrecognized_service_type" and row.meeting_service_type_override:
                continue
            remaining.append(p)
        if remaining:
            unresolved_row_indexes.append(row.row_index)
    if unresolved_row_indexes:
        raise HTTPException(status_code=400, detail={
            "code": "unresolved_problems",
            "message": f"{len(unresolved_row_indexes)} שורות בקבוצה זו עדיין מכילות בעיות שלא טופלו",
            "row_indexes": unresolved_row_indexes,
        })

    import_batch_id = body.import_batch_id or str(uuid4())
    imported, past_count, future_count, future_unqueued = 0, 0, 0, 0
    # Past rows saved with their "יועץ מבצע" as free text only — downloadable as Excel at the end.
    free_text_advisor_rows: list[dict] = []
    errors: list[str] = []
    activity_events: list[dict] = []
    # The file's "הערות" column — shown in the meeting's notes window (📝), see _import_meeting_notes.
    import_notes: list[dict] = []

    for row, val in zip(active_rows, revalidated):
        data_ctx = val["data"]
        try:
            school_id = row.school_id or data_ctx.get("resolved_school_id")
            if not school_id:
                errors.append(f"שורה {row.row_index}: לא נמצא בית ספר")
                continue
            # NEVER fall back to the raw row.meeting_date string here — it may be a value
            # _parse_import_date couldn't understand (that's exactly what "invalid_date" means),
            # and an unparsed string reaching a DATE column fails at the DB layer with a cryptic
            # Postgres error instead of a clean, actionable one. If validation didn't resolve a
            # real true_date, this row must be treated as a failure, not silently inserted.
            true_date = data_ctx.get("true_date")
            if not true_date:
                errors.append(f"שורה {row.row_index}: לא ניתן לפענח את התאריך '{row.meeting_date or ''}'")
                continue
            academic_year = (row.academic_year_override if row.academic_year_override in ACADEMIC_YEARS else None) or data_ctx.get("academic_year") or DEFAULT_ACADEMIC_YEAR
            stage_scope = _normalize_stage_scope(row.stage_scope) or data_ctx.get("stage_scope_normalized")
            # Same rule as true_date above: never fall back to the raw row.start_time/end_time —
            # those may be unparsed AM/PM text or a raw duration column, not a real "HH:MM"
            # value. data_ctx already carries the fully resolved (parsed / override / computed
            # from duration) values from _run_meeting_import_validation.
            resolved_start_time = data_ctx.get("resolved_start_time")
            resolved_end_time = data_ctx.get("resolved_end_time")

            # Role-based matches (from the "תפקיד/י משתתפים" column — e.g. "מנהל, מנהלנית"
            # resolved against this school's actual contacts) come first, additively alongside
            # the free-text participant_name/phone/email fallback below — the two are
            # independent, not mutually exclusive.
            participants = list(data_ctx.get("resolved_participants") or [])
            if row.participant_name or row.participant_phone or row.participant_email:
                participants.append({
                    "key": "extra:import",
                    "name": row.participant_name or "",
                    "phone": row.participant_phone or None,
                    "email": row.participant_email or None,
                })

            effective_mode = data_ctx.get("effective_mode") or body.mode
            # The file's status column reflects what the org filled in assuming the mode they
            # ORIGINALLY picked (e.g. "בוצעה" throughout a file meant as past documentation) —
            # but effective_mode is the row's TRUE classification (its real date vs today),
            # which can differ once a mode_date_mismatch problem was accepted. A row that is
            # truly in the future can't already be "completed" (and would wrongly go through
            # calendar sync as if scheduling a real future meeting while marked done); a row
            # truly in the past can't still be "scheduled" (pending). Neutral statuses that are
            # valid regardless of timing (cancelled/postponed/other) are left untouched.
            # Free-text status / מיקום / סוג from the Excel file are turned into the app's
            # canonical values here (user mapping > synonym table > raw text), so every filter,
            # stat and automation that assumes canonical values works for imported meetings too.
            # The exact original wording is preserved in `import_raw` (nothing is lost).
            row_status = _resolve_import_label(row.status, row.status_override, normalize_meeting_status)
            final_meeting_type = _resolve_import_label(row.meeting_type, row.meeting_type_override, normalize_meeting_type)
            final_service_type = _resolve_import_label(row.meeting_service_type, row.meeting_service_type_override, normalize_meeting_service_type)
            import_raw = {
                "status": row.status,
                "meeting_type": row.meeting_type,
                "meeting_service_type": row.meeting_service_type,
            }
            if row.advisor_name_text:
                import_raw["advisor"] = row.advisor_name_text
            if effective_mode == "future" and row_status == "completed":
                row_status = "scheduled"
            elif effective_mode == "past" and row_status == "scheduled":
                row_status = "completed"

            if effective_mode == "past":
                # Linked only when the import asked for it (advisor_link_mode="link") — the
                # validation then matched the text or the user picked a user. A past meeting
                # with an advisor triggers nothing (no Outlook sync / reminders below).
                # data_ctx only — the validation kept row.resolved_advisor_id only if it's a user of
                # this org; the raw request value is never trusted.
                past_advisor_id = data_ctx.get("resolved_advisor_id") if body.advisor_link_mode == "link" else None
                insert_data = {
                    "school_id": school_id,
                    "created_by": user["id"],
                    "status": row_status or "completed",
                    "meeting_type": final_meeting_type or "remote",
                    "meeting_service_type": final_service_type,
                    "stage_scope": stage_scope,
                    "advisor_ids": [past_advisor_id] if past_advisor_id else [],
                    "advisor_name_text": None if past_advisor_id else row.advisor_name_text,
                    "participants": participants,
                    "notes": row.notes,
                    "reminder_enabled": False,
                    "academic_year": academic_year,
                    "created_via": "import",
                    "import_batch_id": import_batch_id,
                    "import_raw": import_raw,
                }
                if true_date: insert_data["meeting_date"] = true_date
                if resolved_start_time: insert_data["start_time"] = resolved_start_time
                if resolved_end_time: insert_data["end_time"] = resolved_end_time
                past_res = db.table("meetings").insert(insert_data).execute()
                if past_res.data and (row.notes or "").strip():
                    import_notes.append({"meeting_id": past_res.data[0]["id"], "school_id": school_id,
                                         "content": row.notes.strip()})
                if past_res.data and not past_advisor_id and (row.advisor_name_text or "").strip():
                    free_text_advisor_rows.append({
                        "row_index": row.row_index,
                        "reason": ("keep_text" if row.advisor_keep_text else "no_match")
                                  if body.advisor_link_mode == "link" else "text_mode",
                    })
                if past_res.data:
                    activity_events.append(dict(
                        meeting_id=past_res.data[0]["id"], school_id=school_id, org_id=user["org_id"],
                        actor_id=user["id"], actor_type="user", source="import", action="created",
                        after=past_res.data[0], meta={"import_batch_id": import_batch_id},
                    ))
                imported += 1
                past_count += 1
            else:
                # Validated value only (an org user) — never the raw row.resolved_advisor_id.
                advisor_id = data_ctx.get("resolved_advisor_id")
                # Reminder auto-enable is deliberately scoped to ROLE-MATCHED participants only
                # (data_ctx["resolved_participants"] — pulled from the school's own verified
                # contact fields, same source create_meeting's toggle already trusts), never to
                # the free-text participant_name/phone/email columns above. A typo in a
                # spreadsheet email column would otherwise risk silently emailing a reminder to
                # the wrong address, with no one reviewing each of potentially hundreds of
                # imported rows the way a single manual creation is naturally reviewed. Same
                # eligibility function create_meeting/update_meeting use — see
                # _org_reminders_default_on / _reminder_eligible.
                reminder_enabled = _reminder_eligible(
                    true_date, data_ctx.get("resolved_participants") or [], _org_reminders_default_on(db, school_id)
                )
                insert_data = {
                    "school_id": school_id,
                    "created_by": user["id"],
                    "status": row_status or "scheduled",
                    "reminder_enabled": reminder_enabled,
                    "participants": participants,
                    "academic_year": academic_year,
                    "meeting_type": final_meeting_type or "remote",
                    "advisor_ids": [advisor_id] if advisor_id else [],
                    "created_via": "import",
                    "import_batch_id": import_batch_id,
                    "import_raw": import_raw,
                }
                if true_date: insert_data["meeting_date"] = true_date
                if resolved_start_time: insert_data["start_time"] = resolved_start_time
                if resolved_end_time: insert_data["end_time"] = resolved_end_time
                if final_service_type is not None: insert_data["meeting_service_type"] = final_service_type
                if row.notes: insert_data["notes"] = row.notes
                if stage_scope is not None: insert_data["stage_scope"] = stage_scope

                res = db.table("meetings").insert(insert_data).execute()
                meeting = res.data[0]
                if (row.notes or "").strip():
                    import_notes.append({"meeting_id": meeting["id"], "school_id": school_id,
                                         "content": row.notes.strip()})
                activity_events.append(dict(
                    meeting_id=meeting["id"], school_id=school_id, org_id=user["org_id"],
                    actor_id=user["id"], actor_type="user", source="import", action="created",
                    after=meeting, meta={"import_batch_id": import_batch_id},
                ))
                if advisor_id:
                    # Calendar sync for imported future meetings is queued, not sent inline —
                    # a bulk import can contain hundreds/thousands of rows, and calling Graph
                    # once per row synchronously here risks Microsoft Graph throttling (429) and
                    # request timeouts. process_calendar_sync_queue() drains this at a safe,
                    # per-advisor-paced rate. See _sync_new_meeting_calendar for the single-meeting
                    # (non-import) path, which still syncs inline since it's just one call.
                    try:
                        db.table("meeting_calendar_sync_queue").insert({
                            "import_batch_id": import_batch_id,
                            "meeting_id": meeting["id"],
                            "advisor_id": advisor_id,
                            "school_id": school_id,
                            "org_id": user["org_id"],
                        }).execute()
                    except Exception as exc:
                        logger.warning("meeting import row %s: failed to queue calendar sync: %s", row.row_index, exc)
                        future_unqueued += 1
                else:
                    # No advisor resolved for this row — the meeting is still imported, but
                    # nothing will ever create an Outlook event for it (sync_meeting_create
                    # requires at least one advisor_id). Counted separately so the user isn't
                    # left thinking every "future" meeting got (or will get) a calendar invite.
                    future_unqueued += 1
                imported += 1
                future_count += 1
        except Exception as exc:
            logger.warning("meeting import row %s failed: %s", row.row_index, exc)
            errors.append(f"שורה {row.row_index}: {str(exc)}")

    # Imported meetings of the current year's days that already came get their calls, in the
    # background — one provider pull per day, not per meeting (older history is left alone).
    year_start = get_academic_year_date_range(DEFAULT_ACADEMIC_YEAR)[0].isoformat()
    call_days = {
        (e["school_id"], e["after"]["meeting_date"]) for e in activity_events
        if (e["after"].get("meeting_date") or "") >= year_start
    }
    if call_days:
        background_tasks.add_task(_sync_school_days_calls, user["org_id"], call_days)
    activity_events.extend(_import_meeting_notes(db, import_notes, user, import_batch_id))
    meeting_activity.log_meeting_activity_bulk(db, activity_events)
    return {
        "imported": imported, "past": past_count, "future": future_count, "errors": errors,
        "future_unqueued": future_unqueued,
        "free_text_advisor_rows": free_text_advisor_rows,
        "import_batch_id": import_batch_id if future_count else None,
    }


@router.post("/meetings/process-calendar-sync-queue")
def process_calendar_sync_queue(request: Request):
    """Cron-triggered (same GitHub Actions convention as process-booking-email-queue). Drains
    the future-meeting-import calendar-sync queue at a safe, per-advisor-paced rate so a bulk
    import of hundreds/thousands of meetings never approaches Microsoft Graph's throttling limit
    (4 requests/sec per app per mailbox, per Microsoft's docs — this stays far below that).
    Different advisors are different Outlook mailboxes with independent limits, so processing
    round-robins across advisors (one row per advisor per round) rather than draining one
    advisor's backlog before starting the next — this is what gives "parallel per advisor"
    pacing without needing real thread/async concurrency against the shared Supabase client
    (see Architecture Invariant #8 — ThreadPoolExecutor against the singleton is forbidden).
    Bounded to a fixed wall-clock budget per invocation so it never risks Render's request
    timeout; the cron re-invokes this frequently, so a large batch simply drains over many
    invocations (potentially hours for a very large import) rather than one long request.
    A row whose sync attempt fails with a transient-looking error (throttling/5xx/network —
    see graph_client._is_retryable_graph_error) goes back to 'pending' instead of 'failed', so
    it's retried on a later tick rather than needing a synchronous in-request retry/backoff —
    up to MAX_ROW_ATTEMPTS attempts before it's surfaced as a permanent failure. A row whose
    failure looks permanent (advisor not connected, bad request, etc.) is marked 'failed'
    immediately, since waiting won't change the outcome."""
    if not CRON_SECRET or request.headers.get("X-Cron-Secret") != CRON_SECRET:
        raise HTTPException(status_code=401, detail="unauthorized")

    db = get_admin_client()
    MAX_RUNTIME_SECONDS = 30
    PER_ADVISOR_MIN_INTERVAL = 2.0  # seconds between two Graph calls for the SAME advisor — well under the 4/sec Graph limit
    MAX_ROW_ATTEMPTS = 4  # ~20 minutes of retries at this cron's 5-minute cadence before giving up and surfacing as a permanent failure
    started = time.monotonic()

    # Self-heal rows orphaned by a worker crash/restart mid-processing (no in-memory state is
    # ever relied on — see Architecture Invariant #1 — so a stuck 'processing' row just means
    # a previous invocation died before it could record the outcome; safe to retry).
    try:
        db.table("meeting_calendar_sync_queue").update({"status": "pending"}).eq(
            "status", "processing"
        ).lt("attempted_at", (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()).execute()
    except Exception as exc:
        logger.warning("process_calendar_sync_queue: stuck-row recovery failed (non-fatal): %s", exc)

    pending = (
        db.table("meeting_calendar_sync_queue")
        .select("*")
        .eq("status", "pending")
        .order("created_at")
        .limit(500)
        .execute()
        .data or []
    )

    by_advisor: dict[str, list[dict]] = {}
    for row in pending:
        by_advisor.setdefault(row["advisor_id"], []).append(row)
    cursor = {advisor_id: 0 for advisor_id in by_advisor}
    last_call_at: dict[str, float] = {}

    sent, failed = 0, 0
    advisor_ids = list(by_advisor.keys())
    made_progress = True
    while made_progress and (time.monotonic() - started) < MAX_RUNTIME_SECONDS:
        made_progress = False
        for advisor_id in advisor_ids:
            rows = by_advisor[advisor_id]
            idx = cursor[advisor_id]
            if idx >= len(rows):
                continue
            if (time.monotonic() - started) >= MAX_RUNTIME_SECONDS:
                break
            last = last_call_at.get(advisor_id)
            if last is not None:
                wait = PER_ADVISOR_MIN_INTERVAL - (time.monotonic() - last)
                if wait > 0:
                    time.sleep(wait)
            row = rows[idx]
            cursor[advisor_id] += 1
            last_call_at[advisor_id] = time.monotonic()
            made_progress = True
            attempts_so_far = row.get("attempts", 0) + 1

            try:
                # Fresh client per row (Architecture Invariant #5) — if the shared httpx client
                # goes stale mid-run, this row's exception handler resets it so the NEXT row
                # (not just a later cron tick) can recover within the same invocation.
                row_db = get_admin_client()

                # Atomic claim: only proceed if THIS call actually flipped pending->processing.
                # If update_result.data is empty, another (overlapping) invocation already
                # claimed this row first — skip it rather than processing it a second time,
                # which is what let two invocations' terminal writes race on the same row.
                claim = row_db.table("meeting_calendar_sync_queue").update({
                    "status": "processing", "attempts": attempts_so_far, "attempted_at": "now()",
                }).eq("id", row["id"]).eq("status", "pending").execute()
                if not claim.data:
                    continue

                def _finalize(fields: dict) -> None:
                    # Guarded on status='processing' (still held by THIS invocation) so a
                    # straggling write from another invocation that raced us for this same row
                    # can never downgrade/overwrite a terminal status we already set — this is
                    # what makes 'sent' truly terminal and prevents a synced meeting from being
                    # silently flipped back to 'pending' and re-synced (a real duplicate Outlook
                    # event otherwise, since sync_meeting_create has no idempotency check).
                    row_db.table("meeting_calendar_sync_queue").update({
                        **fields, "attempted_at": "now()",
                    }).eq("id", row["id"]).eq("status", "processing").execute()

                meeting_rows = row_db.table("meetings").select(
                    "id, school_id, meeting_date, start_time, end_time, notes, participants, "
                    "advisor_ids, primary_contact_key, meeting_service_type, calendar_sync"
                ).eq("id", row["meeting_id"]).execute().data
                if not meeting_rows:
                    _finalize({"status": "skipped", "error_message": "הפגישה נמחקה"})
                    continue
                meeting = meeting_rows[0]

                synced, error, retryable = _do_sync_new_meeting_calendar(row_db, row["org_id"], row["school_id"], meeting)
                if synced:
                    _finalize({"status": "sent", "error_message": None})
                    sent += 1
                elif retryable and attempts_so_far < MAX_ROW_ATTEMPTS:
                    # Transient-looking failure (throttling/5xx/network/lock contention) with
                    # attempts to spare — go back to 'pending' so a later cron tick retries it
                    # naturally, instead of sleeping/retrying synchronously inside this request.
                    # error_message is still recorded so the progress window can show *why* a
                    # row is taking a while, even though it isn't a final failure yet.
                    _finalize({"status": "pending", "error_message": error})
                else:
                    _finalize({"status": "failed", "error_message": error})
                    failed += 1
            except Exception as exc:
                logger.warning("process_calendar_sync_queue: row %s failed: %s", row["id"], exc)
                reset_admin_client()
                try:
                    final = attempts_so_far >= MAX_ROW_ATTEMPTS
                    get_admin_client().table("meeting_calendar_sync_queue").update({
                        "status": "failed" if final else "pending", "attempted_at": "now()", "error_message": str(exc),
                    }).eq("id", row["id"]).eq("status", "processing").execute()
                    if final:
                        failed += 1
                except Exception as log_exc:
                    logger.error("process_calendar_sync_queue: failed to mark row %s failed: %s", row["id"], log_exc)
                    failed += 1

    return {"ok": True, "sent": sent, "failed": failed, "pending_total": len(pending)}


_CALENDAR_SYNC_STATUS_UNAVAILABLE = {
    "total": 0, "done": 0, "is_complete": False, "counts": {}, "failed_rows": [], "unavailable": True,
}
_CALENDAR_SYNC_STATUS_NOT_FOUND = {
    "total": 0, "done": 0, "is_complete": True, "counts": {}, "failed_rows": [], "not_found": True,
}


@router.get("/meetings/import/{batch_id}/calendar-sync-status")
def get_calendar_sync_status(batch_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Polled every few seconds by the frontend's minimizable calendar-sync progress window
    (see CalendarSyncContext.jsx) to show exactly how many of a meeting import's calendar-sync
    rows are pending/sent/failed/skipped, and the reason for each failure. Per Architecture
    Invariant #9 (endpoints polled periodically for non-critical UI state must never raise),
    this always returns 200 with a safe payload — `unavailable: true` on a transient DB error
    (frontend keeps polling), `not_found: true` with `is_complete: true` when the batch has no
    queue rows at all (frontend's existing is_complete check naturally stops polling instead of
    retrying forever against a batch that will never produce rows — e.g. every future-mode row
    in that import lacked a resolved advisor, so none were ever queued)."""
    _require_manager(user)
    rows = None
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("meeting_calendar_sync_queue")
                .select("id, meeting_id, advisor_id, school_id, status, error_message, attempts")
                .eq("import_batch_id", batch_id)
                .eq("org_id", user["org_id"])
                .execute()
                .data or []
            )
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_calendar_sync_status attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_calendar_sync_status failed after 2 attempts: %s", exc, exc_info=True)
                return _CALENDAR_SYNC_STATUS_UNAVAILABLE

    if not rows:
        return _CALENDAR_SYNC_STATUS_NOT_FOUND

    counts = {"pending": 0, "processing": 0, "sent": 0, "failed": 0, "skipped": 0}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1

    failures = [r for r in rows if r["status"] == "failed"]
    school_ids = list({r["school_id"] for r in failures})
    advisor_ids = list({r["advisor_id"] for r in failures})
    schools_map, advisors_map = {}, {}
    try:
        if school_ids:
            schools_map = {s["id"]: s["name"] for s in db.table("schools").select("id, name").in_("id", school_ids).execute().data or []}
        if advisor_ids:
            advisors_map = {p["id"]: p["full_name"] for p in db.table("profiles").select("id, full_name").in_("id", advisor_ids).execute().data or []}
    except Exception as exc:
        logger.warning("get_calendar_sync_status: school/advisor name enrichment failed (non-fatal): %s", exc)

    failed_rows = [{
        "meeting_id": r["meeting_id"],
        "school_name": schools_map.get(r["school_id"], ""),
        "advisor_name": advisors_map.get(r["advisor_id"], ""),
        "error_message": r["error_message"],
        "attempts": r["attempts"],
    } for r in failures]

    done = counts["sent"] + counts["failed"] + counts["skipped"]
    return {
        "total": len(rows), "done": done, "is_complete": done == len(rows),
        "counts": counts, "failed_rows": failed_rows,
    }


@router.post("/meetings/import/historical-schools")
def create_historical_schools_for_import(body: MeetingImportHistoricalSchoolsIn, user: Annotated[dict, Depends(get_current_user)]):
    """The meetings import's "take the unrecognized schools from the directory": each symbol
    resolves to the org's existing school with that symbol, else to the org's copy of the
    national directory entry (school_directory.adopt — an ordinary 'directory' school, open to
    everyone, its meetings on its card). A symbol the directory doesn't know is returned in
    `not_in_directory` and nothing is created — the row stays a problem (pick a school or skip).
    No separate "historical" school is created any more (they used to be born in the recycle bin,
    which locked them in the directory)."""
    _require_manager(user)
    db = get_admin_client()
    created: dict[str, str] = {}
    not_in_directory: list[str] = []
    errors: list[str] = []
    org_rows = db.table("organizations").select("directory_enabled").eq("id", user["org_id"]).execute().data or []
    directory_on = bool(org_rows and org_rows[0].get("directory_enabled"))
    symbols = list(dict.fromkeys((item.symbol or "").strip() for item in body.schools if (item.symbol or "").strip()))
    # Two lookups for the whole list; only a school the org doesn't have yet costs an adopt.
    existing_by_symbol: dict[str, dict] = {}
    entries: dict[str, str] = {}
    if symbols:
        rows = (
            db.table("schools").select("id, symbol, status").eq("org_id", user["org_id"])
            .in_("symbol", symbols).neq("status", "deleted").execute().data or []
        )
        for r in sorted(rows, key=lambda r: r["status"] == "pending_deletion"):  # a live school wins
            existing_by_symbol.setdefault(r["symbol"], r)
        if directory_on:
            entries = {
                r["symbol"]: r["id"]
                for r in db.table("school_directory").select("id, symbol").in_("symbol", symbols).execute().data or []
            }
    for symbol in symbols:
        try:
            existing = existing_by_symbol.get(symbol)
            if existing and existing["status"] != "pending_deletion":
                created[symbol] = existing["id"]
            elif symbol in entries:
                created[symbol] = school_directory.adopt(db, user["org_id"], entries[symbol], user["id"])["school_id"]
            elif existing:
                created[symbol] = existing["id"]  # a recycle-bin school the directory doesn't know
            else:
                not_in_directory.append(symbol)
        except Exception as exc:
            logger.warning("create_historical_schools_for_import failed for symbol %s: %s", symbol, exc)
            errors.append(f"סמל {symbol}: {str(exc)}")
    return {"created": created, "not_in_directory": not_in_directory, "errors": errors}


_IMPORT_LABEL_FIELDS = {
    "status": (MEETING_STATUS_VALUES, normalize_meeting_status),
    "meeting_type": (MEETING_TYPE_VALUES, normalize_meeting_type),
    "meeting_service_type": (MEETING_SERVICE_TYPE_VALUES, normalize_meeting_service_type),
}


def _org_school_ids(db, org_id: str) -> list[str]:
    rows = db.table("schools").select("id").eq("org_id", org_id).execute().data or []
    return [r["id"] for r in rows]


@router.get("/meetings/import/unrecognized-values")
def list_unrecognized_import_values(user: Annotated[dict, Depends(get_current_user)]):
    """Distinct non-canonical status / meeting_type / meeting_service_type values across the
    org's imported meetings, each with an occurrence count and a suggested canonical mapping
    (from the synonym table, may be null). Drives the standalone "map imported values" screen."""
    _require_manager(user)
    db = get_admin_client()
    school_ids = _org_school_ids(db, user["org_id"])
    out = {"status": [], "meeting_type": [], "meeting_service_type": []}
    if not school_ids:
        return out
    rows = _fetch_all_rows(
        db.table("meetings").select("status, meeting_type, meeting_service_type")
        .eq("created_via", "import").in_("school_id", school_ids)
    )
    for field, (canonical_values, normalizer) in _IMPORT_LABEL_FIELDS.items():
        counts: dict[str, int] = {}
        for m in rows:
            v = (m.get(field) or "").strip()
            if not v or v in canonical_values:
                continue
            counts[v] = counts.get(v, 0) + 1
        out[field] = [
            {"value": v, "count": c, "suggestion": normalizer(v)}
            for v, c in sorted(counts.items(), key=lambda kv: -kv[1])
        ]
    return out


class RemapImportValuesIn(BaseModel):
    # {field: {raw_value: canonical_value_or "__keep__"}}
    status: dict[str, str] | None = None
    meeting_type: dict[str, str] | None = None
    meeting_service_type: dict[str, str] | None = None


@router.post("/meetings/import/remap-values")
def remap_import_values(body: RemapImportValuesIn, user: Annotated[dict, Depends(get_current_user)]):
    """Bulk-rewrites free-text label values on the org's already-imported meetings to canonical
    values. The pre-existing raw value is kept in each row's `import_raw` (populated here for any
    row that doesn't have it yet — normally the one-time backfill has already done that)."""
    _require_manager(user)
    db = get_admin_client()
    school_ids = _org_school_ids(db, user["org_id"])
    if not school_ids:
        return {"updated": {}}
    updated: dict[str, int] = {}
    payload = {"status": body.status, "meeting_type": body.meeting_type, "meeting_service_type": body.meeting_service_type}
    for field, mapping in payload.items():
        if not mapping:
            continue
        canonical_values, _ = _IMPORT_LABEL_FIELDS[field]
        for raw_value, target in mapping.items():
            raw_value = (raw_value or "").strip()
            if not raw_value or not target or target == _KEEP_RAW:
                continue
            if target not in canonical_values:
                raise HTTPException(status_code=400, detail=f"ערך יעד לא חוקי '{target}' עבור השדה {field}")
            matched = _fetch_all_rows(
                db.table("meetings").select("id, school_id, status, meeting_type, meeting_service_type, import_raw")
                .eq("created_via", "import").in_("school_id", school_ids).eq(field, raw_value)
            )
            missing_raw = [m for m in matched if not m.get("import_raw")]
            if len(missing_raw) > 300:
                raise HTTPException(status_code=400, detail="יש להריץ תחילה את פעולת ה-backfill (יותר מדי שורות ללא גיבוי של הערך המקורי)")
            for m in missing_raw:
                db.table("meetings").update({"import_raw": {
                    "status": m.get("status"),
                    "meeting_type": m.get("meeting_type"),
                    "meeting_service_type": m.get("meeting_service_type"),
                }}).eq("id", m["id"]).execute()
            if matched:
                ids = [m["id"] for m in matched]
                activity_before = meeting_activity.fetch_tracked_many(db, ids)
                db.table("meetings").update({field: target}).in_("id", ids).execute()
                meeting_activity.log_meeting_activity_bulk(db, [dict(
                    meeting_id=m["id"], school_id=m.get("school_id"), org_id=user["org_id"],
                    actor_id=user["id"], actor_type="user", source="import_remap", action="updated",
                    before=activity_before.get(m["id"]), after={field: target},
                ) for m in matched])
            updated[f"{field}:{raw_value}"] = len(matched)
    return {"updated": updated}


_DIRECT_COORDINATION_SERVICE_TYPES = {
    "gefen": "גפן", "current": "שוטף", "gefen_current": "גפן+שוטף", "district": "מחוז", "takuma": "תקומה",
}
# Up to 5 hours: a combined "גפן+שוטף" meeting defaults to the sum of both lengths.
_DIRECT_COORDINATION_DURATIONS = set(range(30, 301, 15))


_EMAIL_FORMAT_RE = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")


def _email_maybe_sent(exc: Exception) -> bool:
    """The request reached the mail service but its answer never came back (timed out / cut off
    mid-response), so the email may have gone out. A failure to connect never sent anything."""
    import httpx
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return False
    return isinstance(exc, (httpx.ReadTimeout, httpx.WriteTimeout, httpx.RemoteProtocolError, httpx.ReadError))


def _booking_email_failure(exc: Exception, to_email: str) -> tuple[int, str]:
    """(status, message the manager can act on) for a booking-request email that wasn't sent:
    an address the mail service rejected (fix it in the card), the daily sending quota (try
    tomorrow), or a fault on our side (not their input — retrying right away won't help)."""
    from email_resend import ResendQuotaExceeded
    if isinstance(exc, ResendQuotaExceeded):
        return 503, ("הבקשה לא נשלחה: המערכת הגיעה למכסת שליחת המיילים היומית. "
                     "אפשר לשלוח את הבקשה שוב מחר.")
    response = getattr(exc, "response", None)
    if response is not None and response.status_code in (400, 422):
        try:
            message = str((response.json() or {}).get("message") or "")
        except ValueError:
            message = ""
        # Only the recipient field ("Invalid `to` field…") is the coordinator's address — not
        # `reply_to` (the advisor's) or `from` (ours).
        if "`to`" in message:
            return 400, (f"הבקשה לא נשלחה: שירות המיילים דחה את הכתובת של אחראי/ת התיאום ({to_email}), "
                         "כנראה בגלל טעות בכתובת. יש לבדוק ולתקן אותה בכרטיס בית הספר ואז לשלוח שוב.")
    return 503, ("הבקשה לא נשלחה בגלל תקלה במערכת, לא בגלל הפרטים שהוזנו. "
                 "אפשר לנסות שוב בעוד כמה דקות; אם זה חוזר, נא לפנות לתמיכה.")


@router.post("/{school_id}/meetings/direct-coordination")
def send_direct_coordination_request(
    school_id: str, body: DirectCoordinationIn, user: Annotated[dict, Depends(get_current_user)],
):
    """Sends a 'תיאום ישיר' email to the school's meeting_coordinator with a token-gated
    booking link covering one or more requested date ranges (one meeting request each),
    each with its own service type / advisors' availability / participants chosen up front
    by the manager. Mirrors the AI-agent bulk booking-link flow's building blocks
    (booking_token_logic.py / booking_logic.py / meeting_booking_router.py) but always mints
    a fresh token (no reuse) since this is a one-off targeted action, not a recurring batch.
    Also an advisor allowed to schedule other advisors' meetings ("הרשאות ניהול")."""
    if not _manages_others_meetings(get_admin_client(), user):
        raise HTTPException(status_code=403, detail="אין הרשאה")
    if not body.ranges:
        raise HTTPException(status_code=400, detail="יש להוסיף לפחות טווח תאריכים אחד")

    db = get_admin_client()

    school_res = db.table("schools").select("*").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_res.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    school = school_res.data[0]
    # יועץ מלווה "טרם הוגדר": a link offers an advisor's calendar — none for those meetings yet.
    if school.get("advisor_pending_types"):
        lists = {t: [r["advisor_id"] for r in db.table(table).select("advisor_id").eq("school_id", school_id).execute().data or []]
                 for t, table in _TYPED_ADVISOR_TABLES.items()}
        if advisor_pending.blocked_parts([r.meeting_service_type for r in body.ranges], lists, school["advisor_pending_types"]):
            raise HTTPException(status_code=400, detail={
                "code": "advisor_pending",
                "message": "היועץ המלווה של בית הספר טרם הוגדר — לא ניתן לשלוח קישור לקביעת פגישה. יש להגדיר יועץ מלווה בכרטיס בית הספר.",
            })

    import task_logic  # local import — task_logic imports from this module at module level

    # What the school reads in the email: its official directory name, never the org's nickname.
    official_school_name = school_directory.official_name(db, user["org_id"], school)

    def _resolve_slot(base: str, stage_scope: str | None) -> str | None:
        if base == "district" or school.get("stage") != "sheshshnati":
            return base
        if stage_scope == "chativa":
            return f"{base}_beinayim"
        if stage_scope == "tichon":
            return f"{base}_tichon"
        return None

    type_counts: dict[str, int] = {}
    advisor_ids_union: list[str] = []
    range_slots: list[str] = []
    for r in body.ranges:
        if not (1 <= len(r.date_segments) <= 10):
            raise HTTPException(status_code=400, detail="ניתן להוסיף בין 1 ל-10 טווחי תאריכים לכל פגישה")
        for seg in r.date_segments:
            if seg.start_date > seg.end_date:
                raise HTTPException(status_code=400, detail="טווח תאריכים לא תקין: תאריך ההתחלה מאוחר מתאריך הסיום")
        if r.meeting_service_type not in _DIRECT_COORDINATION_SERVICE_TYPES:
            raise HTTPException(status_code=400, detail="יש לבחור סוג פגישה (גפן/שוטף/גפן+שוטף/מחוז/תקומה) לכל טווח")
        if r.duration_minutes not in _DIRECT_COORDINATION_DURATIONS:
            raise HTTPException(status_code=400, detail="משך פגישה לא תקין")
        if r.min_free_window_minutes is not None and r.min_free_window_minutes not in slot_policy.MIN_FREE_WINDOW_OPTIONS:
            raise HTTPException(status_code=400, detail='ערך לא תקין בשאלה "שמירה על יומן יעיל"')
        if r.start_grid_minutes is not None and r.start_grid_minutes not in slot_policy.START_GRID_OPTIONS:
            raise HTTPException(status_code=400, detail='ערך לא תקין בשאלה "שעת התחלה של הפגישה"')
        if not r.participants:
            raise HTTPException(status_code=400, detail="יש לבחור לפחות משתתף אחד לכל טווח/פגישה")
        if not r.advisor_ids:
            raise HTTPException(status_code=400, detail="יש לבחור יועץ מבצע לכל פגישה")

        # Each range is one concrete meeting request, so it resolves to exactly ONE coordination
        # slot: takuma merges into gefen, district never splits by division, gefen/current split
        # into tichon/beinayim for six-year schools per stage_scope. gefen_current (a combined
        # meeting) goes to the "current" slot when both coordinators are the same person (or only
        # the שוטף one is set), to the "gefen" slot when only that one is set, and to the one the
        # manager picked (coordinator_type) when they are two different people.
        base = "gefen" if r.meeting_service_type == "takuma" else "current" if r.meeting_service_type == "gefen_current" else r.meeting_service_type
        slot = _resolve_slot(base, r.stage_scope)
        if slot is None:
            raise HTTPException(
                status_code=400,
                detail=f"יש לבחור חטיבה (תיכון/חט\"ב) עבור טווח מסוג {_DIRECT_COORDINATION_SERVICE_TYPES[r.meeting_service_type]} — בית ספר שש-שנתי",
            )
        if r.meeting_service_type == "gefen_current":
            gefen_slot = _resolve_slot("gefen", r.stage_scope)
            gefen_coord = _resolve_meeting_coordinator_for_slot(school, gefen_slot)
            current_coord = _resolve_meeting_coordinator_for_slot(school, slot)
            gefen_ok = bool(gefen_coord and gefen_coord.get("email"))
            current_ok = bool(current_coord and current_coord.get("email"))
            if gefen_ok and current_ok and gefen_coord["email"].strip().lower() != current_coord["email"].strip().lower():
                if r.coordinator_type not in ("gefen", "current"):
                    raise HTTPException(
                        status_code=400,
                        detail="לגפן ולשוטף מוגדרים אחראי/ת תיאום שונים — יש לבחור למי לשלוח את בקשת התיאום",
                    )
                if r.coordinator_type == "gefen":
                    slot = gefen_slot
            elif gefen_ok and not current_ok:
                slot = gefen_slot
        range_slots.append(slot)
        type_counts[r.meeting_service_type] = type_counts.get(r.meeting_service_type, 0) + 1
        for aid in r.advisor_ids:
            if aid not in advisor_ids_union:
                advisor_ids_union.append(aid)

    # Resolve the coordinator for each range's slot. A request can legitimately span multiple
    # slots with different coordinators (e.g. a six-year school with separate תיכון/ביניים
    # contacts) — exactly the scenario this feature exists to support — so we don't require a
    # single coordinator for the whole request; ranges are grouped by resolved coordinator email
    # below and one email is sent per group.
    missing_slot_labels = []
    invalid_emails = []
    range_coordinators: list[dict | None] = []
    for slot in range_slots:
        c = _resolve_meeting_coordinator_for_slot(school, slot)
        if not c or not (c.get("email") or "").strip():
            missing_slot_labels.append(_SLOT_LABELS.get(slot, slot))
        else:
            c = {**c, "email": c["email"].strip()}
            if not _EMAIL_FORMAT_RE.match(c["email"]) and c["email"] not in invalid_emails:
                invalid_emails.append(c["email"])
        range_coordinators.append(c)
    if missing_slot_labels:
        raise HTTPException(
            status_code=400,
            detail=f"יש להגדיר אחראי/ת לתיאום פגישות עם כתובת מייל עבור: {', '.join(missing_slot_labels)}",
        )
    if invalid_emails:
        # Caught before a link is minted or anything is sent.
        raise HTTPException(
            status_code=400,
            detail=f"כתובת המייל של אחראי/ת התיאום לא תקינה ({', '.join(invalid_emails)}). יש לתקן אותה בכרטיס בית הספר ואז לשלוח שוב.",
        )

    advisor_rows = (
        db.table("profiles").select("id, full_name, email")
        .eq("org_id", user["org_id"]).in_("id", advisor_ids_union).execute().data or []
    )
    if len(advisor_rows) != len(set(advisor_ids_union)):
        raise HTTPException(status_code=400, detail="אחד או יותר מהיועצים שנבחרו אינם תקינים")
    advisor_names_map = {a["id"]: (a.get("full_name") or a.get("email") or "") for a in advisor_rows}

    type_seen: dict[str, int] = {}
    ranges_data = []
    for i, r in enumerate(body.ranges):
        type_seen[r.meeting_service_type] = type_seen.get(r.meeting_service_type, 0) + 1
        base_label = f"פגישת {_DIRECT_COORDINATION_SERVICE_TYPES[r.meeting_service_type]}"
        label = base_label if type_counts[r.meeting_service_type] == 1 else f"{base_label} ({type_seen[r.meeting_service_type]})"
        segments = [s.model_dump() for s in r.date_segments]
        ranges_data.append({
            "key": f"r{i}-{secrets.token_urlsafe(6)}",
            # start_date/end_date kept as the overall min/max span — consumed as-is by code
            # that only needs the outer window (advisor-access check, token expiry calc), while
            # availability/freebusy computation in meeting_booking_router.py reads `segments`.
            "start_date": min(s["start_date"] for s in segments),
            "end_date": max(s["end_date"] for s in segments),
            "segments": segments,
            "service_type": r.meeting_service_type,
            "duration_minutes": r.duration_minutes,
            "label": label,
            "advisor_ids": r.advisor_ids,
            # A person picked both by name and as "מתאם פגישות" is invited once.
            "participants": _dedupe_participants_by_email([
                {k: v for k, v in p.model_dump().items() if k != "role_label" or v} for p in r.participants
            ]),
            "meeting_type": r.meeting_type,
            "allow_time_range_search": r.allow_time_range_search,
            "min_free_window_minutes": r.min_free_window_minutes,
            "start_grid_minutes": r.start_grid_minutes,
            "requested_upload_years": r.requested_upload_years,
        })

    # Group ranges by distinct resolved coordinator email — one email (and one booking token)
    # per distinct coordinator, each covering only that coordinator's own ranges.
    groups: dict[str, dict] = {}
    for i, c in enumerate(range_coordinators):
        g = groups.setdefault(c["email"], {"coordinator": c, "indices": []})
        g["indices"].append(i)

    import booking_logic
    import booking_token_logic

    booking_urls = []
    for email, g in groups.items():
        coordinator = g["coordinator"]
        group_ranges = [ranges_data[i] for i in g["indices"]]
        group_advisor_ids = list(dict.fromkeys(aid for i in g["indices"] for aid in body.ranges[i].advisor_ids))

        try:
            opted_out_map = task_logic.opted_out_recipients(db, DEFAULT_ACADEMIC_YEAR, {school_id: email})
        except Exception as exc:
            logger.warning("send_direct_coordination_request: opt-out lookup failed (non-fatal): %s", exc)
            opted_out_map = {}
        if school_id in opted_out_map:
            raise HTTPException(
                status_code=400,
                detail="לא ניתן לשלוח — בית הספר ביקש הסרה מרשימת התפוצה, עד שסטטוס הלקוח שלו יהפוך ל'פעיל'",
            )

        token_row = booking_token_logic.create_direct_booking_token(db, user["org_id"], school_id, group_advisor_ids, group_ranges)
        booking_url = f"{os.getenv('APP_URL', '')}/book/{token_row['token']}"
        opt_out_link = None
        client_status = resolve_inherited_year_admin(
            db, [school_id], DEFAULT_ACADEMIC_YEAR
        ).get(school_id, {}).get("client_status")
        if client_status != "active":
            email_lower = email.strip().lower()
            opt_out_link = f"{os.getenv('APP_URL', '')}/tasks/opt-out?email={email_lower}&token={task_logic.make_optout_token(email_lower)}"
        group_advisor_names = [advisor_names_map[aid] for aid in group_advisor_ids]
        html = booking_logic.build_direct_coordination_email_html(
            coordinator["name"], official_school_name, group_advisor_names, group_ranges, booking_url, opt_out_link,
        )
        subject = f"בקשה לתיאום פגישה - {official_school_name}"
        try:
            booking_logic.send_booking_request_email(user["org_id"], group_advisor_ids[0], email, subject, html)
        except Exception as exc:
            logger.error("send_direct_coordination_request: email send failed for school %s: %s", school_id, exc, exc_info=True)
            if _email_maybe_sent(exc):
                # The mail service may have accepted it before the answer was lost: the school may
                # hold this link, so it stays.
                status_code, detail = 503, ("לא התקבל אישור משירות המיילים על שליחת הבקשה, ולכן ייתכן שהיא כן נשלחה. "
                                            "לפני ששולחים שוב, כדאי לבדוק עם בית הספר אם המייל הגיע.")
            else:
                # Nobody received this link — it must not stay live as an open request.
                try:
                    db.table("meeting_booking_tokens").delete().eq("id", token_row["id"]).execute()
                except Exception as cleanup_exc:
                    logger.warning("send_direct_coordination_request: unsent token cleanup failed (non-fatal): %s", cleanup_exc)
                status_code, detail = _booking_email_failure(exc, email)
            if booking_urls:
                detail += " שימו לב: הבקשה לשאר אנשי הקשר כבר נשלחה בהצלחה."
            raise HTTPException(status_code=status_code, detail=detail)
        booking_urls.append(booking_url)

    return {"ok": True, "booking_urls": booking_urls}


@router.put("/{school_id}/meetings/{meeting_id}")
def update_meeting(school_id: str, meeting_id: str, body: MeetingIn, user: Annotated[dict, Depends(get_current_user)],
                   background_tasks: BackgroundTasks,
                   x_client_surface: Annotated[str | None, Header()] = None):
    db = get_admin_client()
    # Org check — the advisor branch below already validated ownership of the meeting
    # itself, but the owner/manager branch previously skipped any org check entirely,
    # letting a manager from org A update org B's meeting by school_id/meeting_id.
    school_check = db.table("schools").select("id, client_type").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    if client_entities.is_entity(school_check.data[0]) and "meeting_service_type" in body.model_fields_set:
        client_entities.check_meeting_service_type(body.meeting_service_type)
    is_manager = _manages_others_meetings(db, user)
    existing_advisor_ids: list[str] = []
    if not is_manager:
        # NOT .single() — that raises PGRST116 on zero matches (e.g. a nonexistent or
        # cross-school meeting_id, which is the normal/expected case here, not an error),
        # which would be misreported as a 503 instead of the intended 404.
        existing_rows = db.table("meetings").select("advisor_ids, advisor_id") \
            .eq("id", meeting_id).eq("school_id", school_id).execute().data
        existing_row = existing_rows[0] if existing_rows else None
        if not existing_row:
            raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
        existing_advisor_ids = existing_row.get("advisor_ids") or ([existing_row["advisor_id"]] if existing_row.get("advisor_id") else [])
        if user["id"] not in existing_advisor_ids:
            raise HTTPException(status_code=403, detail="אין לך הרשאה לערוך פגישה זו — הפגישה משויכת ליועץ אחר")
    data = {
        "participants": body.participants if body.participants is not None else [],
    }
    # status is written only when the client explicitly sent it, which MeetingRow does only
    # when the user changed it — otherwise a field autosave from a row that hasn't seen a
    # server-side auto-completion yet would silently flip the meeting back to 'scheduled'.
    if "status" in body.model_fields_set and body.status:
        data["status"] = body.status
    # reminder_enabled is deliberately NOT mirrored from the PUT body here — every field
    # autosave carries the row's current toggle value, so a save that races a server-side
    # auto-enable (below) would wipe it. The toggle itself writes via PATCH /meetings/{id}.
    # A PUT may still explicitly turn it ON (idempotent, safe); it can never turn it off.
    if body.reminder_enabled is True:
        data["reminder_enabled"] = True
    if body.meeting_date: data["meeting_date"] = body.meeting_date
    if body.start_time: data["start_time"] = body.start_time
    if body.end_time: data["end_time"] = body.end_time
    if body.meeting_type: data["meeting_type"] = body.meeting_type
    if body.meeting_service_type is not None: data["meeting_service_type"] = body.meeting_service_type
    if body.actual_duration: data["actual_duration"] = body.actual_duration
    if body.notes: data["notes"] = body.notes
    if body.academic_year: data["academic_year"] = body.academic_year
    if body.primary_contact_key is not None: data["primary_contact_key"] = body.primary_contact_key
    if body.stage_scope is not None: data["stage_scope"] = body.stage_scope
    if body.requested_upload_years is not None: data["requested_upload_years"] = body.requested_upload_years
    # An advisor-role user never changes the advisor list through a save: they join via
    # POST .../join and leave via POST .../leave. Coercing it to [self] here (the old
    # behavior) silently removed every other advisor — and their Outlook event — on any
    # field autosave after joining (2026-11-22/23). Rows of tabs loaded before the client
    # stopped sending unchanged advisor_ids still send it, so it's ignored, not rejected.
    # For owner/manager, the list is written only when the client sent it (MeetingRow sends
    # it only when the user changed it), so a stale row can't drop an advisor who joined.
    # (Rows carry a legacy null advisor_id, so "sent" means a list or a real id — never the null.)
    # advisor_ids takes precedence; fall back to legacy advisor_id
    requested_advisor_ids = body.advisor_ids if body.advisor_ids is not None else ([body.advisor_id] if body.advisor_id else None)
    if is_manager and requested_advisor_ids is not None:
        data["advisor_ids"] = _enforce_advisor_ids_for_role(db, user, requested_advisor_ids, "update_meeting")
    elif not is_manager and requested_advisor_ids is not None and sorted(requested_advisor_ids) != sorted(existing_advisor_ids):
        logger.warning(
            "advisor %s sent advisor_ids=%s on update_meeting %s — ignored, kept %s",
            user["id"], requested_advisor_ids, meeting_id, existing_advisor_ids,
        )

    # Auto-enable the reminder the first time a meeting becomes eligible for one (gains its
    # first participant, or a future date) — the whole point of the org "send reminders"
    # automation. Fires only on the not-eligible -> eligible transition, so a meeting the
    # user deliberately turned off (already eligible, still off) is left alone.
    if not data.get("reminder_enabled"):
        try:
            cur = db.table("meetings").select("reminder_enabled, participants, meeting_date") \
                .eq("id", meeting_id).eq("school_id", school_id).single().execute().data or {}
            if not cur.get("reminder_enabled"):
                org_on = _org_reminders_default_on(db, school_id)
                was = _reminder_eligible(cur.get("meeting_date"), cur.get("participants"), org_on)
                now = _reminder_eligible(
                    data.get("meeting_date") or cur.get("meeting_date"),
                    data.get("participants"), org_on,
                )
                if now and not was:
                    data["reminder_enabled"] = True
        except Exception as exc:
            logger.warning("update_meeting reminder auto-enable check failed (non-fatal): %s", exc)

    _apply_auto_complete_block(db, school_id, meeting_id, data, status_is_deliberate=bool(body.status_changed))
    activity_before = meeting_activity.fetch_tracked(db, meeting_id)
    try:
        res = db.table("meetings").update(data).eq("id", meeting_id).eq("school_id", school_id).execute()
        meeting = res.data[0] if res.data else {}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"שגיאת DB: {str(e)}")
    if meeting:
        meeting_activity.log_meeting_activity(
            db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
            actor_id=user["id"], actor_type="user", source=meeting_activity.client_surface(x_client_surface),
            action="updated", before=activity_before, after=meeting,
        )
        if activity_before and meeting.get("meeting_service_type") != activity_before.get("meeting_service_type"):
            # "מחליפה" answers the new type no longer holds reopen their requests (asked again below).
            booking_requests.drop_replaces_after_type_change(db, user["org_id"], meeting_id, meeting.get("meeting_service_type"))
        # A new date: the old day's calls leave the meeting and the new (past) day's calls join it.
        # New hours on a day that already came: they decide which of the day's meetings a call
        # belongs to and when "בוצעה" may apply (a past meeting's date is often set before its hours).
        if activity_before and meeting.get("meeting_date") and (
            meeting.get("meeting_date") != activity_before.get("meeting_date")
            or (_meeting_day_came(meeting.get("meeting_date")) and any(
                meeting.get(f) != activity_before.get(f) for f in ("start_time", "end_time")))
        ):
            background_tasks.add_task(_resync_meeting_calls_after_move, user["org_id"], meeting_id)

    try:
        with graph_client.calendar_sync_lock(db, meeting_id) as acquired:
            if acquired:
                existing = db.table("meetings").select("calendar_sync").eq("id", meeting_id).execute()
                previous_sync = (existing.data[0].get("calendar_sync") or {}) if existing.data else {}
                subject = _build_meeting_subject(db, school_id, meeting.get("participants"), meeting.get("primary_contact_key"), meeting.get("meeting_service_type"))
                cancelled_like = is_cancelled_like(meeting.get("status"))
                if cancelled_like:
                    subject = f"[{calendar_status_label(meeting['status'])}] {subject}"
                sync_map = graph_client.sync_meeting_update(
                    db, user["org_id"], {**meeting, "id": meeting_id}, previous_sync, subject,
                    show_as=("free" if cancelled_like else "busy"), clear_attendees=cancelled_like,
                )
                graph_client.persist_calendar_sync(db, meeting_id, sync_map)
                meeting["calendar_sync"] = sync_map
    except Exception as exc:
        logger.warning("calendar sync failed for updated meeting %s (non-fatal): %s", meeting_id, exc)

    if meeting.get("id") and activity_before:
        shared_meetings.notify_moved(db, user["org_id"], meeting, activity_before, user["id"], meeting.get("calendar_sync"))

    meeting["open_booking_requests"] = booking_requests.open_requests_for_meeting(db, user["org_id"], meeting)
    if meeting.get("id") and activity_before:
        meeting["overlapping_meetings"] = meeting_overlaps.overlapping_meetings(db, meeting, activity_before)
    return meeting


def _apply_meeting_patch(db, org_id: str, school_id: str, meeting_id: str, patch_dict: dict,
                         actor_id: str | None = None, actor_type: str = "system", source: str | None = None) -> dict:
    """Shared body of the lightweight meeting PATCH — used by the `patch_meeting` route AND
    internal callers (auto-complete-from-activity job/checks) that have no Request/user to go
    through HTTP with. Includes the same Outlook calendar-sync side effect as the route always
    has had — do not strip that out when calling this from a new internal context."""
    if not patch_dict:
        return {"ok": True}
    activity_before = meeting_activity.fetch_tracked(db, meeting_id)
    try:
        db.table("meetings").update(patch_dict).eq("id", meeting_id).eq("school_id", school_id).execute()
    except Exception:
        raise HTTPException(status_code=500, detail="שגיאה בעדכון פגישה")
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=org_id,
        actor_id=actor_id, actor_type=actor_type, source=source, action="updated",
        before=activity_before, after=patch_dict,
    )
    if (activity_before and "meeting_service_type" in patch_dict
            and patch_dict["meeting_service_type"] != activity_before.get("meeting_service_type")):
        booking_requests.drop_replaces_after_type_change(db, org_id, meeting_id, patch_dict["meeting_service_type"])

    try:
        with graph_client.calendar_sync_lock(db, meeting_id) as acquired:
            if acquired:
                row = db.table("meetings").select("*").eq("id", meeting_id).execute()
                meeting = row.data[0] if row.data else None
                if meeting:
                    previous_sync = meeting.get("calendar_sync") or {}
                    subject = _build_meeting_subject(db, school_id, meeting.get("participants"), meeting.get("primary_contact_key"), meeting.get("meeting_service_type"))
                    cancelled_like = is_cancelled_like(meeting.get("status"))
                    if cancelled_like:
                        subject = f"[{calendar_status_label(meeting['status'])}] {subject}"
                    sync_map = graph_client.sync_meeting_update(
                        db, org_id, meeting, previous_sync, subject,
                        show_as=("free" if cancelled_like else "busy"), clear_attendees=cancelled_like,
                    )
                    graph_client.persist_calendar_sync(db, meeting_id, sync_map)
    except Exception as exc:
        logger.warning("calendar sync failed for patched meeting %s (non-fatal): %s", meeting_id, exc)

    return {"ok": True}


class BookingRequestResolutionIn(BaseModel):
    token_id: str
    range_key: str
    decision: str  # "replaces" | "additional"


@router.post("/{school_id}/meetings/{meeting_id}/booking-request-resolutions")
def resolve_booking_request(school_id: str, meeting_id: str, body: BookingRequestResolutionIn,
                            user: Annotated[dict, Depends(get_current_user)],
                            x_client_surface: Annotated[str | None, Header()] = None):
    """The staff's answer to "this meeting replaces the school's open booking request, or is it
    an additional one?" (MeetingRow's BookingRequestResolutionModal). "replaces" closes the
    request (no more booking through that link, done for the task, no longer reserved in the
    advisor's calendar); "additional" keeps it open and the meeting never counts for it.
    The meeting, the school and the link must all belong to the caller's org."""
    if body.decision not in booking_requests.DECISIONS:
        raise HTTPException(status_code=400, detail="בחירה לא תקינה")
    db = get_admin_client()
    _require_school_access_for_meeting_activity(db, user, school_id)
    meetings = db.table("meetings").select("id, school_id, booking_token_id").eq("id", meeting_id).eq("school_id", school_id).execute().data
    if not meetings:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    tokens = (
        db.table("meeting_booking_tokens").select("id, task_id, date_ranges")
        .eq("id", body.token_id).eq("org_id", user["org_id"]).eq("school_id", school_id).execute().data
    )
    range_row = next((r for r in ((tokens or [{}])[0].get("date_ranges") or []) if r.get("key") == body.range_key), None)
    if not tokens or not range_row:
        raise HTTPException(status_code=404, detail="הבקשה לא נמצאה")
    booking_requests.record_resolution(
        db, org_id=user["org_id"], user_id=user["id"], meeting=meetings[0], token=tokens[0], range_row=range_row,
        decision=body.decision, source=meeting_activity.client_surface(x_client_surface),
    )
    return {"ok": True}


class ContactChangeDecisionIn(BaseModel):
    meeting_id: str
    email: str
    action: Literal["remove", "replace"]


class ContactChangeDecisionsIn(BaseModel):
    decisions: list[ContactChangeDecisionIn]


class ContactChangePreviewIn(BaseModel):
    changes: dict


def _contact_change_school(db, user: dict, school_id: str) -> dict:
    """The card's contact fields, for whoever may edit the card directly (the approver of an
    update request is a manager). 404 for another org's school."""
    rows = (
        db.table("schools").select(f"id, client_type, {contact_change_meetings.SELECT}")
        .eq("id", school_id).eq("org_id", user["org_id"]).execute().data
    )
    if not rows:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    school = rows[0]
    if user["role"] not in ("owner", "manager") and not _can_complete_directory_copy(db, user, school_id):
        if client_entities.is_entity(school):
            # Every org user sees every district/ownership card (clients_router).
            if not _check_permission(db, user, "can_edit_school_directly"):
                raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")
        else:
            _require_direct_edit(db, user, school_id)
    return school


@router.post("/{school_id}/meetings/contact-change-preview")
def preview_contact_change_meetings(school_id: str, body: ContactChangePreviewIn,
                                    user: Annotated[dict, Depends(get_current_user)]):
    """Asked BEFORE a contact save (school card, client card, approving an update request):
    which open future meetings still invite an email these changes take off the card. Writes
    nothing, so "ביטול שינויים" in ContactChangeMeetingsModal simply doesn't save."""
    db = get_admin_client()
    school = _contact_change_school(db, user, school_id)
    return {"items": contact_change_meetings.preview(db, school_id, school, body.changes)}


@router.post("/{school_id}/meetings/contact-change-decisions")
def apply_contact_change_decisions(school_id: str, body: ContactChangeDecisionsIn,
                                   user: Annotated[dict, Depends(get_current_user)]):
    """The answers of ContactChangeMeetingsModal, sent right after the contact save: each
    future meeting that still invites a removed email is kept (nothing sent here), has it
    removed, or has it replaced by the role's CURRENT contact (read from the card here, never
    from the client). Only an email that is no longer on the card, on an open future meeting
    of this school, can be touched."""
    if not body.decisions:
        return {"ok": True, "updated": 0}
    db = get_admin_client()
    school = _contact_change_school(db, user, school_id)
    on_card = contact_change_meetings.card_emails(school)
    meeting_ids = list({d.meeting_id for d in body.decisions})
    meetings = {m["id"]: m for m in contact_change_meetings.open_future_meetings(db, school_id, meeting_ids)}
    # Every decision is checked before any meeting is written, so a refused one never leaves
    # the earlier meetings of the same answer already changed.
    patches = []
    for d in body.decisions:
        meeting = meetings.get(d.meeting_id)
        if not meeting:
            raise HTTPException(status_code=409, detail={
                "code": "meeting_changed", "message": "אחת הפגישות כבר אינה פגישה עתידית פעילה — רעננו את הדף."})
        if d.email.strip().lower() in on_card:
            raise HTTPException(status_code=409, detail={
                "code": "email_on_card", "message": f"המייל {d.email} עדיין מופיע בכרטיס — אין צורך לשנות את הפגישה."})
        try:
            patch = contact_change_meetings.apply_decision(meeting, d.email, d.action, school)
        except ValueError:
            raise HTTPException(status_code=409, detail={
                "code": "no_replacement", "message": "אין איש קשר חדש עם מייל בתפקיד הזה — בחרו להשאיר או להסיר."})
        if patch is None:
            continue
        meeting.update(patch)
        patches.append((meeting["id"], patch))
    for meeting_id, patch in patches:
        _apply_meeting_patch(db, user["org_id"], school_id, meeting_id, patch,
                             actor_id=user["id"], actor_type="user", source="contact_change")
    return {"ok": True, "updated": len(patches)}


@router.patch("/{school_id}/meetings/{meeting_id}")
def patch_meeting(school_id: str, meeting_id: str, body: MeetingStatusPatchIn, user: Annotated[dict, Depends(get_current_user)],
                  x_client_surface: Annotated[str | None, Header()] = None):
    """Partial update — only updates the fields provided. Does not touch advisor_ids, participants, etc."""
    db = get_admin_client()
    school_check = db.table("schools").select("id, client_type").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    if client_entities.is_entity(school_check.data[0]) and "meeting_service_type" in body.model_fields_set:
        client_entities.check_meeting_service_type(body.meeting_service_type)
    if not _manages_others_meetings(db, user):
        # NOT .single() — that raises PGRST116 on zero matches (e.g. a nonexistent or
        # cross-school meeting_id, which is the normal/expected case here, not an error),
        # which would be misreported as a 503 instead of the intended 404.
        existing_rows = db.table("meetings").select("advisor_ids, advisor_id") \
            .eq("id", meeting_id).eq("school_id", school_id).execute().data
        existing_row = existing_rows[0] if existing_rows else None
        if not existing_row:
            raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
        existing_advisor_ids = existing_row.get("advisor_ids") or ([existing_row["advisor_id"]] if existing_row.get("advisor_id") else [])
        if user["id"] not in existing_advisor_ids:
            raise HTTPException(status_code=403, detail="אין לך הרשאה לערוך פגישה זו — הפגישה משויכת ליועץ אחר")
    data = {}
    if body.status is not None: data["status"] = body.status
    if body.notes is not None: data["notes"] = body.notes
    if body.start_time is not None: data["start_time"] = body.start_time
    if body.end_time is not None: data["end_time"] = body.end_time
    # The reminder toggle in MeetingRow writes here (a dedicated PATCH) rather than through
    # the full PUT — so a racing field autosave can never carry a stale reminder value and
    # silently flip it back. This is the ONLY path that turns the reminder off.
    if body.reminder_enabled is not None: data["reminder_enabled"] = body.reminder_enabled
    if body.requested_upload_years is not None: data["requested_upload_years"] = body.requested_upload_years
    _apply_auto_complete_block(db, school_id, meeting_id, data)
    return _apply_meeting_patch(db, user["org_id"], school_id, meeting_id, data,
                                actor_id=user["id"], actor_type="user",
                                source=meeting_activity.client_surface(x_client_surface))


@router.patch("/{school_id}/meetings/{meeting_id}/academic-year")
def move_meeting_academic_year(school_id: str, meeting_id: str, body: MeetingMoveYearIn, user: Annotated[dict, Depends(get_current_user)]):
    """Re-tag a meeting to another academic year, leaving every other field as-is.

    Deliberately does NOT go through _apply_meeting_patch / graph_client: the meeting's date,
    times and participants don't change, so there is nothing to push to Outlook — and a sync
    here would re-send updates (or, for a never-synced past meeting, brand-new invites) to the
    school's contacts. The only side effect is the reminder toggle: a still-off, future,
    scheduled meeting that is eligible under automation 1 gets it turned ON (never OFF)."""
    target = (body.academic_year or "").strip()
    if target not in ACADEMIC_YEARS:
        raise HTTPException(status_code=400, detail="שנת לימודים לא תקינה")
    db = get_admin_client()
    school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    rows = db.table("meetings") \
        .select("academic_year, status, meeting_date, participants, reminder_enabled, advisor_ids, advisor_id") \
        .eq("id", meeting_id).eq("school_id", school_id).execute().data
    meeting = rows[0] if rows else None
    if not meeting:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    if not _manages_others_meetings(db, user):
        existing_advisor_ids = meeting.get("advisor_ids") or ([meeting["advisor_id"]] if meeting.get("advisor_id") else [])
        if user["id"] not in existing_advisor_ids:
            raise HTTPException(status_code=403, detail="אין לך הרשאה לערוך פגישה זו — הפגישה משויכת ליועץ אחר")
    if meeting.get("academic_year") == target:
        return {"ok": True, "unchanged": True, "academic_year": target, "reminder_enabled": bool(meeting.get("reminder_enabled"))}

    data = {"academic_year": target}
    if (not meeting.get("reminder_enabled")
            and meeting.get("status") == "scheduled"
            and _reminder_eligible(meeting.get("meeting_date"), meeting.get("participants"),
                                   _org_reminders_default_on(db, school_id))):
        data["reminder_enabled"] = True
    activity_before = meeting_activity.fetch_tracked(db, meeting_id)
    try:
        db.table("meetings").update(data).eq("id", meeting_id).eq("school_id", school_id).execute()
    except Exception as exc:
        logger.error("move_meeting_academic_year failed for %s: %s", meeting_id, exc, exc_info=True)
        raise HTTPException(status_code=500, detail="שגיאה בהעברת הפגישה")
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=None, action="moved_year",
        before=activity_before, after=data,
    )
    return {
        "ok": True,
        "academic_year": target,
        "reminder_enabled": bool(data.get("reminder_enabled", meeting.get("reminder_enabled"))),
    }


def _resync_meeting_calendar(db, org_id: str, school_id: str, meeting_id: str) -> None:
    """Brings the Outlook events in line with the meeting's current advisors. Non-fatal."""
    try:
        with graph_client.calendar_sync_lock(db, meeting_id) as acquired:
            if acquired:
                row = db.table("meetings").select("*").eq("id", meeting_id).execute()
                meeting = row.data[0] if row.data else None
                if meeting:
                    previous_sync = meeting.get("calendar_sync") or {}
                    subject = _build_meeting_subject(db, school_id, meeting.get("participants"), meeting.get("primary_contact_key"), meeting.get("meeting_service_type"))
                    cancelled_like = is_cancelled_like(meeting.get("status"))
                    if cancelled_like:
                        subject = f"[{calendar_status_label(meeting['status'])}] {subject}"
                    sync_map = graph_client.sync_meeting_update(
                        db, org_id, meeting, previous_sync, subject,
                        show_as=("free" if cancelled_like else "busy"), clear_attendees=cancelled_like,
                    )
                    graph_client.persist_calendar_sync(db, meeting_id, sync_map)
    except Exception as exc:
        logger.warning("calendar sync failed after advisor change on meeting %s (non-fatal): %s", meeting_id, exc)


@router.post("/{school_id}/meetings/{meeting_id}/join")
def join_meeting_as_advisor(school_id: str, meeting_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Lets a user add themselves as an additional performing advisor on a meeting they are
    not currently assigned to — the one exception to "an advisor can't touch a meeting that
    isn't theirs": they may always add themselves, never anyone else, and this never removes
    or changes any other field. Idempotent if already present."""
    db = get_admin_client()
    # Was missing entirely (no org check at all) — any authenticated user could add
    # themselves to a meeting under a school_id belonging to a different org.
    school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    # NOT .single() — that raises PGRST116 on zero matches (e.g. a nonexistent or
    # cross-school meeting_id, which is the normal/expected case here, not an error),
    # which would be misreported as a 503 instead of the intended 404.
    existing_rows = db.table("meetings").select("advisor_ids, advisor_id") \
        .eq("id", meeting_id).eq("school_id", school_id).execute().data
    existing_row = existing_rows[0] if existing_rows else None
    if not existing_row:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    existing_advisor_ids = existing_row.get("advisor_ids") or ([existing_row["advisor_id"]] if existing_row.get("advisor_id") else [])
    if user["id"] in existing_advisor_ids:
        return {"advisor_ids": existing_advisor_ids}
    new_advisor_ids = existing_advisor_ids + [user["id"]]
    activity_before = meeting_activity.fetch_tracked(db, meeting_id)
    res = db.table("meetings").update({"advisor_ids": new_advisor_ids}).eq("id", meeting_id).eq("school_id", school_id).execute()
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=None, action="advisor_joined",
        before=activity_before, after={"advisor_ids": new_advisor_ids},
    )
    _resync_meeting_calendar(db, user["org_id"], school_id, meeting_id)
    return res.data[0] if res.data else {"advisor_ids": new_advisor_ids}


LAST_ADVISOR_LEAVE_MSG = (
    "לא ניתן להשאיר פגישה ללא יועץ מבצע. יש לפנות לגורם האחראי בארגון כדי להוסיף יועץ מבצע אחר "
    "לפגישה ורק אז ניתן יהיה להסיר אותך מהפגישה."
)


@router.post("/{school_id}/meetings/{meeting_id}/leave")
def leave_meeting_as_advisor(school_id: str, meeting_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """The counterpart of /join: a user removes themselves — never anyone else — from a
    meeting's performing advisors, only while another performing advisor remains (a meeting
    is never left with none: 409 last_advisor). Their own Outlook event is removed; the
    other advisors' events are updated as on any save."""
    db = get_admin_client()
    school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    existing_rows = db.table("meetings").select("advisor_ids, advisor_id") \
        .eq("id", meeting_id).eq("school_id", school_id).execute().data
    existing_row = existing_rows[0] if existing_rows else None
    if not existing_row:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    existing_advisor_ids = existing_row.get("advisor_ids") or ([existing_row["advisor_id"]] if existing_row.get("advisor_id") else [])
    if user["id"] not in existing_advisor_ids:
        return {"advisor_ids": existing_advisor_ids}
    new_advisor_ids = [aid for aid in existing_advisor_ids if aid != user["id"]]
    if not new_advisor_ids:
        raise HTTPException(status_code=409, detail={"code": "last_advisor", "message": LAST_ADVISOR_LEAVE_MSG})
    activity_before = meeting_activity.fetch_tracked(db, meeting_id)
    res = db.table("meetings").update({"advisor_ids": new_advisor_ids}).eq("id", meeting_id).eq("school_id", school_id).execute()
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=None, action="advisor_left",
        before=activity_before, after={"advisor_ids": new_advisor_ids},
    )
    _resync_meeting_calendar(db, user["org_id"], school_id, meeting_id)
    return res.data[0] if res.data else {"advisor_ids": new_advisor_ids}


def _remove_meeting(db, user: dict, school_id: str, meeting_id: str, meta: dict | None = None) -> None:
    """Deletes a meeting the caller was already authorized to remove: soft-cancels its Outlook
    events, moves its calls to another meeting of that day, reopens the booking requests it
    filled, and logs it."""
    try:
        with graph_client.calendar_sync_lock(db, meeting_id) as acquired:
            if acquired:
                row = db.table("meetings").select("*").eq("id", meeting_id).execute()
                meeting = row.data[0] if row.data else {}
                previous_sync = meeting.get("calendar_sync") or {}
                subject = _build_meeting_subject(db, school_id, meeting.get("participants"), meeting.get("primary_contact_key"), meeting.get("meeting_service_type"))
                subject = f"[{MEETING_STATUS_LABELS.get('cancelled', 'בוטלה')}] {subject}"
                graph_client.sync_meeting_update(
                    db, user["org_id"], {**meeting, "id": meeting_id}, previous_sync, subject,
                    show_as="free", clear_attendees=True,
                )
    except Exception as exc:
        logger.warning("calendar soft-cancel-sync failed before deleting meeting %s (non-fatal): %s", meeting_id, exc)
    try:
        db.table("calendar_event_index").delete().eq("meeting_id", meeting_id).execute()
    except Exception as exc:
        logger.warning("calendar_event_index cleanup failed for deleted meeting %s (non-fatal): %s", meeting_id, exc)
    activity_before = meeting_activity.fetch_tracked(db, meeting_id)
    # Booking requests this meeting fills reopen once it's gone (booking_requests.py) — read now,
    # since the row and its "replaces" answers disappear with the delete.
    try:
        filled_requests = booking_requests.requests_filled_by_meeting(db, meeting_id)
    except Exception as exc:
        logger.warning("delete_meeting: filled-requests lookup failed for %s (non-fatal): %s", meeting_id, exc)
        filled_requests = []
    try:
        rehomed_to = _rehome_call_links(db, meeting_id, school_id, (activity_before or {}).get("meeting_date"))
    except Exception as exc:
        logger.warning("moving the calls of deleted meeting %s failed (non-fatal): %s", meeting_id, exc)
        rehomed_to = []
    db.table("meetings").delete().eq("id", meeting_id).eq("school_id", school_id).execute()
    if filled_requests:
        booking_requests.reopen_for_deleted_meeting(db, user["org_id"], filled_requests)
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=None, action="deleted", before=activity_before, meta=meta,
    )
    for mid in rehomed_to:
        try:
            _recompute_meeting_aggregates(db, mid)
        except Exception as exc:
            logger.warning("call totals of meeting %s not refreshed after a delete (non-fatal): %s", mid, exc)


class ConfirmSeparateIn(BaseModel):
    other_ids: list[str]


def _meeting_for_overlap_answer(db, user: dict, school_id: str, meeting_id: str) -> dict:
    """The meeting an overlap question was asked about — answerable by its creator, one of its
    advisors, or whoever manages others' meetings (owner/manager, or the admin grant)."""
    _require_school_access_for_meeting_activity(db, user, school_id)
    rows = db.table("meetings").select("*").eq("id", meeting_id).eq("school_id", school_id).execute().data
    if not rows:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    m = rows[0]
    if (not _manages_others_meetings(db, user) and m.get("created_by") != user["id"]
            and user["id"] not in meeting_overlaps.advisor_ids(m)):
        raise HTTPException(status_code=403, detail="אין לך הרשאה לערוך פגישה זו — הפגישה משויכת ליועץ אחר")
    return m


@router.post("/{school_id}/meetings/{meeting_id}/confirm-separate")
def confirm_meeting_separate(school_id: str, meeting_id: str, body: ConfirmSeparateIn,
                             user: Annotated[dict, Depends(get_current_user)],
                             x_client_surface: Annotated[str | None, Header()] = None):
    """"זו פגישה נפרדת" — these meetings really take place at the same time; never ask again."""
    db = get_admin_client()
    meeting = _meeting_for_overlap_answer(db, user, school_id, meeting_id)
    others = []
    if body.other_ids:
        others = db.table("meetings").select("id, start_time, end_time").eq("school_id", school_id) \
            .in_("id", body.other_ids).neq("id", meeting_id).execute().data or []
    if not others:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    known = meeting.get("separate_from_ids") or []
    db.table("meetings").update({
        "separate_from_ids": known + [o["id"] for o in others if o["id"] not in known],
    }).eq("id", meeting_id).eq("school_id", school_id).execute()
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=meeting_activity.client_surface(x_client_surface),
        action="confirmed_separate", before=meeting, meta={"others": others},
    )
    return {"ok": True}


def _today_il_iso() -> str:
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Jerusalem")).date().isoformat()


def _merge_blocker(db, meeting: dict) -> str | None:
    """What the meeting holds that a merge would lose."""
    if meeting.get("booking_token_id"):
        return "קביעה של בית הספר דרך קישור"
    if meeting.get("summary_status") not in (None, "", "none"):
        return "סיכום פגישה"
    if db.table("meeting_upload_files").select("id").eq("meeting_id", meeting["id"]).limit(1).execute().data:
        return "קבצים שהועלו"
    # The school already holds an emailed upload link to this meeting; removing it breaks the link.
    if db.table("meeting_upload_tokens").select("id").eq("meeting_id", meeting["id"]).limit(1).execute().data:
        return "בקשת קבצים שנשלחה לבית הספר"
    return None


@router.post("/{school_id}/meetings/{meeting_id}/merge-into/{target_id}")
def merge_meeting_into(school_id: str, meeting_id: str, target_id: str, background_tasks: BackgroundTasks,
                       user: Annotated[dict, Depends(get_current_user)],
                       x_client_surface: Annotated[str | None, Header()] = None):
    """"הצטרף לפגישה הקיימת": this meeting's advisors, notes, offline work and calls move to
    target_id and this meeting is removed. What target_id already holds stays; only what it lacks
    (hours, participants, "completed" of a day that came) is taken from this one. Not gated by
    can_delete_own_meetings — its content isn't lost. Locked per school + day and re-read inside;
    this meeting stops being live before the lock is released, so two colleagues merging into
    each other at once can't remove both."""
    db = get_admin_client()
    if meeting_id == target_id:
        raise HTTPException(status_code=400, detail="לא ניתן לאחד פגישה עם עצמה")
    first = _meeting_for_overlap_answer(db, user, school_id, meeting_id)
    source = meeting_activity.client_surface(x_client_surface)

    with booking_lock.booking_locks([f"merge:{school_id}:{first.get('meeting_date')}"]):
        db = get_admin_client()
        meeting = _meeting_for_overlap_answer(db, user, school_id, meeting_id)
        target_rows = db.table("meetings").select("*").eq("id", target_id).eq("school_id", school_id).execute().data
        target = target_rows[0] if target_rows else None
        if not target:
            raise HTTPException(status_code=404, detail="הפגישה הקיימת לא נמצאה")
        if target.get("status") not in meeting_overlaps.LIVE_STATUSES:
            raise HTTPException(status_code=409, detail="הפגישה הקיימת כבר אינה פעילה")
        if not meeting.get("meeting_date") or meeting["meeting_date"] != target.get("meeting_date"):
            raise HTTPException(status_code=409, detail="ניתן לאחד רק פגישות של אותו בית ספר באותו יום")
        blocker = _merge_blocker(db, meeting)
        if blocker:
            raise HTTPException(status_code=409, detail=(
                f"לא ניתן לאחד את הפגישות אוטומטית כי בפגישה החדשה כבר יש {blocker}. "
                "ניתן להצטרף לפגישה הקיימת מתפריט הפעולות שלה."
            ))

        target_ids = meeting_overlaps.advisor_ids(target)
        new_ids = target_ids + [uid for uid in meeting_overlaps.advisor_ids(meeting) if uid not in target_ids]
        known_entries = {e.get("id") for e in target.get("offline_work_entries") or []}
        entries = (target.get("offline_work_entries") or []) + [
            e for e in meeting.get("offline_work_entries") or [] if e.get("id") not in known_entries
        ]
        before = meeting_activity.snapshot_of(target)
        filled = {"advisor_ids": new_ids, "offline_work_entries": entries}
        if meeting.get("offline_work_blocks"):
            # Re-split around the target's calls by _recompute_meeting_aggregates below.
            known_blocks = {b.get("id") for b in target.get("offline_work_blocks") or []}
            filled["offline_work_blocks"] = (target.get("offline_work_blocks") or []) + [
                b for b in meeting["offline_work_blocks"] if b.get("id") not in known_blocks
            ]
        mine, theirs = meeting_overlaps.without_placeholder_hours(db, [meeting, target])
        if meeting_overlaps.has_hours(mine) and not meeting_overlaps.has_hours(theirs):
            filled.update(start_time=meeting["start_time"], end_time=meeting["end_time"])
        if meeting.get("participants") and not target.get("participants"):
            filled.update(participants=meeting["participants"], primary_contact_key=meeting.get("primary_contact_key"))
        if (meeting.get("status") == "completed" and target.get("status") == "scheduled"
                and str(target["meeting_date"])[:10] <= _today_il_iso()):
            filled["status"] = "completed"
        db.table("meetings").update(filled).eq("id", target_id).eq("school_id", school_id).execute()
        for table in ("meeting_notes", "mention_notifications", "meeting_call_links"):
            db.table(table).update({"meeting_id": target_id}).eq("meeting_id", meeting_id).execute()
        answers = db.table("meeting_request_resolutions").select("id, meeting_id, token_id, range_key") \
            .in_("meeting_id", [meeting_id, target_id]).execute().data or []
        taken = {(r["token_id"], r["range_key"]) for r in answers if r["meeting_id"] == target_id}
        for r in answers:
            if r["meeting_id"] == meeting_id and (r["token_id"], r["range_key"]) not in taken:
                db.table("meeting_request_resolutions").update({"meeting_id": target_id}).eq("id", r["id"]).execute()

        meeting_activity.log_meeting_activity(
            db, meeting_id=target_id, school_id=school_id, org_id=user["org_id"],
            actor_id=user["id"], actor_type="user", source=source,
            action="advisor_joined" if new_ids != target_ids else "updated", before=before, after=filled,
        )
        meeting_activity.log_meeting_activity(
            db, meeting_id=target_id, school_id=school_id, org_id=user["org_id"],
            actor_id=user["id"], actor_type="user", source=source, action="merged_into",
            before={**before, **filled},
            meta={"merged": {k: meeting.get(k) for k in ("id", "meeting_date", "start_time", "end_time")}},
        )
        # Its Outlook removal may outlast the lock: from here on nobody can merge into it.
        db.table("meetings").update({"status": "cancelled"}).eq("id", meeting_id).eq("school_id", school_id).execute()

    _remove_meeting(db, user, school_id, meeting_id, meta={"merged_into": target_id})
    try:
        _recompute_meeting_aggregates(db, target_id)
        _maybe_auto_complete_meeting(db, user["org_id"], target_id)
    except Exception as exc:
        logger.warning("merge: call totals of meeting %s not refreshed (non-fatal): %s", target_id, exc)
    background_tasks.add_task(_resync_meeting_calendar, db, user["org_id"], school_id, target_id)

    result = {**target, **filled}
    try:
        result = (db.table("meetings").select("*").eq("id", target_id).execute().data or [result])[0]
        result["advisor_profiles"] = db.table("profiles").select("id, full_name, email").in_("id", new_ids).execute().data if new_ids else []
    except Exception as exc:
        logger.warning("merge: reading back meeting %s failed (non-fatal): %s", target_id, exc)
    return result


@router.delete("/{school_id}/meetings/{meeting_id}")
def delete_meeting(school_id: str, meeting_id: str, user: Annotated[dict, Depends(get_current_user)],
                   confirm_all: bool = False, discard_draft: bool = False):
    """A meeting with other performing advisors isn't deleted from under them: an advisor may only
    leave it (POST .../leave); an owner/manager deletes it for everyone with confirm_all.
    discard_draft: cleaning up a meeting the caller just created and never completed."""
    db = get_admin_client()
    if not _check_permission(db, user, "can_delete_own_meetings"):
        raise HTTPException(status_code=403, detail="אין הרשאה למחוק פגישות")
    # Org ownership must be checked before the Outlook soft-cancel below — otherwise a caller
    # from another org could both delete the row and push a cancellation to its attendees.
    school_check = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute()
    if not school_check.data:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    existing = db.table("meetings").select("id, advisor_ids, advisor_id, created_by, created_at") \
        .eq("id", meeting_id).eq("school_id", school_id).execute().data
    if not existing:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    advisors = shared_meetings.org_advisors(db, user["org_id"], existing[0])
    advisor_ids = [a["id"] for a in advisors]
    is_manager = _manages_others_meetings(db, user)
    if not is_manager and advisor_ids and user["id"] not in advisor_ids:
        raise HTTPException(status_code=403, detail="אין לך הרשאה למחוק פגישה זו — הפגישה משויכת ליועץ אחר")
    is_draft = (
        discard_draft and existing[0].get("created_by") == user["id"]
        and datetime.fromisoformat(existing[0]["created_at"]) > datetime.now(timezone.utc) - timedelta(hours=24)
    )
    if len(advisors) > 1 and not is_draft and not (is_manager and confirm_all):
        raise HTTPException(status_code=409, detail={
            "code": "multiple_advisors", "advisors": advisors,
            "message": "לא ניתן למחוק את הפגישה משום שקיים בה יועץ מבצע נוסף",
        })
    _remove_meeting(db, user, school_id, meeting_id)
    return {"ok": True}


class MeetingReassignSchoolIn(BaseModel):
    new_school_id: str


@router.patch("/meetings/{meeting_id}/reassign-school")
def reassign_meeting_school(meeting_id: str, body: MeetingReassignSchoolIn, user: Annotated[dict, Depends(get_current_user)],
                            background_tasks: BackgroundTasks):
    """Move an existing meeting to a different school. Used by the admin 'פגישות' tab school-picker cell.

    Clears `participants`/`primary_contact_key` on reassignment — they refer to the
    *old* school's staff, and re-syncing without clearing them would build the Outlook
    subject from a mismatched name (old school's contact) + phone (looked up fresh from
    the new school), which is worse than just showing the school name until participants
    are re-selected for the new school.
    """
    admin_access.require_admin_access(get_admin_client(), user, "admin_meetings_manage_others")
    db = None
    meeting = None
    for attempt in range(2):
        try:
            db = get_admin_client()
            sch = db.table("schools").select("id, client_type").eq("id", body.new_school_id).eq("org_id", user["org_id"]).execute()
            if not sch.data:
                raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
            # The NEW school's org was already validated above, but the meeting_id itself was
            # never checked — without this, a manager could reassign another org's meeting
            # (by guessing/enumerating meeting_id) into one of their OWN org's schools.
            m_check = (
                db.table("meetings").select("id, schools!inner(org_id, client_type)")
                .eq("id", meeting_id).eq("schools.org_id", user["org_id"]).execute()
            )
            if not m_check.data:
                raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
            # A district/ownership meeting stays with a district/ownership (and a school's with a school).
            if client_entities.is_entity(sch.data[0]) or client_entities.is_entity(m_check.data[0].get("schools")):
                raise HTTPException(status_code=400, detail="אי אפשר להעביר פגישה בין בית ספר לבין מחוז או בעלות")
            activity_before = meeting_activity.fetch_tracked(db, meeting_id)
            res = db.table("meetings").update({
                "school_id": body.new_school_id,
                "participants": [],
                "primary_contact_key": None,
            }).eq("id", meeting_id).execute()
            meeting = res.data[0] if res.data else {}
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("reassign_meeting_school attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("reassign_meeting_school failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    try:
        with graph_client.calendar_sync_lock(db, meeting_id) as acquired:
            if acquired:
                existing = db.table("meetings").select("calendar_sync").eq("id", meeting_id).execute()
                previous_sync = (existing.data[0].get("calendar_sync") or {}) if existing.data else {}
                subject = _build_meeting_subject(db, body.new_school_id, [], None, meeting.get("meeting_service_type"))
                sync_map = graph_client.sync_meeting_update(db, user["org_id"], {**meeting, "id": meeting_id}, previous_sync, subject)
                graph_client.persist_calendar_sync(db, meeting_id, sync_map)
    except Exception as exc:
        logger.warning("calendar sync failed for reassigned meeting %s (non-fatal): %s", meeting_id, exc)

    school_names = {}
    try:
        old_school_id = (activity_before or {}).get("school_id")
        ids = [i for i in (old_school_id, body.new_school_id) if i]
        school_names = {r["id"]: r.get("name") for r in db.table("schools").select("id, name").in_("id", ids).execute().data or []}
    except Exception as exc:
        logger.warning("reassign activity school names failed (non-fatal): %s", exc)
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=body.new_school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=None, action="reassigned_school",
        before=activity_before, after=meeting,
        meta={"from_school_name": school_names.get((activity_before or {}).get("school_id")),
              "to_school_name": school_names.get(body.new_school_id)},
    )
    # The old school's calls leave the meeting; the new school's calls of its day join it.
    if meeting.get("meeting_date"):
        background_tasks.add_task(_resync_meeting_calls_after_move, user["org_id"], meeting_id)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Meeting notes ("הערות פגישה" — the floating, minimizable notes window opened
# from the "+"/📝 column in every meetings surface: school card, אזור אישי,
# ניהול). Modeled directly on the school_notes pattern above (group_id/segments,
# same edit/delete role-rank rules) — meeting_notes just has meeting_id instead
# of note_type/quarter as the discriminator, and no imported_from_excel case.
# @-mentions are parsed here (server-side) rather than per-caller on the
# frontend, so every one of the three meetings surfaces behaves identically.
# ---------------------------------------------------------------------------

def _group_meeting_note_rows(rows: list[dict], profiles_map: dict) -> list[dict]:
    by_group: dict = {}
    for r in rows:
        author_profile = profiles_map.get(r["author_id"]) or {}
        segment = {
            "id": r["id"],
            "author_id": r["author_id"],
            "author_name": "סיכום אוטומטי מהקלטה" if r.get("author_id") is None else author_profile.get("full_name"),
            "author_role": author_profile.get("role"),
            "content": r["content"],
            # Without it the window shows (and re-opens for editing) only the plain text, so a
            # re-saved note silently lost all of its formatting.
            "content_html": r.get("content_html"),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }
        by_group.setdefault(r["group_id"], []).append(segment)
    group_list = []
    for group_id, segments in by_group.items():
        segments.sort(key=lambda s: s["created_at"])  # oldest segment first within a record
        group_list.append({"group_id": group_id, "segments": segments})
    group_list.sort(key=lambda g: g["segments"][0]["created_at"], reverse=True)  # newest record first
    return group_list


def _count_meeting_notes(meeting_ids: list[str]) -> dict[str, int]:
    """Batched, chunked count of meeting_notes rows per meeting — used only to drive the
    📝/+ indicator in meeting list tables. Chunked at 200 ids per request so a large org's
    meeting list never builds the ~25KB IN-list URL that broke school_id filtering before
    (see _fetch_all_rows / list_all_meetings comments). Non-fatal: a failure here degrades
    the indicator to "no notes" rather than failing the whole meetings list."""
    counts: dict[str, int] = {}
    if not meeting_ids:
        return counts
    try:
        db = get_admin_client()
        CHUNK = 200
        for i in range(0, len(meeting_ids), CHUNK):
            chunk = meeting_ids[i:i + CHUNK]
            rows = db.table("meeting_notes").select("meeting_id").in_("meeting_id", chunk).execute().data or []
            for r in rows:
                counts[r["meeting_id"]] = counts.get(r["meeting_id"], 0) + 1
    except Exception as exc:
        logger.warning("meeting notes count enrichment failed (non-fatal): %s", exc)
    return counts


@router.get("/{school_id}/meetings/{meeting_id}/notes")
def get_meeting_notes(school_id: str, meeting_id: str, user: Annotated[dict, Depends(get_current_user)]):
    rows = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            # Was missing entirely (no access check at all).
            _require_school_in_org(db, user, school_id)
            rows = (db.table("meeting_notes").select("*")
                    .eq("meeting_id", meeting_id).eq("school_id", school_id)
                    .order("created_at").execute().data or [])
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_meeting_notes attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_meeting_notes failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    author_ids = list({r["author_id"] for r in rows if r.get("author_id")})
    profiles_map = {}
    if author_ids:
        try:
            db = get_admin_client()
            p_rows = db.table("profiles").select("id, full_name, role").in_("id", author_ids).execute()
            profiles_map = {p["id"]: p for p in (p_rows.data or [])}
        except Exception as exc:
            logger.warning("get_meeting_notes profile enrichment failed (non-fatal): %s", exc)

    # For the delete-confirmation title; the window may be opened from a notification, which
    # doesn't know the meeting's date.
    meeting_date = None
    try:
        db = get_admin_client()
        m_rows = (db.table("meetings").select("meeting_date")
                  .eq("id", meeting_id).eq("school_id", school_id).execute().data or [])
        meeting_date = m_rows[0].get("meeting_date") if m_rows else None
    except Exception as exc:
        logger.warning("get_meeting_notes meeting date enrichment failed (non-fatal): %s", exc)

    # "✉ שלח מייל" (note_emails.py): is email available, and each note's sent emails / own draft.
    import note_emails
    note_email = note_emails.summary_for_meeting(get_admin_client(), user["org_id"], meeting_id, school_id, user["id"])

    return {"groups": _group_meeting_note_rows(rows, profiles_map), "meeting_date": meeting_date,
            "note_email": note_email}


_ACTIVITY_MERGE_WINDOW_SECONDS = 600


def _parse_db_timestamp(value: str) -> datetime:
    """PostgREST timestamptz strings can carry 1-6 fractional digits (e.g. '...:03.31+00:00');
    pad to 6 so datetime.fromisoformat accepts them on every supported Python version."""
    value = value.replace("Z", "+00:00")
    m = re.match(r"^(.*T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$", value)
    if m:
        frac = (m.group(2) or "0")[:6].ljust(6, "0")
        value = f"{m.group(1)}.{frac}{m.group(3)}"
    return datetime.fromisoformat(value)


def _merge_meeting_activity(events: list[dict]) -> list[dict]:
    """Collapses consecutive 'updated' events by the same actor + source within 10 minutes
    into one row (autosave fires per field on blur). Oldest-first in, oldest-first out; a
    field changed and then changed back inside the window drops out of the merged row."""
    merged: list[dict] = []
    for ev in events:
        prev = merged[-1] if merged else None
        # Notes are saved repeatedly while being written (save-and-continue / Ctrl+S): consecutive
        # saves of the same note by the same user within the window collapse into one row — an
        # add followed by edits stays "note_added" with the final text; edits keep the first
        # "before" and the last "after".
        ev_note = (ev.get("meta") or {}).get("note_id")
        if (prev and ev_note and ev["action"] == "note_edited" and prev["action"] in ("note_added", "note_edited")
                and (prev.get("meta") or {}).get("note_id") == ev_note
                and ev.get("actor_id") == prev.get("actor_id")):
            try:
                gap = (_parse_db_timestamp(ev["created_at"]) - _parse_db_timestamp(prev["created_at"])).total_seconds()
            except Exception:
                gap = _ACTIVITY_MERGE_WINDOW_SECONDS + 1
            if gap <= _ACTIVITY_MERGE_WINDOW_SECONDS:
                prev["meta"] = {**(prev.get("meta") or {}), "content": (ev.get("meta") or {}).get("content")}
                prev["created_at"] = ev["created_at"]
                prev["merged_count"] = prev.get("merged_count", 1) + 1
                continue
        if (prev and ev["action"] == "updated" and prev["action"] == "updated"
                and ev.get("actor_id") == prev.get("actor_id") and ev.get("actor_type") == prev.get("actor_type")
                and ev.get("source") == prev.get("source")):
            try:
                gap = (_parse_db_timestamp(ev["created_at"]) - _parse_db_timestamp(prev["created_at"])).total_seconds()
            except Exception:
                gap = _ACTIVITY_MERGE_WINDOW_SECONDS + 1
            if gap <= _ACTIVITY_MERGE_WINDOW_SECONDS:
                changes = dict(prev.get("changes") or {})
                for f, ch in (ev.get("changes") or {}).items():
                    changes[f] = {"from": changes[f]["from"], "to": ch["to"]} if f in changes else ch
                changes = {f: ch for f, ch in changes.items()
                           if meeting_activity._norm(f, ch["from"]) != meeting_activity._norm(f, ch["to"])}
                prev.update(changes=changes, snapshot=ev.get("snapshot"), created_at=ev["created_at"])
                prev["merged_count"] = prev.get("merged_count", 1) + 1
                if not changes:
                    merged.pop()
                continue
        merged.append(dict(ev))
    return merged


@router.get("/{school_id}/meetings/{meeting_id}/activity")
def get_meeting_activity(school_id: str, meeting_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Activity log ("תיעוד פעילות") for one meeting — newest first. See meeting_activity.py."""
    rows, meeting = [], None
    for attempt in range(2):
        try:
            db = get_admin_client()
            _require_school_in_org(db, user, school_id)
            m_rows = (db.table("meetings")
                      .select("id, school_id, created_at, created_by, created_via, booking_token_id")
                      .eq("id", meeting_id).eq("school_id", school_id).execute().data)
            if not m_rows:
                raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
            meeting = m_rows[0]
            rows = (db.table("meeting_activity").select("*")
                    .eq("meeting_id", meeting_id).eq("org_id", user["org_id"])
                    .order("created_at").execute().data or [])
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_meeting_activity attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_meeting_activity failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    events = _merge_meeting_activity(rows)

    # Meetings created before the log existed: derive the creation row from the meeting itself.
    if not any(e["action"] == "created" for e in events):
        via = meeting.get("created_via")
        source = "import" if via == "import" else ("booking_link" if meeting.get("booking_token_id") else None)
        events.insert(0, {
            "id": f"legacy-{meeting_id}",
            "action": "created",
            "legacy": True,
            "actor_id": meeting.get("created_by"),
            "actor_type": "user" if meeting.get("created_by") else ("school" if meeting.get("booking_token_id") else "unknown"),
            "source": source,
            "created_at": meeting.get("created_at"),
            "changes": None,
            "snapshot": None,
            "meta": {"booking_token_id": meeting.get("booking_token_id")} if meeting.get("booking_token_id") else None,
        })

    # Enrichment (non-fatal): user names and task names referenced by the events.
    user_ids, task_ids, token_ids = set(), set(), set()
    for e in events:
        if e.get("actor_id"):
            user_ids.add(e["actor_id"])
        for src in ((e.get("snapshot") or {}).get("advisor_ids") or [],
                    *[(ch.get("from") or []) + (ch.get("to") or []) for f, ch in (e.get("changes") or {}).items() if f == "advisor_ids"]):
            user_ids.update(a for a in src if isinstance(a, str))
        meta = e.get("meta") or {}
        user_ids.update(meta.get("calendar_owner_ids") or [])
        for k in ("token_advisor_id", "author_id"):
            if meta.get(k):
                user_ids.add(meta[k])
        if meta.get("task_id"):
            task_ids.add(meta["task_id"])
        if meta.get("booking_token_id"):
            token_ids.add(meta["booking_token_id"])
    profiles, tasks = {}, {}
    try:
        db = get_admin_client()
        if token_ids:
            for t in db.table("meeting_booking_tokens").select("id, task_id").in_("id", list(token_ids)).execute().data or []:
                for e in events:
                    if (e.get("meta") or {}).get("booking_token_id") == t["id"] and t.get("task_id"):
                        e["source"] = "task_booking_link"
                        e["meta"]["task_id"] = t["task_id"]
                        task_ids.add(t["task_id"])
        if user_ids:
            profiles = {p["id"]: {"full_name": p.get("full_name"), "email": p.get("email")}
                        for p in db.table("profiles").select("id, full_name, email").in_("id", list(user_ids)).execute().data or []}
        if task_ids:
            tasks = {t["id"]: t.get("name") for t in db.table("org_tasks").select("id, name")
                     .in_("id", list(task_ids)).eq("org_id", user["org_id"]).execute().data or []}
    except Exception as exc:
        logger.warning("get_meeting_activity enrichment failed (non-fatal): %s", exc)

    events.reverse()  # newest first
    return {"events": events, "profiles": profiles, "tasks": tasks}


_SCHOOL_ACTIVITY_LIST_FIELDS = ("restrict_access_to", *school_activity.ADVISOR_FIELDS)
_REQUEST_INTERNAL_KEYS = {"_action", "add_advisor_to_school"}


def _merge_school_activity(events: list[dict]) -> list[dict]:
    """Collapses consecutive 'updated' events by the same actor + source + academic year within
    10 minutes into one row (ליווי fields autosave one at a time; the advisors editor fires one
    call per added/removed advisor). Oldest-first in and out; a field changed and then changed
    back inside the window drops out."""
    merged: list[dict] = []
    for ev in events:
        prev = merged[-1] if merged else None
        if (prev and ev["action"] == "updated" and prev["action"] == "updated"
                and not ev.get("request_id") and not prev.get("request_id")
                and ev.get("actor_id") == prev.get("actor_id") and ev.get("source") == prev.get("source")
                and ev.get("academic_year") == prev.get("academic_year")):
            try:
                gap = (_parse_db_timestamp(ev["created_at"]) - _parse_db_timestamp(prev["created_at"])).total_seconds()
            except Exception:
                gap = _ACTIVITY_MERGE_WINDOW_SECONDS + 1
            if gap <= _ACTIVITY_MERGE_WINDOW_SECONDS:
                changes = dict(prev.get("changes") or {})
                for f, ch in (ev.get("changes") or {}).items():
                    changes[f] = {"from": changes[f]["from"], "to": ch["to"]} if f in changes else ch
                changes = {f: ch for f, ch in changes.items()
                           if school_activity._norm(f, ch["from"]) != school_activity._norm(f, ch["to"])}
                prev.update(changes=changes, created_at=ev["created_at"])
                prev["merged_count"] = prev.get("merged_count", 1) + 1
                if not changes:
                    merged.pop()
                continue
        merged.append(dict(ev))
    return merged


@router.get("/{school_id}/activity")
def get_school_activity(school_id: str, user: Annotated[dict, Depends(get_current_user)], fields: str | None = None):
    """Activity log ("תיעוד פעולות") of the school card's "פרטי בית הספר" tab — newest first.
    Merges direct changes (school_activity, see school_activity.py) with update requests
    (school_update_requests: requester, per-field before/after and approve/reject decision).
    `fields` (comma-separated) narrows it to those fields."""
    only = {f.strip() for f in (fields or "").split(",") if f.strip()} or None
    school, rows, requests = None, [], []
    for attempt in range(2):
        try:
            db = get_admin_client()
            _ensure_can_view_school_card(db, user)
            _require_school_in_org(db, user, school_id)
            school = (db.table("schools").select("id, created_at, created_via")
                      .eq("id", school_id).eq("org_id", user["org_id"]).execute().data or [None])[0]
            rows = (db.table("school_activity").select("*")
                    .eq("school_id", school_id).eq("org_id", user["org_id"])
                    .order("created_at").execute().data or [])
            requests = (db.table("school_update_requests").select("*")
                        .eq("school_id", school_id).order("created_at").execute().data or [])
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_school_activity attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_school_activity failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    if only:
        narrowed = []
        for r in rows:
            ch = {k: v for k, v in (r.get("changes") or {}).items() if k in only}
            if ch:
                narrowed.append({**r, "changes": ch})
        rows = narrowed
        requests = [{**q, "proposed_changes": {k: v for k, v in (q.get("proposed_changes") or {}).items() if k in only}}
                    for q in requests]
        requests = [q for q in requests if q["proposed_changes"]]

    # Changes applied by approving a request are shown inside that request's card, not twice.
    applied_by_request: dict[str, dict] = {}
    direct = []
    for r in rows:
        if r.get("request_id"):
            applied_by_request.setdefault(r["request_id"], {}).update(r.get("changes") or {})
        else:
            direct.append(r)
    events = []
    for e in _merge_school_activity(direct):
        events.append({**e, "kind": "change" if e["action"] == "updated" else e["action"]})

    # Sent emails (note_emails.py): did one bounce since? — non-fatal.
    email_ids = [((e.get("changes") or {}).get("email") or {}).get("to", {}).get("email_id")
                 for e in events if e["kind"] == "email_sent"]
    email_ids = [i for i in email_ids if i]
    if email_ids:
        try:
            bounced = {r["id"] for r in (get_admin_client().table("meeting_note_emails").select("id")
                       .in_("id", email_ids).eq("bounce_check_status", "bounced").execute().data or [])}
            for e in events:
                if e["kind"] == "email_sent":
                    e["bounced"] = (((e.get("changes") or {}).get("email") or {}).get("to") or {}).get("email_id") in bounced
        except Exception as exc:
            logger.warning("school activity: email bounce enrichment failed (non-fatal): %s", exc)

    for req in requests:
        proposed = req.get("proposed_changes") or {}
        is_delete = proposed.get("_action") == "delete_school"
        originals = req.get("original_values") or {}
        decisions = req.get("field_decisions") or {}
        applied = applied_by_request.get(req["id"], {})
        req_rows = []
        for f, to in proposed.items():
            if f in _REQUEST_INTERNAL_KEYS:
                continue
            if f in originals:
                frm, known = originals[f], True
            elif f in applied:
                frm, known = applied[f].get("from"), True
            else:
                frm, known = None, False
            if req["status"] == "pending":
                decision = "pending"
            else:
                decision = decisions.get(f) or ("approved" if req["status"] == "approved" else "rejected")
            req_rows.append({"field": f, "from": frm, "from_known": known, "to": to, "decision": decision})
        if not req_rows and not is_delete:
            continue
        events.append({
            "id": req["id"],
            "kind": "request",
            "is_delete": is_delete,
            "status": req["status"],
            "actor_id": req.get("requester_id"),
            "actor_type": "user",
            "source": "update_request",
            "created_at": req.get("resolved_at") or req.get("created_at"),
            "submitted_at": req.get("created_at"),
            "resolved_at": req.get("resolved_at"),
            "reviewer_id": req.get("reviewer_id"),
            "reviewer_note": req.get("reviewer_note"),
            "rows": req_rows,
        })

    # Schools created before the log existed: derive the creation row from the school itself.
    if school and not only and not any(e["kind"] == "created" for e in events):
        events.append({
            "id": f"legacy-{school_id}",
            "kind": "created",
            "legacy": True,
            "actor_id": None,
            "actor_type": "unknown",
            "source": "import" if (school.get("created_via") or "").startswith("import") else None,
            "created_at": school.get("created_at"),
            "changes": None,
        })

    oldest = datetime.min.replace(tzinfo=timezone.utc)

    def _sort_key(e):
        try:
            return _parse_db_timestamp(e["created_at"]) if e.get("created_at") else oldest
        except Exception:
            return oldest
    events.sort(key=_sort_key, reverse=True)

    # Enrichment (non-fatal): names of actors, reviewers and of user ids inside list values.
    user_ids: set[str] = set()
    for e in events:
        for k in ("actor_id", "reviewer_id"):
            if e.get(k):
                user_ids.add(e[k])
        pairs = [(f, ch.get("from"), ch.get("to")) for f, ch in (e.get("changes") or {}).items()]
        pairs += [(r["field"], r.get("from"), r.get("to")) for r in e.get("rows") or []]
        for f, frm, to in pairs:
            if f in _SCHOOL_ACTIVITY_LIST_FIELDS:
                for v in (frm or []) + (to or []):
                    if isinstance(v, str):
                        user_ids.add(v)
    profiles = {}
    if user_ids:
        try:
            db = get_admin_client()
            profiles = {p["id"]: {"full_name": p.get("full_name"), "email": p.get("email")}
                        for p in db.table("profiles").select("id, full_name, email").in_("id", list(user_ids)).execute().data or []}
        except Exception as exc:
            logger.warning("get_school_activity enrichment failed (non-fatal): %s", exc)
    return {"events": events, "profiles": profiles}


class MeetingNoteCreateIn(BaseModel):
    content: str
    content_html: str | None = None


# Rich-text meeting notes (RichNoteEditor / TipTap output). `content` stays the plain-text
# version (mentions, notification previews, activity log); `content_html` is only ever rendered
# by RichNoteView, which runs DOMPurify with the same allowlist (rich_html.py) as a second layer.
def _sanitize_note_html(html: str | None) -> str | None:
    return sanitize_rich_html(html, too_long_detail="ההערה ארוכה מדי")


@router.post("/{school_id}/meetings/{meeting_id}/notes")
def create_meeting_note(school_id: str, meeting_id: str, body: MeetingNoteCreateIn, user: Annotated[dict, Depends(get_current_user)]):
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="לא ניתן לשמור הערה ריקה")
    content_html = _sanitize_note_html(body.content_html)
    db = get_admin_client()
    # Was missing entirely (no access check at all).
    _require_school_in_org(db, user, school_id)
    row = db.table("meeting_notes").insert({
        "meeting_id": meeting_id,
        "school_id": school_id,
        "group_id": str(uuid4()),
        "author_id": user["id"],
        "content": content,
        "content_html": content_html,
    }).execute()
    note = row.data[0]
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=None, action="note_added",
        meta={"content": content, "note_id": note["id"]},
    )
    _notify_note_mentions(db, user, school_id, meeting_id, note["id"], content)
    return note


def _notify_note_mentions(db, user: dict, school_id: str, meeting_id: str, note_id: str,
                          content: str, previous_content: str = "") -> None:
    """Sends a "mention" notification to every org user tagged (@Full Name) in `content` who was
    NOT already tagged in `previous_content` — so a note saved repeatedly while being written
    (save-and-continue) notifies each person once, when they are first tagged. Non-fatal."""
    try:
        profiles = db.table("profiles").select("id, full_name").eq("org_id", user["org_id"]).execute().data or []
        mentioned_ids = [
            p["id"] for p in profiles
            if p.get("full_name") and f'@{p["full_name"]}' in content
            and f'@{p["full_name"]}' not in (previous_content or "") and p["id"] != user["id"]
        ]
        if mentioned_ids:
            school_row = db.table("schools").select("name, authority, symbol").eq("id", school_id).execute()
            school = school_row.data[0] if school_row.data else {}
            school_name = school.get("name") or "בית ספר"
            notif_rows = [{
                "recipient_id": uid,
                "type": "mention",
                "ref_id": meeting_id,
                "school_id": school_id,
                "data": {
                    "title": f'{user.get("full_name", "משתמש")} תייג אותך בהערה ב-{school_name}',
                    "school_name": school_name,
                    "school_authority": school.get("authority"),
                    "school_symbol": school.get("symbol"),
                    "sender_name": user.get("full_name", ""),
                    "note_preview": content[:100],
                    "note_id": note_id,
                    "meeting_id": meeting_id,
                    "deeplink": f"/school/{school_id}?tab=meetings&meeting={meeting_id}&note={note_id}",
                },
            } for uid in mentioned_ids]
            _create_notifications(db, notif_rows, pref_key="notify_mention")
    except Exception as exc:
        logger.warning("meeting note mention notify failed (non-fatal): %s", exc)


class MeetingNoteSegmentIn(BaseModel):
    content: str
    content_html: str | None = None


def _get_meeting_note_author(db, user: dict, school_id: str, meeting_id: str, segment_id: str) -> str:
    # The school must be the caller's org's (and an advisor's), and the note that school's.
    _require_school_in_org(db, user, school_id)
    existing = (db.table("meeting_notes").select("author_id").eq("id", segment_id)
                .eq("meeting_id", meeting_id).eq("school_id", school_id).execute())
    if not existing.data:
        raise HTTPException(status_code=404, detail="ההערה לא נמצאה")
    return existing.data[0]["author_id"]


# Meeting notes are strictly self-edit/self-delete only — unlike school_notes /
# partial_row_updates above, there is NO cross-user override for owner/manager here. Every
# user, regardless of role, can only edit or delete a note they authored themselves; every
# other user's note is view-only to them.
@router.patch("/{school_id}/meetings/{meeting_id}/notes/segments/{segment_id}")
def edit_meeting_note_segment(school_id: str, meeting_id: str, segment_id: str, body: MeetingNoteSegmentIn, user: Annotated[dict, Depends(get_current_user)]):
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="לא ניתן לשמור הערה ריקה")
    content_html = _sanitize_note_html(body.content_html)
    db = get_admin_client()
    author_id = _get_meeting_note_author(db, user, school_id, meeting_id, segment_id)
    if user["id"] != author_id:
        raise HTTPException(status_code=403, detail="ניתן לערוך רק הערות שכתבת בעצמך")
    old_content = None
    try:
        old_content = (db.table("meeting_notes").select("content").eq("id", segment_id).execute().data or [{}])[0].get("content")
    except Exception as exc:
        logger.warning("note edit activity: old content read failed (non-fatal): %s", exc)
    db.table("meeting_notes").update({
        "content": content,
        "content_html": content_html,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", segment_id).execute()
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=None, action="note_edited",
        meta={"content": content, "previous_content": old_content, "note_id": segment_id},
    )
    # Only when the previous content is known — otherwise every existing tag would re-notify.
    if old_content is not None:
        _notify_note_mentions(db, user, school_id, meeting_id, segment_id, content, old_content)
    return {"ok": True, "content_html": content_html}


@router.delete("/{school_id}/meetings/{meeting_id}/notes/segments/{segment_id}")
def delete_meeting_note_segment(school_id: str, meeting_id: str, segment_id: str, user: Annotated[dict, Depends(get_current_user)]):
    # Deletion (unlike editing above) DOES have an owner/manager override — they may delete
    # any user's note, gated in the frontend behind a "are you sure" confirmation naming the
    # original author. An advisor may still only delete their own.
    db = get_admin_client()
    author_id = _get_meeting_note_author(db, user, school_id, meeting_id, segment_id)
    if user["id"] != author_id and user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="ניתן למחוק רק הערות שכתבת בעצמך")
    deleted_content = None
    try:
        deleted_content = (db.table("meeting_notes").select("content").eq("id", segment_id).execute().data or [{}])[0].get("content")
    except Exception as exc:
        logger.warning("note delete activity: content read failed (non-fatal): %s", exc)
    db.table("meeting_notes").delete().eq("id", segment_id).eq("meeting_id", meeting_id).execute()
    meeting_activity.log_meeting_activity(
        db, meeting_id=meeting_id, school_id=school_id, org_id=user["org_id"],
        actor_id=user["id"], actor_type="user", source=None, action="note_deleted",
        meta={"content": deleted_content, "author_id": author_id},
    )
    return {"ok": True}


# ---------------------------------------------------------------------------
# Permissions — role defaults + per-user overrides
# ---------------------------------------------------------------------------

# All supported permission keys with their role defaults
PERMISSION_DEFAULTS: dict[str, dict[str, bool]] = {
    "can_view_school_card":         {"manager": True,  "advisor": True},
    "can_approve_update_requests":  {"manager": False, "advisor": False},
    "can_invite_users":             {"manager": True,  "advisor": False},
    "can_delete_users":             {"manager": False, "advisor": False},
    "can_change_user_role":         {"manager": False, "advisor": False},
    "can_delete_schools":           {"manager": False, "advisor": False},
    "can_add_school":               {"manager": True,  "advisor": False},
    # Excel import of many schools at once — needs can_add_school too. Granted by the owner only.
    "can_import_schools":           {"manager": True,  "advisor": False},
    "can_edit_school_directly":     {"manager": True,  "advisor": False},
    "can_request_school_update":    {"manager": True,  "advisor": True},
    "can_delete_own_meetings":      {"manager": True,  "advisor": True},
    # Advisor: only files they uploaded; manager: any file a manager/advisor uploaded, never the
    # owner's (schools_router._school_file_delete_refusal).
    "can_delete_school_files":      {"manager": True,  "advisor": True},
    "can_manage_user_permissions":  {"manager": False, "advisor": False},
    "can_manage_manager_permissions": {"manager": False, "advisor": False},
    "can_view_billing":             {"manager": False, "advisor": False},
    "can_manage_billing":           {"manager": False, "advisor": False},
    "can_edit_meeting_automations": {"manager": True,  "advisor": False},
    "can_edit_goal_automations":    {"manager": True,  "advisor": False},
    "can_remove_call_from_school":  {"manager": True,  "advisor": False},
    # Self-service edit of one's own profile fields. Relevant to advisors only
    # (manager/owner always edit their own profile directly). Default ON = direct edit;
    # OFF routes the change through the approval flow (profile_update_requests).
    "can_edit_own_work_phone":       {"manager": True,  "advisor": True},
    "can_edit_own_knowledge_areas":  {"manager": True,  "advisor": True},
    # ניהול → "הגדרות" (org details + office phones). Managers only; granted by the owner only.
    "can_view_org_settings":         {"manager": False, "advisor": False},
    "can_edit_org_settings":         {"manager": False, "advisor": False},
}

# Permission keys only the owner may grant or revoke (role default or per-user override) —
# a manager holding can_manage_*_permissions must not be able to grant them to themselves
# through another manager or the role default.
OWNER_ONLY_GRANT_PERMISSIONS = {"can_view_org_settings", "can_edit_org_settings", "can_import_schools"}

# Permission keys that are not applicable to managers (manager/owner always edit their
# own profile directly, so these gates only ever apply to advisors).
MANAGER_NA_PERMISSIONS = {"can_edit_own_work_phone", "can_edit_own_knowledge_areas"}

PERMISSION_LABELS: dict[str, str] = {
    "can_view_school_card":         "צפייה בכרטיס בית ספר",
    "can_approve_update_requests":  "לאשר בקשות עריכת פרטים",
    "can_invite_users":             "להוסיף משתמש חדש",
    "can_delete_users":             "למחוק משתמש קיים",
    "can_change_user_role":         "לשנות תפקיד של משתמש",
    "can_delete_schools":           "למחוק בית ספר קיים",
    "can_add_school":               "להוסיף בית ספר חדש",
    "can_import_schools":           "לייבא בתי ספר מקובץ אקסל (הוספה ועדכון של הרבה בתי ספר בבת אחת)",
    "can_edit_school_directly":     "לערוך בית ספר קיים ישירות (מבלי להגיש בקשה לעריכת פרטים)",
    "can_request_school_update":    "להגיש בקשה לעריכת פרטי בית ספר",
    "can_delete_own_meetings":      "למחוק נתוני פגישה של בית ספר",
    "can_delete_school_files":      "למחוק קבצים מאזור 'קבצים' בכרטיס בית ספר",
    "can_manage_user_permissions":  "לערוך הרשאות של יועצים",
    "can_manage_manager_permissions": "לערוך הרשאות בהתאמה אישית של מנהלים אחרים",
    "can_view_billing":             "לצפות באזור 'חיובים' של הארגון",
    "can_manage_billing":           "לנהל את אזור 'חיובים' (לרבות אמצעי תשלום)",
    "can_edit_meeting_automations": "לערוך אוטומציות של פגישות",
    "can_edit_goal_automations":    "לערוך אוטומציות של יעדים",
    "can_remove_call_from_school":  "להסיר שיחה מטאב 'שיחות' בכרטיס בית ספר",
    "can_edit_own_work_phone":      "לערוך ישירות מספר טלפון עבודה",
    "can_edit_own_knowledge_areas": "לערוך ישירות תחומי ידע",
    "can_view_org_settings":        "לצפות באזור 'הגדרות' של הארגון (פרטי הארגון וטלפוני משרד)",
    "can_edit_org_settings":        "לערוך את אזור 'הגדרות' (טלפון הבעלים וטלפוני משרד)",
}


class PermissionSettingIn(BaseModel):
    role: str
    permission: str
    allowed: bool


class UserPermissionOverrideIn(BaseModel):
    permission: str
    allowed: bool | None  # None = remove override (revert to role default)


def _get_owner_id(db, user: dict) -> str:
    """Return the owner's profile ID for the current tenant.
    org_id on profiles is the organizations table ID, NOT the owner's profile ID.
    To find the owner: query profiles WHERE role='owner' AND org_id=user['org_id'].
    """
    if user["role"] == "owner" and not user.get("support_mode"):
        return user["id"]
    if user.get("org_id"):
        rows = db.table("profiles").select("id").eq("role", "owner").eq("org_id", user["org_id"]).execute().data or []
        if rows:
            return rows[0]["id"]
    # No unscoped fallback: an org-less "any owner" lookup would hand back ANOTHER org's
    # owner, cross-wiring permission settings between tenants.
    raise HTTPException(status_code=404, detail="לא נמצא בעלים בארגון")


# Effective-permission cache. _check_permission costs up to 3 queries and ran ~80k times a day
# (~13% of Supabase log ingestion), while permissions change rarely. Every write path that can
# change an answer (role defaults, per-user overrides, role change, user deletion) calls
# invalidate_permission_cache(), so a change made through the app applies at once, as before.
# The TTL only bounds changes made outside this process (a manual DB edit) — same model as
# auth._profile_cache. Role and org are part of the key, so a new role / another org never
# reuses an answer.
_PERMISSION_CACHE_TTL = 60  # seconds
_permission_cache: dict = {}  # (user_id, role, org_id, permission) -> (allowed, monotonic time)
_permission_cache_gen = 0
_permission_cache_lock = threading.Lock()


def invalidate_permission_cache() -> None:
    """Drops every cached answer. Bumping the generation also stops a lookup that began before
    the change from storing its (now stale) answer after it."""
    global _permission_cache_gen
    with _permission_cache_lock:
        _permission_cache.clear()
        _permission_cache_gen += 1
    admin_access.clear_cache()


def _check_permission(db, user: dict, permission: str) -> bool:
    """Resolve effective permission for a user: override → role default → system default.
    Owner always returns True. Errors fall through to system default (fail-open for non-destructive,
    but callers decide whether to raise 403 or silently skip). An answer reached through an error
    is never cached, so a transient failure doesn't outlive its own request.
    """
    if user["role"] == "owner":
        return True
    # "הרשאות ניהול" → בתי ספר → "עריכה מלאה" is direct editing of the school's details, so every
    # direct-edit path (card, contacts, accompanying advisors, accounts) treats it as this permission.
    if (permission == "can_edit_school_directly" and user["role"] == "advisor"
            and admin_access.has_admin_access(db, user, "admin_schools_edit")):
        return True

    key = (user["id"], user["role"], user.get("org_id"), permission)
    cached = _permission_cache.get(key)
    if cached and time.monotonic() - cached[1] < _PERMISSION_CACHE_TTL:
        return cached[0]
    gen = _permission_cache_gen

    def _remember(allowed: bool) -> bool:
        with _permission_cache_lock:
            if gen == _permission_cache_gen:
                _permission_cache[key] = (allowed, time.monotonic())
        return allowed

    lookups_ok = True

    # Layer 1: per-user override
    try:
        ov = db.table("user_permission_overrides").select("allowed") \
            .eq("user_id", user["id"]).eq("permission", permission).execute()
        if ov.data:
            return _remember(ov.data[0]["allowed"])
    except Exception as exc:
        lookups_ok = False
        logger.warning("_check_permission override lookup failed (non-fatal): %s", exc)

    # Layer 2: org role default
    try:
        owner_id = _get_owner_id(db, user)
        rs = db.table("permission_settings").select("allowed") \
            .eq("owner_id", owner_id).eq("role", user["role"]).eq("permission", permission).execute()
        if rs.data:
            allowed = rs.data[0]["allowed"]
            return _remember(allowed) if lookups_ok else allowed
    except Exception as exc:
        lookups_ok = False
        logger.warning("_check_permission role default lookup failed (non-fatal): %s", exc)

    # Layer 3: system default
    allowed = PERMISSION_DEFAULTS.get(permission, {}).get(user["role"], False)
    return _remember(allowed) if lookups_ok else allowed


@router.get("/permissions/defaults")
def get_permission_defaults(user: Annotated[dict, Depends(get_current_user)]):
    """Return role defaults for this org merged with system defaults."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            owner_id = _get_owner_id(db, user)
            saved = db.table("permission_settings").select("role,permission,allowed").eq("owner_id", owner_id).execute().data or []
            saved_map = {(r["role"], r["permission"]): r["allowed"] for r in saved}

            result = {}
            for perm, role_defaults in PERMISSION_DEFAULTS.items():
                result[perm] = {
                    "label": PERMISSION_LABELS[perm],
                    "manager": saved_map.get(("manager", perm), role_defaults["manager"]),
                    "advisor": saved_map.get(("advisor", perm), role_defaults["advisor"]),
                }
            return result
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_permission_defaults attempt 1 failed: %s — retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_permission_defaults failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב")


@router.put("/permissions/defaults")
def set_permission_default(body: PermissionSettingIn, user: Annotated[dict, Depends(get_current_user)]):
    """Owner saves a role-level default. Manager with can_manage_user_permissions can edit advisor defaults only."""
    if user["role"] == "manager":
        db_pre = get_admin_client()
        if not _check_permission(db_pre, user, "can_manage_user_permissions"):
            raise HTTPException(status_code=403, detail="אין הרשאה לעריכת הרשאות")
        if body.role != "advisor":
            raise HTTPException(status_code=403, detail="מנהל יכול לערוך הרשאות של יועצים בלבד")
    elif user["role"] != "owner":
        raise HTTPException(status_code=403, detail="פעולה זו מיועדת לבעלים בלבד")

    if body.permission not in PERMISSION_DEFAULTS:
        raise HTTPException(status_code=400, detail="הרשאה לא מוכרת")
    if body.permission in OWNER_ONLY_GRANT_PERMISSIONS and user["role"] != "owner":
        raise HTTPException(status_code=403, detail="רק הבעלים יכול לשנות הרשאה זו")
    if body.role not in ("manager", "advisor"):
        raise HTTPException(status_code=400, detail="תפקיד לא תקין")

    for attempt in range(2):
        try:
            db = get_admin_client()
            owner_id = _get_owner_id(db, user)
            db.table("permission_settings").upsert(
                {"owner_id": owner_id, "role": body.role, "permission": body.permission, "allowed": body.allowed},
                on_conflict="owner_id,role,permission",
            ).execute()
            invalidate_permission_cache()
            return {"ok": True}
        except Exception as exc:
            if attempt == 0:
                logger.warning("set_permission_default attempt 1 failed: %s — retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("set_permission_default failed: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב")


def _require_can_edit_automations(db, user: dict) -> None:
    if user["role"] == "owner":
        return
    if user["role"] == "manager" and _check_permission(db, user, "can_edit_meeting_automations"):
        return
    raise HTTPException(status_code=403, detail="אין הרשאה לעריכת אוטומציות")


@router.get("/meetings/automations")
def get_meeting_automations(user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _require_can_edit_automations(db, user)
    org = db.table("organizations").select(
        "meeting_reminders_enabled, secretary_upload_request_enabled, auto_complete_meetings_from_activity_enabled, "
        + _OVERDUE_SETTINGS_COLS
    ).eq("id", user["org_id"]).single().execute().data or {}
    return {
        "meeting_reminders_enabled": org.get("meeting_reminders_enabled", True),
        "secretary_upload_request_enabled": org.get("secretary_upload_request_enabled", True),
        # Defaults to False, unlike the other automations above — higher-impact (auto-changes
        # meeting status), must stay opt-in until an owner/manager explicitly turns it on.
        "auto_complete_meetings_from_activity_enabled": org.get("auto_complete_meetings_from_activity_enabled", False),
        "overdue_status_alerts_enabled": bool(org.get("overdue_status_alerts_enabled")),
        "overdue_status_alert_days": overdue_status_alerts.clean_days(org.get("overdue_status_alert_days"))
            or overdue_status_alerts.DEFAULT_DAYS,
        "overdue_status_alert_hours": overdue_status_alerts.clean_hours(org.get("overdue_status_alert_hours"))
            or overdue_status_alerts.DEFAULT_HOURS,
        "overdue_summary_enabled": bool(org.get("overdue_summary_enabled")),
        "overdue_summary_recipient_ids": [str(x) for x in (org.get("overdue_summary_recipient_ids") or [])],
        "overdue_summary_frequency": org.get("overdue_summary_frequency") or "weekly",
        "overdue_summary_weekday": org.get("overdue_summary_weekday") if org.get("overdue_summary_weekday") is not None else 0,
        "overdue_summary_hour": org.get("overdue_summary_hour") if org.get("overdue_summary_hour") is not None else 8,
        # "חלונית סוף פגישה" — NULL = as before the setting; the effective value is shown.
        **{f"end_prompt_{k}": v for k, v in meeting_end_prompts.settings_of(org).items() if k != "since"},
    }


_OVERDUE_SETTINGS_COLS = (
    "overdue_status_alerts_enabled, overdue_status_alert_days, overdue_status_alert_hours, "
    "overdue_summary_enabled, overdue_summary_recipient_ids, overdue_summary_frequency, "
    "overdue_summary_weekday, overdue_summary_hour, "
    "end_prompt_scope, end_prompt_delay_minutes, end_prompt_mode, end_prompt_dismiss"
)


class MeetingAutomationsIn(BaseModel):
    meeting_reminders_enabled: bool | None = None
    secretary_upload_request_enabled: bool | None = None
    auto_complete_meetings_from_activity_enabled: bool | None = None
    overdue_status_alerts_enabled: bool | None = None
    overdue_status_alert_days: list[int] | None = None
    overdue_status_alert_hours: list[int] | None = None
    overdue_summary_enabled: bool | None = None
    overdue_summary_recipient_ids: list[str] | None = None
    overdue_summary_frequency: str | None = None
    overdue_summary_weekday: int | None = None
    overdue_summary_hour: int | None = None
    end_prompt_scope: str | None = None
    end_prompt_delay_minutes: int | None = None
    end_prompt_mode: str | None = None
    end_prompt_dismiss: str | None = None


@router.put("/meetings/automations")
def set_meeting_automations(body: MeetingAutomationsIn, user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _require_can_edit_automations(db, user)
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    if "overdue_status_alert_days" in patch:
        patch["overdue_status_alert_days"] = overdue_status_alerts.clean_days(patch["overdue_status_alert_days"])
        if not patch["overdue_status_alert_days"]:
            raise HTTPException(status_code=400, detail="יש לבחור לפחות יום אחד")
    if "overdue_status_alert_hours" in patch:
        patch["overdue_status_alert_hours"] = overdue_status_alerts.clean_hours(patch["overdue_status_alert_hours"])
        if not patch["overdue_status_alert_hours"]:
            raise HTTPException(status_code=400, detail="יש לבחור לפחות שעה אחת")
    if "overdue_summary_frequency" in patch and patch["overdue_summary_frequency"] not in overdue_status_alerts.SUMMARY_FREQUENCIES:
        raise HTTPException(status_code=400, detail="תדירות לא תקינה")
    if "overdue_summary_weekday" in patch and not 0 <= patch["overdue_summary_weekday"] <= 6:
        raise HTTPException(status_code=400, detail="יום לא תקין")
    if "overdue_summary_hour" in patch and patch["overdue_summary_hour"] not in overdue_status_alerts.ALERT_HOURS:
        raise HTTPException(status_code=400, detail="שעה לא תקינה")
    if "overdue_summary_recipient_ids" in patch:
        # Owners/managers of the caller's own org only.
        wanted = list(dict.fromkeys(str(x) for x in patch["overdue_summary_recipient_ids"]))
        own = {
            p["id"] for p in (
                db.table("profiles").select("id").eq("org_id", user["org_id"]).in_("role", ["owner", "manager"])
                .in_("id", wanted).execute().data or []
            )
        } if wanted else set()
        patch["overdue_summary_recipient_ids"] = [x for x in wanted if x in own]
    for field, allowed in (("end_prompt_scope", meeting_end_prompts.SCOPES),
                           ("end_prompt_delay_minutes", meeting_end_prompts.DELAYS),
                           ("end_prompt_mode", meeting_end_prompts.MODES),
                           ("end_prompt_dismiss", meeting_end_prompts.DISMISS)):
        if field in patch and patch[field] not in allowed:
            raise HTTPException(status_code=400, detail="ערך לא תקין בהגדרות חלונית סוף פגישה")
    if patch.get("end_prompt_dismiss") == "until_answered":
        # Asked again only about meetings that ended from now on — never a flood of the past week.
        current = db.table("organizations").select("end_prompt_dismiss").eq("id", user["org_id"]).execute().data or [{}]
        if current[0].get("end_prompt_dismiss") != "until_answered":
            patch["end_prompt_since"] = datetime.now(timezone.utc).isoformat()
    if not patch:
        return {"ok": True}
    db.table("organizations").update(patch).eq("id", user["org_id"]).execute()
    closed = ((overdue_status_alerts.KIND_PERSONAL, overdue_status_alerts.KIND_SUMMARY)
              if patch.get("overdue_status_alerts_enabled") is False
              else (overdue_status_alerts.KIND_SUMMARY,) if patch.get("overdue_summary_enabled") is False else ())
    if closed:
        try:
            overdue_status_alerts.close_pending(db, user["org_id"], closed)
        except Exception as exc:
            logger.warning("set_meeting_automations: closing pending overdue alerts failed (non-fatal): %s", exc)
    return {"ok": True, **({"overdue_summary_recipient_ids": patch["overdue_summary_recipient_ids"]}
                           if "overdue_summary_recipient_ids" in patch else {})}


# "עדכון סטטוס פגישה" — the end-of-meeting popup (meeting_end_prompts.py).

def _end_prompt_org(db, org_id: str) -> dict:
    rows = db.table("organizations").select(meeting_end_prompts.SETTINGS_COLS).eq("id", org_id).execute().data
    return rows[0] if rows else {}


@router.get("/meetings/end-prompts/due")
def get_due_end_prompts(user: Annotated[dict, Depends(get_current_user)]):
    """Polled by the sidebar every minute — never raises (§9)."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            org = _end_prompt_org(db, user["org_id"])
            settings = meeting_end_prompts.settings_of(org)
            return {"mode": settings["mode"], "dismiss": settings["dismiss"],
                    "prompts": meeting_end_prompts.due_for_user(db, org, user["org_id"], user["id"])}
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("get_due_end_prompts failed after 2 attempts: %s", exc)
    # mode None = unknown: the sidebar then holds a manager's manual reminder until the next poll.
    return {"mode": None, "dismiss": "allow", "prompts": []}


def _end_prompt_meeting(db, user: dict, meeting_id: str, school_id: str | None = None) -> dict:
    """A meeting of the caller's org on which the caller is a performing advisor."""
    q = (db.table("meetings").select("id, school_id, meeting_date, start_time, end_time, status, advisor_ids, schools!inner(org_id)")
         .eq("id", meeting_id).eq("schools.org_id", user["org_id"]))
    if school_id:
        q = q.eq("school_id", school_id)
    rows = q.execute().data or []
    if not rows:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    if user["id"] not in (rows[0].get("advisor_ids") or []):
        raise HTTPException(status_code=403, detail="אינך יועץ מבצע בפגישה זו")
    return rows[0]


class EndPromptActionIn(BaseModel):
    action: str  # "shown" | "later" | "answered"
    answer: str | None = None


@router.post("/meetings/{meeting_id}/end-prompt")
def record_end_prompt(meeting_id: str, body: EndPromptActionIn, user: Annotated[dict, Depends(get_current_user)]):
    if body.action not in ("shown", "later", "answered"):
        raise HTTPException(status_code=400, detail="פעולה לא תקינה")
    db = get_admin_client()
    meeting = _end_prompt_meeting(db, user, meeting_id)
    settings = meeting_end_prompts.settings_of(_end_prompt_org(db, user["org_id"]))
    meeting_end_prompts.record(db, org_id=user["org_id"], meeting=meeting, user_id=user["id"],
                               action=body.action, answer=body.answer, settings=settings)
    return {"ok": True}


@router.get("/meetings/{meeting_id}/end-prompt/calls")
def get_end_prompt_calls(meeting_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """The caller's calls linked to the meeting now — the popup re-reads it on "זמן שונה", since a
    call may be linked after the popup opened."""
    db = get_admin_client()
    _end_prompt_meeting(db, user, meeting_id)
    count, seconds = meeting_end_prompts.my_calls(db, [meeting_id], user["id"]).get(meeting_id, (0, 0))
    return {"my_calls_count": count, "my_calls_seconds": seconds}


class EndReportIn(BaseModel):
    kind: str  # "yes" | "other_time" | "calls_only"
    start_time: str | None = None
    end_time: str | None = None
    details: str | None = None


@router.post("/{school_id}/meetings/{meeting_id}/end-report")
def report_meeting_end(school_id: str, meeting_id: str, body: EndReportIn, user: Annotated[dict, Depends(get_current_user)]):
    """The popup's answer when the org reports offline work ("שמור תכנון ורשום עבודה עצמאית"): the
    planned hours stay; the caller's time is added as their own offline work (split around the
    calls), and a still-scheduled meeting becomes completed. "calls_only" adds nothing."""
    if body.kind not in ("yes", "other_time", "calls_only"):
        raise HTTPException(status_code=400, detail="תשובה לא תקינה")
    db = get_admin_client()
    _require_school_access_for_meeting_activity(db, user, school_id)
    meeting = _end_prompt_meeting(db, user, meeting_id, school_id)
    span = None
    if body.kind != "calls_only":
        start = body.start_time if body.kind == "other_time" else (meeting.get("start_time") or "")[:5]
        end = body.end_time if body.kind == "other_time" else (meeting.get("end_time") or "")[:5]
        _validate_offline_span(start, end)
        span = (start, end)
    elif meeting.get("status") == "scheduled" and not meeting_end_prompts.my_calls(db, [meeting_id], user["id"]).get(meeting_id):
        # No call of the caller is linked yet: the meeting stays "נקבעה" until one is
        # (_complete_meetings_waiting_for_calls), so it is never "בוצעה" with no actual time.
        meeting_end_prompts.record(db, org_id=user["org_id"], meeting=meeting, user_id=user["id"],
                                   action="answered", answer=meeting_end_prompts.CALLS_PENDING)
        return {"ok": True, "waiting_for_calls": True}
    if span:
        # A span overlapping the caller's offline work in another meeting is refused (409
        # offline_overlap) before anything changes. Time already reported on this meeting is
        # simply left out of the span (skip_own_reported below).
        probe = {"id": "-", "start_time": offline_work_split.normalize_hm(span[0]),
                 "end_time": offline_work_split.normalize_hm(span[1]), "user_ids": [user["id"]]}
        _require_no_offline_overlap(db, user, _load_offline_meeting(db, school_id, meeting_id), probe, [])
    # The status first: a retry after a failure in between finds it completed and adds the time
    # once — the other order would report the span twice.
    current = db.table("meetings").select("status").eq("id", meeting_id).execute().data or [{}]
    if current[0].get("status") == "scheduled":
        data = {"status": "completed"}
        _apply_auto_complete_block(db, school_id, meeting_id, data)
        _apply_meeting_patch(db, user["org_id"], school_id, meeting_id, data,
                             actor_id=user["id"], actor_type="user", source="status_popup")
    if span:
        details = (body.details or "").strip()
        notes = f"{meeting_end_prompts.AUTO_REPORT_NOTE}: {details}" if details else meeting_end_prompts.AUTO_REPORT_NOTE
        _add_offline_block(db, user, school_id, meeting_id, span[0], span[1], notes, source="status_popup",
                           skip_own_reported=True)
    meeting_end_prompts.record(db, org_id=user["org_id"], meeting=meeting, user_id=user["id"],
                               action="answered", answer=body.kind)
    return {"ok": True}


# "תזכורת לעדכון סטטוס פגישות שהתאריך שלהן עבר" (overdue_status_alerts.py) — the live lists behind the
# bell notifications / popups, and the status update from them.

@router.get("/meetings/overdue-status/popup-due")
def get_overdue_popup_due(user: Annotated[dict, Depends(get_current_user)], include_advisor_pending: bool = False,
                          include_attendance: bool = False):
    """Polled every minute by the sidebar — one small query, never raises (§9). The daily
    "יועץ מלווה טרם הוגדר" and "שעון נוכחות" popups are checked only when asked (the sidebar asks
    every 5 minutes)."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            due = overdue_status_alerts.popups_due(db, user["org_id"], user["id"], overdue_status_alerts.il_now())
            is_manager = user["role"] in ("owner", "manager")
            # The daily "יועץ מלווה טרם הוגדר" popup rides on the same poll (no second request a minute).
            return {"popup_due": overdue_status_alerts.KIND_PERSONAL in due,
                    "summary_popup_due": is_manager and overdue_status_alerts.KIND_SUMMARY in due,
                    "advisor_pending_popup_due": bool(include_advisor_pending and is_manager
                                                      and advisor_pending_alerts.popup_due(db, user["org_id"], user["id"])),
                    **_attendance_popup(db, user, include_attendance)}
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("get_overdue_popup_due failed after 2 attempts: %s", exc)
    return {"popup_due": False, "summary_popup_due": False, "advisor_pending_popup_due": False,
            "attendance_popup_due": False, "attendance_popup_months": []}


def _attendance_popup(db, user: dict, asked: bool) -> dict:
    """The daily "שעון נוכחות" popup + the month it asks about (on the 1st: the previous month's
    final reminder). Its own try: a failure here never hides the meetings popups of the same poll."""
    months: list[str] = []
    if asked:
        try:
            months = attendance_reminders.popup_due(db, user["org_id"], user["id"], attendance_reminders.il_now())
        except Exception as exc:
            logger.warning("attendance popup-due check failed (non-fatal): %s", exc)
    return {"attendance_popup_due": bool(months), "attendance_popup_months": months}


@router.get("/meetings/overdue-status/my")
def get_my_overdue_meetings(user: Annotated[dict, Depends(get_current_user)]):
    """The caller's own list (popup / bell row)."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            org_id = user["org_id"]
            profiles = overdue_status_alerts.fetch_org_profiles(db, org_id)
            by_user = overdue_status_alerts.group_by_user(
                overdue_status_alerts.fetch_overdue_meetings(db, org_id, overdue_status_alerts.il_now().date()), profiles)
            return {"meetings": [overdue_status_alerts.serialize_meeting(m, profiles) for m in by_user.get(user["id"], [])]}
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_my_overdue_meetings attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_my_overdue_meetings failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.get("/meetings/overdue-status/by-user")
def get_overdue_meetings_summary(user: Annotated[dict, Depends(get_current_user)]):
    _require_manager(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            org_id = user["org_id"]
            profiles = overdue_status_alerts.fetch_org_profiles(db, org_id)
            by_user = overdue_status_alerts.group_by_user(
                overdue_status_alerts.fetch_overdue_meetings(db, org_id, overdue_status_alerts.il_now().date()), profiles)
            return {"users": overdue_status_alerts.summary_rows(by_user, profiles)}
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_overdue_meetings_summary attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_overdue_meetings_summary failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


class OverduePopupShownIn(BaseModel):
    kind: str = "personal"


@router.post("/meetings/overdue-status/popup-shown")
def mark_overdue_popup_shown(body: OverduePopupShownIn, user: Annotated[dict, Depends(get_current_user)]):
    if body.kind not in (overdue_status_alerts.KIND_PERSONAL, overdue_status_alerts.KIND_SUMMARY, "advisor_pending",
                         attendance_reminders.POPUP_KIND):
        raise HTTPException(status_code=400, detail="סוג לא תקין")
    try:
        if body.kind == attendance_reminders.POPUP_KIND:
            attendance_reminders.mark_popup_shown(get_admin_client(), user["org_id"], user["id"])
        elif body.kind == "advisor_pending":
            advisor_pending_alerts.mark_popup_shown(get_admin_client(), user["org_id"], user["id"])
        else:
            overdue_status_alerts.mark_popup_shown(get_admin_client(), user["org_id"], user["id"], body.kind)
    except Exception as exc:
        logger.warning("mark_overdue_popup_shown failed (non-fatal): %s", exc)
    return {"ok": True}


class OverdueStatusUpdateIn(BaseModel):
    status: str
    note: str | None = None


@router.patch("/meetings/overdue-status/{meeting_id}")
def update_overdue_meeting_status(meeting_id: str, body: OverdueStatusUpdateIn,
                                  user: Annotated[dict, Depends(get_current_user)]):
    """Status update from the alert table. Allowed for the meeting's own recipients (incl. the creator
    of a meeting with no advisor, whom the regular PATCH refuses) and for owners/managers."""
    if body.status not in overdue_status_alerts.ALLOWED_NEW_STATUSES:
        raise HTTPException(status_code=400, detail="סטטוס לא תקין")
    db = get_admin_client()
    org_id = user["org_id"]
    rows = (db.table("meetings").select(overdue_status_alerts.MEETING_COLS + ", status")
            .eq("id", meeting_id).eq("schools.org_id", org_id).execute().data or [])
    if not rows:
        raise HTTPException(status_code=404, detail="פגישה לא נמצאה")
    meeting = rows[0]
    if user["role"] not in ("owner", "manager"):
        profiles = overdue_status_alerts.fetch_org_profiles(db, org_id)
        if user["id"] not in overdue_status_alerts.recipients_for(meeting, profiles):
            raise HTTPException(status_code=403, detail="אין לך הרשאה לעדכן פגישה זו")
    if meeting.get("status") != "scheduled":
        raise HTTPException(status_code=409, detail={"code": "already_updated", "status": meeting.get("status")})
    data: dict = {"status": body.status}
    school_id = meeting["school_id"]
    _apply_auto_complete_block(db, school_id, meeting_id, data)
    result = _apply_meeting_patch(db, org_id, school_id, meeting_id, data,
                                  actor_id=user["id"], actor_type="user", source="overdue_alert")
    # The note goes where meeting notes live (the 📝 window) — meetings.notes is no longer shown.
    note = (body.note or "").strip()
    note_saved = None
    if note:
        try:
            row = db.table("meeting_notes").insert({
                "meeting_id": meeting_id, "school_id": school_id, "group_id": str(uuid4()),
                "author_id": user["id"], "content": note, "content_html": None,
            }).execute().data[0]
            meeting_activity.log_meeting_activity(
                db, meeting_id=meeting_id, school_id=school_id, org_id=org_id,
                actor_id=user["id"], actor_type="user", source="overdue_alert", action="note_added",
                meta={"content": note, "note_id": row["id"]},
            )
            note_saved = True
        except Exception as exc:
            logger.warning("update_overdue_meeting_status: note insert failed (status saved): %s", exc)
            note_saved = False
    return {**(result if isinstance(result, dict) else {}), "note_saved": note_saved}


# "בדיקת ביטולי פגישות" — daily alerts on meetings still "בוטלה" (cancel_review_alerts.py).
# Owner only, off by default; recipients are any users of the owner's own org.

@router.get("/meetings/cancel-review-alerts")
def get_cancel_review_alerts(user: Annotated[dict, Depends(get_current_user)]):
    _require_owner(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            org = db.table("organizations").select(
                "cancel_review_alerts_enabled, cancel_review_alert_recipient_ids"
            ).eq("id", user["org_id"]).single().execute().data or {}
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_cancel_review_alerts attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_cancel_review_alerts failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    return {
        "enabled": bool(org.get("cancel_review_alerts_enabled")),
        "recipient_ids": org.get("cancel_review_alert_recipient_ids") or [],
    }


class CancelReviewAlertsIn(BaseModel):
    enabled: bool | None = None
    recipient_ids: list[str] | None = None


@router.put("/meetings/cancel-review-alerts")
def set_cancel_review_alerts(body: CancelReviewAlertsIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_owner(user)
    db = get_admin_client()
    patch: dict = {}
    if body.recipient_ids is not None:
        wanted = list(dict.fromkeys(str(x) for x in body.recipient_ids))
        own = {
            p["id"] for p in (
                db.table("profiles").select("id").eq("org_id", user["org_id"]).in_("id", wanted).execute().data or []
            )
        } if wanted else set()
        patch["cancel_review_alert_recipient_ids"] = [x for x in wanted if x in own]
    if body.enabled is not None:
        current = db.table("organizations").select("cancel_review_alerts_enabled") \
            .eq("id", user["org_id"]).single().execute().data or {}
        patch["cancel_review_alerts_enabled"] = body.enabled
        if body.enabled and not current.get("cancel_review_alerts_enabled"):
            # Only cancellations from now on — turning it on never floods the org with older ones.
            patch["cancel_review_scan_after"] = datetime.now(timezone.utc).isoformat()
    if patch:
        db.table("organizations").update(patch).eq("id", user["org_id"]).execute()
    return {"ok": True, **({"recipient_ids": patch["cancel_review_alert_recipient_ids"]}
                           if "cancel_review_alert_recipient_ids" in patch else {})}


def _require_can_edit_goal_automations(db, user: dict) -> None:
    if user["role"] == "owner":
        return
    if user["role"] == "manager" and _check_permission(db, user, "can_edit_goal_automations"):
        return
    raise HTTPException(status_code=403, detail="אין הרשאה לעריכת אוטומציות")


class GoalAutomationsIn(BaseModel):
    goal_auto_update_enabled: bool | None = None


@router.get("/goals/automations")
def get_goal_automations(user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _require_can_edit_goal_automations(db, user)
    org = db.table("organizations").select("goal_auto_update_enabled").eq("id", user["org_id"]).single().execute().data or {}
    return {"goal_auto_update_enabled": org.get("goal_auto_update_enabled", True)}


@router.put("/goals/automations")
def set_goal_automations(body: GoalAutomationsIn, user: Annotated[dict, Depends(get_current_user)]):
    db = get_admin_client()
    _require_can_edit_goal_automations(db, user)
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    if not patch:
        return {"ok": True}
    db.table("organizations").update(patch).eq("id", user["org_id"]).execute()
    return {"ok": True}


@router.get("/permissions/overrides/counts")
def get_override_counts(user: Annotated[dict, Depends(get_current_user)]):
    """Return override count per user_id for all users in the org (manager+ only)."""
    _require_manager(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            # Was unscoped — returned override counts for users in EVERY org. Scope to the
            # caller's org via profiles.
            org_user_ids = {p["id"] for p in (db.table("profiles").select("id").eq("org_id", user["org_id"]).execute().data or [])}
            rows = db.table("user_permission_overrides").select("user_id, permission").execute().data or []
            rows = [r for r in rows if r["user_id"] in org_user_ids]
            # "הרשאות ניהול" have their own badge (GET /permissions/admin-access) — not counted here.
            rows = [r for r in rows if r.get("permission") not in admin_access.ALL_KEYS]
            counts: dict[str, int] = {}
            for r in rows:
                uid = r["user_id"]
                if user["role"] == "manager" and uid == user["id"]:
                    # Managers must never see their own override count/badge.
                    continue
                counts[uid] = counts.get(uid, 0) + 1
            return counts
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_override_counts attempt 1 failed: %s — retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_override_counts failed: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב")


@router.get("/permissions/overrides/{user_id}")
def get_user_overrides(user_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Return per-user overrides for a specific user (manager+ or self; a manager may never view their own)."""
    if user["role"] == "manager" and user["id"] == user_id:
        raise HTTPException(status_code=403, detail="אינך יכול/ה לצפות בהרשאות בהתאמה אישית של עצמך")
    if user["role"] not in ("owner", "manager") and user["id"] != user_id:
        raise HTTPException(status_code=403, detail="אין הרשאה")

    for attempt in range(2):
        try:
            db = get_admin_client()
            # user_id was never validated against the caller's org — a manager could read
            # another org's user's overrides by guessing their id.
            if user["id"] != user_id:
                target = db.table("profiles").select("id, role").eq("id", user_id).eq("org_id", user["org_id"]).execute()
                if not target.data:
                    raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
                if user["role"] == "manager" and target.data[0]["role"] == "manager":
                    if not _check_permission(db, user, "can_manage_manager_permissions"):
                        raise HTTPException(status_code=403, detail="אין הרשאה לצפייה בהרשאות של מנהלים אחרים")
            rows = db.table("user_permission_overrides").select("permission,allowed").eq("user_id", user_id).execute().data or []
            return {r["permission"]: r["allowed"] for r in rows}
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_user_overrides attempt 1 failed: %s — retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("get_user_overrides failed: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב")


@router.put("/permissions/overrides/{user_id}")
def set_user_override(user_id: str, body: UserPermissionOverrideIn, user: Annotated[dict, Depends(get_current_user)]):
    """Set or remove a per-user permission override (owner, or manager with can_manage_user_permissions).
    A manager may never edit their own overrides, and may only edit another manager's overrides
    if also granted can_manage_manager_permissions."""
    _require_manager(user)
    if user["role"] == "manager" and user_id == user["id"]:
        raise HTTPException(status_code=403, detail="אינך יכול/ה לערוך הרשאות בהתאמה אישית של עצמך")
    db_pre = get_admin_client()
    # user_id was never validated against the caller's org on the owner path — an owner
    # could set/clear an override for ANY org's user by id.
    target_rows = db_pre.table("profiles").select("role").eq("id", user_id).eq("org_id", user["org_id"]).execute().data or []
    if not target_rows:
        raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
    if user["role"] != "owner":
        if not _check_permission(db_pre, user, "can_manage_user_permissions"):
            raise HTTPException(status_code=403, detail="אין הרשאה לעריכת הרשאות משתמשים")
        target_role = target_rows[0]["role"]
        if target_role == "manager":
            if not _check_permission(db_pre, user, "can_manage_manager_permissions"):
                raise HTTPException(status_code=403, detail="אין הרשאה לעריכת הרשאות של מנהלים אחרים")
        elif target_role != "advisor":
            raise HTTPException(status_code=403, detail="מנהל יכול לערוך הרשאות של יועצים ומנהלים אחרים בלבד")
    if body.permission not in PERMISSION_DEFAULTS:
        raise HTTPException(status_code=400, detail="הרשאה לא מוכרת")
    if body.permission in OWNER_ONLY_GRANT_PERMISSIONS and user["role"] != "owner":
        raise HTTPException(status_code=403, detail="רק הבעלים יכול לשנות הרשאה זו")

    for attempt in range(2):
        try:
            db = get_admin_client()
            owner_id = _get_owner_id(db, user)
            if body.allowed is None:
                db.table("user_permission_overrides").delete().eq("user_id", user_id).eq("permission", body.permission).execute()
            else:
                db.table("user_permission_overrides").upsert(
                    {"user_id": user_id, "owner_id": owner_id, "permission": body.permission, "allowed": body.allowed},
                    on_conflict="user_id,permission",
                ).execute()
            invalidate_permission_cache()
            return {"ok": True}
        except Exception as exc:
            if attempt == 0:
                logger.warning("set_user_override attempt 1 failed: %s — retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("set_user_override failed: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב")


# ---------------------------------------------------------------------------
# "הרשאות ניהול" — ניהול tabs granted to one advisor (backend/admin_access.py)
# ---------------------------------------------------------------------------

class AdminAccessIn(BaseModel):
    keys: list[str]


def _require_can_grant_admin_access(db, user: dict) -> None:
    """Owner, or a manager with "לערוך הרשאות של יועצים" (decided 2026-12-24)."""
    if user["role"] == "owner":
        return
    if user["role"] == "manager" and _check_permission(db, user, "can_manage_user_permissions"):
        return
    raise HTTPException(status_code=403, detail="אין לך הרשאה להעניק הרשאות ניהול")


@router.get("/permissions/admin-access")
def get_admin_access_overview(user: Annotated[dict, Depends(get_current_user)]):
    """The window's options + what every advisor of the org holds ({user_id: [keys]})."""
    _require_manager(user)
    db = get_admin_client()
    can_edit = user["role"] == "owner" or _check_permission(db, user, "can_manage_user_permissions")
    options = {
        "tabs": [{"key": t["key"], "label": t["label"]} for t in admin_access.TABS if t["available"]],
        "actions": [{"key": a["key"], "parent": a["parent"], "label": a["label"]}
                    for a in admin_access.ACTIONS if a["parent"] in admin_access.AVAILABLE_TAB_KEYS],
    }
    granted: dict[str, list[str]] = {}
    try:
        advisor_ids = [p["id"] for p in (db.table("profiles").select("id").eq("org_id", user["org_id"])
                                          .eq("role", "advisor").execute().data or [])]
        if advisor_ids:
            rows = db.table("user_permission_overrides").select("user_id, permission, allowed") \
                .in_("user_id", advisor_ids).in_("permission", sorted(admin_access.ALL_KEYS)).execute().data or []
            for r in rows:
                if r.get("allowed") is True and r["permission"] in admin_access.GRANTABLE_KEYS:
                    granted.setdefault(r["user_id"], []).append(r["permission"])
    except Exception as exc:
        logger.warning("get_admin_access_overview lookup failed (non-fatal): %s", exc)
    return {"options": options, "granted": granted, "can_edit": can_edit}


@router.put("/permissions/admin-access/{user_id}")
def set_admin_access(user_id: str, body: AdminAccessIn, user: Annotated[dict, Depends(get_current_user)]):
    """Replaces the advisor's "הרשאות ניהול" with exactly `keys` (what the window shows ticked)."""
    db = get_admin_client()
    _require_can_grant_admin_access(db, user)
    if user_id == user["id"]:
        raise HTTPException(status_code=403, detail="לא ניתן לשנות הרשאות ניהול של עצמך")
    target = db.table("profiles").select("id, role, full_name, email").eq("id", user_id) \
        .eq("org_id", user["org_id"]).execute().data or []
    if not target:
        raise HTTPException(status_code=404, detail="המשתמש לא נמצא")
    if target[0].get("role") != "advisor":
        raise HTTPException(status_code=400, detail="הרשאות ניהול ניתנות ליועצים בלבד — למנהל יש כבר גישה לכל הטאבים")
    wanted = admin_access.clean_requested_keys(body.keys)

    existing = db.table("user_permission_overrides").select("permission, allowed").eq("user_id", user_id) \
        .in_("permission", sorted(admin_access.ALL_KEYS)).execute().data or []
    before = {r["permission"] for r in existing if r.get("allowed") is True}
    # Rows of keys not offered right now (a tab not yet available) are left as they are.
    to_remove = [r["permission"] for r in existing
                 if r["permission"] in admin_access.GRANTABLE_KEYS and r["permission"] not in wanted]
    to_add = sorted(wanted - before)
    owner_id = _get_owner_id(db, user)
    if to_remove:
        db.table("user_permission_overrides").delete().eq("user_id", user_id).in_("permission", to_remove).execute()
    if to_add:
        db.table("user_permission_overrides").upsert(
            [{"user_id": user_id, "owner_id": owner_id, "permission": k, "allowed": True} for k in to_add],
            on_conflict="user_id,permission",
        ).execute()
    invalidate_permission_cache()

    added_tabs = [admin_access.LABELS[k] for k in to_add if k in admin_access.TAB_KEYS]
    removed_tabs = [admin_access.LABELS[k] for k in to_remove if k in admin_access.TAB_KEYS]
    # Actions inside a tab the advisor kept (a removed tab already says its actions are gone).
    added_actions = [admin_access.LABELS[k] for k in to_add if k in admin_access.ACTION_PARENT]
    removed_actions = [admin_access.LABELS[k] for k in to_remove
                       if k in admin_access.ACTION_PARENT and admin_access.ACTION_PARENT[k] not in to_remove]
    logger.info("admin access for %s changed by %s: +%s -%s", user_id, user["id"], to_add, to_remove)
    parts = []
    if added_tabs:
        parts.append("קיבלת גישה בניהול ל: " + ", ".join(added_tabs))
    if added_actions:
        parts.append("נוספה לך הרשאה: " + ", ".join(added_actions))
    if removed_tabs:
        parts.append("הוסרה הגישה שלך בניהול ל: " + ", ".join(removed_tabs))
    if removed_actions:
        parts.append("הוסרה ממך ההרשאה: " + ", ".join(removed_actions))
    if parts:
        _create_notifications(db, [{
            "recipient_id": user_id,
            "type": "admin_access_changed",
            "data": {
                "title": " · ".join(parts),
                "changer_name": user.get("full_name") or user.get("email", ""),
                "added": to_add,
                "removed": to_remove,
                # A click opens ניהול (nothing to open when access was only removed).
                **({"deeplink": "/admin"} if (added_tabs or added_actions) else {}),
            },
        }], pref_key="notify_role_changed")
    return {"ok": True, "keys": sorted(wanted)}


# ---------------------------------------------------------------------------
# Schools list export — PDF
# ---------------------------------------------------------------------------

class SchoolsPdfExportIn(BaseModel):
    title: str = "רשימת בתי ספר"
    headers: list[str]
    rows: list[list[str]]


@router.post("/export-pdf")
def export_schools_pdf(
    body: SchoolsPdfExportIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    pdf_bytes = _build_schools_pdf(body.title, body.headers, body.rows)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="schools.pdf"'},
    )


class TableXlsxExportIn(BaseModel):
    headers: list[str]
    rows: list[list[str]]
    bold_columns: list[int] = []
    sheet_name: str = "פגישות"


def _build_table_xlsx(headers: list[str], rows: list[list[str]], bold_columns: list[int], sheet_name: str) -> bytes:
    """An RTL sheet whose every column is exactly as wide as its widest cell.

    Built here (not in the browser) because the browser's xlsx library can't write bold cells.
    """
    wb = Workbook()
    ws = wb.active
    ws.title = (re.sub(r"[\\/?*\[\]:]", "", sheet_name or "") or "גיליון")[:31]
    ws.sheet_view.rightToLeft = True
    bold_cols = {i for i in bold_columns if 0 <= i < len(headers)}
    ws.append([str(h) for h in headers])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for row in rows:
        # A plain whole number (e.g. a school symbol) is written as a number, or Excel flags every
        # such cell as "number stored as text"; a leading zero stays text so it isn't lost.
        ws.append([
            int(c) if isinstance(c, str) and c.isascii() and c.isdigit() and len(c) <= 15 and not (len(c) > 1 and c[0] == "0")
            else ("" if c is None else str(c))
            for c in row[:len(headers)]
        ])
    for i in bold_cols:
        for (cell,) in ws.iter_rows(min_row=2, min_col=i + 1, max_col=i + 1):
            cell.font = Font(bold=True)
    for i, header in enumerate(headers):
        widest = max([len(str(header))] + [len(str(r[i])) for r in rows if i < len(r) and r[i] is not None])
        ws.column_dimensions[get_column_letter(i + 1)].width = min(widest + 2, 255)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@router.post("/export-xlsx")
def export_table_xlsx(
    body: TableXlsxExportIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    return Response(
        content=_build_table_xlsx(body.headers, body.rows, body.bold_columns, body.sheet_name),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="export.xlsx"'},
    )


class MeetingsExportInfoIn(BaseModel):
    school_ids: list[str]


@router.post("/meetings/export-info")
def meetings_export_info(
    body: MeetingsExportInfoIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Per school of exported meetings: the name as in the national directory (the org's own
    name when the school isn't linked to it), symbol, ownership and district as on the card.
    Only the caller's org schools are answered."""
    ids = list({sid for sid in body.school_ids if sid})[:5000]
    if not ids:
        return {}
    for attempt in range(2):
        try:
            db = get_admin_client()
            schools = (
                db.table("schools").select("id, name, symbol, authority, district")
                .eq("org_id", user["org_id"]).in_("id", ids).execute().data or []
            )
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("meetings_export_info attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("meetings_export_info failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    directory_names = school_directory.official_names(get_admin_client(), user["org_id"], schools)  # never raises
    return {
        s["id"]: {
            "name": directory_names.get(s["id"]) or s.get("name") or "",
            "symbol": s.get("symbol") or "",
            "authority": s.get("authority") or "",
            "district": s.get("district") or "",
        }
        for s in schools
    }
