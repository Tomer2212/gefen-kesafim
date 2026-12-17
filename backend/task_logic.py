"""Criteria engine for the "משימות" (Tasks) feature.

A task's `criteria` is an OR-of-AND tree:
    {"groups": [{"conditions": [...]}, {"conditions": [...]}]}
A school matches the task if it satisfies ALL conditions in AT LEAST ONE group.

Each condition is one of:
    {"type": "meeting", "meeting_service_type": "gefen"|"current"|"gefen_current"|None,
     "date_from": "YYYY-MM-DD", "date_to": "YYYY-MM-DD", "negate": bool}
        -> True if the school has (or, if negate, does NOT have) at least one
           meeting with status in (scheduled, completed) in the date range
           (and matching meeting_service_type — the meetings-area "סוג" column — if given).
    {"type": "field", "field": "<key>", "op": "eq"|"ne"|"gt"|"gte"|"lt"|"lte"|"contains", "value": ...}
        -> Compares a school-level or school_year_admin_data-level field against `value`.
    {"type": "goal", "goal_key": "<key>", "budget_names": ["<name>", ...], "value": "yes"|"no"|"unset",
     "division_type": "tikkon"|"beinayim"|"yesodi"|"other"}  # division_type: legacy only, see below
        -> Compares the school's school_goals row(s) for (budget_name, goal_key) against `value`
           ("unset" = no row / met is NULL). `budget_names` is AND'd — every listed budget must
           independently satisfy `value`. `division_type` is a legacy field: if a condition still
           has it set (saved before the per-school auto-detected division split existed), it's
           evaluated against that ONE division_type exactly, unchanged, for backward
           compatibility. New conditions never set it — the UI no longer offers a division
           picker, since which division_type(s) apply is inherently per-school (a six-year
           school has two) — instead the check is evaluated across ALL division_type rows that
           exist for the school for that budget/goal, ANDed together.
    {"type": "control_letter", "field": "status"|"received_date"|"days_to_answer"|"notes",
     "op": "eq"|...|"contains", "value": ..., "division_type": "tikkon"|"beinayim"|"yesodi"|"other"}
        -> Compares the school's control_letters row(s) against `value`. Same division_type
           legacy/auto-detect split as "goal" above (a school can have up to 2 rows — one per
           division — ANDed together when division_type isn't set on the condition).

Only bounded DB queries are ever issued (schools, meetings, school_goals, control_letters,
per-service-type advisor tables) — never a per-school loop — per Architecture Invariant #7
(no Python-side table scans).
"""

import hashlib
import hmac
import logging
import os
import time

from academic_years import (
    DEFAULT_ACADEMIC_YEAR,
    merge_inherited_year_admin,
    resolve_inherited_year_admin,
)
import client_entities
import meeting_rules
from routers.schools_router import GOAL_DEFINITIONS, DIVISION_LABELS
from supabase_client import get_admin_client, reset_admin_client

_SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")

_log = logging.getLogger(__name__)

# Mirrors ADMIN_TEXT_COLUMNS / ADMIN_NUMBER_COLUMNS / ADMIN_SELECT_COLUMNS in
# backend/routers/agent_router.py — kept as a separate list here because task
# field-conditions also need to know which table each field lives on.
SCHOOL_FIELDS = {
    "name": "text", "symbol": "text", "city": "text", "authority": "text", "stage": "select",
    "ministry_stage": "select", "ministry_stage_other_text": "text",
    "district": "select", "finance_software": "select", "finance_software_other_text": "text",
    "principal_name": "text", "principal_phone": "text", "principal_email": "text",
    "secretary_name": "text", "secretary_phone": "text", "secretary_email": "text",
    "finance_contact_name": "text", "finance_contact_phone": "text", "finance_contact_email": "text",
    "school_phone": "text", "address": "text", "notes": "text", "meeting_coordinator": "select",
    # advisor_* and meetings_* aren't real `schools` columns — _fetch_schools_and_meetings
    # attaches them onto each school dict from separate per-service-type advisor tables and a
    # meetings-stats RPC (see there), but from _eval_field_condition's point of view they're
    # indistinguishable from any other school-level field once attached.
    "advisor_gefen": "select", "advisor_current": "select", "advisor_district": "select",
    "advisor_gefen_current_same": "bool",
    "meetings_completed": "number", "meetings_hours": "number",
}
# JSONB/array-shaped school fields (restrict_access_to, extra_contacts, *_day_off) are
# deliberately NOT exposed here — _eval_field_condition's eq/ne/gt/contains comparison model
# isn't built for nested membership search inside them.
STAGE_OPTIONS = ["yesodi", "beinayim", "tikkon", "sheshshnati", "other"]
# schools.ministry_stage — descriptive only; the stored value IS the Hebrew string. Mirrors
# frontend/src/constants/ministryStages.js's MINISTRY_STAGE_VALUES.
MINISTRY_STAGE_OPTIONS = ["יסודי בלבד", 'חט"ב בלבד', "עליונה בלבד", 'יסודי וחט"ב', 'חט"ב + עליונה', "יסודי ועליונה", 'יסודי חט"ב ועליונה', "אחר"]
FINANCE_SOFTWARE_OPTIONS = ["kesafim2000", "payscool", "schoolcash", "other"]
MEETING_COORDINATOR_OPTIONS = ["principal", "secretary", "finance_contact"]
# The school card's "מחוז" — a closed list edited via <select>, not free text (the raw stored
# value IS the Hebrew display string, no separate code). Single source: client_entities.DISTRICTS.
DISTRICT_OPTIONS = client_entities.DISTRICTS

# Goals/control-letters are scoped per (school, division_type[, budget_name, academic_year]) —
# not a flat per-school value — so they're separate condition types ("goal"/"control_letter"),
# not entries in SCHOOL_FIELDS/YEAR_ADMIN_FIELDS. See module docstring.
DIVISION_TYPE_OPTIONS = ["tikkon", "beinayim", "yesodi", "combined", "other"]
# Every raw budget_name in school_goals/check_metrics passes through
# zihuy_core.normalize_budget_name, which maps to one of these 8 names (or leaves it unchanged
# if nothing matches) — not a DB-enforced enum, but the practical universe of stored values.
BUDGET_NAME_OPTIONS = ["גפן חירום", "גפן", "תנופה", "תקומה", "דוקאטי", "חינוך לסובלנות", "קולות קוראים", 'פל"ג']
# Only "planning"/"reporting" kind goals are trackable per-school (school_goals rows) — "date"
# kind entries in GOAL_DEFINITIONS are read-only informational deadlines, never saved.
GOAL_DEFS = [d for d in GOAL_DEFINITIONS if d["kind"] in ("planning", "reporting")]
GOAL_VALUE_OPTIONS = ["yes", "no", "unset"]
GOAL_VALUE_LABELS = {"yes": "כן", "no": "לא", "unset": "טרם הוגדר"}
CONTROL_LETTER_FIELDS = {"status": "select", "received_date": "text", "days_to_answer": "number", "notes": "text"}
CONTROL_LETTER_STATUS_OPTIONS = ["in_progress", "problem", "handled_1", "further_fix", "handled_2", "ok"]
CONTROL_LETTER_STATUS_LABELS = {
    "in_progress": "בתהליך", "problem": "בעיה", "handled_1": "טופל 1",
    "further_fix": "תיקון נוסף", "handled_2": "טופל 2", "ok": "תקין",
}
CONTROL_LETTER_FIELD_LABELS = {
    "status": "סטטוס", "received_date": "תאריך קבלה", "days_to_answer": "ימים למענה", "notes": "הערות",
}

YEAR_ADMIN_FIELDS = {
    "service_type": "select", "client_status": "select",
    "order_method": "select", "order_method_other_text": "text",
    "order_amount_gefen": "number", "hours_ordered": "number", "rate": "number",
    "payment_received": "number", "payment_requests_sent": "number",
    "contract_sent": "bool", "contract_received": "bool", "receipts_sent": "number",
    "closure_parents_status": "bool", "closure_parents_notes": "text",
    "closure_authority_status": "bool", "closure_authority_notes": "text",
    "meeting_allocation_gefen": "number", "meeting_allocation_current": "number",
    "meeting_allocation_district": "number",
    "meeting_duration_gefen": "number", "meeting_duration_current": "number",
    "meeting_duration_district": "number",
    "invoice_transaction_status": "text", "payment_method": "text", "amount_paid": "number",
}
# invoice_numbers / deposit_dates (list[str]) excluded for the same JSONB/array reason as above.
# Matches SchoolPage.jsx's SERVICE_TYPE_OPTIONS/CLIENT_STATUS_OPTIONS and the real
# school_year_admin_data.order_method values (FUNDING_METHOD_OPTIONS there) — these three used
# to be stale/incomplete here (missing "district"/"in_progress"/"former", and order_method had
# entirely fabricated values that don't exist anywhere else in the codebase).
SERVICE_TYPE_OPTIONS = ["gefen", "current", "gefen_current", "district", "takuma"]
CLIENT_STATUS_OPTIONS = ["active", "inactive", "in_progress", "former"]
ORDER_METHOD_OPTIONS = ["private", "authority", "district", "other"]

# Hebrew display labels for every fixed-choice field's raw stored value, mirroring the label
# maps already duplicated across DashboardPage.jsx/SchoolPage.jsx — centralized here so
# field_options() can hand the frontend {value, label} pairs directly instead of raw values.
# schools.stage is shown as "חשבונות במערכת גפן" (how checks split by division).
STAGE_LABELS = {"yesodi": "חשבון אחד – יסודי", "beinayim": 'חשבון אחד – חט"ב', "tikkon": "חשבון אחד – עליונה", "sheshshnati": 'שני חשבונות – חט"ב + עליונה', "other": "אחר"}
FINANCE_SOFTWARE_LABELS = {"kesafim2000": "כספים 2000", "payscool": "פייסקול", "schoolcash": "סקולקאש", "other": "אחר"}
MEETING_COORDINATOR_LABELS = {"principal": "מנהל/ת", "secretary": "מנהלנ/ית", "finance_contact": "אחראי/ת כספים"}
SERVICE_TYPE_LABELS = {"gefen": "גפן", "current": "שוטף", "gefen_current": "גפן+שוטף", "district": "מחוז", "takuma": "תקומה"}
CLIENT_STATUS_LABELS = {"active": "פעיל", "inactive": "לא פעיל", "in_progress": "בתהליך", "former": "לקוח עבר"}
ORDER_METHOD_LABELS = {"private": "פרטי", "authority": "רשות", "district": "מחוז", "other": "אחר"}
BOOL_LABELS = {"yes": "כן", "no": "לא"}


def make_optout_token(email: str) -> str:
    """Same HMAC-token convention as signup_router._make_unsub_token, kept independent since
    this opts a contact out of task/school messages specifically, not the unrelated
    marketing-leads list signup_router manages. Shared (moved from tasks_router) so
    schools_router's non-task send paths (direct coordination, booking-agent emails, due
    reminders) can build/verify the same opt-out links and _opted_out_recipients below."""
    return hmac.new(_SUPABASE_KEY.encode(), email.lower().encode(), hashlib.sha256).hexdigest()[:32]


def fetch_opted_out_emails(db, emails: list[str]) -> set[str]:
    if not emails:
        return set()
    rows = db.table("task_opted_out_contacts").select("email").in_("email", emails).execute().data or []
    return {r["email"] for r in rows}


def opted_out_recipients(
    db, academic_year: str, resolved_emails_by_school_id: dict[str, str | None],
) -> dict[str, str]:
    """Returns {school_id: email} for every school whose resolved recipient email is on the
    global opt-out list AND whose CURRENT client_status isn't 'active' — i.e. genuinely
    suppressed right now. Re-evaluated fresh on every call (no caching, no separate
    "reactivated" state) so a school becomes sendable again automatically the instant its
    status flips back to 'active', with zero manual list-management. The opt-out row itself is
    never deleted — if the school later goes inactive again, suppression resumes immediately."""
    school_ids = [sid for sid, email in resolved_emails_by_school_id.items() if email]
    if not school_ids:
        return {}
    emails = list({(email or "").strip().lower() for email in resolved_emails_by_school_id.values() if email})
    opted_out_emails = fetch_opted_out_emails(db, emails)
    if not opted_out_emails:
        return {}
    client_status_map = {
        sid: fields.get("client_status")
        for sid, fields in resolve_inherited_year_admin(db, school_ids, academic_year).items()
    }
    return {
        sid: email.strip().lower()
        for sid, email in resolved_emails_by_school_id.items()
        if email and email.strip().lower() in opted_out_emails and client_status_map.get(sid) != "active"
    }

FIELD_LABELS = {
    "name": "שם בית ספר",
    "symbol": "סמל מוסד", "city": "עיר", "authority": "בעלות", "stage": "חשבונות במערכת גפן",
    "ministry_stage": "שלב חינוך", "ministry_stage_other_text": "שלב חינוך - טקסט חופשי (אחר)",
    "district": "מחוז", "finance_software": "תוכנת כספים",
    "finance_software_other_text": "תוכנת כספים - טקסט חופשי (אחר)",
    "principal_name": "שם מנהל/ת", "principal_phone": "טלפון מנהל/ת", "principal_email": "מייל מנהל/ת",
    "secretary_name": "שם מזכיר/ה", "secretary_phone": "טלפון מזכיר/ה", "secretary_email": "מייל מזכיר/ה",
    "finance_contact_name": "שם אחראי/ת כספים", "finance_contact_phone": "טלפון אחראי/ת כספים",
    "finance_contact_email": "מייל אחראי/ת כספים",
    "school_phone": "טלפון בית ספר", "address": "כתובת", "notes": "הערות",
    "meeting_coordinator": "אחראי/ת לתיאום פגישות",
    "advisor_gefen": "יועץ מלווה [גפן]", "advisor_current": "יועץ מלווה [שוטף]", "advisor_district": "יועץ מלווה [מחוז]",
    "advisor_gefen_current_same": "יועץ גפן ויועץ שוטף זהים",
    "meetings_completed": 'סה"כ פגישות שבוצעו', "meetings_hours": 'סה"כ שעות שבוצעו',
    "service_type": "סוג שירות", "client_status": "סטטוס לקוח",
    "order_method": "אמצעי הזמנה", "order_method_other_text": "אמצעי הזמנה - טקסט חופשי (אחר)",
    "order_amount_gefen": 'מחיר כולל מע"מ',
    "hours_ordered": "מספר שעות שהוזמנו", "rate": "תעריף",
    "payment_received": "תשלום שהתקבל", "payment_requests_sent": "דרישות תשלום שנשלחו",
    "contract_sent": "חוזה נשלח", "contract_received": "חוזה התקבל",
    "receipts_sent": "אסמכתאות שנשלחו",
    "closure_parents_status": "סטטוס סגירה מול הורים", "closure_parents_notes": "הערות סגירה מול הורים",
    "closure_authority_status": "סטטוס סגירה מול רשות", "closure_authority_notes": "הערות סגירה מול רשות",
    "meeting_allocation_gefen": "מכסת פגישות — גפן", "meeting_allocation_current": "מכסת פגישות — שוטף",
    "meeting_allocation_district": "מכסת פגישות — מחוז",
    "meeting_duration_gefen": "משך פגישה — גפן", "meeting_duration_current": "משך פגישה — שוטף",
    "meeting_duration_district": "משך פגישה — מחוז",
    "invoice_transaction_status": "סטטוס עסקת חשבונית", "payment_method": "אמצעי תשלום",
    "amount_paid": "סכום ששולם",
}

# Matches meetings.meeting_service_type (see frontend/src/components/meetings/constants.js
# MEETING_SERVICE_TYPE_OPTIONS) — the meetings-area "סוג" column, NOT meeting_type
# (physical/remote), which is a different, unrelated field ("אופן" the meeting happens).
MEETING_SERVICE_TYPE_OPTIONS = ["gefen", "current", "gefen_current", "district", "takuma"]
NUMBER_OPS = {"eq", "ne", "gt", "gte", "lt", "lte"}


def _labeled(values: list[str] | None, labels: dict[str, str]) -> list[dict] | None:
    if values is None:
        return None
    return [{"value": v, "label": labels.get(v, v)} for v in values]


def _fetch_org_advisor_options(org_id: str) -> list[dict]:
    """Bounded query for the org's users, for the advisor_gefen/current/district field
    dropdowns — mirrors schools_router.list_users' query shape."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("profiles").select("id, full_name").eq("org_id", org_id)
                .order("full_name").execute().data or []
            )
            return [{"value": p["id"], "label": p.get("full_name") or p["id"]} for p in rows]
        except Exception as exc:
            if attempt == 0:
                _log.warning("_fetch_org_advisor_options attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                _log.error("_fetch_org_advisor_options failed after 2 attempts: %s", exc, exc_info=True)
                return []


def field_options(org_id: str | None = None) -> dict:
    """Everything the frontend's condition builder needs (GET /tasks/field-options):
    - "fields": flat list for plain 'field' conditions (as before). `options` (when present)
      is a list of {value, label} pairs — value is the raw stored value, label is the Hebrew
      text shown elsewhere in the app (e.g. the school card).
    - "goal_options"/"division_options"/"budget_name_options"/"control_letter_fields": the
      extra pickers a 'goal'/'control_letter' condition needs (see module docstring) — kept as
      separate top-level keys rather than folded into "fields" because those two condition
      types need dedicated UI (division/budget selectors), not the plain field/op/value form.

    `org_id=None` (used by agent_router.py's module-load-time `_TASK_FIELD_OPTIONS`, which is
    org-agnostic and only needs field names/types/labels for an LLM prompt, not actual advisor
    names) skips the advisor-options DB query entirely — advisor_gefen/current/district simply
    get `options: None` in that case.
    """
    advisor_options = _fetch_org_advisor_options(org_id) if org_id else None
    school_options = {
        "stage": _labeled(STAGE_OPTIONS, STAGE_LABELS),
        "ministry_stage": _labeled(MINISTRY_STAGE_OPTIONS, {}),
        "finance_software": _labeled(FINANCE_SOFTWARE_OPTIONS, FINANCE_SOFTWARE_LABELS),
        "meeting_coordinator": _labeled(MEETING_COORDINATOR_OPTIONS, MEETING_COORDINATOR_LABELS),
        "district": _labeled(DISTRICT_OPTIONS, {}),
        "advisor_gefen": advisor_options, "advisor_current": advisor_options, "advisor_district": advisor_options,
        "advisor_gefen_current_same": _labeled(["yes", "no"], BOOL_LABELS),
    }
    fields = []
    for key, ftype in SCHOOL_FIELDS.items():
        fields.append({
            "field": key, "type": ftype, "table": "schools", "label": FIELD_LABELS[key],
            "options": school_options.get(key),
        })
    for key, ftype in YEAR_ADMIN_FIELDS.items():
        options = None
        if key == "service_type":
            options = _labeled(SERVICE_TYPE_OPTIONS, SERVICE_TYPE_LABELS)
        elif key == "client_status":
            options = _labeled(CLIENT_STATUS_OPTIONS, CLIENT_STATUS_LABELS)
        elif key == "order_method":
            options = _labeled(ORDER_METHOD_OPTIONS, ORDER_METHOD_LABELS)
        elif ftype == "bool":
            options = _labeled(["yes", "no"], BOOL_LABELS)
        fields.append({
            "field": key, "type": ftype, "table": "school_year_admin_data",
            "label": FIELD_LABELS[key], "options": options,
        })

    # "kind" ("planning"/"reporting") lets the frontend build a short title like "תכנון 70%"
    # without hardcoding a second copy of GOAL_DEFS' planning/reporting split (see
    # FieldMetricEditor.jsx's goalTitle).
    goal_options = [{"key": d["key"], "label": d["label"], "goal_number": d["goal_number"], "kind": d["kind"]} for d in GOAL_DEFS]
    division_options = _labeled(DIVISION_TYPE_OPTIONS, DIVISION_LABELS)
    budget_name_options = _labeled(BUDGET_NAME_OPTIONS, {})
    control_letter_fields = [
        {
            "field": key, "type": ftype, "label": CONTROL_LETTER_FIELD_LABELS[key],
            "options": _labeled(CONTROL_LETTER_STATUS_OPTIONS, CONTROL_LETTER_STATUS_LABELS) if key == "status" else None,
        }
        for key, ftype in CONTROL_LETTER_FIELDS.items()
    ]

    return {
        "fields": fields,
        "goal_options": goal_options,
        "division_options": division_options,
        "budget_name_options": budget_name_options,
        "control_letter_fields": control_letter_fields,
        "goal_value_options": _labeled(GOAL_VALUE_OPTIONS, GOAL_VALUE_LABELS),
    }


_ADVISOR_TABLES = {"gefen": "school_advisors_gefen", "current": "school_advisors_current", "district": "school_advisors_district"}


def _fetch_schools_and_meetings(
    org_id: str, academic_year: str, only_school_ids: list[str] | None = None,
    details_only: bool = False, meetings_from: str | None = None,
) -> tuple[list[dict], list[dict], dict[str, dict], dict[str, list[dict]], dict[str, list[dict]]]:
    """One bounded query for active schools, one for their year-admin-data rows, one for their
    meetings, one per advisor-type table (attached directly onto each school dict), one for
    meetings-stats (RPC, also attached onto each school dict), one for school_goals, one for
    control_letters — mirrors the pattern in booking_logic.find_schools_missing_meetings /
    schools_router.list_schools' enrichment queries. Returns
    (schools, meetings, year_map, goal_map, control_letter_map) — goal_map/control_letter_map
    are {school_id: [rows]}, same shape as _meetings_for_school expects for meetings.
    only_school_ids narrows everything to those schools, for callers that know their audience.
    details_only skips the meetings, goals and letters (most of the time of a whole-org fetch);
    meetings_from leaves out the meetings before that date, and the goals and letters."""
    if only_school_ids is not None and not only_school_ids:
        return [], [], {}, {}, {}
    for attempt in range(2):
        try:
            db = get_admin_client()
            schools_query = (
                db.table("schools")
                .select(
                    "id, name, symbol, city, authority, stage, ministry_stage, ministry_stage_other_text, district, finance_software, "
                    "finance_software_other_text, "
                    "principal_name, principal_phone, principal_email, "
                    "secretary_name, secretary_phone, secretary_email, "
                    "finance_contact_name, finance_contact_phone, finance_contact_email, "
                    "school_phone, address, notes, meeting_coordinator, advisor_pending_types"
                )
                .eq("org_id", org_id)
                .eq("status", "active")
            )
            if only_school_ids is not None:
                schools_query = schools_query.in_("id", only_school_ids)
            schools = schools_query.execute().data or []
            school_ids = [s["id"] for s in schools]
            if not school_ids:
                return [], [], {}, {}, {}

            year_rows = (
                db.table("school_year_admin_data")
                .select("*")
                .eq("academic_year", academic_year)
                .in_("school_id", school_ids)
                .execute()
                .data or []
            )
            year_map = {r["school_id"]: r for r in year_rows}
            # client_status / service_type carry forward from earlier years for schools
            # without an explicit value this year (audience criteria evaluate against these).
            merge_inherited_year_admin(
                year_map, resolve_inherited_year_admin(db, school_ids, academic_year), academic_year
            )

            meetings: list[dict] = []
            if not details_only:
                meetings_query = (
                    db.table("meetings")
                    .select("id, school_id, meeting_date, meeting_service_type, status, stage_scope, meeting_type, booking_token_id, "
                            + meeting_rules.MEETING_COLUMNS)
                    .in_("school_id", school_ids)
                    .in_("status", ["scheduled", "completed"])
                )
                if meetings_from:
                    meetings_query = meetings_query.gte("meeting_date", meetings_from)
                meetings = meetings_query.execute().data or []
            # A school's own "what counts as a meeting" rule travels with its meetings (meeting_rules).
            for m in meetings:
                meeting_rules_row = year_map.get(m["school_id"]) or {}
                m["plan_rule"] = meeting_rules.clean_or_none((meeting_rules_row.get("meeting_plan") or {}).get("rules"))
                m["card_minutes"] = {p: meeting_rules_row.get(f"meeting_duration_{'gefen' if p == 'takuma' else p}")
                                     for p in meeting_rules.PARTS}
            # "מחליפה או נוספת?" answers (booking_requests.py) — read by _matching_meetings when a
            # task's progress is computed. Non-fatal: without them progress is exactly as before.
            try:
                resolution_rows = (
                    db.table("meeting_request_resolutions")
                    .select("meeting_id, token_id, service_type, stage_scope, decision")
                    .eq("org_id", org_id).execute().data or []
                )
                resolutions_by_meeting: dict[str, list[dict]] = {}
                for r in resolution_rows:
                    resolutions_by_meeting.setdefault(r["meeting_id"], []).append(r)
                for m in meetings:
                    m["request_resolutions"] = resolutions_by_meeting.get(m["id"], [])
            except Exception as exc:
                _log.warning("meeting_request_resolutions lookup failed (non-fatal): %s", exc)

            # advisor_gefen/current/district — attached directly onto each school dict as a
            # list of advisor_ids, so _eval_field_condition's existing "actual is a list ->
            # membership check" branch handles them with zero new eval code.
            advisor_ids_by_school = {t: {} for t in _ADVISOR_TABLES}
            for service_type, table_name in _ADVISOR_TABLES.items():
                rows = db.table(table_name).select("school_id, advisor_id").in_("school_id", school_ids).execute().data or []
                for r in rows:
                    advisor_ids_by_school[service_type].setdefault(r["school_id"], []).append(r["advisor_id"])

            try:
                # One row per (school, service_type) — summed per school, and paged like
                # schools_router.list_schools (RPCs aren't covered by the 1,000-row auto-paging).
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
                stats_by_school = sum_meeting_stats(stats_rows)
            except Exception as exc:
                _log.warning("get_meetings_stats RPC failed (non-fatal, meetings_completed/hours will be 0): %s", exc)
                stats_by_school = {}

            for s in schools:
                for service_type in _ADVISOR_TABLES:
                    s[f"advisor_{service_type}"] = advisor_ids_by_school[service_type].get(s["id"], [])
                # "יועץ גפן ויועץ שוטף זהים" — the same non-empty set of advisors on both lists,
                # i.e. a school where one combined "גפן+שוטף" meeting needs just one advisor.
                gefen_set, current_set = set(s["advisor_gefen"]), set(s["advisor_current"])
                s["advisor_gefen_current_same"] = bool(gefen_set) and gefen_set == current_set
                stats = stats_by_school.get(s["id"])
                s["meetings_completed"] = stats["completed"] if stats else 0
                s["meetings_hours"] = round((stats["total_minutes"] or 0) / 60, 1) if stats else 0

            if details_only or meetings_from:
                return schools, meetings, year_map, {}, {}

            goal_rows = (
                db.table("school_goals")
                .select("school_id, division_type, budget_name, goal_key, met")
                .eq("academic_year", academic_year)
                .in_("school_id", school_ids)
                .execute()
                .data or []
            )
            goal_map: dict[str, list[dict]] = {}
            for r in goal_rows:
                goal_map.setdefault(r["school_id"], []).append(r)

            cl_rows = (
                db.table("control_letters")
                .select("school_id, division_type, received_date, days_to_answer, status, notes")
                .eq("academic_year", academic_year)
                .in_("school_id", school_ids)
                .execute()
                .data or []
            )
            cl_map: dict[str, list[dict]] = {}
            for r in cl_rows:
                cl_map.setdefault(r["school_id"], []).append(r)

            return schools, meetings, year_map, goal_map, cl_map
        except Exception as exc:
            if attempt == 0:
                _log.warning("_fetch_schools_and_meetings attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                _log.error("_fetch_schools_and_meetings failed after 2 attempts: %s", exc, exc_info=True)
                raise


def _meetings_for_school(meetings: list[dict], school_id: str) -> list[dict]:
    return [m for m in meetings if m["school_id"] == school_id]


def _rows_for_school(rows_map: dict[str, list[dict]], school_id: str) -> list[dict]:
    return rows_map.get(school_id) or []


def _date_in_cond_window(md: str, cond: dict) -> bool:
    """True if `md` (a meeting_date) falls inside the condition's date window. The
    "אילו פגישות יש לקבוע?" scheduling-requirement card (ConditionGroupsEditor.jsx,
    forceMeetingNegateFalse) stores its window as `date_segments` — a list of up to 10 OR'd
    {date_from, date_to} ranges (the multi-date-range feature) — leaving the legacy singular
    date_from/date_to empty. The generic "יש/אין פגישה" audience-filter meeting condition still
    uses the legacy singular pair and has no date_segments. Checking both (segments take
    priority when present) keeps both condition shapes working correctly."""
    segments = cond.get("date_segments")
    if segments:
        for seg in segments:
            seg_from, seg_to = seg.get("date_from"), seg.get("date_to")
            if (not seg_from or md >= seg_from) and (not seg_to or md <= seg_to):
                return True
        return False
    date_from, date_to = cond.get("date_from"), cond.get("date_to")
    if date_from and md < date_from:
        return False
    if date_to and md > date_to:
        return False
    return True


def sum_meeting_stats(stats_rows: list[dict]) -> dict[str, dict]:
    """get_meetings_stats returns one row per (school, service_type); a school's totals are
    the sum over all of its rows."""
    out: dict[str, dict] = {}
    for r in stats_rows:
        entry = out.setdefault(r["school_id"], {"completed": 0, "total_minutes": 0})
        entry["completed"] += r.get("completed") or 0
        entry["total_minutes"] += r.get("total_minutes") or 0
    return out


def _matching_meetings(cond: dict, school_meetings: list[dict], task_token_ids: set[str] | None = None) -> list[dict]:
    meeting_service_type = cond.get("meeting_service_type")
    # status/meeting_type are optional filters added for audience-filtering condition cards
    # (ConditionGroupsEditor.jsx) — a condition dict missing these keys (e.g. every audience
    # saved before this round) reads back None/falsy here, so the check is skipped exactly like
    # today, preserving old saved criteria unchanged.
    status = cond.get("status")
    meeting_type = cond.get("meeting_type")
    # "בקש לקבוע פגישה נוספת" — when set, a pre-existing meeting must never satisfy this
    # requirement; only a meeting booked specifically through one of THIS task's own booking
    # tokens counts (task_token_ids is None for callers that don't track this, e.g. audience
    # targeting — see _eval_meeting_condition's docstring — in which case this filter is
    # skipped entirely, matching old behavior).
    require_additional = cond.get("require_additional_meeting") and task_token_ids is not None
    out = []
    for m in school_meetings:
        md = m.get("meeting_date")
        if not md:
            continue
        if not _date_in_cond_window(md, cond):
            continue
        if status and m.get("status") != status:
            continue
        # The staff's "מחליפה או נוספת?" answer about one of THIS task's requests of this type
        # overrides the automatic matching (only in a task's own progress, task_token_ids set):
        # "replaces" counts the meeting even if its type differs or the request asks for an
        # additional meeting, and in the request's division; "additional" never counts it.
        if task_token_ids is not None and meeting_service_type:
            answers = [r for r in m.get("request_resolutions") or []
                       if r.get("token_id") in task_token_ids and r.get("service_type") == meeting_service_type]
            replacing = next((r for r in answers if r.get("decision") == "replaces"), None)
            if replacing:
                out.append({**m, "stage_scope": replacing.get("stage_scope") or m.get("stage_scope")})
                continue
            if answers:
                continue
        if (meeting_service_type and m.get("meeting_service_type") != meeting_service_type
                and m.get("meeting_service_type") not in (cond.get("also_matches_types") or [])):
            continue
        # A meeting booked through one of THIS task's own links is what the link offered: its
        # type can differ from the condition's only when the range was offered remotely on
        # purpose (a physical meeting no visiting advisor goes to — tasks_router
        # _build_meeting_ranges, held_remotely), so it counts as booked.
        booked_via_task_link = task_token_ids is not None and m.get("booking_token_id") in task_token_ids
        # count_any_meeting_type (stamped on meeting tasks' conditions at creation): physical/remote
        # only says how a NEW meeting is offered — a meeting held either way counts, as for the
        # round and the booking page (meeting_booking_router._range_existing_meeting).
        if (meeting_type and m.get("meeting_type") != meeting_type and not booked_via_task_link
                and not cond.get("count_any_meeting_type")):
            continue
        if require_additional and m.get("booking_token_id") not in task_token_ids:
            continue
        # A round with rules of what counts as a meeting (set by meeting_rounds, for its tasks too).
        if cond.get("counting") and not meeting_rules.counts_in_round(m, cond["counting"]):
            continue
        out.append(m)
    return out


def _meeting_exists(cond: dict, school_meetings: list[dict]) -> bool:
    """Raw existence check (ignores `negate`) — whether a matching meeting exists at all.
    Exposed separately from _eval_meeting_condition so the UI can show "יש/אין פגישה"
    based on actual meeting existence rather than on condition-satisfied (which flips
    for negated conditions and reads as backwards to a manager)."""
    return len(_matching_meetings(cond, school_meetings)) > 0


def _count_matching_meetings(cond: dict, school_meetings: list[dict]) -> int:
    """Actual count of matching meetings (ignores `negate`) — feeds improvement #5's
    "X of Y required actions" progress metric when a meeting condition has a required_count."""
    return len(_matching_meetings(cond, school_meetings))


def _eval_meeting_condition(cond: dict, school_meetings: list[dict]) -> bool:
    """Raw criteria-match (WITH negate applied) — used only for the creation-time snapshot
    (find_matching_schools/evaluate_tree): "which schools currently match the task's targeting
    criteria". Do NOT use this for progress/success tracking — see _resolve_condition."""
    matched = _meeting_exists(cond, school_meetings)
    return (not matched) if cond.get("negate") else matched


def effective_stage_scope(cond: dict, school: dict | None) -> str | None:
    """The division choice for THIS school: its own entry in the condition's
    stage_scope_by_school (the wizard's "התאמה אישית"), otherwise the condition-level
    stage_scope. That default also covers any school with no entry, e.g. one that only joined
    the audience when a scheduled task activated. Every read of a task condition's division
    choice must go through this; a condition with no overrides returns stage_scope as before."""
    overrides = cond.get("stage_scope_by_school") or {}
    return overrides.get((school or {}).get("id")) or cond.get("stage_scope")


# "לפי סוג שירות בכרטיס בית ספר" — a meeting-task condition type that is never stored on a
# meeting or a booking range: each school's condition is expanded into plain conditions by
# expand_meeting_condition, from the school's own service type for the task's year.
BY_SERVICE = "by_service"
# What a "גפן+שוטף" school whose גפן and שוטף advisors differ gets: two meetings, or one with all.
GEFEN_CURRENT_SPLIT_VALUES = ("separate", "combined")


def gefen_current_separate(year_row: dict | None) -> bool:
    """The school's work plan for that year says its גפן and שוטף meetings are booked separately
    ("פגישות גפן ושוטף נקבעות בנפרד" — meeting_plan.SEPARATE_KEY)."""
    return bool(((year_row or {}).get("meeting_plan") or {}).get("gefen_current_separate"))


def expand_meeting_condition(cond: dict, card_service_type: str | None, gefen_current_same: bool,
                             separate: bool = False, school_id: str | None = None) -> list[dict]:
    """The plain meeting conditions this school is asked for. A condition that isn't
    BY_SERVICE comes back unchanged; a BY_SERVICE one becomes the meeting of the school's card
    service type (גפן+שוטף: one combined meeting when both advisor lists are the same, otherwise
    per the condition's gefen_current_split). No service type → [] (nothing can be asked).
    separate = the school's work plan says its גפן and שוטף meetings are booked separately
    (gefen_current_separate): a גפן+שוטף school is then always asked for both, whoever its advisors
    are and whatever the split; a combined meeting held anyway still counts for each.
    Everything downstream (ranges, pre-check, progress) runs on the result, so it never sees
    BY_SERVICE. A שוטף meeting has no division choice, as in the wizard.
    A round's choices (stamped on its tasks): gefen_current_split_by_school {school_id: combined |
    separate} — this school's own choice, wins over everything; gefen_current_same_split — the
    default for a school whose גפן and שוטף advisors are the same people (none = one combined
    meeting, as before). The card's "נקבעות בנפרד" applies when the school has no own choice."""
    if cond.get("meeting_service_type") != BY_SERVICE:
        return [cond]
    if card_service_type not in MEETING_SERVICE_TYPE_OPTIONS:
        return []
    if card_service_type == "gefen_current":
        own = ((cond.get("gefen_current_split_by_school") or {}).get(school_id)) if school_id else None
        if own == "combined":
            separate, cond = False, {**cond, "gefen_current_split": "combined"}
        elif own == "separate":
            if gefen_current_same:
                separate = True
            else:
                cond = {**cond, "gefen_current_split": "separate"}
        elif gefen_current_same and cond.get("gefen_current_same_split") == "separate":
            separate = True
    if card_service_type == "gefen_current" and separate:
        combined = {**cond, "meeting_service_type": "gefen_current"}
        return [_one_part_of_combined(combined, "gefen"), _one_part_of_combined(combined, "current")]
    if card_service_type == "gefen_current" and not gefen_current_same and cond.get("gefen_current_split") == "separate":
        types = ["gefen", "current"]
    else:
        types = [card_service_type]
    out = []
    for t in types:
        c = {**cond, "meeting_service_type": t}
        if t == "current":
            c["stage_scope"] = None
            c["stage_scope_by_school"] = None
        out.append(c)
    return out


# "יועצים שקובעים לעצמם" — {advisor_id: ["all"] | [part, ...]}: the parts of a meeting no request
# is sent for, because that advisor books them on their own. A condition carries it as
# advisor_exclusions (stamped at task creation / from a round); see apply_advisor_exclusions.
ADVISOR_EXCLUSION_TYPES = ("gefen", "current", "district", "takuma")


def clean_advisor_exclusions(raw, allowed_advisor_ids: set[str] | None = None) -> dict[str, list[str]]:
    """A valid exclusions map: known part types only ("all" alone when present), advisors limited
    to allowed_advisor_ids when given (the org's users), entries with nothing left dropped."""
    out: dict[str, list[str]] = {}
    for aid, types in (raw or {}).items() if isinstance(raw, dict) else []:
        if not isinstance(aid, str) or (allowed_advisor_ids is not None and aid not in allowed_advisor_ids):
            continue
        types = [t for t in (types or []) if t == "all" or t in ADVISOR_EXCLUSION_TYPES]
        if "all" in types:
            out[aid] = ["all"]
        elif types:
            out[aid] = [t for t in ADVISOR_EXCLUSION_TYPES if t in types]
    return out


def _excluded_from(exclusions: dict, advisor_id: str, part: str) -> bool:
    types = exclusions.get(advisor_id) or []
    return "all" in types or part in types


def apply_advisor_exclusions(cond: dict, school_advisors: dict) -> list[dict]:
    """A plain meeting condition minus the parts its excluded advisors book themselves.
    school_advisors = {"gefen": [ids], "current": [ids], "district": [ids]} from the card
    (takuma uses the גפן list). A "גפן+שוטף" meeting is a גפן part plus a שוטף part. Each part
    loses the advisors excluded from its type; a part left with nobody is dropped (one that had
    nobody on the card to begin with stays, so the pre-check still reports the gap). What's left
    decides the request: both parts → גפן+שוטף, one → that type (its own card length), none → []
    (nothing is asked of the school for it). Advisors removed from a part that stays are listed
    in exclude_advisor_ids (_build_meeting_ranges drops them). A manually chosen advisor list
    (advisor_mode "manual") keeps its type and only loses advisors excluded from every part of it.
    No exclusions → [cond] unchanged."""
    exclusions = cond.get("advisor_exclusions") or {}
    if not exclusions:
        return [cond]
    base = {k: v for k, v in cond.items() if k != "advisor_exclusions"}
    t = cond.get("meeting_service_type")
    parts = ["gefen", "current"] if t == "gefen_current" else [t]
    if any(p not in ADVISOR_EXCLUSION_TYPES for p in parts):
        return [base]
    if cond.get("advisor_mode") == "manual":
        ids = list(cond.get("advisor_ids") or [])
        kept = [a for a in ids if not all(_excluded_from(exclusions, a, p) for p in parts)]
        if ids and not kept:
            return []
        return [{**base, "advisor_ids": kept}] if ids else [base]
    lists = {p: list(school_advisors.get("gefen" if p == "takuma" else p) or []) for p in parts}
    kept_parts = [p for p in parts
                  if not lists[p] or any(not _excluded_from(exclusions, a, p) for a in lists[p])]
    if not kept_parts:
        return []
    staying = {a for p in kept_parts for a in lists[p] if not _excluded_from(exclusions, a, p)}
    removed = [a for a in dict.fromkeys(a for p in kept_parts for a in lists[p]) if a not in staying]
    out = dict(base)
    if t == "gefen_current" and len(kept_parts) == 1:
        # The advisor who books their own part may well book one combined meeting.
        out = _one_part_of_combined(out, kept_parts[0])
    if removed:
        out["exclude_advisor_ids"] = removed
    return [out]


def _one_part_of_combined(cond: dict, part: str) -> dict:
    """A "גפן+שוטף" condition asked as one of its parts only; a combined meeting held anyway still
    counts for it."""
    out = {**cond, "meeting_service_type": part, "also_matches_types": ["gefen_current"]}
    if part == "current":
        out["stage_scope"] = None
        out["stage_scope_by_school"] = None
    return out


# "פגישה לא נדרשת בסבב" — meeting_rounds.part_exclusions {school_id: [part, ...]}: the parts a
# round doesn't ask of one school (e.g. a גפן+שוטף school that needs only its שוטף meeting this
# time). Stamped on the round's tasks' meeting conditions as school_part_exclusions.
def clean_part_exclusions(raw) -> list[str]:
    return [t for t in ADVISOR_EXCLUSION_TYPES if t in (raw or [])]


def meeting_parts(service_type: str | None) -> list[str]:
    return ["gefen", "current"] if service_type == "gefen_current" else [service_type] if service_type else []


def apply_part_exclusions(cond: dict, school_id: str | None) -> list[dict]:
    """A plain meeting condition minus the parts its round doesn't need from this school: none
    left → [] (nothing is asked), one part of a גפן+שוטף left → that part. The map itself is
    dropped from the result, so what follows sees a plain condition."""
    base = {k: v for k, v in cond.items() if k != "school_part_exclusions"}
    excluded = set(((cond.get("school_part_exclusions") or {}).get(school_id) or []) if school_id else [])
    if not excluded:
        return [base]
    t = cond.get("meeting_service_type")
    kept = [p for p in meeting_parts(t) if p not in excluded]
    if not kept:
        return []
    if t == "gefen_current" and len(kept) == 1:
        return [_one_part_of_combined(base, kept[0])]
    return [base]


# "הוסף בכל זאת" — meeting_rounds.part_additions {school_id: {part: {advisor_ids, length}}}: a
# meeting type the school's card doesn't have, asked of it in this round only (the card never
# changes). Stamped on the round's tasks' meeting conditions as school_part_additions; added by
# expand_for_school_reason / tasks_router._school_meeting_conditions right after the card's parts,
# with its own advisors and length (no card list to take them from).
def apply_part_additions(expanded: list[dict], cond: dict, school_id: str | None) -> list[dict]:
    adds = ((cond.get("school_part_additions") or {}).get(school_id) or {}) if school_id else {}
    out = [{k: v for k, v in c.items() if k != "school_part_additions"} for c in expanded]
    if not adds:
        return out
    have = {p for c in out for p in meeting_parts(c.get("meeting_service_type"))}
    # Keeps school_part_exclusions: "פגישה לא נדרשת בסבב" applies to an added part too.
    base = {k: v for k, v in cond.items() if k != "school_part_additions"}
    for part in ADVISOR_EXCLUSION_TYPES:
        a = adds.get(part)
        if part in have or not isinstance(a, dict) or not a.get("advisor_ids"):
            continue
        c = {**base, "meeting_service_type": part, "advisor_mode": "manual", "advisor_ids": list(a["advisor_ids"]),
             "added_by_round": True}
        if a.get("length"):
            c.update({"duration_mode": "manual", "duration_minutes": int(a["length"])})
        if part == "current":  # a שוטף meeting has no division choice
            c["stage_scope"] = None
            c["stage_scope_by_school"] = None
        out.append(c)
    return out


def school_advisor_lists(school: dict) -> dict:
    return {t: school.get(f"advisor_{t}") or [] for t in ("gefen", "current", "district")}


# "יותר מיועץ מלווה אחד מאותו סוג" — when a part of a school-booked meeting has 2+ card advisors,
# the manager picks which of them (or all) the meeting is for. Stored per school as
# {choice key: [advisor ids]} in org_tasks.meeting_overrides[sid]["advisor_choices"] and, for a
# round, meeting_rounds.advisor_choices[sid]. Key = the part ("gefen" / "current" / "district",
# or "gefen_current" when both lists are the same people) + "@tichon"/"@chativa" for a range of
# one division, so a six-year school is asked per division. Used by the task pre-check and
# ranges (tasks_router) and by the round's per-school advisors (meeting_rounds.school_status).
ADVISOR_CHOICE_PART_LABELS = {"gefen": "גפן", "current": "שוטף", "district": "מחוז", "gefen_current": "גפן+שוטף"}
_CARD_LISTS_FOR_MEETING = {"gefen": ["gefen"], "current": ["current"], "district": ["district"],
                           "takuma": ["gefen"], "gefen_current": ["gefen", "current"]}


def advisor_choice_parts(by_type: dict, service_type: str, exclude: list[str] | None = None) -> list[tuple[str, list[str]]]:
    """[(part, advisor ids)] a meeting type draws from the card, minus advisors who book it
    themselves. A combined meeting whose גפן and שוטף lists are the same people is one part."""
    parts = [(t, [a for a in by_type.get(t) or [] if a not in (exclude or [])])
             for t in _CARD_LISTS_FOR_MEETING.get(service_type, [])]
    if len(parts) == 2 and parts[0][1] and set(parts[0][1]) == set(parts[1][1]):
        return [("gefen_current", parts[0][1])]
    return parts


def advisor_choice_key(part: str, split_scope: str | None) -> str:
    return f"{part}@{split_scope}" if split_scope in ("tichon", "chativa") else part


def chosen_default_advisors(
    by_type: dict, service_type: str, exclude: list[str] | None, split_scope: str | None, choices: dict | None,
) -> tuple[list[str], list[dict]]:
    """(advisor ids, open questions) of one range in "default" advisor mode. A part with 2+
    advisors uses the saved choice (only ids still on the card count); with none it keeps every
    advisor — the original behavior — and is returned as an open question for the pre-check."""
    out: list[str] = []
    questions: list[dict] = []
    for part, ids in advisor_choice_parts(by_type, service_type, exclude):
        picked = ids
        if len(ids) > 1:
            key = advisor_choice_key(part, split_scope)
            chosen = [a for a in (choices or {}).get(key) or [] if a in ids]
            if chosen:
                picked = chosen
            else:
                questions.append({"key": key, "part": part, "stage_scope": split_scope, "advisor_ids": ids})
        for aid in picked:
            if aid not in out:
                out.append(aid)
    return out, questions


_FILTER_ADVISOR_FIELDS = {"gefen": "advisor_gefen", "current": "advisor_current", "district": "advisor_district"}


def filter_advisor_choices(criteria: dict | None) -> dict[str, list[str]]:
    """Advisor choices the audience filter already answers: a filter "יועץ מלווה גפן = דנה" means a
    school with דנה and יוסי as גפן advisors entered for דנה, so the meeting is with her. Only a type
    named (op eq) in EVERY "או" group counts — a school that matched a group not naming it says
    nothing about who. Returned for every choice key of the part (both divisions too); the caller
    keeps only advisors on the card (chosen_default_advisors), and the task's / round's own answer
    wins (tasks_router._effective_advisor_choices). A manual school list has no filter: pass None."""
    groups = [g for g in (criteria or {}).get("groups") or [] if g.get("conditions")]
    if not groups:
        return {}
    named: dict[str, set[str]] = {}
    for t, field in _FILTER_ADVISOR_FIELDS.items():
        union: set[str] = set()
        for g in groups:
            ids: set[str] = set()
            for c in g["conditions"]:
                if c.get("type") == "field" and c.get("field") == field and (c.get("op") or "eq") == "eq":
                    v = c.get("value")
                    ids |= {str(x) for x in (v if isinstance(v, (list, tuple)) else [v]) if x}
            if not ids:
                union = set()
                break
            union |= ids
        if union:
            named[t] = union
    if "gefen" in named or "current" in named:
        named["gefen_current"] = named.get("gefen", set()) | named.get("current", set())
    return {f"{part}{suffix}": sorted(ids) for part, ids in named.items() for suffix in ("", "@tichon", "@chativa")}


def range_split_scopes(school: dict, stage_scope: str | None) -> list[str | None]:
    """The division of each range one meeting condition becomes for a school (_build_meeting_ranges):
    a six-year school's "separate" is two ranges; any other school has one, whatever was chosen."""
    if school.get("stage") != "sheshshnati":
        return [None]
    return ["tichon", "chativa"] if stage_scope == "separate" else [stage_scope]


def expand_for_school_reason(cond: dict, school: dict, year_row: dict | None) -> tuple[list[dict], str | None]:
    """(the plain conditions asked of this school, why nothing is asked). The reason is
    "not_needed" when the round doesn't need any of its parts (apply_part_exclusions) and
    "self_scheduled" when every part left belongs to an advisor who books it themselves — either
    way nothing is asked (not a missing card type, which is [] with no reason)."""
    expanded = expand_meeting_condition(
        cond, (year_row or {}).get("service_type"), bool(school.get("advisor_gefen_current_same")),
        gefen_current_separate(year_row), school.get("id"),
    )
    if cond.get("school_part_additions"):
        expanded = apply_part_additions(expanded, cond, school.get("id"))
    if not expanded:
        return expanded, None
    if cond.get("school_part_exclusions"):
        expanded = [c2 for c in expanded for c2 in apply_part_exclusions(c, school.get("id"))]
        if not expanded:
            return [], "not_needed"
    if not cond.get("advisor_exclusions"):
        return apply_combined_split(expanded), None
    advisors = school_advisor_lists(school)
    out = [c2 for c in expanded for c2 in apply_advisor_exclusions(c, advisors)]
    return apply_combined_split(out), None if out else "self_scheduled"


def apply_combined_split(conds: list[dict]) -> list[dict]:
    """A round "לפי תוכנית" asks a combined גפן+שוטף meeting only for what both parts have; what
    one part has beyond the other is a meeting of that part alone (meeting_plan.combined_split,
    carried as combined_split by meeting_rounds.plan_detail / with_round_plan). Each condition gets
    its own months (plan_entry) and counts only meetings of its own type — a combined meeting is
    never counted again for the extra one. Conditions without combined_split are unchanged."""
    out: list[dict] = []
    for c in conds:
        split = c.get("combined_split")
        if c.get("meeting_service_type") != "gefen_current" or not isinstance(split, dict):
            out.append(c)
            continue
        base = {k: v for k, v in c.items() if k != "combined_split"}
        kept = []
        for t in ("gefen_current", "gefen", "current"):
            e = split.get(t)
            if not isinstance(e, dict) or not (int(e.get("planned_in") or 0) + int(e.get("carried") or 0)):
                continue
            one = {**base, "meeting_service_type": t, "plan_entry": e}
            one.pop("also_matches_types", None)
            if t == "current":
                one["stage_scope"] = None
                one["stage_scope_by_school"] = None
            kept.append(one)
        # Nothing asked at all: the combined condition stays (its count is 0 — "not needed").
        out.extend(kept or [{**base, "plan_entry": split.get("gefen_current")}])
    return out


def expand_for_school_detail(cond: dict, school: dict, year_row: dict | None) -> tuple[list[dict], bool]:
    """(the plain conditions asked of this school, nothing asked — see expand_for_school_reason)."""
    out, reason = expand_for_school_reason(cond, school, year_row)
    return out, reason is not None


def _expand_for_school(cond: dict, school: dict, year_row: dict | None) -> list[dict]:
    return expand_for_school_detail(cond, school, year_row)[0]


def _needs_school_expansion(cond: dict) -> bool:
    return (cond.get("meeting_service_type") == BY_SERVICE or bool(cond.get("advisor_exclusions"))
            or bool(cond.get("school_part_exclusions")) or bool(cond.get("school_part_additions"))
            or bool(cond.get("combined_split")))


def stage_scope_is_covered(requested_scope: str, meeting_scopes) -> bool:
    """Whether a school's meetings (given by their stage_scope values) satisfy a requested
    division choice. The single rule shared by task progress and the public booking page, so
    the two can't disagree: a meeting counts only for the division it is explicitly marked for,
    "both" covers both divisions, and an unmarked (NULL) meeting counts for nothing. "both" and
    "separate" require each division to be covered."""
    scopes = set(meeting_scopes)
    has_tichon = bool(scopes & {"tichon", "both"})
    has_chativa = bool(scopes & {"chativa", "both"})
    if requested_scope == "tichon":
        return has_tichon
    if requested_scope == "chativa":
        return has_chativa
    return has_tichon and has_chativa


def _required_count_for_condition(cond: dict, school: dict | None = None) -> int:
    """Round 17 — default required count for a meeting condition. A stage_scope="separate"
    requirement needs exactly 2 (one per principal) ONLY for a six-year (sheshshnati) school —
    every other school has just one principal/division regardless of what was selected at the
    condition level, so it always needs exactly 1 (bug fix: this used to return 2 for EVERY
    school whenever stage_scope=="separate", inflating a non-six-year school's required-action
    count and making its single, already-booked meeting read as "0/2" — see
    _build_meeting_ranges's matching school-stage guard in tasks_router.py for the companion fix
    on the send side). Every other meeting condition uses the manager's required_count if set,
    otherwise 1 — matching _meeting_exists's original ">=1 match" behavior exactly, so this is a
    no-op for every condition that doesn't use these new features."""
    # A round "לפי תוכנית" sets each school's own count per meeting type (meeting_rounds.compute_round
    # via meeting_plan.required_by_meeting_type). 0 = nothing is asked of the school in this round.
    by_type = cond.get("required_count_by_type")
    if by_type is not None and cond.get("meeting_service_type") in by_type:
        n = by_type[cond["meeting_service_type"]]
        if n <= 0:
            return 0
        if effective_stage_scope(cond, school) == "separate" and (school or {}).get("stage") == "sheshshnati":
            return 2
        return n
    if cond.get("type") == "meeting" and effective_stage_scope(cond, school) == "separate" and (school or {}).get("stage") == "sheshshnati":
        return 2
    return cond.get("required_count") or 1


def round_covers(cond: dict, school: dict | None, division: str | None = None) -> bool:
    """Whether the task's round no longer needs what this plain condition asks of the school
    (cond["_round"], set per school by meeting_rounds.apply_round_rule) — the round's answer is the
    single truth for its tasks, whatever narrower dates / type / "פגישה נוספת" the task asked with.
    division limits it to one division of a six-year school. A task outside a round: always False."""
    rule = cond.get("_round")
    if not rule or rule["needed"] is None:
        return False
    parts = meeting_parts(cond.get("meeting_service_type"))
    if not parts or set(parts) & set(rule["keep_parts"]):
        return False  # kept in the task as an exception — the task's own rule decides
    scope = division or (effective_stage_scope(cond, school) if (school or {}).get("stage") == "sheshshnati" else None)
    divisions = {scope} if scope in ("tichon", "chativa") else {"tichon", "chativa"}
    return not any(p in parts and (d is None or d in divisions) for p, d in rule["needed"])


def _fulfilled_count_for_meeting_condition(
    cond: dict, school_meetings: list[dict], task_token_ids: set[str] | None = None, school: dict | None = None,
) -> int:
    """Round 17 — for stage_scope="separate" on a six-year school, counts DISTINCT principal
    slots fulfilled (0-2) via each matching meeting's own stage_scope, not the raw row count —
    booking only the tichon principal's meeting must not count as 2/2. A "both"-scoped meeting
    counts toward either slot, since it covers both principals at once. On a condition stamped
    explicit_stage_scope_only (every task created since that rule), "tichon"/"chativa"/"both" on a
    six-year school follow the same stage_scope_is_covered rule, so a chativa meeting doesn't
    satisfy a tichon requirement and an unmarked meeting satisfies none of them; older conditions
    keep the raw count, so a task's results never change after the fact.
    For a non-six-year school (or a condition with no division choice), this is just the raw
    match count (identical to _count_matching_meetings) — bug fix: a non-six-year school's single
    booked meeting is stored with stage_scope=None (see _build_meeting_ranges), which never
    matches "tichon"/"chativa"/"both", so the distinct-slot counting used to always read 0
    fulfilled for such a school even after it booked its one and only meeting.
    task_token_ids: see _matching_meetings — threaded through for "require_additional_meeting"."""
    matches = _matching_meetings(cond, school_meetings, task_token_ids)
    if round_covers(cond, school):
        return max(len(matches), _required_count_for_condition(cond, school))
    if (school or {}).get("stage") == "sheshshnati":
        scope = effective_stage_scope(cond, school)
        meeting_scopes = [m.get("stage_scope") for m in matches]
        if scope == "separate":
            return sum(int(stage_scope_is_covered(d, meeting_scopes) or round_covers(cond, school, d))
                       for d in ("tichon", "chativa"))
        if cond.get("explicit_stage_scope_only"):
            if scope == "both":
                return int(stage_scope_is_covered("both", meeting_scopes))
            if scope in ("tichon", "chativa"):
                return sum(1 for s in meeting_scopes if s in (scope, "both"))
    return len(matches)


def _meeting_exists_for_school(cond: dict, school_meetings: list[dict], school: dict | None,
                               task_token_ids: set[str] | None = None) -> bool:
    """The results table's "יש/אין" for one school. On a six-year school with a division choice
    this follows the same coverage rule as progress, so the cell can't read "יש" next to a
    requirement that a meeting of the other division doesn't actually satisfy. Like
    _meeting_exists, it doesn't apply the "require_additional_meeting" token filter — but it
    does follow the staff's "מחליפה או נוספת?" answers about this task's requests, as progress
    does: a meeting marked "additional" is not shown as the meeting, one marked "replaces" is."""
    if round_covers(cond, school):
        return True
    service_type = cond.get("meeting_service_type")
    if task_token_ids and service_type:
        def answers(m):
            return {r.get("decision") for r in m.get("request_resolutions") or []
                    if r.get("token_id") in task_token_ids and r.get("service_type") == service_type}
        if any("replaces" in answers(m) and m.get("meeting_date") and _date_in_cond_window(m["meeting_date"], cond)
               for m in school_meetings):
            return True
        school_meetings = [m for m in school_meetings if not answers(m)]
    if task_token_ids and cond.get("meeting_type"):
        # Booked through this task's own link = the type the link offered (see _matching_meetings).
        school_meetings = [{**m, "meeting_type": cond["meeting_type"]} if m.get("booking_token_id") in task_token_ids else m
                           for m in school_meetings]
    if cond.get("explicit_stage_scope_only") and (school or {}).get("stage") == "sheshshnati" and effective_stage_scope(cond, school):
        return _fulfilled_count_for_meeting_condition(cond, school_meetings, None, school) > 0
    return _meeting_exists(cond, school_meetings)


def _coerce_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("yes", "כן", "true", "1")


def _compare(ftype: str | None, op: str, actual, target) -> bool:
    """Shared value comparison — factored out of _eval_field_condition so
    _eval_control_letter_condition can reuse it against a control_letters row instead of a
    school/year_admin row, with identical eq/ne/gt/gte/lt/lte/contains/list-membership rules."""
    if ftype == "bool":
        # The UI's yes/no chips send a list (e.g. ["yes"]); a list must not be coerced as one
        # value, which made "כן" match only the schools where the field is "לא".
        if isinstance(target, (list, tuple)):
            is_member = _coerce_bool(actual) in {_coerce_bool(t) for t in target}
            return not is_member if op == "ne" else is_member
        return _coerce_bool(actual) == _coerce_bool(target)
    if ftype == "number":
        try:
            actual_n, target_n = float(actual), float(target)
        except (TypeError, ValueError):
            return False
        if op not in NUMBER_OPS:
            op = "eq"
        return {
            "eq": actual_n == target_n, "ne": actual_n != target_n,
            "gt": actual_n > target_n, "gte": actual_n >= target_n,
            "lt": actual_n < target_n, "lte": actual_n <= target_n,
        }[op]
    if op == "contains":
        return str(target or "").strip().lower() in str(actual or "").lower()
    if isinstance(target, (list, tuple)) and isinstance(actual, list):
        # Both sides are lists — e.g. advisor_gefen/current/district, where `actual` is the
        # school's own list of assigned advisor ids and `target` is the multi-select chips'
        # list of chosen advisor ids. Must be checked before the scalar-actual branch below,
        # which would otherwise stringify the whole `actual` list into one bogus value that can
        # never match any single chosen id. "Any overlap" = a match (OR semantics, same as the
        # scalar-actual branch below).
        actual_set = {str(a or "").strip() for a in actual}
        target_set = {str(t or "").strip() for t in target}
        is_member = bool(actual_set & target_set)
        return not is_member if op == "ne" else is_member
    if isinstance(target, (list, tuple)):
        # Multi-select "one of" condition (select-type fields in ConditionGroupsEditor no
        # longer offer a single-value dropdown — the value is always a list of accepted raw
        # values now, ORed together). "ne" isn't exposed in the UI for select fields (the
        # relation picker is hidden entirely) but inverting here costs nothing and keeps the
        # door open.
        is_member = str(actual or "").strip() in {str(t or "").strip() for t in target}
        return not is_member if op == "ne" else is_member
    if isinstance(actual, list):
        is_member = target in actual
        return not is_member if op == "ne" else is_member
    is_equal = str(actual or "").strip() == str(target or "").strip()
    return not is_equal if op == "ne" else is_equal


def _eval_field_condition(cond: dict, school: dict, year_row: dict | None) -> bool:
    field = cond.get("field")
    op = cond.get("op") or "eq"
    target = cond.get("value")

    if field in SCHOOL_FIELDS:
        actual = school.get(field)
    elif field in YEAR_ADMIN_FIELDS:
        actual = (year_row or {}).get(field)
    else:
        return False

    ftype = SCHOOL_FIELDS.get(field) or YEAR_ADMIN_FIELDS.get(field)
    return _compare(ftype, op, actual, target)


def _goal_budget_names(cond: dict) -> list[str]:
    """budget_names (new, list) with a fallback to the legacy singular budget_name for
    conditions saved before the multi-select UI existed."""
    names = cond.get("budget_names")
    if names:
        return names
    legacy = cond.get("budget_name")
    return [legacy] if legacy else [None]


def _goal_values(cond: dict) -> list[str]:
    """`value` (new, list — same multi-select convention as budget_names) with a fallback for
    conditions saved before the multi-select value picker existed (a bare "yes"/"no"/"unset"
    string, or falsy meaning "unset")."""
    value = cond.get("value")
    if isinstance(value, list):
        return value or ["unset"]
    return [value] if value else ["unset"]


def _eval_single_goal(division_type, budget_name, goal_key: str, values: list[str], goal_rows: list[dict]) -> bool:
    row = next((
        r for r in goal_rows
        if r.get("division_type") == division_type
        and r.get("budget_name") == budget_name
        and r.get("goal_key") == goal_key
    ), None)
    met = row.get("met") if row else None
    met_str = "yes" if met is True else "no" if met is False else "unset"
    return met_str in values


def _eval_goal_condition(cond: dict, goal_rows: list[dict], combine_divisions: str = "and") -> bool:
    """No negate/op concept — `value` ("yes"/"no"/"unset") is the whole comparison. "unset"
    means no school_goals row exists for the relevant (division_type, budget_name, goal_key)
    combination, or one exists with met still NULL (never explicitly toggled).

    `division_type`: legacy exact-match path when a condition still has one saved (old data) —
    unchanged single-row check. New conditions never set it: instead every division_type that
    actually has a school_goals row for this goal_key is checked (a six-year school naturally
    has two). Both `budget_names` and `value` are multi-select lists ORed together within a
    division — matching any one of the checked budgets against any one of the checked
    yes/no/unset values is enough (see _goal_budget_names/_goal_values for the legacy-scalar
    fallback each one supports).

    `combine_divisions` controls how the per-division results are combined:
    - "and" (default, used for success-criteria evaluation via _resolve_condition): every
      division the school has must satisfy the condition. Unchanged from the original
      behavior — success tracking shouldn't silently change semantics for existing tasks.
    - "or" (used for audience/targeting evaluation via _eval_condition_for_matching): any one
      division satisfying the condition is enough — e.g. a six-year school where only the
      ביניים division fails a goal should still match a "לא עומד ביעד" audience filter, even
      though the עליונה division meets it.
    """
    goal_key = cond.get("goal_key")
    values = _goal_values(cond)
    budget_names = _goal_budget_names(cond)
    division_type = cond.get("division_type")
    if division_type:
        divisions = [division_type]
    else:
        divisions = sorted({r["division_type"] for r in goal_rows if r.get("goal_key") == goal_key}) or [None]
    per_division = [
        any(_eval_single_goal(d, b, goal_key, values, goal_rows) for b in budget_names)
        for d in divisions
    ]
    return any(per_division) if combine_divisions == "or" else all(per_division)


def _eval_single_control_letter(division_type, field: str, op: str, target, cl_rows: list[dict]) -> bool:
    row = next((r for r in cl_rows if r.get("division_type") == division_type), None)
    ftype = CONTROL_LETTER_FIELDS.get(field)
    if ftype is None:
        return False
    actual = (row or {}).get(field)
    return _compare(ftype, op, actual, target)


def _eval_control_letter_condition(cond: dict, cl_rows: list[dict]) -> bool:
    """Same legacy-vs-auto-detect division_type split as _eval_goal_condition — a school can
    have up to 2 control_letters rows (one per division); new conditions check all of them,
    ANDed together, instead of forcing a single pre-chosen division."""
    field = cond.get("field")
    op = cond.get("op") or "eq"
    target = cond.get("value")
    division_type = cond.get("division_type")
    if division_type:
        divisions = [division_type]
    else:
        divisions = sorted({r["division_type"] for r in cl_rows if r.get("division_type")}) or [None]
    return all(_eval_single_control_letter(d, field, op, target, cl_rows) for d in divisions)


def _eval_condition_for_matching(
    cond: dict, school: dict, school_meetings: list[dict], year_row: dict | None,
    goal_rows: list[dict], cl_rows: list[dict],
) -> bool:
    """Dispatch used by evaluate_tree (targeting/audience — negate-aware for meetings)."""
    ctype = cond.get("type")
    if ctype == "meeting":
        return _eval_meeting_condition(cond, school_meetings)
    if ctype == "goal":
        return _eval_goal_condition(cond, goal_rows, combine_divisions="or")
    if ctype == "control_letter":
        return _eval_control_letter_condition(cond, cl_rows)
    return _eval_field_condition(cond, school, year_row)


def evaluate_tree(
    criteria: dict, school: dict, school_meetings: list[dict], year_row: dict | None,
    goal_rows: list[dict] | None = None, cl_rows: list[dict] | None = None,
) -> bool:
    groups = (criteria or {}).get("groups") or []
    if not groups:
        return False
    goal_rows = goal_rows or []
    cl_rows = cl_rows or []
    for group in groups:
        conditions = group.get("conditions") or []
        if not conditions:
            continue
        if all(
            _eval_condition_for_matching(c, school, school_meetings, year_row, goal_rows, cl_rows)
            for c in conditions
        ):
            return True
    return False


def _resolve_condition(
    cond: dict, school: dict, school_meetings: list[dict], year_row: dict | None,
    goal_rows: list[dict] | None = None, cl_rows: list[dict] | None = None,
    task_token_ids: set[str] | None = None,
) -> bool:
    """Plain evaluation of a single condition against current data — used ONLY for walking a
    success tree (either `task.success_criteria` or the auto-derived inverse of `criteria`,
    see invert_criteria/compute_task_progress). Unlike _eval_meeting_condition, this has no
    `negate` semantics for meetings: a success tree is expected to already encode "achieved"
    directly via a meeting condition with negate=False (invert_criteria strips `negate`;
    the meeting-task wizard fast-path's success condition is built the same way), so meeting
    resolution here is always plain `meeting_exists`. Field/goal/control_letter conditions
    have no negate concept to begin with, so their "resolved" state is just whether they
    currently evaluate true — same eval functions used for targeting, reused directly.

    This function replaces the former _condition_resolved (kept the "always meeting_exists,
    regardless of how the condition is phrased" fix from the earlier bug), but is no longer
    the thing that decides *which* tree encodes success — that decision now happens once per
    task (success_criteria vs. auto-inverted criteria vs. track_success=False), not per
    condition. See compute_task_progress."""
    ctype = cond.get("type")
    if ctype == "meeting" and _needs_school_expansion(cond):
        expanded, self_scheduled = expand_for_school_detail(cond, school, year_row)
        if self_scheduled:
            return True  # nothing is asked of the school — its advisor books it themselves
        return bool(expanded) and all(
            _resolve_condition(c, school, school_meetings, year_row, goal_rows, cl_rows, task_token_ids) for c in expanded
        )
    if ctype == "meeting":
        # Round 17 — now required-count-aware (was a plain >=1 existence check). Defaults to
        # requiring exactly 1 match for every condition that doesn't set required_count or
        # stage_scope="separate", so this is behavior-identical to the old _meeting_exists check
        # for the vast majority of existing conditions (confirmed against the regression task,
        # which has no explicit required_count on any condition).
        return _fulfilled_count_for_meeting_condition(cond, school_meetings, task_token_ids, school) >= _required_count_for_condition(cond, school)
    if ctype == "goal":
        return _eval_goal_condition(cond, goal_rows or [])
    if ctype == "control_letter":
        return _eval_control_letter_condition(cond, cl_rows or [])
    return _eval_field_condition(cond, school, year_row)


_OP_INVERSE = {"eq": "ne", "ne": "eq", "gt": "lte", "gte": "lt", "lt": "gte", "lte": "gt"}


def _invert_field_condition(cond: dict) -> dict | None:
    """Returns the logical-inverse field condition, or None if not cleanly invertible
    (op == 'contains', or an unknown/missing op). Used only by invert_criteria."""
    op = cond.get("op") or "eq"
    if op not in _OP_INVERSE:
        return None
    return {**cond, "op": _OP_INVERSE[op]}


def invert_criteria(criteria: dict) -> dict | None:
    """Auto-derives a success tree from targeting criteria — the "success = the opposite of
    what I filtered for" default (option (a) in the wizard's "מה נחשב הצלחה?" step). Returns
    None when no clean logical inverse exists, forcing the caller into explicit
    success_criteria instead:
      - criteria has more than one group (an OR of ANDs) — De Morgan's expansion of that
        shape is a cross-product of groups, not representable in this engine without
        exponential blowup, so multi-group criteria are simply not auto-invertible.
      - any condition uses op == "contains" (no clean inverse — see _invert_field_condition).
    For a single group, each condition is inverted independently: meeting conditions always
    become {"negate": False} (achieving = a matching meeting now exists, regardless of how
    the targeting condition was phrased — same "always meeting_exists" principle as
    _resolve_condition); field conditions go through _invert_field_condition. Note per-
    condition inversion of an AND group is "NOT A AND NOT B", not the strict De Morgan
    "NOT(A AND B)" — this is a deliberate, documented approximation matching what a manager
    reading "success = the opposite of my filter" would expect for each individual test."""
    groups = (criteria or {}).get("groups") or []
    if len(groups) != 1:
        return None
    conditions = groups[0].get("conditions") or []
    if not conditions:
        return None
    inverted = []
    for c in conditions:
        if c.get("type") == "meeting":
            inverted.append({**c, "negate": False})
        elif c.get("type") == "goal":
            # No clean inverse — "value" is yes/no/unset, not an op, so _invert_field_condition
            # doesn't apply (it would silently misinterpret the missing "op" as "eq"). Same
            # treatment as "contains": force explicit success_criteria instead of guessing.
            return None
        else:
            inv = _invert_field_condition(c)
            if inv is None:
                return None
            inverted.append(inv)
    return {"groups": [{"conditions": inverted}]}


def only_field_conditions(criteria: dict | None) -> bool:
    """The filter reads only the school's details — no meetings, goals or letters needed."""
    return all(
        c.get("type") not in ("meeting", "goal", "control_letter")
        for g in (criteria or {}).get("groups") or [] for c in g.get("conditions") or []
    )


def find_matching_schools(
    org_id: str, criteria: dict, academic_year: str = DEFAULT_ACADEMIC_YEAR,
    manual_school_ids: list[str] | None = None,
) -> list[dict]:
    """Creation-time snapshot: returns the schools matching `criteria` right now, UNLESS
    manual_school_ids is given, in which case that explicit list IS the audience (bypasses
    criteria evaluation entirely) — the meeting-task wizard fast-path's "pick schools
    manually" mode."""
    details_only = manual_school_ids is not None or only_field_conditions(criteria)
    schools, meetings, year_map, goal_map, cl_map = _fetch_schools_and_meetings(org_id, academic_year, details_only=details_only)
    if manual_school_ids is not None:
        wanted = set(manual_school_ids)
        return [
            {"school_id": s["id"], "school_name": s["name"], "symbol": s.get("symbol"), "city": s.get("city"), "authority": s.get("authority"), "stage": s.get("stage")}
            for s in schools if s["id"] in wanted
        ]
    matched = []
    for s in schools:
        school_meetings = _meetings_for_school(meetings, s["id"])
        if evaluate_tree(
            criteria, s, school_meetings, year_map.get(s["id"]),
            _rows_for_school(goal_map, s["id"]), _rows_for_school(cl_map, s["id"]),
        ):
            matched.append({
                "school_id": s["id"], "school_name": s["name"],
                "symbol": s.get("symbol"), "city": s.get("city"), "authority": s.get("authority"), "stage": s.get("stage"),
            })
    return matched


def _meeting_condition_result(
    cond: dict, school: dict, school_meetings: list[dict], year_row: dict | None, task_token_ids: set[str] | None,
) -> dict:
    """One results-table cell for a meeting condition. A "לפי סוג שירות" condition stays one
    column: its plain meetings for this school are summed (resolved_types says which they were),
    so the table has the same columns for every school."""
    expanded, reason = expand_for_school_reason(cond, school, year_row)
    is_six_year = school.get("stage") == "sheshshnati"
    if reason:
        return {"ok": True, "meeting_exists": False, "actual_count": 0, "required_count": 0,
                "requested_scope": None, "resolved_types": [], reason: True}
    if not expanded:
        return {"ok": False, "meeting_exists": False, "actual_count": 0, "required_count": 1,
                "requested_scope": None, "resolved_types": []}
    ok = all(_resolve_condition(c, school, school_meetings, year_row, None, None, task_token_ids) for c in expanded)
    result = {
        "ok": ok,
        "meeting_exists": all(_meeting_exists_for_school(c, school_meetings, school, task_token_ids) for c in expanded),
        # Round 17: required-count-aware — always >=1 for a meeting condition now (was raw match
        # count / manager-set-or-None), so a "separate" split condition shows 0-2 distinct-slot
        # progress instead of a raw row count that could misleadingly read "1/1" after only one
        # of two principals was booked.
        "actual_count": sum(min(_fulfilled_count_for_meeting_condition(c, school_meetings, task_token_ids, school),
                                _required_count_for_condition(c, school)) if len(expanded) > 1
                            else _fulfilled_count_for_meeting_condition(c, school_meetings, task_token_ids, school)
                            for c in expanded),
        "required_count": sum(_required_count_for_condition(c, school) for c in expanded),
        # What was asked of THIS school — differs per school under "התאמה אישית".
        "requested_scope": next((effective_stage_scope(c, school) for c in expanded
                                 if effective_stage_scope(c, school)), None) if is_six_year else None,
    }
    if _needs_school_expansion(cond):
        result["resolved_types"] = [c["meeting_service_type"] for c in expanded]
    return result


def _by_service_stage_row(
    cond: dict, school: dict, school_meetings: list[dict], year_row: dict | None,
    task_token_ids: set[str] | None, row_stage: str,
) -> dict:
    """A "לפי סוג שירות" (or advisor-exclusions) cell in one division row of a six-year school:
    each of the school's plain meetings counts in the rows of its own division (a שוטף meeting,
    with no division, in both) — the same per-stage rules as a plain condition below."""
    parts = []
    for c in _expand_for_school(cond, school, year_row):
        scope = effective_stage_scope(c, school)
        if scope == "separate":
            parts.append(round_covers(c, school, row_stage) or any(
                m.get("stage_scope") in (row_stage, "both")
                for m in _matching_meetings(c, school_meetings, task_token_ids)))
        elif scope in ("tichon", "chativa"):
            if scope == row_stage:
                parts.append(_resolve_condition(c, school, school_meetings, year_row, None, None, task_token_ids))
        else:
            parts.append(_resolve_condition(c, school, school_meetings, year_row, None, None, task_token_ids))
    if not parts:
        return {"ok": None, "merged": False, "not_applicable": True}
    return {"ok": all(parts), "merged": False, "not_applicable": False}


def plan_round_for_task(task: dict) -> dict | None:
    """The round "לפי תוכנית" a task's meeting conditions follow (they carry round_plan), or None.
    Non-fatal: on a failed lookup the task is evaluated as a plain one."""
    if not task.get("round_id"):
        return None
    tree = task.get("success_criteria") or {}
    if not any(c.get("round_plan") for g in tree.get("groups") or [] for c in g.get("conditions") or []):
        return None
    try:
        rows = get_admin_client().table("meeting_rounds").select("*").eq("id", task["round_id"]).execute().data or []
    except Exception as exc:
        _log.warning("plan_round_for_task: round lookup failed (non-fatal) for task %s: %s", task.get("id"), exc)
        return None
    return rows[0] if rows and rows[0].get("plan_mode") == "plan" else None


def _groups_with_round_plan(rnd: dict, groups: list[dict], school: dict, school_meetings: list[dict], year_row: dict | None) -> list[dict]:
    """The success groups with this school's own counts from its round (meeting_rounds.with_round_plan)."""
    import meeting_rounds  # local: meeting_rounds imports this module
    return [{**g, "conditions": [meeting_rounds.with_round_plan(rnd, c, school, school_meetings, year_row)
                                 for c in g.get("conditions") or []]} for g in groups]


def compute_task_progress(
    org_id: str, task: dict, academic_year: str = DEFAULT_ACADEMIC_YEAR,
    prefetched: tuple | None = None, task_token_ids: set[str] | None = None,
    round_ctx: dict | None = None, strict_round: bool = False,
) -> dict:
    """Live re-evaluation, scoped only to the task's frozen `matched_school_ids` snapshot.

    "Success" (is_done/progress_pct/which schools still need a reminder) is now walked over
    an INDEPENDENT tree from the targeting `criteria` used to select matched_school_ids in
    the first place — see the round-2 redesign: task["success_criteria"] if the manager
    defined one explicitly, else invert_criteria(task["criteria"]) if track_success is on
    (the auto-derived "opposite of my filter" default), else no success tracking at all
    (track_success=False — "just track sends" tasks have no done/not-done concept).

    Per-condition status is computed against the FIRST group of the success tree only when
    multiple groups exist, for column display purposes — the group actually satisfied is
    reported per school so the frontend can show which OR-branch a school completed under.

    prefetched / task_token_ids: refresh_task_progress_for_org evaluates many tasks at once, so it
    passes one shared _fetch_schools_and_meetings result and each task's token ids instead of a
    query per task. Omitted, both are fetched here as usual.

    A task of a round follows the round (meeting_rounds.school_rule): a part the round no longer
    needs is done, and a school no longer in the round is done, marked out_of_round and left out of
    the totals. round_ctx = an already loaded meeting_rounds.load_context. strict_round: a failed
    round lookup raises (a send or the cron must not act on the task's own rule alone); otherwise
    the screen shows the task's own rule.
    """
    import meeting_rounds  # local: meeting_rounds imports this module
    track_success = task.get("track_success", True)
    if task.get("round_id") and round_ctx is None:
        try:
            round_ctx = meeting_rounds.load_context(get_admin_client(), task["round_id"], org_id)
        except Exception as exc:
            if strict_round:
                raise
            _log.warning("compute_task_progress: round lookup failed (non-fatal) for task %s: %s", task.get("id"), exc)
    schools, meetings, year_map, goal_map, cl_map = prefetched or _fetch_schools_and_meetings(org_id, academic_year)
    schools_by_id = {s["id"]: s for s in schools}
    matched_ids = set(task.get("matched_school_ids") or [])

    # "בקש לקבוע פגישה נוספת" — IDs of every booking token ever minted for THIS task, so a
    # require_additional_meeting condition can require a meeting booked specifically through one
    # of them (see _matching_meetings) rather than accept any pre-existing meeting. Non-fatal:
    # a failed lookup degrades to "no token counts yet" (empty set), which is the safe direction
    # — such a condition just stays unresolved (red ✕) rather than wrongly marked done.
    if task_token_ids is None:
        task_token_ids = set()
        try:
            db = get_admin_client()
            token_rows = db.table("meeting_booking_tokens").select("id").eq("task_id", task["id"]).execute().data or []
            task_token_ids = {r["id"] for r in token_rows}
        except Exception as exc:
            _log.warning("compute_task_progress: task_token_ids lookup failed (non-fatal) for task %s: %s", task.get("id"), exc)

    if not track_success:
        rows = []
        for school_id in matched_ids:
            school = schools_by_id.get(school_id)
            if not school:
                continue
            rows.append({
                "school_id": school_id, "school_name": school["name"],
                "out_of_round": meeting_rounds.is_out_of_round(round_ctx, task, school_id),
                "symbol": school.get("symbol"), "authority": school.get("authority"),
                "district": school.get("district"), "city": school.get("city"),
                "done": None, "condition_results": [],
                "stage_label": STAGE_LABELS.get(school.get("stage"), school.get("stage")), "stage_rows": None,
            })
        return {
            "schools": rows, "total": len(rows), "completed": None, "progress_pct": None,
            "action_progress": None, "track_success": False,
            "round_closed": meeting_rounds.is_round_closed(round_ctx, task),
        }

    success_tree = task.get("success_criteria")
    if success_tree is None:
        success_tree = invert_criteria(task.get("criteria") or {})
        if success_tree is None:
            # Data-integrity fallback (should not happen if the wizard enforces the choice —
            # see round-2 plan §"מה נחשב הצלחה?"): degrade to "nobody resolved yet" rather
            # than crash. Logged non-fatally by the caller (get_task), not here, to avoid
            # log spam on every progress computation of an affected task.
            success_tree = {"groups": []}
    all_groups = success_tree.get("groups") or []
    # A task of a round "לפי תוכנית": each school is asked its own number of meetings.
    plan_round = plan_round_for_task(task)

    rows = []
    out_of_round_count = 0
    completed_count = 0
    required_actions_total = 0
    completed_actions_total = 0
    meetings_by_school: dict[str, list[dict]] = {}
    for m in meetings:
        meetings_by_school.setdefault(m["school_id"], []).append(m)
    for school_id in matched_ids:
        school = schools_by_id.get(school_id)
        if not school:
            continue
        school_meetings = meetings_by_school.get(school_id, [])
        year_row = year_map.get(school_id)
        goal_rows = _rows_for_school(goal_map, school_id)
        cl_rows = _rows_for_school(cl_map, school_id)
        groups = (all_groups if plan_round is None
                  else _groups_with_round_plan(plan_round, all_groups, school, school_meetings, year_row))
        rule = meeting_rounds.school_rule(round_ctx, task, school, school_meetings, year_row)
        groups = meeting_rounds.groups_with_round_rule(rule, groups)
        out_of_round = bool(rule and rule["out"])

        satisfied_group_idx = None
        for gi, group in enumerate(groups):
            conditions = group.get("conditions") or []
            if conditions and all(_resolve_condition(c, school, school_meetings, year_row, goal_rows, cl_rows, task_token_ids) for c in conditions):
                satisfied_group_idx = gi
                break

        display_group = groups[satisfied_group_idx] if satisfied_group_idx is not None else (groups[0] if groups else {"conditions": []})
        conds = display_group.get("conditions") or []
        condition_results = [
            (
                _meeting_condition_result(c, school, school_meetings, year_row, task_token_ids)
                if c.get("type") == "meeting"
                else {"ok": _resolve_condition(c, school, school_meetings, year_row, goal_rows, cl_rows, task_token_ids), "meeting_exists": None, "actual_count": None, "required_count": None}
            )
            for c in conds
        ]
        is_done = satisfied_group_idx is not None
        if out_of_round:
            # Nothing is asked of a school that left the round: done, and not part of the totals.
            is_done = True
            out_of_round_count += 1
        elif is_done:
            completed_count += 1

        # Improvement #5: "X of Y required actions" — additive to (not a replacement for) the
        # school-count-based is_done/completed_count model above, since other features
        # (send-status, exclusions) key off `done` at the school level. Round 17: now runs for
        # EVERY meeting condition (required_count is always populated, >=1, never None anymore)
        # instead of only ones with an explicit manager-set required_count — non-meeting
        # conditions still don't contribute (required_count stays None for them), so this has
        # zero effect on tasks with no meeting conditions at all.
        for res in condition_results:
            if res.get("required_count") and not out_of_round:
                required_actions_total += res["required_count"]
                completed_actions_total += min(res["actual_count"] or 0, res["required_count"])

        # Round 17 — per-stage row breakdown for TaskPanel.jsx: only when this school is
        # six-year (two real principals) AND the display group has at least one stage-specific
        # meeting condition (tichon/chativa/separate). Reuses condition_results' already-computed
        # `ok` for merged (non-split) conditions and the matching-stage case, so this never
        # re-derives anything the main condition_results didn't already establish — only
        # "separate" needs a fresh per-stage (single-slot, not both-required) check, since
        # condition_results' `ok` for it reflects the combined 2-of-2 requirement.
        stage_rows = None
        is_six_year_split = (
            school.get("stage") == "sheshshnati" and not school.get("principal_same_person")
            and any(c.get("type") == "meeting" and effective_stage_scope(c, school) in ("tichon", "chativa", "separate") for c in conds)
        )
        if is_six_year_split:
            stage_rows = []
            for row_stage, row_label in (("tichon", "תיכון"), ("chativa", "חטיבת ביניים")):
                row_results = []
                for c, base_res in zip(conds, condition_results):
                    cond_stage_scope = effective_stage_scope(c, school)
                    if c.get("type") == "meeting" and _needs_school_expansion(c):
                        row_results.append(_by_service_stage_row(c, school, school_meetings, year_row, task_token_ids, row_stage))
                    elif c.get("type") == "meeting" and cond_stage_scope in ("tichon", "chativa", "separate"):
                        if cond_stage_scope == "separate":
                            matches = _matching_meetings(c, school_meetings, task_token_ids)
                            ok = round_covers(c, school, row_stage) or any(m.get("stage_scope") in (row_stage, "both") for m in matches)
                            row_results.append({"ok": ok, "merged": False, "not_applicable": False})
                        elif cond_stage_scope == row_stage:
                            row_results.append({"ok": base_res["ok"], "merged": False, "not_applicable": False})
                        else:
                            row_results.append({"ok": None, "merged": False, "not_applicable": True})
                    else:
                        row_results.append({"ok": base_res["ok"], "merged": True, "not_applicable": False, "requested_scope": base_res.get("requested_scope")})
                stage_rows.append({"stage_label": row_label, "condition_results": row_results})

        rows.append({
            "school_id": school_id,
            "school_name": school["name"],
            "symbol": school.get("symbol"),
            "authority": school.get("authority"),
            "district": school.get("district"),
            "city": school.get("city"),
            "done": is_done,
            "out_of_round": out_of_round,
            "round_exception": bool(rule and rule["exception"]),
            "condition_results": condition_results,
            "stage_label": STAGE_LABELS.get(school.get("stage"), school.get("stage")),
            "stage_rows": stage_rows,
        })

    total = len(rows) - out_of_round_count
    progress_pct = round((completed_count / total) * 100, 2) if total else 0.0
    action_progress = None
    if required_actions_total:
        action_progress = {
            "completed": completed_actions_total, "required": required_actions_total,
            "pct": round((completed_actions_total / required_actions_total) * 100, 2),
        }
    return {
        "schools": rows, "total": total, "completed": completed_count, "progress_pct": progress_pct,
        "action_progress": action_progress, "track_success": True,
        "round_closed": meeting_rounds.is_round_closed(round_ctx, task),
    }


_OK_SKIP_REASONS_FOR_COMPLETION = {"already_done", "opted_out"}


def recompute_task_status_and_cache(
    db, org_id: str, task: dict, prefetched: tuple | None = None,
    task_token_ids: set[str] | None = None, skip_unchanged: bool = False, round_ctx: dict | None = None,
) -> dict | None:
    """Single source of truth for the 3-state status transition (active <-> archived, i.e.
    open <-> closed/"סגורה") AND the cached progress columns (cached_total_schools/
    cached_actions_needed/cached_actions_completed/cached_progress_pct) — computed together so
    they can never drift apart. Mirrors has_meeting_send_problems' established convention:
    written at specific mutation touchpoints in tasks_router.py, never computed live inside
    list_tasks, so the tasks list stays a cheap read of stored columns regardless of org size.
    Self-healing both directions — a task can reopen (archived -> active) if it later becomes
    incomplete again (e.g. a newly-matched school, or a message needing resend). No-ops for
    'scheduled' tasks (nothing to evaluate before activation). Non-fatal: never raises.
    skip_unchanged: don't write when nothing changed — the scheduled refresh would otherwise
    rewrite every task of every org. prefetched / task_token_ids: see compute_task_progress."""
    if task.get("status") == "scheduled":
        return None
    try:
        academic_year = task.get("academic_year") or DEFAULT_ACADEMIC_YEAR
        progress = compute_task_progress(org_id, task, academic_year, prefetched, task_token_ids, round_ctx, strict_round=True)
        matched_ids = [r["school_id"] for r in progress["schools"] if not r.get("out_of_round")]
        total = len(matched_ids)

        if progress["track_success"]:
            completed = progress["completed"]
            is_complete = total > 0 and completed == total
            # "actions" here must mean the exact same thing the live detail view's own
            # action_progress does (get_task/TaskDetailContent's "פעולות: X מתוך Y") — a
            # required-count-aware aggregate (e.g. 2 stage-split meetings counted as 2 actions
            # for one school), NOT a re-labeling of the school total/completed counts. Falls
            # back to the school-level counts only when the success tree has no required_count-
            # bearing meeting condition at all (action_progress is None then), since in that case
            # "the school reaching the condition" IS the only unit of "action" that exists.
            if progress["action_progress"]:
                actions_needed = progress["action_progress"]["required"]
                actions_completed = progress["action_progress"]["completed"]
                progress_pct = progress["action_progress"]["pct"]
            else:
                actions_needed, actions_completed = total, completed
                progress_pct = progress["progress_pct"]
        elif not matched_ids:
            is_complete, actions_needed, actions_completed, progress_pct = False, 0, 0, 0.0
        else:
            # No done/not-done concept from compute_task_progress for track_success=False —
            # completion is instead about actual send outcomes: a school counts as "handled"
            # only via a confirmed 'sent' message (not 'outlook_pending', still unconfirmed) or a
            # skip the MANAGER deliberately chose (already_done / opted_out / their own
            # excluded_emails) — never a 'failed' send or a missing-contact/config problem, so a
            # real unresolved issue can never silently read as "task complete". A note's
            # skip_reason is only trusted if it's at least as recent as the school's latest
            # message attempt — org_task_school_notes is never cleared after a skip, so a STALE
            # skip_reason (e.g. the school was opted-out once, later reactivated, resent, and
            # THAT later attempt failed) must not keep masking a genuinely newer failure.
            # excluded_emails is different: it's a standing manager decision re-checked LIVE at
            # every future send attempt (_queue_messages_for_schools), not a one-time snapshot —
            # so it's trusted regardless of recency, same as it already behaves at send-time.
            msg_rows = (
                db.table("org_task_messages").select("school_id, status, created_at")
                .eq("task_id", task["id"]).order("created_at", desc=True).execute().data or []
            )
            latest_by_school = {}
            for m in msg_rows:
                latest_by_school.setdefault(m["school_id"], m)
            notes_map = {
                r["school_id"]: r for r in (
                    db.table("org_task_school_notes").select("school_id, skip_reason, excluded_emails, updated_at")
                    .eq("task_id", task["id"]).in_("school_id", matched_ids).execute().data or []
                )
            }
            completed = 0
            for school_id in matched_ids:
                latest = latest_by_school.get(school_id)
                note = notes_map.get(school_id) or {}
                note_is_current = not latest or not note.get("updated_at") or note["updated_at"] >= latest["created_at"]
                if (
                    (latest and latest.get("status") == "sent")
                    or (note_is_current and note.get("skip_reason") in _OK_SKIP_REASONS_FOR_COMPLETION)
                    or note.get("excluded_emails")
                ):
                    completed += 1
            is_complete = completed == total
            actions_needed, actions_completed = total, completed
            progress_pct = round((completed / total) * 100, 2) if total else 0.0

        current_status = task.get("status")
        new_status = current_status
        if not total and progress["schools"]:
            pass  # every school left the round — nothing to complete, nothing to reopen
        elif is_complete and current_status != "archived":
            new_status = "archived"
        elif not is_complete and current_status == "archived":
            new_status = "active"

        patch = {
            "status": new_status,
            "cached_total_schools": total,
            "cached_actions_needed": actions_needed,
            "cached_actions_completed": actions_completed,
            "cached_progress_pct": progress_pct,
            "cache_updated_at": "now()",
        }
        if skip_unchanged and not _task_cache_changed(task, patch):
            return patch
        db.table("org_tasks").update(patch).eq("id", task["id"]).execute()
        return patch
    except Exception as exc:
        _log.warning("recompute_task_status_and_cache failed (non-fatal) for task %s: %s", task.get("id"), exc)
        return None


def _task_cache_changed(task: dict, patch: dict) -> bool:
    return any(task.get(k) != v for k, v in patch.items() if k != "cache_updated_at")


def refresh_task_progress_for_org(db, org_id: str, tasks: list[dict]) -> int:
    """Brings one org's tasks' status and cached progress up to date, whatever changed the
    underlying data (a booking, a meeting edit or cancellation, an import, Outlook, ...). Returns
    how many tasks changed. One data fetch per academic year, however many tasks share it, and
    only for the schools those tasks actually cover.
    A failed token lookup raises rather than degrading: with no token ids a "פגישה נוספת" task
    would read as incomplete and a closed one would reopen, so the org just waits for the next run."""
    token_rows = (
        db.table("meeting_booking_tokens").select("id, task_id")
        .in_("task_id", [t["id"] for t in tasks]).execute().data or []
    )
    tokens_by_task: dict[str, set[str]] = {}
    for r in token_rows:
        tokens_by_task.setdefault(r["task_id"], set()).add(r["id"])

    tasks_by_year: dict[str, list[dict]] = {}
    for t in tasks:
        tasks_by_year.setdefault(t.get("academic_year") or DEFAULT_ACADEMIC_YEAR, []).append(t)

    import meeting_rounds  # local: meeting_rounds imports this module
    round_ctxs: dict[str, dict | None] = {}
    for rid in {t["round_id"] for t in tasks if t.get("round_id")}:
        try:
            round_ctxs[rid] = meeting_rounds.load_context(db, rid, org_id)
        except Exception as exc:
            _log.warning("refresh_task_progress_for_org: round %s lookup failed — its tasks wait for the next run: %s", rid, exc)

    changed = 0
    for academic_year, year_tasks in tasks_by_year.items():
        school_ids = list({sid for t in year_tasks for sid in t.get("matched_school_ids") or []})
        prefetched = _fetch_schools_and_meetings(org_id, academic_year, school_ids)
        for t in year_tasks:
            if t.get("round_id") and t["round_id"] not in round_ctxs:
                continue
            patch = recompute_task_status_and_cache(
                db, org_id, t, prefetched, tokens_by_task.get(t["id"], set()), skip_unchanged=True,
                round_ctx=round_ctxs.get(t.get("round_id")),
            )
            if patch and _task_cache_changed(t, patch):
                changed += 1
    return changed


_CONTACT_NAME_FIELDS = {
    "principal": "principal_name",
    "principal_chativa": "principal_chativa_name",
    "secretary": "secretary_name",
    "secretary_chativa": "secretary_chativa_name",
    "finance_contact": "finance_contact_name",
    "finance_contact_chativa": "finance_contact_chativa_name",
}


def find_schools_by_contact_name(org_id: str, name: str) -> list[dict]:
    """Reverse lookup — given a person's (partial) name, finds which school(s) they're the
    contact for, and which fixed role they match. Does NOT search extra_contacts (JSONB) —
    a documented limitation, not a blocking one. One bounded query (Invariant #7)."""
    name = (name or "").strip()
    if not name:
        return []
    for attempt in range(2):
        try:
            db = get_admin_client()
            filters = ",".join(f"{field}.ilike.%{name}%" for field in _CONTACT_NAME_FIELDS.values())
            rows = (
                db.table("schools")
                .select("id, name, " + ", ".join(_CONTACT_NAME_FIELDS.values()))
                .eq("org_id", org_id)
                .eq("status", "active")
                .or_(filters)
                .execute()
                .data or []
            )
            break
        except Exception as exc:
            if attempt == 0:
                _log.warning("find_schools_by_contact_name attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                _log.error("find_schools_by_contact_name failed after 2 attempts: %s", exc, exc_info=True)
                raise

    results = []
    needle = name.lower()
    for s in rows:
        for role, field in _CONTACT_NAME_FIELDS.items():
            value = s.get(field)
            if value and needle in value.lower():
                results.append({
                    "school_id": s["id"], "school_name": s["name"],
                    "matched_role": role, "matched_name": value,
                })
    return results
