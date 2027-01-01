import base64
import copy
import hmac
import html
import io
import logging
import os
import re
import secrets
import shutil
import tempfile
import contextvars
import threading
import time
import urllib.parse
import uuid
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, UploadFile, File
from fastapi.responses import Response
from openpyxl import load_workbook, Workbook
from pydantic import BaseModel, field_validator

import advisor_pending
import advisor_pending_alerts
import booking_requests
import cancel_review_alerts
import meeting_participants
import meeting_plan
import meeting_rounds
import round_capacity_daily
import work_hours
import round_conflicts
import round_requests
import overdue_status_alerts
import rich_html
import booking_token_logic
import graph_client
import school_activity
import school_directory
import slot_policy
import booking_lock
import task_logic
import whatsapp_twilio
from routers import meeting_booking_router as _meeting_booking_router
from routers import schools_router as _schools_router
from academic_years import DEFAULT_ACADEMIC_YEAR, resolve_inherited_year_admin
from auth import get_current_user
from booking_logic import get_org_mailbox_capability, format_ranges_html, format_ranges_text
from email_resend import ResendQuotaExceeded, send_resend_email
import admin_access
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

CRON_SECRET = os.getenv("CRON_SECRET", "")
APP_URL = os.getenv("APP_URL", "http://localhost:5173")


_ROLE_CONTACT_FIELDS = {
    "principal": ("principal_name", "principal_email", "principal_phone"),
    "principal_chativa": ("principal_chativa_name", "principal_chativa_email", "principal_chativa_phone"),
    "secretary": ("secretary_name", "secretary_email", "secretary_phone"),
    "secretary_chativa": ("secretary_chativa_name", "secretary_chativa_email", "secretary_chativa_phone"),
    "finance_contact": ("finance_contact_name", "finance_contact_email", "finance_contact_phone"),
    "finance_contact_chativa": ("finance_contact_chativa_name", "finance_contact_chativa_email", "finance_contact_chativa_phone"),
}
_PARTICIPANT_ROLE_LABELS = {
    "principal": "מנהל/ת", "principal_chativa": 'מנהל/ת חט"ב',
    "secretary": "מנהלנ/ית", "secretary_chativa": 'מנהלנ/ית חט"ב',
    "finance_contact": "אחראי/ת כספים", "finance_contact_chativa": 'אחראי/ת כספים חט"ב',
}
_MEETING_TYPE_LABELS = {"gefen": "גפן", "current": "שוטף", "gefen_current": "גפן+שוטף", "district": "מחוז", "takuma": "תקומה"}
_TYPED_ADVISOR_TABLES = {"gefen": "school_advisors_gefen", "current": "school_advisors_current", "district": "school_advisors_district"}


def _card_types_for_meeting(service_type: str) -> list[str]:
    """Which of the school card's per-type advisor lists / "זמן לפגישה" fields a meeting type
    draws its defaults from: takuma reuses גפן, and the combined "גפן+שוטף" meeting uses both."""
    if service_type == "gefen_current":
        return ["gefen", "current"]
    if service_type == "takuma":
        return ["gefen"]
    return [service_type]


def _default_advisor_ids(by_type: dict, service_type: str) -> list[str]:
    """The school card's advisors for a meeting type. "גפן+שוטף" gets both lists (deduped), so
    one meeting is booked with all of them, at a time when every one of them is free."""
    out: list[str] = []
    for t in _card_types_for_meeting(service_type):
        for aid in by_type.get(t) or []:
            if aid not in out:
                out.append(aid)
    return out


# "יותר מיועץ מלווה אחד מאותו סוג" — see task_logic.chosen_default_advisors (shared with the rounds).
ADVISOR_CHOICE_PART_LABELS = task_logic.ADVISOR_CHOICE_PART_LABELS
_advisor_choice_parts = task_logic.advisor_choice_parts
advisor_choice_key = task_logic.advisor_choice_key
_chosen_default_advisors = task_logic.chosen_default_advisors
_range_split_scopes = task_logic.range_split_scopes


def _missing_default_advisor_types(by_type: dict, service_type: str) -> list[str]:
    return [t for t in _card_types_for_meeting(service_type) if not by_type.get(t)]


def _missing_default_duration_types(duration_row: dict, service_type: str) -> list[str]:
    return [t for t in _card_types_for_meeting(service_type) if not duration_row.get(f"meeting_duration_{t}")]


def _default_duration_minutes(duration_row: dict, service_type: str) -> int | None:
    """The school card's meeting length for a meeting type; "גפן+שוטף" is the sum of the גפן
    and שוטף lengths. None when any of the needed fields is empty."""
    if _missing_default_duration_types(duration_row, service_type):
        return None
    return sum(duration_row[f"meeting_duration_{t}"] for t in _card_types_for_meeting(service_type))


_SAME_PERSON_FIELD = {
    "principal": "principal_same_person",
    "secretary": "secretary_same_person",
    "finance_contact": "finance_same_person",
}
_CHATIVA_ROLE = {
    "principal": "principal_chativa",
    "secretary": "secretary_chativa",
    "finance_contact": "finance_contact_chativa",
}
_TICHON_LABEL = {"principal": 'מנהל/ת חט"ע', "secretary": 'מנהלנ/ית חט"ע', "finance_contact": 'אחראי/ת כספים חט"ע'}


def _role_slots_for_school(school: dict, role: str, stage_scope: str | None) -> list[str]:
    """Which of [role, role+'_chativa'] a participant role actually resolves to for this
    school, given the meeting requirement's chosen stage_scope ('tichon'/'chativa'/'both', same
    convention as the existing meetings.stage_scope feature — see StageScopeModal.jsx).
    Generalizes the original principal-only version (round 8) to also cover secretary/
    finance_contact — each splits independently via its own school.<role>_same_person flag, so
    a six-year school with (say) a shared principal but separate secretaries invites correctly
    either way. A role with no chativa counterpart, or a school where that role's
    *_same_person flag is true, collapses to a single slot regardless of stage_scope — there's
    only one real person to invite either way."""
    chativa_role = _CHATIVA_ROLE.get(role)
    same_person_field = _SAME_PERSON_FIELD.get(role)
    if not chativa_role or school.get("stage") != "sheshshnati" or school.get(same_person_field):
        return [role]
    scope = stage_scope or "both"
    slots = []
    # "separate" (round 16 — two independent meetings, one per principal) still needs both
    # slots' contact details resolved/checked, exactly like "both" (one merged meeting) — the
    # two scopes only differ in how _build_meeting_ranges groups the resolved participants into
    # one range vs two, not in who needs a valid contact.
    if scope in ("tichon", "both", "separate"):
        slots.append(role)
    if scope in ("chativa", "both", "separate"):
        slots.append(chativa_role)
    return slots


def _principal_slots_for_school(school: dict, stage_scope: str | None) -> list[str]:
    return _role_slots_for_school(school, "principal", stage_scope)


def _principal_role_label(school: dict, slot: str) -> str:
    """The display label for a role slot (principal/secretary/finance_contact, base or
    _chativa) in THIS school's context — six-year schools with a real second contact for that
    role get the חט"ע/חט"ב-qualified labels; everyone else just the plain role label."""
    if slot.endswith("_chativa"):
        base_role = slot[: -len("_chativa")]
        return _PARTICIPANT_ROLE_LABELS.get(f"{base_role}_chativa", 'מנהל/ת חט"ב')
    same_person_field = _SAME_PERSON_FIELD.get(slot)
    if school.get("stage") == "sheshshnati" and same_person_field and not school.get(same_person_field):
        return _TICHON_LABEL.get(slot, _PARTICIPANT_ROLE_LABELS.get(slot, slot))
    return _PARTICIPANT_ROLE_LABELS.get(slot, slot)


# Participant role "מתאם פגישות [סוג]" — whoever the school card names as the meeting
# coordinator of the meeting's type, resolved per school (and per range division).
MEETING_COORDINATOR_PARTICIPANT = "meeting_coordinator"


def _coordinator_participant_key(ref: str) -> str:
    """A coordinator ref ('secretary', 'extra:3') as a meeting-participant key — participants
    spell extra contacts 'extra_<i>' (schoolContacts.js, _build_meeting_subject)."""
    return f"extra_{ref.split(':', 1)[1]}" if ref.startswith("extra:") else ref


def _coordinator_participants(school: dict, service_type: str | None, stage_scope: str | None) -> list[dict]:
    """Every coordinator a meeting range invites: one division's coordinator for a single-
    division range, both divisions' for a merged six-year range ("both"/unset), and both the
    גפן and שוטף coordinators for a combined meeting. A slot with no coordinator is skipped —
    the link itself can't be sent without one (_coordinator_problem)."""
    if not service_type:
        return []
    out = []
    for slot in _coordinator_slot_candidates(school, service_type, stage_scope):
        c = _schools_router._resolve_meeting_coordinator_for_slot(school, slot)
        if not c:
            continue
        out.append({
            "key": _coordinator_participant_key(c["role"]), "name": c["name"],
            "email": c.get("email") or None, "phone": c.get("phone") or None, "role_label": c.get("role_label"),
        })
    return _dedupe_contacts(out)


def _dedupe_contacts(contacts: list[dict]) -> list[dict]:
    """Keeps the first entry per key and per (case-insensitive) email, so one person picked
    both by role and as the coordinator is invited — and reminded — once."""
    seen_keys, seen_emails, out = set(), set(), []
    for c in contacts:
        email = (c.get("email") or "").strip().lower()
        if c.get("key") in seen_keys or (email and email in seen_emails):
            continue
        seen_keys.add(c.get("key"))
        if email:
            seen_emails.add(email)
        out.append(c)
    return out


def _build_school_contacts(
    school: dict, roles: list[str], stage_scope: str | None = None, service_type: str | None = None,
) -> list[dict]:
    """Round-5 meeting-requirement participants — role-level selection resolved to that
    school's actual named contact, reusing _ROLE_CONTACT_FIELDS (same 3 roles
    RECIPIENT_ROLE_OPTIONS/taskShared.js already use for message recipients). Mirrors
    frontend/src/components/meetings/schoolContacts.js's buildSchoolContacts, but keyed by the
    tasks-domain role names (principal/secretary/finance_contact) instead of the
    meetings-domain ones (principal/secretary/finance) to stay consistent with the rest of
    this file — deliberately does NOT include extra_contacts (the participant-role picker only
    offers the 3 fixed roles, unlike the single-school "תיאום ישיר" modal). Round 8
    (generalized): principal/secretary/finance_contact each expand to 1-2 concrete slots via
    _role_slots_for_school before resolution, so a six-year school's participant correctly
    becomes the tichon and/or chativa contact depending on stage_scope and that role's own
    *_same_person flag — any other role is unaffected."""
    contacts = []
    for role in roles:
        if role == MEETING_COORDINATOR_PARTICIPANT:
            continue
        if role.startswith("extra_"):
            # A card's fixed participant from its "אנשי קשר נוספים" (_effective_participant_roles).
            ec = _extra_contact(school, role)
            if ec and ec.get("name"):
                contacts.append({"key": role, "name": ec["name"], "email": ec.get("email") or None,
                                 "phone": ec.get("phone") or None, "role_label": ec.get("role") or "איש קשר נוסף"})
            continue
        slots = _role_slots_for_school(school, role, stage_scope) if role in _CHATIVA_ROLE else [role]
        for slot in slots:
            fields = _ROLE_CONTACT_FIELDS.get(slot)
            if not fields:
                continue
            name_field, email_field, _phone_field = fields
            name = school.get(name_field)
            if name:
                contacts.append({"key": slot, "name": name, "email": school.get(email_field) or None})
    if MEETING_COORDINATOR_PARTICIPANT in roles:
        contacts += _coordinator_participants(school, service_type, stage_scope)
    return _dedupe_contacts(contacts)


def _extra_contact(school: dict, key: str) -> dict | None:
    """The card's extra contact of a participant key 'extra_<i>'."""
    try:
        idx = int(key.split("_", 1)[1])
    except (IndexError, ValueError):
        return None
    extras = school.get("extra_contacts") or []
    return extras[idx] if 0 <= idx < len(extras) else None


def _effective_participant_roles(cond: dict, school: dict, card_participants: dict | None) -> tuple[list[str], dict]:
    """Who a meeting condition invites from THIS school — the one rule for the send, the pre-check
    and the round preview. participant_source "card" ("לפי המשתתפים הקבועים בכרטיס בית הספר"):
    the card's fixed participants of the meeting's type (meeting_participants, inherited from an
    earlier year when this one has none), extra contacts as 'extra_<i>'; with nothing set for the
    type — or nothing of it still on the card — the condition's participant_roles ("עדיפות 2").
    Any other source (incl. every condition saved before this existed): participant_roles, as is.
    Returns (roles, info) — info = {source: roles|card|fallback, missing: [names of extra
    contacts that left the card]}."""
    fallback = list(cond.get("participant_roles") or [])
    if cond.get("participant_source") != "card":
        return fallback, {"source": "roles", "missing": []}
    items = meeting_participants.roles_for(card_participants, cond.get("meeting_service_type"))
    roles, missing = [], []
    for item in items or []:
        if isinstance(item, str):
            roles.append(item)
        else:
            idx = meeting_participants.resolve_extra(school, item)
            if idx is None:
                missing.append(item.get("name"))
            elif f"extra_{idx}" not in roles:
                roles.append(f"extra_{idx}")
    if not roles:
        return fallback, {"source": "fallback", "missing": missing}
    return roles, {"source": "card", "missing": missing}


def _require_manager(user: dict):
    if user["role"] not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")


def _require_tasks_view(user: dict) -> None:
    """ניהול → משימות (school tasks, rounds, advisors' tasks): owner/manager, or an advisor granted
    the tab in "הרשאות ניהול" (admin_access)."""
    admin_access.require_admin_access(get_admin_client(), user, "admin_tab_tasks")


def _require_tasks_manage(user: dict) -> None:
    """Creating / sending / editing / deleting there: also "יצירה ושליחה של משימות וסבבים"."""
    admin_access.require_admin_access(get_admin_client(), user, "admin_tasks_manage")


def _resolve_recipient(school: dict, recipient_role: str) -> dict:
    """Resolves a recipient_role ('meeting_coordinator'|'principal'|'secretary'|
    'finance_contact'|'extra:<index>') against a school row into {name, email, phone} —
    mirrors schools_router._resolve_meeting_coordinator's reference-resolution convention.
    'meeting_coordinator' is a level of indirection: it follows school['meeting_coordinator']
    (itself one of the other role refs, as configured in "פרטי בית הספר") rather than naming
    a fixed field — same value schools_router surfaces as meeting_coordinator_contact."""
    if recipient_role == "meeting_coordinator":
        # General-purpose single-recipient fallback (no specific meeting/slot context available
        # here — used for non-meeting tasks and as the pre-creation "is ANY coordinator
        # configured at all" check). Prefers the new per-slot map (any populated slot) over the
        # deprecated single `meeting_coordinator` field. _queue_messages_for_schools' meeting-task
        # path resolves per-range slots precisely instead of using this fallback — see
        # _group_ranges_by_coordinator.
        coordinators = school.get("meeting_coordinators") or {}
        ref = next((v for v in coordinators.values() if v), None) or school.get("meeting_coordinator")
        return _resolve_recipient(school, ref) if ref else {"name": None, "email": None, "phone": None}
    if recipient_role in _ROLE_CONTACT_FIELDS:
        name_f, email_f, phone_f = _ROLE_CONTACT_FIELDS[recipient_role]
        return {"name": school.get(name_f), "email": school.get(email_f), "phone": school.get(phone_f)}
    if recipient_role and recipient_role.startswith("extra:"):
        try:
            idx = int(recipient_role.split(":", 1)[1])
        except ValueError:
            return {"name": None, "email": None, "phone": None}
        extra = (school.get("extra_contacts") or [])
        if 0 <= idx < len(extra):
            c = extra[idx]
            return {"name": c.get("name"), "email": c.get("email"), "phone": c.get("phone")}
    return {"name": None, "email": None, "phone": None}


def _channel_missing_contact(channel: str, recipient: dict) -> bool:
    if channel == "whatsapp_twilio":
        return not recipient.get("phone")
    return not recipient.get("email")


# Round-2 redesign: cascading fallback order used by the pre-creation contact-resolution flow
# (TaskContactResolutionModal) when the primary/chosen recipient_role has no contact info for
# a given school — matches the priority the product owner specified.
MEETING_TASK_ROLE_PRIORITY = ["meeting_coordinator", "secretary", "principal", "finance_contact"]
GENERAL_TASK_ROLE_PRIORITY = ["principal", "secretary", "finance_contact"]


def _resolve_recipient_with_cascade(
    school: dict, primary_role: str, is_meeting_task: bool, channel: str, alternate_role: str | None = None,
) -> dict:
    """Tries alternate_role (if given) or primary_role first, then cascades through the fixed
    priority order above until a contact with the field the channel needs (email/phone) is
    found. Returns {"recipient": {name,email,phone}, "resolved_via": role|None} — resolved_via
    is None only if no contact was found anywhere in the cascade (the "zero contacts" case
    that routes to the Excel export/import flow)."""
    priority = MEETING_TASK_ROLE_PRIORITY if is_meeting_task else GENERAL_TASK_ROLE_PRIORITY
    candidates = [alternate_role or primary_role]
    for role in priority:
        if role not in candidates:
            candidates.append(role)
    tried = set()
    for role in candidates:
        if not role or role in tried:
            continue
        tried.add(role)
        recipient = _resolve_recipient(school, role)
        if not _channel_missing_contact(channel, recipient):
            return {"recipient": recipient, "resolved_via": role}
    return {"recipient": {"name": None, "email": None, "phone": None}, "resolved_via": None}


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(status_code=422, detail="פורמט תאריך/שעה לא תקין")


class ConditionsIn(BaseModel):
    groups: list[dict] = []


class AttachmentKeyIn(BaseModel):
    key: str
    filename: str | None = None


class MessageConfigIn(BaseModel):
    recipient_role: str
    channel: str  # 'email_resend' | 'email_outlook' | 'whatsapp_twilio'
    subject: str | None = None
    body_template: str = ""
    # Formatted version of body_template (RichNoteEditor / TipTap HTML, placeholders kept as
    # literal {key} text). Optional: without it email sends use body_template as before.
    body_html: str | None = None
    attachment_keys: list[AttachmentKeyIn] = []

    @field_validator("body_html")
    @classmethod
    def _clean_body_html(cls, v):
        return rich_html.sanitize_rich_html(v, too_long_detail="תוכן ההודעה ארוך מדי")


class TaskCreateIn(BaseModel):
    name: str
    criteria: ConditionsIn
    message_config: MessageConfigIn
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    scheduled_for: str | None = None  # ISO datetime; if set (and in the future), the school
    # list is left empty and evaluated later by process-scheduled-tasks instead of now — lets
    # a manager set up a task ("קביעת פגישות רבעון 3") ahead of time, matched against whichever
    # schools meet the criteria on that future date rather than today's.
    manual_school_ids: list[str] | None = None  # bypasses criteria matching — the meeting-task
    # wizard fast-path's "pick schools manually" mode (round-2 redesign).
    success_criteria: ConditionsIn | None = None  # None = auto-derive from `criteria` when
    # track_success is on (task_logic.invert_criteria); explicit = evaluated directly instead.
    track_success: bool = True  # False = "just track sends" — no success/progress concept.
    is_meeting_task: bool = False  # cosmetic only (which wizard path created this task) — no
    # backend logic branches on it; behavior is driven purely by the fields above.
    confirm_outlook_limit: bool = False  # set after the manager confirms past the warning below
    excluded_school_ids: list[str] | None = None  # round-5 TaskMeetingResolutionModal's
    # per-row "הסרה מהמשימה" — subtracted from matched_school_ids right after matching,
    # regardless of whether the audience came from criteria or manual_school_ids.
    # The manager's own removals ("הסר מהמשימה" in the wizard / the pre-check's) — a subset of
    # excluded_school_ids stored on the task (org_tasks.excluded_school_ids), so a scheduled task
    # still leaves them out when it activates. The rest of excluded_school_ids (e.g. a round's
    # already-booked schools) is a snapshot of the moment and is re-evaluated at activation.
    removed_school_ids: list[str] | None = None
    meeting_overrides: dict | None = None  # round-6 "קבע אחר לפגישה זו בלבד" —
    # {school_id: {meeting_service_type: {"advisor_ids":[...], "duration_minutes": int}}},
    # consulted by _build_meeting_ranges ahead of the school's own card defaults but
    # never written back to the school itself (see _build_meeting_ranges's docstring).
    round_id: str | None = None  # "סבב פגישות" this task belongs to (meeting_rounds.py); its
    # audience is always narrowed to the round's schools.
    include_open_requests: bool = False  # round only: also send to schools that already hold a
    # live request from another task of the round (by default they're left out).
    advisor_exclusions: dict | None = None  # "יועצים שקובעים לעצמם" — {advisor_id: ["all"] |
    # [part, ...]}; stamped on every meeting condition (task_logic.apply_advisor_exclusions).
    client_request_id: uuid.UUID | None = None  # one per wizard opening — a repeated create
    # (e.g. clicked again after a timeout) returns the task already created instead of a second one.


def _org_default_exclusions(org_id: str) -> dict:
    rows = get_admin_client().table("organizations").select("advisor_exclusions").eq("id", org_id).execute().data or []
    return (rows[0].get("advisor_exclusions") if rows else None) or {}


def _org_advisor_exclusions(org_id: str, raw: dict | None) -> dict:
    """raw cleaned (task_logic.clean_advisor_exclusions), advisors limited to this org's users,
    so a stored exclusion never refers to another org's advisor. None (a caller that doesn't send
    the field, e.g. a tab opened before it existed) = the org's default list; {} = none."""
    if raw is None:
        raw = _org_default_exclusions(org_id)
    if not raw:
        return {}
    ids = [aid for aid in raw if isinstance(aid, str)]
    if not ids:
        return {}
    db = get_admin_client()
    rows = db.table("profiles").select("id").eq("org_id", org_id).in_("id", ids).execute().data or []
    return task_logic.clean_advisor_exclusions(raw, {r["id"] for r in rows})


def _self_scheduled_school_ids(db, task: dict, school_ids: list[str]) -> set[str]:
    """Schools whose every meeting in this task is booked by its advisors themselves — they
    leave the task's audience (no request, not counted in its progress)."""
    all_conditions = _meeting_conditions_from_success_criteria(task)
    if not school_ids or not any(c.get("advisor_exclusions") or c.get("school_part_exclusions") for c in all_conditions):
        return set()
    advisor_map: dict[str, dict[str, list[str]]] = {}
    for service_type, table_name in _TYPED_ADVISOR_TABLES.items():
        for r in db.table(table_name).select("school_id, advisor_id").in_("school_id", school_ids).execute().data or []:
            advisor_map.setdefault(r["school_id"], {}).setdefault(service_type, []).append(r["advisor_id"])
    service_types = {}
    separate_ids: set[str] = set()
    if any(c.get("meeting_service_type") == task_logic.BY_SERVICE for c in all_conditions):
        year = task.get("academic_year") or DEFAULT_ACADEMIC_YEAR
        service_types = {sid: f.get("service_type") for sid, f in resolve_inherited_year_admin(
            db, school_ids, year).items()}
        separate_ids = _separate_meeting_school_ids(db, school_ids, year)
    return {sid for sid in school_ids
            if _is_self_scheduled(all_conditions, _school_meeting_conditions(
                all_conditions, advisor_map.get(sid, {}), service_types.get(sid), sid, sid in separate_ids))}


def _round_member_ids(db, org_id: str, round_id: str | None, include_open_requests: bool = True) -> set[str] | None:
    """The schools a task of this round may reach (None = not in a round): the round's schools,
    minus — unless include_open_requests — those already holding a live request from another of
    its tasks, so any filter the task uses never sends a school a second request. 404 for a round
    of another org, so a task can never be attached to it."""
    if not round_id:
        return None
    rows = db.table("meeting_rounds").select("school_ids, excluded_school_ids").eq("id", round_id).eq("org_id", org_id).execute().data
    if not rows:
        raise HTTPException(status_code=404, detail="הסבב לא נמצא")
    members = set(meeting_rounds.round_school_ids(rows[0]))
    if not include_open_requests:
        members -= meeting_rounds.open_request_school_ids(db, round_id)
    return members


class TaskPatchIn(BaseModel):
    name: str | None = None
    status: str | None = None
    message_config: MessageConfigIn | None = None


class PreviewIn(BaseModel):
    criteria: ConditionsIn
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    manual_school_ids: list[str] | None = None


class SendIn(BaseModel):
    only_school_ids: list[str] | None = None  # None = send to everyone not-yet-done
    scheduled_at: str | None = None  # ISO datetime; if set (and in the future), messages are
    # queued now but held until process-message-queue's scheduled_at filter releases them.
    confirm_outlook_limit: bool = False  # set after the manager confirms past the warning below
    # A round task's school with an advisor short of time (round_capacity_daily): "wait" = nothing
    # goes to it yet; "send_rest" = its other requests go now.
    capacity_mode: Literal["wait", "send_rest"] = "wait"


# Real documented Microsoft Graph/Exchange Online limits: 30 messages/minute (fixed, not
# adjustable) and 10,000 recipients/day (cumulative). This constant is a per-task *warning*
# threshold, not the hard Graph limit itself — deliberately set well below 10,000 so a manager
# is warned before a single task's bulk-send would meaningfully eat into the daily cap shared
# by every other Outlook send in the org that day. Configurable since org size varies.
OUTLOOK_SEND_WARN_THRESHOLD = int(os.getenv("OUTLOOK_SEND_WARN_THRESHOLD", "300"))

# Round 12 — real enforcement of Microsoft's actual cumulative daily cap (10,000 recipients/day,
# shared by every Outlook send in the org that day), not just the per-task warning above.
# Deliberately set below the real 10,000 so this stops sends before Microsoft itself would.
OUTLOOK_DAILY_SEND_CAP = int(os.getenv("OUTLOOK_DAILY_SEND_CAP", "9500"))

# Real enforcement of Microsoft's actual per-minute Graph sendMail cap (30/minute, fixed) —
# process_message_queue's BATCH_SIZE/cron-cadence combo only gave incidental protection (no
# guaranteed spacing between individual sends within one drained batch). 2.2s gives ~27/min
# actual throughput, a real safety margin under 30, not sitting exactly on the limit.
OUTLOOK_SEND_MIN_INTERVAL_SECONDS = float(os.getenv("OUTLOOK_SEND_MIN_INTERVAL_SECONDS", "2.2"))


def _outlook_daily_count_ok_and_increment(org_id: str) -> bool:
    """Checked/incremented against org_outlook_send_counts (org_id, send_date) right before every
    real email_outlook send — this is live DB state, not in-memory (Architecture Invariant #1),
    so it stays correct across the cron-drained queue and the immediate-send path alike."""
    today = date.today().isoformat()
    for attempt in range(2):
        try:
            db2 = get_admin_client()
            rows = (
                db2.table("org_outlook_send_counts").select("count")
                .eq("org_id", org_id).eq("send_date", today).execute().data or []
            )
            current = rows[0]["count"] if rows else 0
            if current >= OUTLOOK_DAILY_SEND_CAP:
                return False
            db2.table("org_outlook_send_counts").upsert(
                {"org_id": org_id, "send_date": today, "count": current + 1},
                on_conflict="org_id,send_date",
            ).execute()
            return True
        except Exception as exc:
            if attempt == 0:
                logger.warning("_outlook_daily_count_ok_and_increment attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("_outlook_daily_count_ok_and_increment failed after 2 attempts: %s", exc, exc_info=True)
                return True  # fail-open: never block a real send over a transient DB hiccup


@router.get("/field-options")
def get_field_options(user: Annotated[dict, Depends(get_current_user)]):
    # No manager gate — this is a static label/options catalog (field names, goal
    # planning/reporting percentages, control-letter status labels, etc.), not per-school data.
    # An advisor viewing their own field-kind person-task in אזור אישי needs this catalog too
    # (to render the "מדד הצלחה" column's title/options), so gating it manager-only left every
    # advisor's fetch silently 403ing (swallowed by the frontend's .catch), which meant they
    # never got real labels — just raw goal_key/field-key fallback text.
    return {
        **task_logic.field_options(user["org_id"]),
        "meeting_types": task_logic.MEETING_SERVICE_TYPE_OPTIONS,
    }


class TemplateIn(BaseModel):
    name: str
    subject: str | None = None
    body_template: str = ""
    body_html: str | None = None

    @field_validator("body_html")
    @classmethod
    def _clean_body_html(cls, v):
        return rich_html.sanitize_rich_html(v, too_long_detail="תוכן ההודעה ארוך מדי")


@router.get("/templates")
def list_templates(user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_view(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            return (
                db.table("org_task_message_templates")
                .select("*")
                .eq("org_id", user["org_id"])
                .order("created_at", desc=True)
                .execute()
                .data or []
            )
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_templates attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_templates failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.post("/templates")
def create_template(body: TemplateIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            row = (
                db.table("org_task_message_templates")
                .insert({
                    "org_id": user["org_id"],
                    "created_by": user["id"],
                    "name": body.name,
                    "subject": body.subject,
                    "body_template": body.body_template,
                    "body_html": body.body_html,
                })
                .execute()
            )
            return row.data[0]
        except Exception as exc:
            if attempt == 0:
                logger.warning("create_template attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("create_template failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.delete("/templates/{template_id}")
def delete_template(template_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("org_task_message_templates").delete().eq("id", template_id).eq("org_id", user["org_id"]).execute()
            return {"ok": True}
        except Exception as exc:
            if attempt == 0:
                logger.warning("delete_template attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("delete_template failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


class AudienceIn(BaseModel):
    name: str
    criteria: ConditionsIn
    academic_year: str | None = None


@router.get("/audiences")
def list_audiences(user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_view(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            return (
                db.table("org_task_audiences")
                .select("*")
                .eq("org_id", user["org_id"])
                .order("created_at", desc=True)
                .execute()
                .data or []
            )
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_audiences attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("list_audiences failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.post("/audiences")
def create_audience(body: AudienceIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            row = (
                db.table("org_task_audiences")
                .insert({
                    "org_id": user["org_id"],
                    "created_by": user["id"],
                    "name": body.name,
                    "criteria": body.criteria.model_dump(),
                    "academic_year": body.academic_year,
                })
                .execute()
            )
            return row.data[0]
        except Exception as exc:
            if attempt == 0:
                logger.warning("create_audience attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("create_audience failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.patch("/audiences/{audience_id}")
def update_audience(audience_id: str, body: AudienceIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            row = (
                db.table("org_task_audiences")
                .update({"name": body.name, "criteria": body.criteria.model_dump()})
                .eq("id", audience_id)
                .eq("org_id", user["org_id"])
                .execute()
            )
            if not row.data:
                raise HTTPException(status_code=404, detail="קהל לא נמצא")
            return row.data[0]
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("update_audience attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("update_audience failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.delete("/audiences/{audience_id}")
def delete_audience(audience_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("org_task_audiences").delete().eq("id", audience_id).eq("org_id", user["org_id"]).execute()
            return {"ok": True}
        except Exception as exc:
            if attempt == 0:
                logger.warning("delete_audience attempt 1 failed: %s — resetting client and retrying", exc)
                reset_admin_client()
                time.sleep(0.3)
            else:
                logger.error("delete_audience failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.get("/channel-availability")
def get_channel_availability(user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_view(user)
    outlook = get_org_mailbox_capability(user["org_id"])
    twilio = whatsapp_twilio.get_org_twilio_connection(user["org_id"])
    return {"email_outlook": outlook["connected"], "whatsapp_twilio": twilio["connected"]}


class AdvisorExclusionsIn(BaseModel):
    advisor_exclusions: dict = {}


@router.get("/advisor-exclusions-default")
def get_advisor_exclusions_default(user: Annotated[dict, Depends(get_current_user)]):
    """The org's standing "יועצים שקובעים לעצמם" list — what every new round and meeting task
    starts with (each may change it for itself)."""
    _require_tasks_view(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = db.table("organizations").select("advisor_exclusions").eq("id", user["org_id"]).execute().data or []
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_advisor_exclusions_default attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_advisor_exclusions_default failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    return {"advisor_exclusions": (rows[0].get("advisor_exclusions") if rows else None) or {}}


@router.put("/advisor-exclusions-default")
def put_advisor_exclusions_default(body: AdvisorExclusionsIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    cleaned = _org_advisor_exclusions(user["org_id"], body.advisor_exclusions)
    get_admin_client().table("organizations").update({"advisor_exclusions": cleaned}).eq("id", user["org_id"]).execute()
    return {"advisor_exclusions": cleaned}


class TwilioSettingsIn(BaseModel):
    account_sid: str | None = None
    auth_token: str | None = None
    from_number: str | None = None


@router.get("/twilio-settings")
def get_twilio_settings(user: Annotated[dict, Depends(get_current_user)]):
    _require_manager(user)
    db = get_admin_client()
    rows = db.table("twilio_connections").select("*").eq("org_id", user["org_id"]).execute().data or []
    row = rows[0] if rows else {}
    return {
        "status": row.get("status", "disconnected"),
        "has_credentials": bool(row.get("account_sid") and row.get("auth_token")),
        "from_number": row.get("from_number"),
    }


@router.put("/twilio-settings")
def put_twilio_settings(body: TwilioSettingsIn, user: Annotated[dict, Depends(get_current_user)]):
    """Infra-only (see plan): stores credentials but never flips status to 'connected' —
    whatsapp_twilio.send_whatsapp_message always raises until real API wiring is built."""
    _require_manager(user)
    db = get_admin_client()
    db.table("twilio_connections").upsert({
        "org_id": user["org_id"],
        "account_sid": body.account_sid,
        "auth_token": body.auth_token,
        "from_number": body.from_number,
        "status": "disconnected",
    }, on_conflict="org_id").execute()
    return {"ok": True}


@router.post("/preview")
def preview_task(body: PreviewIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    matched = task_logic.find_matching_schools(
        user["org_id"], body.criteria.model_dump(), body.academic_year, manual_school_ids=body.manual_school_ids,
    )
    # For the "התאמה אישית" modal's one-principal tag. Queried here, not added to
    # _fetch_schools_and_meetings: compute_task_progress's split check reads this field from that
    # select, and today's two-row display of one-principal schools relies on it being absent.
    six_year_ids = [m["school_id"] for m in matched if m.get("stage") == "sheshshnati"]
    if six_year_ids:
        try:
            db = get_admin_client()
            rows = db.table("schools").select("id, principal_same_person").in_("id", six_year_ids).execute().data or []
            same_person = {r["id"]: bool(r.get("principal_same_person")) for r in rows}
            for m in matched:
                if m["school_id"] in same_person:
                    m["principal_same_person"] = same_person[m["school_id"]]
        except Exception as exc:
            logger.warning("preview_task principal_same_person enrichment failed (non-fatal): %s", exc)
    return {"count": len(matched), "schools": matched}


class DeriveSuccessIn(BaseModel):
    criteria: ConditionsIn


@router.post("/derive-success-criteria")
def derive_success_criteria(body: DeriveSuccessIn, user: Annotated[dict, Depends(get_current_user)]):
    """Powers the wizard's "מה נחשב הצלחה?" step, option (a) — auto-derive. `invertible=False`
    means the criteria isn't cleanly invertible (multi-group, or a `contains` op present) and
    the wizard must disable that option, forcing (b) custom or (c) track_success=False."""
    _require_tasks_manage(user)
    inverted = task_logic.invert_criteria(body.criteria.model_dump())
    return {"success_criteria": inverted, "invertible": inverted is not None}


class ContactsCheckIn(BaseModel):
    criteria: ConditionsIn | None = None
    manual_school_ids: list[str] | None = None
    recipient_role: str
    channel: str
    is_meeting_task: bool = False
    alternate_role: str | None = None
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    # The message has {booking_link}: also check whose calendar each school's link is built on.
    needs_booking_link: bool = False
    meeting_overrides: dict | None = None


def _plain_link_service_type(criteria: dict | None, card_service_type: str | None) -> str | None:
    """The meeting type a general task's plain {booking_link} is for: its "אין פגישה" filter's type,
    else the school's card service type (None = no type → no accompanying advisor to build it on)."""
    t = (_first_meeting_condition(criteria or {}) or {}).get("meeting_service_type")
    if t in _MEETING_TYPE_LABELS:
        return t
    return card_service_type if card_service_type in _MEETING_TYPE_LABELS else None


def _plain_link_advisors(by_type: dict, service_type: str | None, choices: dict | None) -> tuple[list[str], list[dict]]:
    """(advisor ids, open questions) of a general task's plain {booking_link} — the card's accompanying
    advisors of the type, narrowed by the manager's choice (same rule as meeting tasks)."""
    if not service_type:
        return [], []
    return _chosen_default_advisors(by_type, service_type, None, None, choices)


def _access_advisor_map(db, school_ids: list[str]) -> dict[str, list[str]]:
    """{school_id: [advisor ids with access (advisor_schools)]} — a plain link's fallback for a school
    with no accompanying advisor on its card (e.g. a prospect with no service type)."""
    out: dict[str, list[str]] = {}
    for r in db.table("advisor_schools").select("school_id, advisor_id").in_("school_id", school_ids).execute().data or [] if school_ids else []:
        out.setdefault(r["school_id"], []).append(r["advisor_id"])
    return out


def _plain_link_fallback(card_ids: list[str], access_ids: list[str] | None) -> list[str]:
    """The card's advisors; with none, the single advisor with access (as plain links always did) —
    never a guess between several of them (the school then gets no_card_advisor)."""
    if card_ids:
        return card_ids
    return list(access_ids) if access_ids and len(access_ids) == 1 else []


def _typed_advisor_map(db, school_ids: list[str]) -> dict[str, dict[str, list[str]]]:
    """{school_id: {gefen/current/district/takuma: [advisor ids]}} — one query per typed table."""
    out: dict[str, dict[str, list[str]]] = {}
    for t, table_name in _TYPED_ADVISOR_TABLES.items() if school_ids else ():
        for r in db.table(table_name).select("school_id, advisor_id").in_("school_id", school_ids).execute().data or []:
            out.setdefault(r["school_id"], {}).setdefault(t, []).append(r["advisor_id"])
    for by_type in out.values():
        by_type["takuma"] = by_type.get("gefen", [])
    return out


def _attach_advisor_names(db, questions: list[dict]) -> None:
    """Adds advisors [{id, name}] to each advisor-choice question (non-fatal)."""
    ids = {aid for q in questions for aid in q["advisor_ids"]}
    names: dict[str, str] = {}
    if ids:
        try:
            names = {p["id"]: p.get("full_name") or p.get("email") or ""
                     for p in db.table("profiles").select("id, full_name, email").in_("id", list(ids)).execute().data or []}
        except Exception as exc:
            logger.warning("_attach_advisor_names failed (non-fatal): %s", exc)
    for q in questions:
        q["advisors"] = [{"id": aid, "name": names.get(aid) or ""} for aid in q["advisor_ids"]]


def _missing_contact_detail(school: dict) -> dict:
    """Shared by /contacts/check and /meetings/check's coordinator problem — surfaces a
    school's existing contact rows (even partially-filled ones, e.g. a name with no email) so
    a resolution modal can offer to complete/pick one instead of jumping straight to "add a
    brand-new contact" — most "missing" schools already have a name on file, just not the
    field the chosen channel needs."""
    return {
        "contacts": [
            {"role": role, "role_label": _PARTICIPANT_ROLE_LABELS[role],
             "name": school.get(name_f), "email": school.get(email_f), "phone": school.get(phone_f)}
            for role, (name_f, email_f, phone_f) in _ROLE_CONTACT_FIELDS.items()
        ],
        "meeting_coordinator": school.get("meeting_coordinator"),
    }


def _check_contact_problems(
    org_id: str, criteria: dict, manual_school_ids: list[str] | None, recipient_role: str,
    channel: str, is_meeting_task: bool, alternate_role: str | None, academic_year: str,
    excluded_school_ids: list[str] | None = None,
    needs_booking_link: bool = False, meeting_overrides: dict | None = None,
) -> dict:
    """Extracted from the /contacts/check endpoint handler so it can be reused for a scheduled
    general (non-meeting) task's re-validation right before activation (see
    _try_activate_scheduled_task) — same reasoning as _check_meeting_problems for the meeting
    track. Resolves each matched school's recipient through the role-priority cascade and
    reports who has a usable contact and who doesn't.
    needs_booking_link (the message has {booking_link}, general tasks only): also reports, per
    school, the link's accompanying advisors (_plain_link_advisors) — advisor_choice (2+ of the
    type, answered or not; blocking while unanswered) and no_card_advisor (none on the card, not
    "טרם הוגדר" — blocking). advisor_problem_count counts schools with a blocking one."""
    matched = task_logic.find_matching_schools(org_id, criteria, academic_year, manual_school_ids=manual_school_ids)
    if excluded_school_ids:
        matched = [m for m in matched if m["school_id"] not in set(excluded_school_ids)]
    school_ids = [m["school_id"] for m in matched]
    db = get_admin_client()
    schools = db.table("schools").select("*").in_("id", school_ids).execute().data or [] if school_ids else []
    schools_by_id = {s["id"]: s for s in schools}

    # Needed only so TaskContactResolutionModal's "fix it here" save can write the picked role
    # into EVERY slot currently applicable to the school (see meeting_coordinators below) — this
    # endpoint has no per-meeting-requirement context (unlike _check_meeting_problems), so
    # "which slot" isn't answerable here; setting all of them keeps the fix consistent with how
    # _resolve_recipient's meeting_coordinator fallback reads "any populated slot".
    service_type_by_school = {}
    plain_link = needs_booking_link and not is_meeting_task
    if (recipient_role == "meeting_coordinator" or plain_link) and school_ids:
        try:
            service_type_by_school = {
                sid: fields.get("service_type")
                for sid, fields in resolve_inherited_year_admin(db, school_ids, academic_year).items()
            }
        except Exception as exc:
            logger.warning("_check_contact_problems: service_type lookup failed (non-fatal): %s", exc)
    advisor_map = _typed_advisor_map(db, school_ids) if plain_link else {}
    access_map = _access_advisor_map(db, school_ids) if plain_link else {}
    filter_choices = task_logic.filter_advisor_choices(criteria) if plain_link and manual_school_ids is None else {}

    resolved_by_school = {}
    entries_by_school = {}
    for m in matched:
        school = schools_by_id.get(m["school_id"])
        if not school:
            continue
        res = _resolve_recipient_with_cascade(school, recipient_role, is_meeting_task, channel, alternate_role)
        entry = {
            "school_id": m["school_id"], "school_name": m["school_name"],
            "symbol": m.get("symbol"), "authority": m.get("authority"),
            "resolved_via": res["resolved_via"], "has_contact": res["resolved_via"] is not None,
            "opted_out": None,
        }
        if not entry["has_contact"]:
            entry.update(_missing_contact_detail(school))
        if recipient_role == "meeting_coordinator":
            entry["stage"] = school.get("stage")
            entry["service_type"] = service_type_by_school.get(m["school_id"])
            entry["meeting_coordinators"] = school.get("meeting_coordinators") or {}
        if plain_link:
            sid = m["school_id"]
            by_type = advisor_map.get(sid, {})
            link_type = _plain_link_service_type(criteria, service_type_by_school.get(sid))
            task_choices = ((meeting_overrides or {}).get(sid) or {}).get("advisor_choices") or {}
            choices = _effective_advisor_choices(sid, meeting_overrides, None, filter_choices)
            ids, _ = _plain_link_advisors(by_type, link_type, choices)
            ids = _plain_link_fallback(ids, access_map.get(sid))
            pending =advisor_pending.pending_types(school.get("advisor_pending_types"), by_type)
            questions = []
            for part, part_ids in _advisor_choice_parts(by_type, link_type) if link_type else ():
                if len(part_ids) < 2:
                    continue
                chosen = [a for a in choices.get(part) or [] if a in part_ids]
                questions.append({
                    "key": part, "part": part, "part_label": ADVISOR_CHOICE_PART_LABELS[part], "stage_scope": None,
                    "advisor_ids": part_ids, "chosen": chosen or None,
                    "from_filter": bool(chosen) and part not in task_choices,
                })
            entry["advisor_choice"] = questions or None
            # "טרם הוגדר" is skipped at send with its own reason — not reported as missing here.
            entry["no_card_advisor"] = not ids and not pending
        resolved_by_school[m["school_id"]] = res["recipient"].get("email")
        entries_by_school[m["school_id"]] = entry

    # Purely informational, never affects has_contact/missing_count — an opted-out school still
    # "has a contact", it's just currently suppressed from receiving messages (see task_logic.
    # opted_out_recipients). TaskContactResolutionModal is confirmed non-blocking regardless.
    try:
        opted_out_map = task_logic.opted_out_recipients(db, academic_year, resolved_by_school)
    except Exception as exc:
        logger.warning("_check_contact_problems: opt-out lookup failed (non-fatal): %s", exc)
        opted_out_map = {}
    for school_id, email in opted_out_map.items():
        entries_by_school[school_id]["opted_out"] = {"email": email}

    results = list(entries_by_school.values())
    if plain_link:
        _attach_advisor_names(db, [q for r in results for q in r.get("advisor_choice") or []])
    return {"schools": results, "missing_count": sum(1 for r in results if not r["has_contact"]),
            "advisor_problem_count": sum(1 for r in results if _has_plain_link_advisor_problem(r))}


def _has_plain_link_advisor_problem(entry: dict) -> bool:
    return bool(entry.get("no_card_advisor")) or any(not q.get("chosen") for q in entry.get("advisor_choice") or [])


@router.post("/contacts/check")
def check_contacts(body: ContactsCheckIn, user: Annotated[dict, Depends(get_current_user)]):
    """Pre-creation contact-resolution check (TaskContactResolutionModal) — for the task's
    audience (by criteria or manual_school_ids), resolves each school's recipient through the
    role-priority cascade and reports who has a usable contact and who doesn't. Round 6: for
    meeting-scheduling tasks specifically, this coordinator check has been folded into the
    unified POST /tasks/meetings/check + TaskMeetingResolutionModal instead — this endpoint
    (and TaskContactResolutionModal) now only runs for general/non-meeting tasks."""
    _require_tasks_manage(user)
    criteria = body.criteria.model_dump() if body.criteria else {}
    return _check_contact_problems(
        user["org_id"], criteria, body.manual_school_ids, body.recipient_role,
        body.channel, body.is_meeting_task, body.alternate_role, body.academic_year,
        needs_booking_link=body.needs_booking_link,
        meeting_overrides=_clean_override_advisor_choices(get_admin_client(), user["org_id"], body.meeting_overrides),
    )


_CONTACT_EXPORT_COLUMNS = [
    ("שם מנהל/ת", "principal_name"), ("טלפון מנהל/ת", "principal_phone"), ("מייל מנהל/ת", "principal_email"),
    ("שם מנהלנ/ית", "secretary_name"), ("טלפון מנהלנ/ית", "secretary_phone"), ("מייל מנהלנ/ית", "secretary_email"),
    ("שם אחראי/ת כספים", "finance_contact_name"), ("טלפון אחראי/ת כספים", "finance_contact_phone"), ("מייל אחראי/ת כספים", "finance_contact_email"),
]


class ExportMissingContactsIn(BaseModel):
    school_ids: list[str]


@router.post("/contacts/export-missing")
def export_missing_contacts(body: ExportMissingContactsIn, user: Annotated[dict, Depends(get_current_user)]):
    """Generates a ready-to-fill Excel for schools with zero usable contact info at all (the
    tail end of the contact-resolution cascade) — filled columns get written back to `schools`
    via POST /tasks/contacts/import. `meeting_coordinator` is intentionally not a column here:
    it's an indirection pointing at one of the three roles below, configured separately in
    "פרטי בית הספר" — filling in any one of the three roles gives the cascade something to
    resolve to regardless of that pointer."""
    _require_tasks_manage(user)
    db = get_admin_client()
    schools = db.table("schools").select("*").in_("id", body.school_ids).eq("org_id", user["org_id"]).execute().data or []

    wb = Workbook()
    ws = wb.active
    ws.title = "בתי ספר חסרי פרטי קשר"
    ws.sheet_view.rightToLeft = True
    ws.append(["שם מוסד", "סמל מוסד", "בעלות"] + [label for label, _ in _CONTACT_EXPORT_COLUMNS])
    for s in schools:
        ws.append([s.get("name"), s.get("symbol"), s.get("authority")] + [s.get(field) for _, field in _CONTACT_EXPORT_COLUMNS])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = "בתי_ספר_חסרי_פרטי_קשר.xlsx"
    encoded_name = urllib.parse.quote(filename)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=\"missing-contacts.xlsx\"; filename*=UTF-8''{encoded_name}"},
    )


def _resync_calls_if_phones_changed(background_tasks: BackgroundTasks, org_id: str, before: dict, patch: dict) -> None:
    """A contact phone saved here may belong to calls on the school's past meetings too
    (same as saving it on the school card)."""
    phones = _schools_router._school_phone_suffixes
    if phones(before) != phones({**before, **patch}):
        background_tasks.add_task(_schools_router._resync_school_meetings_after_contact_change, org_id, before["id"])


@router.post("/contacts/import")
async def import_missing_contacts(user: Annotated[dict, Depends(get_current_user)], background_tasks: BackgroundTasks,
                                  file: UploadFile = File(...)):
    """Parses the completed export-missing file back and writes the filled contact fields into
    `schools`, matched by סמל מוסד (symbol) — mirrors the header-detection/per-row-error
    convention of schools_router.import_schools, but updates existing schools instead of
    creating new ones."""
    _require_tasks_manage(user)
    if not (file.filename or "").lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, "יש להעלות קובץ Excel בלבד (.xlsx)")

    content = await file.read()
    wb = load_workbook(io.BytesIO(content), data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return {"updated": 0, "errors": ["הקובץ ריק"]}

    first_cell = str(rows[0][0] or "").strip()
    start = 1 if first_cell in ("שם מוסד", "שם בית ספר", "שם", "name", "Name") else 0

    db = get_admin_client()
    updated = 0
    errors = []
    for i, row in enumerate(rows[start:], start=start + 2):
        symbol = str(row[1] or "").strip().split(".")[0] if len(row) > 1 else ""
        if not symbol:
            continue
        school_rows = db.table("schools").select(school_activity.TRACKED_SCHOOL_SELECT).eq("org_id", user["org_id"]).eq("symbol", symbol).execute().data or []
        if not school_rows:
            errors.append(f"שורה {i}: לא נמצא בית ספר עם סמל מוסד '{symbol}'")
            continue
        patch = {}
        for col_idx, (_label, field) in enumerate(_CONTACT_EXPORT_COLUMNS):
            cell_idx = 3 + col_idx
            if len(row) > cell_idx and row[cell_idx]:
                patch[field] = str(row[cell_idx]).strip()
        if patch:
            db.table("schools").update(patch).eq("id", school_rows[0]["id"]).execute()
            school_activity.log_school_activity(
                db, school_id=school_rows[0]["id"], org_id=user["org_id"], actor_id=user["id"],
                source="tasks_contacts_import", action="updated", before=school_rows[0], after=patch,
            )
            _resync_calls_if_phones_changed(background_tasks, user["org_id"], school_rows[0], patch)
            updated += 1
    return {"updated": updated, "errors": errors}


class MeetingRequirementIn(BaseModel):
    meeting_service_type: str
    date_from: str | None = None
    date_to: str | None = None
    advisor_mode: str = "default"
    advisor_ids: list[str] = []
    duration_mode: str = "default"
    duration_minutes: int | None = None
    participant_roles: list[str] = []
    # "roles" (missing = every condition saved before it): participant_roles for every school.
    # "card": each school's fixed participants from its work plan; participant_roles = "עדיפות 2"
    # for schools with none for the type (_effective_participant_roles).
    participant_source: Literal["roles", "card"] | None = "roles"  # None (a stored null) = "roles"
    stage_scope: str | None = None  # round 8: 'tichon' | 'chativa' | 'both' — only meaningful
    # when "principal" is a participant_role and meeting_service_type != "current" (see
    # _principal_slots_for_school); ignored for non-six-year schools either way.
    stage_scope_by_school: dict[str, str] | None = None  # the wizard's "התאמה אישית" — per-school
    # exceptions to stage_scope; read through _req_stage_scope.
    gefen_current_split: str | None = None  # "לפי סוג שירות" only — see task_logic.expand_meeting_condition
    use_field_days: bool = False  # physical meetings offered only on the advisor's field days
    # "יועצים שקובעים לעצמם" — see task_logic.apply_advisor_exclusions. advisor_exclusions is
    # stamped on a task's conditions at creation; the other two are set on a school's expanded copy.
    advisor_exclusions: dict | None = None
    exclude_advisor_ids: list[str] = []
    also_matches_types: list[str] = []
    # Stamped at creation (_prepare_meeting_conditions): the pre-check asks which advisor when a
    # part has several. Tasks created before that keep sending to all of them, never held back.
    ask_advisor_choice: bool = False
    # "פגישה לא נדרשת בסבב" — {school_id: [part, ...]} copied from the task's round
    # (task_logic.apply_part_exclusions); never taken from the request body.
    school_part_exclusions: dict | None = None
    # "הוסף בכל זאת" — {school_id: {part: {advisor_ids, length}}} from the task's round
    # (task_logic.apply_part_additions); never taken from the request body.
    school_part_additions: dict | None = None
    added_by_round: bool = False
    # A round's גפן+שוטף choices (task_logic.expand_meeting_condition) — stamped from the round only.
    gefen_current_same_split: str | None = None
    gefen_current_split_by_school: dict | None = None
    # Stamped at creation (_prepare_meeting_conditions) — see task_logic._matching_meetings.
    count_any_meeting_type: bool = False


def _stamp_gefen_current_choices(cond: dict, requirement: dict | None) -> None:
    """A round's גפן+שוטף choices on one of its tasks' meeting conditions (task_logic.expand_meeting_condition)."""
    req = requirement or {}
    for key in ("gefen_current_same_split", "gefen_current_split_by_school"):
        if req.get(key):
            cond[key] = req[key]
        else:
            cond.pop(key, None)


def _stamp_round_plan(db, org_id: str, round_id: str | None, success_criteria: dict | None) -> None:
    """A task of a round: its meeting conditions carry the round's "פגישה לא נדרשת בסבב" map
    (school_part_exclusions — restamped by rounds_router when it changes). A round "לפי תוכנית":
    they also follow the round's per-school numbers (round_plan — meeting_rounds.with_round_plan /
    plan_request_windows), and "בקש לקבוע פגישה נוספת" is turned off for them: the plan already
    counts what the school has, and that option would count only meetings booked through this task."""
    if not round_id or not success_criteria:
        return
    rows = db.table("meeting_rounds").select("plan_mode, part_exclusions, part_additions, requirement").eq("id", round_id).eq("org_id", org_id).execute().data or []
    if not rows:
        return
    is_plan = rows[0].get("plan_mode") == "plan"
    part_exclusions = rows[0].get("part_exclusions") or None
    part_additions = rows[0].get("part_additions") or None
    for g in success_criteria.get("groups") or []:
        for c in g.get("conditions") or []:
            if c.get("type") != "meeting":
                continue
            if part_exclusions:
                c["school_part_exclusions"] = part_exclusions
            if part_additions:
                c["school_part_additions"] = part_additions
            _stamp_gefen_current_choices(c, rows[0].get("requirement"))
            if is_plan:
                c["round_plan"] = True
                c["require_additional_meeting"] = None


def _require_inside_round(db, org_id: str, round_id: str | None, success_criteria: dict | None, advisor_exclusions: dict | None) -> None:
    """A task never asks beyond its round (dates, meeting type, division, "קובעים לעצמם") — 422
    with what goes beyond it. A closed round takes no new tasks. The round's own division choice per
    school is filled in first, where the task says nothing about it."""
    if not round_id:
        return
    rows = db.table("meeting_rounds").select("*").eq("id", round_id).eq("org_id", org_id).execute().data or []
    if not rows:
        raise HTTPException(status_code=404, detail="הסבב לא נמצא")
    round_conflicts.fit_stage_scopes(rows[0], success_criteria)
    problems = [{"kind": "closed", "message": "הסבב סגור"}] if rows[0].get("status") == "closed" else []
    problems += round_conflicts.task_problems(rows[0], success_criteria, advisor_exclusions)
    if problems:
        raise HTTPException(status_code=422, detail={
            "code": "outside_round", "problems": problems,
            "message": "המשימה חורגת מהגדרות הסבב: " + "; ".join(p["message"] for p in problems),
        })


def _round_part_additions(db, org_id: str, round_id: str | None) -> dict:
    """The round's "הוסף בכל זאת" map, for the wizard's pre-check (like _round_part_exclusions)."""
    if not round_id:
        return {}
    try:
        rows = db.table("meeting_rounds").select("part_additions").eq("id", round_id).eq("org_id", org_id).execute().data or []
    except Exception as exc:
        logger.warning("_round_part_additions failed (non-fatal): %s", exc)
        return {}
    return (rows[0].get("part_additions") if rows else None) or {}


def _round_part_exclusions(db, org_id: str, round_id: str | None) -> dict:
    """The round's "פגישה לא נדרשת בסבב" map, for the wizard's pre-check (a created task's
    conditions carry it stamped)."""
    if not round_id:
        return {}
    try:
        rows = db.table("meeting_rounds").select("part_exclusions").eq("id", round_id).eq("org_id", org_id).execute().data or []
    except Exception as exc:
        logger.warning("_round_part_exclusions failed (non-fatal): %s", exc)
        return {}
    return (rows[0].get("part_exclusions") if rows else None) or {}


def _round_advisor_choices(db, org_id: str, round_id: str | None) -> dict[str, dict]:
    """{school_id: {choice key: [advisor ids]}} remembered by a round for its tasks."""
    if not round_id:
        return {}
    try:
        rows = (
            db.table("meeting_rounds").select("advisor_choices")
            .eq("id", round_id).eq("org_id", org_id).execute().data or []
        )
    except Exception as exc:
        logger.warning("_round_advisor_choices failed (non-fatal): %s", exc)
        return {}
    return dict((rows[0].get("advisor_choices") if rows else None) or {})


def _merge_round_advisor_choices(db, org_id: str, round_id: str | None, by_school: dict) -> None:
    """Remembers a task's advisor choices on its round, so the round's next tasks aren't asked again."""
    by_school = {sid: c for sid, c in (by_school or {}).items() if c}
    if not round_id or not by_school:
        return
    try:
        current = _round_advisor_choices(db, org_id, round_id)
        for sid, choices in by_school.items():
            current[sid] = {**(current.get(sid) or {}), **choices}
        db.table("meeting_rounds").update({"advisor_choices": current}).eq("id", round_id).eq("org_id", org_id).execute()
    except Exception as exc:
        logger.warning("_merge_round_advisor_choices failed (non-fatal): %s", exc)


_REQUEST_CAP_TYPES = ("gefen", "current", "gefen_current", "district", "takuma")


def _clean_request_caps(meeting_overrides: dict | None) -> dict | None:
    """"צור משימה לסבב": meeting_overrides[sid]["request_caps"] = {"MM|type": n} — this task asks a
    school for fewer meetings of a type in a month ("MM", "*" = not tied to a month) than the round
    does; the round still counts the rest as missing. Only well-formed keys and 0..MAX_PER_ROUND
    are kept (raising is never done here — that changes the round itself)."""
    if not meeting_overrides:
        return meeting_overrides
    out = {}
    for sid, o in meeting_overrides.items():
        if not isinstance(o, dict):
            out[sid] = o
            continue
        school = {k: v for k, v in o.items() if k != "request_caps"}
        caps = {}
        for key, n in (o.get("request_caps") or {}).items() if isinstance(o.get("request_caps"), dict) else ():
            month, _, t = str(key).partition("|")
            well_formed = t in _REQUEST_CAP_TYPES and (month == "*" or (len(month) == 2 and month.isdigit()))
            if well_formed and isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= meeting_plan.MAX_PER_ROUND:
                caps[f"{month}|{t}"] = n
        if caps:
            school["request_caps"] = caps
        out[sid] = school
    return out


def _apply_request_caps(ranges: list[dict] | None, caps: dict | None) -> list[dict] | None:
    """A school's ranges cut to the task's request_caps: of each month + type, only the first n —
    the month's in-person requests come first (_round_plan_requests), so a cut drops remote ones first."""
    if not ranges or not caps:
        return ranges
    seen: dict[str, int] = {}
    out = []
    for r in ranges:
        key = f"{r.get('round_month') or '*'}|{r.get('service_type')}"
        if key in caps:
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > caps[key]:
                continue
        out.append(r)
    return out


def _clean_override_advisor_choices(db, org_id: str, meeting_overrides: dict | None) -> dict | None:
    """The wizard's meeting_overrides with each school's advisor_choices narrowed to this org's
    schools, valid keys and advisors on that school's card list for the part — a client can
    never put another advisor on a booking link through it."""
    if not meeting_overrides:
        return meeting_overrides
    raw = {sid: (o or {}).get("advisor_choices") for sid, o in meeting_overrides.items() if isinstance(o, dict) and (o or {}).get("advisor_choices")}
    if not raw:
        return meeting_overrides
    own_ids = {r["id"] for r in db.table("schools").select("id").eq("org_id", org_id).in_("id", list(raw)).execute().data or []}
    card: dict[str, dict[str, set[str]]] = {}
    for t, table_name in _TYPED_ADVISOR_TABLES.items() if own_ids else ():
        for r in db.table(table_name).select("school_id, advisor_id").in_("school_id", list(own_ids)).execute().data or []:
            card.setdefault(r["school_id"], {}).setdefault(t, set()).add(r["advisor_id"])
    out = dict(meeting_overrides)
    for sid, choices in raw.items():
        cleaned = {}
        for key, ids in (choices if isinstance(choices, dict) else {}).items():
            part, _, scope = str(key).partition("@")
            if part not in ADVISOR_CHOICE_PART_LABELS or scope not in ("", "tichon", "chativa"):
                continue
            allowed = set().union(*(card.get(sid, {}).get(t, set()) for t in (("gefen", "current") if part == "gefen_current" else (part,))))
            kept = [a for a in dict.fromkeys(ids or []) if a in allowed]
            if kept:
                cleaned[key] = kept
        school = {k: v for k, v in out[sid].items() if k != "advisor_choices"}
        if cleaned and sid in own_ids:
            school["advisor_choices"] = cleaned
        out[sid] = school
    return out


def _effective_advisor_choices(school_id: str, meeting_overrides: dict | None, round_choices: dict | None,
                               filter_choices: dict | None = None) -> dict:
    """A school's advisor choices: the task's own over the round's over what its audience filter
    names (task_logic.filter_advisor_choices — the same for every school of the task)."""
    task_choices = (((meeting_overrides or {}).get(school_id) or {}).get("advisor_choices")) or {}
    return {**(filter_choices or {}), **((round_choices or {}).get(school_id) or {}), **task_choices}


def _task_filter_choices(task: dict) -> dict:
    """filter_advisor_choices of a stored task — none for a hand-picked school list."""
    return {} if task.get("manual_school_ids") is not None else task_logic.filter_advisor_choices(task.get("criteria"))


def _field_days_by_advisor(db, org_id: str, advisor_ids: list[str]) -> dict[str, list[str]]:
    """{advisor_id: [day, ...]} — upcoming field days (advisor_field_days, set from a "סבב
    פגישות") of these advisors."""
    if not advisor_ids:
        return {}
    rows = (
        db.table("advisor_field_days").select("advisor_id, day").eq("org_id", org_id)
        .in_("advisor_id", list(dict.fromkeys(advisor_ids))).gte("day", date.today().isoformat())
        .execute().data or []
    )
    out: dict[str, list[str]] = {}
    for r in rows:
        out.setdefault(r["advisor_id"], []).append(r["day"])
    return {aid: sorted(days) for aid, days in out.items()}


def _round_field_rules(db, org_id: str, round_id: str | None) -> tuple[set[str], dict[str, list[str]]]:
    """A round's field-day rules: advisors exempted from field days, and per school who visits
    ({school_id: [advisor_id]}). Nothing outside a round."""
    if not round_id:
        return set(), {}
    rows = (
        db.table("meeting_rounds").select("field_exempt_advisor_ids, physical_visitors")
        .eq("id", round_id).eq("org_id", org_id).execute().data or []
    )
    if not rows:
        return set(), {}
    return set(rows[0].get("field_exempt_advisor_ids") or []), dict(rows[0].get("physical_visitors") or {})


def _visiting_advisors(advisor_ids: list[str], exempt: set[str] | None, visitors: list[str] | None) -> list[str]:
    """The advisors of a physical meeting who actually go to the school — the round dashboard's
    rule too (meeting_rounds.visiting_advisors), so it sends each missing meeting to the right task."""
    return meeting_rounds.visiting_advisors(advisor_ids, exempt, visitors)


def _field_day_segments(
    windows: list[tuple[str, str]], advisor_ids: list[str], field_days: dict[str, list[str]],
    exempt: set[str] | None = None, visitors: list[str] | None = None,
) -> list[dict]:
    """A physical meeting's dates: the days every one of its visiting advisors is in the field,
    inside the requested windows — one single-day segment each (_visiting_advisors). The others
    don't narrow the days — they only need to be free then; a meeting with no visiting advisor
    keeps its windows (it's held remotely, see _build_meeting_ranges)."""
    field_advisors = _visiting_advisors(advisor_ids, exempt, visitors)
    if not field_advisors:
        return [{"start_date": lo, "end_date": hi} for lo, hi in windows] if advisor_ids else []
    common = set(field_days.get(field_advisors[0]) or [])
    for aid in field_advisors[1:]:
        common &= set(field_days.get(aid) or [])
    days = sorted(d for d in common if any(lo <= d <= hi for lo, hi in windows))
    return [{"start_date": d, "end_date": d} for d in days]


def _same_gefen_current_advisors(school_advisors: dict) -> bool:
    """Same rule as task_logic's advisor_gefen_current_same: both lists non-empty and equal."""
    gefen, current = set(school_advisors.get("gefen") or []), set(school_advisors.get("current") or [])
    return bool(gefen) and gefen == current


def _separate_meeting_school_ids(db, school_ids: list[str], academic_year: str) -> set[str]:
    """The schools whose work plan for the year books their גפן and שוטף meetings separately
    (task_logic.gefen_current_separate)."""
    if not school_ids:
        return set()
    rows = (
        db.table("school_year_admin_data").select("school_id, meeting_plan")
        .eq("academic_year", academic_year).in_("school_id", school_ids).execute().data or []
    )
    return {r["school_id"] for r in rows if task_logic.gefen_current_separate(r)}


def _school_meeting_conditions(
    conditions: list[dict], school_advisors: dict, card_service_type: str | None, school_id: str | None = None,
    separate: bool = False,
) -> list[dict] | None:
    """A task's meeting conditions as asked of ONE school: each "לפי סוג שירות בכרטיס" condition
    becomes that school's plain meeting(s) (task_logic.expand_meeting_condition), so everything
    after this runs on plain types only. None when one can't be resolved (no service type in the
    card for the task's year) — the school can't be sent anything sensible. The parts booked by
    advisors who schedule their own meetings are then removed (apply_advisor_exclusions), so []
    means nothing at all is asked of this school (_is_self_scheduled). The parts its round doesn't
    need from it (task_logic.apply_part_exclusions) are removed first. separate = the school's
    work plan books its גפן and שוטף meetings separately (_separate_meeting_school_ids)."""
    same = _same_gefen_current_advisors(school_advisors)
    out: list[dict] = []
    for c in conditions:
        expanded = task_logic.expand_meeting_condition(c, card_service_type, same, separate, school_id)
        if c.get("school_part_additions"):
            expanded = task_logic.apply_part_additions(expanded, c, school_id)  # "הוסף בכל זאת" of its round
        if not expanded:
            return None
        for e in expanded:
            for kept in task_logic.apply_part_exclusions(e, school_id):
                out.extend(task_logic.apply_advisor_exclusions(kept, school_advisors))
    return out


def _booked_meetings_for_send(task: dict, org_id: str, school_ids: list[str]) -> tuple[dict[str, list[dict]], set[str], dict, dict] | None:
    """({school_id: meetings}, the task's token ids, {school_id: school}, {school_id: year row})
    exactly as task progress reads them, so a send can leave out what each school already booked
    (_still_missing_conditions) and a round-plan task can work out each school's requests. None
    when the lookup fails — the send then asks for everything, as before."""
    try:
        fetched_schools, meetings, year_map, _goals, _cl = task_logic._fetch_schools_and_meetings(
            org_id, task.get("academic_year") or DEFAULT_ACADEMIC_YEAR, only_school_ids=school_ids,
        )
        # A task not created yet (POST /tasks/round-requests-preview) has no links of its own.
        token_rows = (get_admin_client().table("meeting_booking_tokens").select("id").eq("task_id", task["id"]).execute().data or []
                      if task.get("id") else [])
    except Exception as exc:
        logger.warning("_booked_meetings_for_send failed for task %s (non-fatal, asking for everything): %s", task.get("id"), exc)
        return None
    by_school: dict[str, list[dict]] = {}
    for m in meetings:
        by_school.setdefault(m["school_id"], []).append(m)
    return by_school, {r["id"] for r in token_rows}, {s["id"]: s for s in fetched_schools}, year_map


_HEBREW_MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"]


def _window_label(a: date, b: date) -> str:
    """How the school sees a request's dates: its month, or "עד DD/MM" for one spanning months
    (a meeting missing from before the round may be booked any time in it)."""
    if (a.year, a.month) == (b.year, b.month):
        return _HEBREW_MONTHS[a.month - 1]
    return f"עד {b:%d/%m}"


def _round_plan_requests(rnd: dict, conditions: list[dict], school: dict, school_meetings: list[dict],
                         year_row: dict | None, today: date) -> list[dict]:
    """A round-plan task's plain conditions as requests: one per meeting the school still needs,
    each with its own dates (meeting_rounds.plan_request_windows) and marked round_plan_request,
    so the booking page keeps it open until the school's need in the round is met. A school still
    without numbers in the round gets nothing — the round shows it as "חסרה תוכנית" until the
    manager fills them in."""
    out: list[dict] = []
    for c in conditions:
        if not c.get("round_plan"):
            out.append(c)
            continue
        if school.get("stage") == "sheshshnati" and task_logic.effective_stage_scope(c, school) == "separate":
            # Already one request per division (_build_meeting_ranges), one meeting each — splitting
            # it by month too would ask for twice as many.
            out.append(c)
            continue
        windows = meeting_rounds.plan_request_windows(rnd, c, school, school_meetings, year_row, today, tagged=True)
        per_meeting = meeting_rounds.marks_per_meeting(rnd, school["id"])
        parts = task_logic.meeting_parts(c.get("meeting_service_type"))
        plan = rnd.get("school_plan") or {}
        swap = {}
        for part in parts:
            swap.update((((plan.get(school["id"]) or {}).get(part) or {}).get("advisor_swap")) or {})
        # How many of each month's requests go in person: the month's 🏫 count minus the in-person
        # meetings already booked in it (meeting_rounds.physical_split); the first ones of the month.
        in_person_left: dict = {}
        if per_meeting:
            booked = {}
            for m in task_logic._matching_meetings(c, school_meetings, None):
                d = (m.get("meeting_date") or "")[:10]
                if rnd["start_date"] <= d <= rnd["end_date"] and m.get("meeting_type") == "physical":
                    booked[d[5:7]] = booked.get(d[5:7], 0) + 1
            own = c.get("plan_entry") if isinstance(c.get("plan_entry"), dict) and "physical" in c["plan_entry"] else None
            for month in {w[2] for w in windows}:
                total = sum(1 for w in windows if w[2] == month)
                if own is not None:
                    # A split combined meeting: this condition's own share of the month's 🏫 count
                    # (meeting_plan.split_physical — the combined ones first).
                    k = meeting_rounds.part_physical_count(own, month) if month else 0
                    in_person_left[month] = total if k is None else max(0, min(total, k - booked.get(month, 0)))
                    continue
                in_person_left[month] = meeting_rounds.physical_split(
                    rnd, school["id"], parts, month, total, booked.get(month, 0)) if month else 0
        for a, b, month in windows:
            where = {}
            if swap:
                where["advisor_swap"] = swap
            length = meeting_rounds.plan_length(plan, school["id"], parts, month)
            if length:
                where.update({"duration_mode": "manual", "duration_minutes": length})  # this round's length
            if per_meeting:
                # The round marks each meeting: in person only as many as the month's 🏫 count
                # (offered on the advisor's field days), remote otherwise — whatever the task said.
                physical = in_person_left.get(month, 0) > 0
                if physical:
                    in_person_left[month] -= 1
                where.update({"use_field_days": physical, "meeting_type": "physical" if physical else "remote"})
                assigned = meeting_rounds.assigned_field_days(rnd, school["id"], parts, month) if physical else None
                if assigned is not None:
                    where["field_day_dates"] = assigned  # booked only on these days (none → no request)
                    hours = meeting_rounds.assigned_field_day_hours(rnd, school["id"], parts, month)
                    if hours:
                        where["field_day_hours"] = hours  # and only inside these hours on a day that has them
            out.append({**c, **where, "round_month": month, "date_segments": [{"date_from": a.isoformat(), "date_to": b.isoformat()}],
                        "round_plan_request": True, "round_id": rnd["id"], "label_suffix": _window_label(a, b),
                        # A physical request whose month has none of the advisor's field days falls
                        # back to the rest of the round (_build_meeting_ranges) instead of vanishing.
                        "round_rest": {"date_from": max(today, date.fromisoformat(rnd["start_date"])).isoformat(),
                                       "date_to": rnd["end_date"]}})
    return out


def _still_missing_conditions(conditions: list[dict], school: dict, school_meetings: list[dict], token_ids: set[str]) -> list[dict]:
    """The school's plain meeting conditions minus what it already booked, judged by the task
    progress rule itself — a reminder never asks again for a meeting that counts. A six-year
    "separate" condition with one division already covered keeps only the other one
    (skip_split_scopes, read by _build_meeting_ranges)."""
    out = []
    for c in conditions:
        if (task_logic._fulfilled_count_for_meeting_condition(c, school_meetings, token_ids, school)
                >= task_logic._required_count_for_condition(c, school)):
            continue
        if school.get("stage") == "sheshshnati" and task_logic.effective_stage_scope(c, school) == "separate":
            scopes = [m.get("stage_scope") for m in task_logic._matching_meetings(c, school_meetings, token_ids)]
            covered = [s for s in ("tichon", "chativa")
                       if task_logic.stage_scope_is_covered(s, scopes) or task_logic.round_covers(c, school, s)]
            if covered:
                c = {**c, "skip_split_scopes": covered}
        out.append(c)
    return out


def _is_self_scheduled(conditions: list[dict], school_conditions: list | None) -> bool:
    """Every meeting of the task belongs to advisors who book it themselves for this school."""
    return bool(conditions) and school_conditions == []


def _school_meeting_requirements(
    meeting_requirements: list["MeetingRequirementIn"], school_advisors: dict, card_service_type: str | None,
    school_id: str | None = None, separate: bool = False,
) -> list["MeetingRequirementIn"] | None:
    expanded = _school_meeting_conditions([r.model_dump() for r in meeting_requirements], school_advisors,
                                          card_service_type, school_id, separate)
    return None if expanded is None else [MeetingRequirementIn(**c) for c in expanded]


def _req_stage_scope(req: MeetingRequirementIn, school: dict) -> str | None:
    return task_logic.effective_stage_scope(
        {"stage_scope": req.stage_scope, "stage_scope_by_school": req.stage_scope_by_school}, school,
    )


class MeetingsCheckIn(BaseModel):
    criteria: ConditionsIn | None = None
    manual_school_ids: list[str] | None = None
    meeting_requirements: list[MeetingRequirementIn]
    channel: str
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    round_id: str | None = None  # a task of a "סבב פגישות": its field-day exemptions apply
    advisor_exclusions: dict | None = None  # "יועצים שקובעים לעצמם" chosen in the wizard


def _slot_coordinator_ok(school: dict, slot: str, needs_phone: bool) -> bool:
    c = _schools_router._resolve_meeting_coordinator_for_slot(school, slot)
    if not c:
        return False
    return bool(c.get("phone")) if needs_phone else bool(c.get("email"))


def _coordinator_problem(school: dict, channel: str, meeting_requirements: list | None = None) -> dict | None:
    """The 'who receives the scheduling email itself' check for a meeting task. When
    meeting_requirements is given, checks EVERY requirement's actual coordination slot(s)
    (_coordinator_slot_candidates — same resolution _group_ranges_by_coordinator uses at send
    time), so a school that passes this pre-check is guaranteed not to hit a 'missing
    coordinator' skip later. The returned dict's `needed_slots` lists every slot still missing a
    contact, across every requirement (not just the first) — TaskMeetingResolutionModal's fix-it
    save writes the manager's chosen contact into all of them at once, so one save actually
    resolves the whole coordinator problem instead of leaving other slots still broken. Falls
    back to the generic meeting_coordinator cascade (any coordinator-ish contact at all) only
    when no requirements are available to check against."""
    needs_phone = channel == "whatsapp_twilio"
    if meeting_requirements:
        needed_slots: list[str] = []
        for req in meeting_requirements:
            if req.meeting_service_type not in _MEETING_TYPE_LABELS:
                continue
            scope = _req_stage_scope(req, school)
            # "separate" sends each division's range to its own coordinator and
            # _group_ranges_by_coordinator needs both resolved, so both are checked here too —
            # otherwise a school passes this check and then fails as "missing contact" at send.
            for range_scope in (["tichon", "chativa"] if scope == "separate" else [scope]):
                candidates = _coordinator_slot_candidates(school, req.meeting_service_type, range_scope)
                if not any(_slot_coordinator_ok(school, s, needs_phone) for s in candidates):
                    for s in candidates:
                        if s not in needed_slots:
                            needed_slots.append(s)
        if not needed_slots:
            return None
        detail = _missing_contact_detail(school)
        detail["needed_slots"] = needed_slots
        return detail
    res = _resolve_recipient_with_cascade(school, "meeting_coordinator", True, channel)
    if res["resolved_via"] is not None:
        return None
    detail = _missing_contact_detail(school)
    detail["needed_slots"] = []
    return detail


def _has_blocking_meeting_problem(entry: dict) -> bool:
    """Every problem kind except the informational opted_out one blocks sending."""
    return bool(entry["coordinator"] or entry["participants"] or entry["meeting_defaults"]
                or entry["advisor_access"] or entry.get("coordinator_conflict") or entry.get("missing_service_type")
                or entry.get("missing_field_days") or entry.get("advisor_pending")
                or any(not q.get("chosen") for q in entry.get("advisor_choice") or []))


def _check_meeting_problems(
    org_id: str, criteria: dict, manual_school_ids: list[str] | None,
    meeting_requirements: list[MeetingRequirementIn], channel: str, academic_year: str,
    meeting_overrides: dict | None = None, round_id: str | None = None,
    advisor_exclusions: dict | None = None, ask_all_advisor_choices: bool = False,
    excluded_school_ids: list[str] | None = None,
) -> dict:
    """Round-6 unified pre-creation check (TaskMeetingResolutionModal) for 'קביעת פגישות'
    tasks — replaces both the old split-out advisor/participant-name-only version of this
    endpoint AND a separate call to /tasks/contacts/check for the coordinator. Per matched
    school, reports up to four independent problem kinds:
    - coordinator: who actually receives the "pick a time" email — same cascade /contacts/check
      uses, fixed to recipient_role="meeting_coordinator".
    - participants: named contacts invited to the meeting itself, deduped across every meeting
      requirement's participant_roles for this school (not one row per requirement) — requires
      BOTH a name and the channel-specific field (email for email channels, phone for
      whatsapp), not just a name like the old version only checked.
    - meeting_defaults: a "default"-mode advisor or duration left unset on the school's own
      card for a division actually being requested — never checked before round 6 (silently
      fell back to 60 minutes at send time instead). One entry per meeting_service_type that
      has either gap, not two separate entries.
    - advisor_access: a manually-chosen advisor who no longer has access to the school's card.
    - coordinator_conflict: a combined "גפן+שוטף" meeting whose גפן and שוטף coordinators are
      different people, with no choice yet in meeting_overrides (the existing task's saved
      overrides; the wizard keeps its choices client-side until creation).
    - advisor_choice: a part of a requested meeting with 2+ card advisors of its type — which of
      them (or all) the meeting is for (_chosen_default_advisors). Asked for every requirement
      in the wizard (ask_all_advisor_choices), and for a stored task only on conditions stamped
      ask_advisor_choice. Answered ones (the task's own, or remembered by its round) are listed
      too, non-blocking, so the manager can change them.

    Extracted out of the /meetings/check endpoint handler so it can be reused both for the
    pre-creation wizard check AND for re-validating an already-created task right before a
    scheduled send (see /tasks/{task_id}/meetings/check and _try_activate_scheduled_task) —
    behavior is byte-for-byte identical to the original inline version, just parameterized."""
    matched = task_logic.find_matching_schools(
        org_id, criteria, academic_year, manual_school_ids=manual_school_ids,
    )
    if excluded_school_ids:
        # Removed from the task by the manager ("הסר מהמשימה") — never sent, so never checked.
        matched = [m for m in matched if m["school_id"] not in set(excluded_school_ids)]
    school_ids = [m["school_id"] for m in matched]
    if not school_ids:
        return {"schools": [], "total_schools": 0, "ok_schools": 0, "self_scheduled": []}

    db = get_admin_client()
    schools = db.table("schools").select("*").in_("id", school_ids).execute().data or []
    schools_by_id = {s["id"]: s for s in schools}

    advisor_map: dict[str, dict[str, list[str]]] = {}
    for service_type, table_name in _TYPED_ADVISOR_TABLES.items():
        rows = db.table(table_name).select("school_id, advisor_id").in_("school_id", school_ids).execute().data or []
        for r in rows:
            advisor_map.setdefault(r["school_id"], {}).setdefault(service_type, []).append(r["advisor_id"])
    # "takuma" has no typed advisor table of its own — it reuses the school's גפן advisor list,
    # same convention as everywhere else in the app (SERVICE_TYPE_TO_DIVISIONS, resolveDefaultAdvisorIds, etc.).
    for school_id, by_type in advisor_map.items():
        by_type["takuma"] = by_type.get("gefen", [])

    duration_rows = (
        db.table("school_year_admin_data")
        .select("school_id, meeting_duration_gefen, meeting_duration_current, meeting_duration_district")
        .eq("academic_year", academic_year).in_("school_id", school_ids).execute().data or []
    )
    duration_by_school = {r["school_id"]: r for r in duration_rows}
    needs_phone = channel == "whatsapp_twilio"
    # "לפי סוג שירות בכרטיס" — each school's requirements are its own plain meetings, from its
    # service type for this year (carried forward from an earlier year, as everywhere else).
    task_requirements = meeting_requirements
    if advisor_exclusions:
        # The wizard's list (an existing task's conditions already carry their own).
        task_requirements = [r if r.advisor_exclusions else r.model_copy(update={"advisor_exclusions": advisor_exclusions})
                             for r in task_requirements]
    round_part_exclusions = _round_part_exclusions(db, org_id, round_id) if round_id else {}
    if round_part_exclusions:
        # The wizard's requirements aren't stamped yet (a created task's conditions are).
        task_requirements = [r if r.school_part_exclusions else r.model_copy(update={"school_part_exclusions": round_part_exclusions})
                             for r in task_requirements]
    if round_id:
        # The round's גפן+שוטף choices (a created task's conditions carry them stamped).
        try:
            rq = (db.table("meeting_rounds").select("requirement").eq("id", round_id).eq("org_id", org_id).execute().data or [{}])[0].get("requirement")
        except Exception as exc:
            logger.warning("_check_meeting_problems: round requirement lookup failed (non-fatal): %s", exc)
            rq = None
        if rq:
            task_requirements = [r.model_copy(update={k: rq.get(k) for k in ("gefen_current_same_split", "gefen_current_split_by_school")})
                                 for r in task_requirements]
    round_part_additions = _round_part_additions(db, org_id, round_id) if round_id else {}
    if round_part_additions:
        task_requirements = [r if r.school_part_additions else r.model_copy(update={"school_part_additions": round_part_additions})
                             for r in task_requirements]
    has_exclusions = any(r.advisor_exclusions or r.school_part_exclusions or r.school_part_additions for r in task_requirements)
    has_by_service = any(r.meeting_service_type == task_logic.BY_SERVICE for r in task_requirements)
    service_type_by_school = (
        {sid: f.get("service_type") for sid, f in resolve_inherited_year_admin(db, school_ids, academic_year).items()}
        if has_by_service else {}
    )
    separate_ids = _separate_meeting_school_ids(db, school_ids, academic_year) if has_by_service else set()
    # Physical meetings on field days: every advisor's upcoming field days, fetched once.
    field_days = None
    if any(r.use_field_days for r in task_requirements):
        candidate_ids = {aid for by_type in advisor_map.values() for ids in by_type.values() for aid in ids}
        candidate_ids |= {aid for r in task_requirements for aid in r.advisor_ids}
        field_days = _field_days_by_advisor(db, org_id, list(candidate_ids))
    field_exempt, field_visitors = _round_field_rules(db, org_id, round_id) if field_days is not None else (set(), {})
    round_choices = _round_advisor_choices(db, org_id, round_id)
    filter_choices = task_logic.filter_advisor_choices(criteria) if manual_school_ids is None else {}
    # "לפי המשתתפים הקבועים בכרטיס בית הספר" — the same rule the send uses (_effective_participant_roles).
    card_participants = (
        {sid: v["participants"] for sid, v in meeting_participants.effective_for_schools(db, school_ids, academic_year).items()}
        if any(r.participant_source == "card" for r in task_requirements) else {}
    )
    # Informational: per meeting type, the schools invited by "עדיפות 2" (nothing set on their card).
    participants_fallback: dict[str, dict] = {}
    participants_from_card = 0

    entries_by_school: dict[str, dict] = {}
    coordinator_emails: dict[str, str | None] = {}
    self_scheduled: list[dict] = []
    for m in matched:
        school = schools_by_id.get(m["school_id"])
        if not school:
            continue

        school_advisors = advisor_map.get(school["id"], {})
        meeting_requirements = task_requirements
        missing_service_type = None
        if has_by_service or has_exclusions:
            meeting_requirements = _school_meeting_requirements(
                task_requirements, school_advisors, service_type_by_school.get(school["id"]), school["id"],
                school["id"] in separate_ids,
            )
            if meeting_requirements == [] and task_requirements:
                # Every meeting here is booked by its advisors themselves — nothing is sent, so
                # nothing to check (informational: the school leaves the task's audience).
                self_scheduled.append({"school_id": school["id"], "school_name": school["name"]})
                continue
            if meeting_requirements is None:
                # Nothing can be asked of this school until its card says what service it gets;
                # the other requirements are still checked so one fix-up round covers everything.
                missing_service_type = {"academic_year": academic_year}
                meeting_requirements = _school_meeting_requirements(
                    [r for r in task_requirements if r.meeting_service_type != task_logic.BY_SERVICE],
                    school_advisors, None, school["id"],
                ) or []

        # With nothing resolvable yet there are no ranges whose coordinator could be checked.
        coordinator = _coordinator_problem(school, channel, meeting_requirements) if meeting_requirements or not missing_service_type else None
        coordinator_emails[school["id"]] = _resolve_recipient_with_cascade(
            school, "meeting_coordinator", True, channel,
        )["recipient"].get("email")

        # Round 8 (generalized): principal/secretary/finance_contact each expand to 1-2
        # concrete slots (tichon/chativa) per this school's stage_scope-aware resolution and
        # their own *_same_person flag — any other role stays a flat 1:1 pass-through.
        participant_roles_needed: set[str] = set()
        req_roles: dict[int, list[str]] = {}
        card_participant_missing: list[str] = []
        used_card = False
        for req in meeting_requirements:
            roles, info = _effective_participant_roles(
                {"participant_source": req.participant_source, "participant_roles": req.participant_roles,
                 "meeting_service_type": req.meeting_service_type},
                school, card_participants.get(school["id"]),
            )
            req_roles[id(req)] = roles
            for name in info["missing"]:
                if name not in card_participant_missing:
                    card_participant_missing.append(name)
            if info["source"] == "card":
                used_card = True
            elif info["source"] == "fallback" and req.meeting_service_type in _MEETING_TYPE_LABELS:
                fb = participants_fallback.setdefault(req.meeting_service_type, {
                    "meeting_service_type": req.meeting_service_type, "roles": list(req.participant_roles), "schools": [],
                })
                if not any(x["school_id"] == school["id"] for x in fb["schools"]):
                    fb["schools"].append({"school_id": school["id"], "school_name": school["name"]})
            for role in roles:
                if role.startswith("extra_"):
                    continue  # checked below — fixable only in the card
                if role in _CHATIVA_ROLE:
                    participant_roles_needed.update(_role_slots_for_school(school, role, _req_stage_scope(req, school)))
                else:
                    participant_roles_needed.add(role)
        bad_roles = []
        for role in participant_roles_needed:
            fields = _ROLE_CONTACT_FIELDS.get(role)
            if not fields:
                continue
            name_f, email_f, phone_f = fields
            channel_field_ok = bool(school.get(phone_f)) if needs_phone else bool(school.get(email_f))
            if not (school.get(name_f) and channel_field_ok):
                bad_roles.append(role)

        # "מתאם פגישות [סוג]" participants. The coordinator who receives the link is already
        # checked above (coordinator problem); this catches the OTHER coordinators a range also
        # invites (the second division of a merged six-year meeting, the other side of גפן+שוטף).
        # Skipped while the coordinator problem is open: its fix fills the same slots.
        role_label_overrides: dict[str, str] = {}
        # Extra-contact coordinators can only be fixed in the card, so they are a non-blocking
        # notice (like opted_out) — a blocking one would hold a scheduled task back for good.
        card_only: dict[str, dict] = {}
        # A card's fixed participant from "אנשי קשר נוספים" with no email/phone: invited, not reminded.
        for req in meeting_requirements:
            for role in req_roles[id(req)]:
                ec = _extra_contact(school, role) if role.startswith("extra_") else None
                if ec and not (ec.get("phone") if needs_phone else ec.get("email")):
                    label = f"משתתף/ת קבוע/ה — {ec.get('role') or 'איש קשר נוסף'}"
                    card_only.setdefault(role, {"label": label, "name": ec.get("name")})
        if used_card:
            participants_from_card += 1
        if not coordinator:
            for req in meeting_requirements:
                if MEETING_COORDINATOR_PARTICIPANT not in req_roles[id(req)] or req.meeting_service_type not in _MEETING_TYPE_LABELS:
                    continue
                scope = _req_stage_scope(req, school)
                type_label = _MEETING_TYPE_LABELS[req.meeting_service_type]
                for range_scope in (["tichon", "chativa"] if scope == "separate" else [scope]):
                    for c in _coordinator_participants(school, req.meeting_service_type, range_scope):
                        if c.get("phone") if needs_phone else c.get("email"):
                            continue
                        key = c["key"]
                        base_label = _principal_role_label(school, key) if key in _ROLE_CONTACT_FIELDS else c.get("role_label")
                        label = f"מתאם פגישות [{type_label}] — {base_label}"
                        if key not in _ROLE_CONTACT_FIELDS:
                            card_only.setdefault(key, {"label": label, "name": c.get("name")})
                            continue
                        role_label_overrides.setdefault(key, label)
                        if key not in bad_roles:
                            bad_roles.append(key)

        participants = None
        if bad_roles:
            participants = {
                "roles": bad_roles,
                "role_labels": {
                    role: role_label_overrides.get(role) or _principal_role_label(school, role) for role in bad_roles
                },
                "contacts": {
                    role: {"name": school.get(_ROLE_CONTACT_FIELDS[role][0]),
                           "email": school.get(_ROLE_CONTACT_FIELDS[role][1]),
                           "phone": school.get(_ROLE_CONTACT_FIELDS[role][2])}
                    for role in bad_roles
                },
            }
        coordinator_missing_contact = list(card_only.values()) or None

        duration_row = duration_by_school.get(school["id"], {})
        school_overrides = (meeting_overrides or {}).get(school["id"]) or {}
        type_needs: dict[str, dict] = {}
        for req in meeting_requirements:
            service_type = req.meeting_service_type
            if service_type not in _MEETING_TYPE_LABELS:
                continue
            entry = type_needs.setdefault(service_type, {
                "missing_advisor": False, "missing_duration": False,
                "missing_advisor_types": [], "missing_duration_types": [],
            })
            if req.added_by_round:
                entry["added_by_round"] = True  # its advisors are the round's (apply_part_additions)
            # A saved "קבע אחר לפגישה זו בלבד" value fills the gap, exactly as in
            # _build_meeting_ranges — otherwise a scheduled task that used one would be held back.
            type_override = school_overrides.get(service_type) or {}
            if req.advisor_mode != "manual" and not type_override.get("advisor_ids"):
                missing_types = _missing_default_advisor_types(school_advisors, service_type)
                if missing_types:
                    entry["missing_advisor"] = True
                    entry["missing_advisor_types"] = missing_types
            if req.duration_mode != "manual" and not type_override.get("duration_minutes"):
                missing_types = _missing_default_duration_types(duration_row, service_type)
                if missing_types:
                    entry["missing_duration"] = True
                    entry["missing_duration_types"] = missing_types
        # יועץ מלווה "טרם הוגדר" (advisor_pending.py): no link for that meeting, whatever advisor
        # mode — the only fix is an advisor on the card. Reported instead of missing_advisor.
        advisor_pending_types = []
        pending_marked = school.get("advisor_pending_types")
        for t in list(type_needs):
            if type_needs[t].get("added_by_round") or not advisor_pending.blocked_parts([t], school_advisors, pending_marked):
                continue
            pending_advisor_types = [a for a in advisor_pending.pending_types(pending_marked, school_advisors)
                                     if a in _card_types_for_meeting(t)]
            advisor_pending_types.append({"meeting_service_type": t, "advisor_types": pending_advisor_types})
            type_needs[t]["missing_advisor"] = False
            type_needs[t]["missing_advisor_types"] = []
        meeting_defaults = [
            {"meeting_service_type": t, **flags}
            for t, flags in type_needs.items() if flags["missing_advisor"] or flags["missing_duration"]
        ]

        chosen_coordinator = (
            ((meeting_overrides or {}).get(school["id"]) or {}).get("gefen_current") or {}
        ).get("coordinator_type")
        coordinator_conflict = None
        if not chosen_coordinator:
            conflict_scopes = []
            for req in meeting_requirements:
                if req.meeting_service_type != "gefen_current":
                    continue
                scope = _req_stage_scope(req, school)
                is_six_year = school.get("stage") == "sheshshnati"
                range_scopes = [None] if not is_six_year else (["tichon", "chativa"] if scope == "separate" else [scope])
                for range_scope in range_scopes:
                    conflict = _coordinator_conflict_scope(school, range_scope)
                    if conflict:
                        conflict_scopes.append(conflict)
            if conflict_scopes:
                coordinator_conflict = {"scopes": conflict_scopes}

        task_choices = school_overrides.get("advisor_choices") or {}
        school_round_choices = round_choices.get(school["id"]) or {}
        choices = _effective_advisor_choices(school["id"], meeting_overrides, round_choices, filter_choices)
        advisor_choice: dict[str, dict] = {}
        for req in meeting_requirements:
            if (req.advisor_mode == "manual" or req.meeting_service_type not in _MEETING_TYPE_LABELS
                    or not (ask_all_advisor_choices or req.ask_advisor_choice)
                    or (school_overrides.get(req.meeting_service_type) or {}).get("advisor_ids")):
                continue
            for split_scope in _range_split_scopes(school, _req_stage_scope(req, school)):
                for part, ids in _advisor_choice_parts(school_advisors, req.meeting_service_type, req.exclude_advisor_ids):
                    key = advisor_choice_key(part, split_scope)
                    if len(ids) < 2 or key in advisor_choice:
                        continue
                    chosen = [a for a in choices.get(key) or [] if a in ids]
                    advisor_choice[key] = {
                        "key": key, "part": part, "part_label": ADVISOR_CHOICE_PART_LABELS[part],
                        "stage_scope": split_scope, "advisor_ids": ids, "chosen": chosen or None,
                        "from_round": bool(chosen) and key not in task_choices and key in school_round_choices,
                        "from_filter": bool(chosen) and key not in task_choices and key not in school_round_choices,
                    }

        # Advisor-access check — the "the manually picked advisor can't actually reach this
        # school's card" case from the temp-access-grant feature. Only relevant for manual-mode
        # requirements (a "default" advisor is resolved from the school's own card, which
        # implicitly already has access via advisors_gefen/current/district assignment).
        advisor_access = []
        for req in meeting_requirements:
            if req.advisor_mode != "manual" or not req.advisor_ids:
                continue
            for advisor_id in req.advisor_ids:
                if not _schools_router._advisor_has_access_to_school_row(db, advisor_id, school):
                    advisor_access.append({
                        "meeting_service_type": req.meeting_service_type,
                        "advisor_id": advisor_id,
                        "date_from": req.date_from,
                        "date_to": req.date_to,
                    })

        # A physical meeting with no field day its advisors share in the window can't be offered.
        missing_field_days = []
        for req in meeting_requirements:
            if not req.use_field_days or req.meeting_service_type not in _MEETING_TYPE_LABELS:
                continue
            type_override = school_overrides.get(req.meeting_service_type) or {}
            # Per range, with the advisors it will really have (the advisor choice narrows them).
            for split_scope in _range_split_scopes(school, _req_stage_scope(req, school)):
                if req.advisor_mode == "manual":
                    req_advisors = req.advisor_ids
                elif type_override.get("advisor_ids"):
                    req_advisors = type_override["advisor_ids"]
                    if req.meeting_service_type == "gefen_current":
                        req_advisors = list(dict.fromkeys(_default_advisor_ids(school_advisors, req.meeting_service_type) + type_override["advisor_ids"]))
                else:
                    req_advisors, _ = _chosen_default_advisors(school_advisors, req.meeting_service_type, req.exclude_advisor_ids, split_scope, choices)
                req_advisors = [a for a in req_advisors if a not in req.exclude_advisor_ids]
                if not req_advisors:
                    continue  # reported as a missing advisor (meeting_defaults)
                window = [(req.date_from or "0000-01-01", req.date_to or "9999-12-31")]
                school_visitors = field_visitors.get(school["id"])
                if not _visiting_advisors(req_advisors, field_exempt, school_visitors):
                    continue  # held remotely — no field day needed
                if not _field_day_segments(window, req_advisors, field_days or {}, field_exempt, school_visitors):
                    missing_field_days.append({"meeting_service_type": req.meeting_service_type, "advisor_ids": req_advisors})
                    break

        open_advisor_choice = any(not q["chosen"] for q in advisor_choice.values())
        if (coordinator or participants or meeting_defaults or advisor_access or coordinator_conflict
                or coordinator_missing_contact or missing_service_type or missing_field_days or open_advisor_choice
                or advisor_pending_types or card_participant_missing):
            entries_by_school[school["id"]] = {
                "school_id": school["id"], "school_name": school["name"],
                "symbol": school.get("symbol"), "authority": school.get("authority"),
                "stage": school.get("stage"), "meeting_coordinators": school.get("meeting_coordinators") or {},
                "coordinator": coordinator, "participants": participants, "meeting_defaults": meeting_defaults,
                "advisor_access": advisor_access, "coordinator_conflict": coordinator_conflict, "opted_out": None,
                "missing_service_type": missing_service_type,
                "missing_field_days": missing_field_days or None,
                "advisor_pending": advisor_pending_types or None,
                # Answered questions ride along (to stay changeable) only when the school is listed anyway.
                "advisor_choice": list(advisor_choice.values()) or None,
                # Informational only (never blocks) — see card_only above.
                "coordinator_missing_contact": coordinator_missing_contact,
                # Informational: a fixed participant (extra contact) that left the card — not invited.
                "card_participant_missing": card_participant_missing or None,
            }

    # Purely informational (never a blocking leaf) — an opted-out coordinator is added even to
    # an otherwise-clean school so the manager sees it, but never contributes to ok_schools math
    # below in a way that would block "צור משימה" (TaskMeetingResolutionModal keeps this field
    # out of its leaves/blocking system entirely).
    try:
        opted_out_map = task_logic.opted_out_recipients(db, academic_year, coordinator_emails)
    except Exception as exc:
        logger.warning("_check_meeting_problems: opt-out lookup failed (non-fatal): %s", exc)
        opted_out_map = {}
    for school_id, email in opted_out_map.items():
        school = schools_by_id.get(school_id)
        if not school:
            continue
        entry = entries_by_school.setdefault(school_id, {
            "school_id": school_id, "school_name": school["name"],
            "symbol": school.get("symbol"), "authority": school.get("authority"),
            "coordinator": None, "participants": None, "meeting_defaults": [],
            "advisor_access": [], "coordinator_conflict": None, "opted_out": None,
        })
        entry["opted_out"] = {"email": email}

    # Informational too: a round school whose advisor is short of time that month ("שעות
    # ליועצים") — its request waits until a manager allows it (round_capacity_daily).
    if round_id:
        try:
            rnd_rows = (db.table("meeting_rounds").select("id, school_plan, capacity_snapshot, capacity_overrides, advisor_exclusions")
                        .eq("id", round_id).eq("org_id", org_id).execute().data or [])
            rnd = rnd_rows[0] if rnd_rows else None
            short = round_capacity_daily.short_keys(rnd)
            for m in matched if short else []:
                school = schools_by_id.get(m["school_id"])
                lines_ = round_capacity_daily.school_short_lines(rnd, m["school_id"], advisor_map.get(m["school_id"], {}), short) if school else []
                if not lines_:
                    continue
                entry = entries_by_school.setdefault(m["school_id"], {
                    "school_id": m["school_id"], "school_name": school["name"],
                    "symbol": school.get("symbol"), "authority": school.get("authority"),
                    "coordinator": None, "participants": None, "meeting_defaults": [],
                    "advisor_access": [], "coordinator_conflict": None, "opted_out": None,
                })
                entry["capacity_short"] = lines_
        except Exception as exc:
            logger.warning("_check_meeting_problems: capacity lookup failed (non-fatal): %s", exc)

    results = list(entries_by_school.values())
    choice_advisor_ids = {aid for r in results for q in r.get("advisor_choice") or [] for aid in q["advisor_ids"]}
    choice_advisor_ids |= {c["advisor_id"] for r in results for c in r.get("capacity_short") or []}
    names: dict[str, str] = {}
    if choice_advisor_ids:
        try:
            names = {
                p["id"]: p.get("full_name") or p.get("email") or ""
                for p in db.table("profiles").select("id, full_name, email").in_("id", list(choice_advisor_ids)).execute().data or []
            }
        except Exception as exc:
            logger.warning("_check_meeting_problems: advisor names lookup failed (non-fatal): %s", exc)
    for r in results:
        for q in r.get("advisor_choice") or []:
            q["advisors"] = [{"id": aid, "name": names.get(aid) or ""} for aid in q["advisor_ids"]]
        for c in r.get("capacity_short") or []:
            c["advisor_name"] = names.get(c["advisor_id"]) or ""
    blocking_count = sum(1 for r in results if _has_blocking_meeting_problem(r))
    return {"schools": results, "total_schools": len(matched), "ok_schools": len(matched) - blocking_count,
            "self_scheduled": self_scheduled,
            # "לפי כרטיס בית הספר": who goes by "עדיפות 2" (informational, never blocks).
            "participants_fallback": list(participants_fallback.values()),
            "participants_from_card": participants_from_card}


class RoundRequestsPreviewIn(BaseModel):
    round_id: str
    academic_year: str = DEFAULT_ACADEMIC_YEAR
    success_criteria: dict
    school_ids: list[str]
    advisor_exclusions: dict | None = None
    meeting_overrides: dict | None = None


# What the preview shows of each request (the rest of a range is internal to the booking page).
_PREVIEW_RANGE_FIELDS = ("key", "label", "service_type", "start_date", "end_date", "meeting_type",
                         "advisor_ids", "duration_minutes", "round_month")


@router.post("/round-requests-preview")
def round_requests_preview(body: RoundRequestsPreviewIn, user: Annotated[dict, Depends(get_current_user)]):
    """"צור משימה לסבב": exactly what a task of the round with these meeting conditions would ask
    each school — the very send path (_queue_messages_for_schools, preview mode) on a task that
    isn't created yet, prepared and stamped like create_task does. Nothing is written, no link
    is minted, nothing is sent. Schools outside the round are dropped (404 for another org's round)."""
    _require_tasks_manage(user)
    org_id = user["org_id"]
    db = get_admin_client()
    members = _round_member_ids(db, org_id, body.round_id)
    school_ids = [sid for sid in dict.fromkeys(body.school_ids) if sid in members]
    success_criteria = copy.deepcopy(body.success_criteria)
    advisor_exclusions = _org_advisor_exclusions(org_id, body.advisor_exclusions)
    _prepare_meeting_conditions(success_criteria, org_id, advisor_exclusions)
    _stamp_round_plan(db, org_id, body.round_id, success_criteria)
    task = {
        "id": None, "org_id": org_id, "round_id": body.round_id, "academic_year": body.academic_year,
        "is_meeting_task": True, "success_criteria": success_criteria, "advisor_exclusions": advisor_exclusions,
        "meeting_overrides": _clean_request_caps(_clean_override_advisor_choices(db, org_id, body.meeting_overrides)),
        "message_config": {"recipient_role": "meeting_coordinator", "channel": "email_resend", "body_template": "{booking_link}"},
    }
    out: dict = {}
    if school_ids:
        _queue_messages_for_schools(db, task, org_id, school_ids, send_now=False, preview=out)
    schools = []
    for sid in school_ids:
        entry = out.get(sid) or {"skipped": "not_asked"}
        if entry.get("ranges") is not None:
            entry = {**entry, "ranges": [{k: r.get(k) for k in _PREVIEW_RANGE_FIELDS} for r in entry["ranges"]]}
        schools.append({"school_id": sid, **entry})
    return {"schools": schools}


@router.post("/meetings/check")
def check_meetings(body: MeetingsCheckIn, user: Annotated[dict, Depends(get_current_user)]):
    """Pre-creation check, driven by TaskMeetingResolutionModal in the task-creation wizard.
    See _check_meeting_problems for the actual problem-detection logic."""
    _require_tasks_manage(user)
    criteria = body.criteria.model_dump() if body.criteria else {}
    return _check_meeting_problems(
        user["org_id"], criteria, body.manual_school_ids, body.meeting_requirements,
        body.channel, body.academic_year, None, body.round_id,
        _org_advisor_exclusions(user["org_id"], body.advisor_exclusions), ask_all_advisor_choices=True,
    )


def _meeting_requirements_from_task(task: dict) -> list[MeetingRequirementIn]:
    """Reconstructs the meeting_requirements list an already-created task was built with,
    straight from its persisted success_criteria — same source _meeting_conditions_from_
    success_criteria (used by _queue_messages_for_schools) already reads from. Extra keys
    like "type" on each condition dict are silently ignored by MeetingRequirementIn."""
    return [MeetingRequirementIn(**c) for c in _meeting_conditions_from_success_criteria(task)]


@router.get("/{task_id}/meetings/check")
def check_task_meeting_problems(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Live re-check of an already-created meeting-scheduling task's current problems — used
    by the 'בעיות' screen opened from a red task-card badge or a task_send_problems
    notification (see has_meeting_send_problems / _try_activate_scheduled_task)."""
    _require_tasks_view(user)
    db = get_admin_client()
    task_row = db.table("org_tasks").select("*").eq("id", task_id).eq("org_id", user["org_id"]).execute().data
    if not task_row:
        raise HTTPException(status_code=404, detail="משימה לא נמצאה")
    task = task_row[0]
    meeting_requirements = _meeting_requirements_from_task(task)
    channel = (task.get("message_config") or {}).get("channel") or "email_resend"
    result = _check_meeting_problems(
        user["org_id"], task.get("criteria") or {}, task.get("manual_school_ids"),
        meeting_requirements, channel, task.get("academic_year") or DEFAULT_ACADEMIC_YEAR,
        task.get("meeting_overrides"), task.get("round_id"),
        excluded_school_ids=task.get("excluded_school_ids"),
    )
    if task.get("round_id") and task.get("status") == "scheduled":
        rounds = db.table("meeting_rounds").select("*").eq("id", task["round_id"]).eq("org_id", user["org_id"]).execute().data or []
        if rounds:
            result["round_problems"] = [p["message"] for p in round_conflicts.round_problems(rounds[0], task)]
    return result


@router.get("/{task_id}/advisor-choice-questions")
def get_task_advisor_choice_questions(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """"Which of the card's advisors" questions of an existing task's schools, answered or not —
    for a school a send held back (skip_reason advisor_choice_open), e.g. after a second advisor
    was added to its card. Meeting tasks: _check_meeting_problems' advisor_choice; a general task
    with {booking_link}: _check_contact_problems' (its plain link). Answers are saved through
    PATCH /{task_id}/meeting-overrides/{school_id}."""
    _require_tasks_view(user)
    db = get_admin_client()
    task = _get_task_or_404(db, task_id, user["org_id"])
    year = task.get("academic_year") or DEFAULT_ACADEMIC_YEAR
    message_config = task.get("message_config") or {}
    if task.get("is_meeting_task"):
        check = _check_meeting_problems(
            user["org_id"], task.get("criteria") or {}, task.get("manual_school_ids"),
            _meeting_requirements_from_task(task), message_config.get("channel") or "email_resend", year,
            task.get("meeting_overrides"), task.get("round_id"), excluded_school_ids=task.get("excluded_school_ids"),
        )
    elif "{booking_link}" in (message_config.get("body_template") or ""):
        check = _check_contact_problems(
            user["org_id"], task.get("criteria") or {}, task.get("manual_school_ids"),
            message_config.get("recipient_role") or "meeting_coordinator", message_config.get("channel") or "email_resend",
            False, None, year, task.get("excluded_school_ids"),
            needs_booking_link=True, meeting_overrides=task.get("meeting_overrides"),
        )
    else:
        return {"schools": []}
    members = set(task.get("matched_school_ids") or [])
    return {"schools": [
        {"school_id": s["school_id"], "school_name": s.get("school_name"), "advisor_choice": s["advisor_choice"]}
        for s in check.get("schools") or [] if s.get("advisor_choice") and s["school_id"] in members
    ]}


class MeetingOverrideIn(BaseModel):
    # One of two choices per call: a combined meeting's coordinator...
    meeting_service_type: str | None = None
    coordinator_type: str | None = None  # "gefen" | "current"
    # ...or which of several card advisors a part is for (see ADVISOR_CHOICE_PART_LABELS).
    advisor_choice_key: str | None = None
    advisor_ids: list[str] | None = None


@router.patch("/{task_id}/meeting-overrides/{school_id}")
def set_task_meeting_override(
    task_id: str, school_id: str, body: MeetingOverrideIn, user: Annotated[dict, Depends(get_current_user)],
):
    """Saves the manager's choice of who receives a combined "גפן+שוטף" meeting's link when the
    school's גפן and שוטף coordinators differ, on an already-created task (the 'בעיות' screen of a
    scheduled task that was held back). The wizard sends the same choice in meeting_overrides at
    creation instead. Also saves which of a school's several card advisors of a type a meeting is
    for (advisor_choice_key + advisor_ids, only advisors on that card list), and remembers it on
    the task's round."""
    _require_tasks_manage(user)
    is_advisor_choice = body.advisor_choice_key is not None
    if is_advisor_choice:
        part, _, scope = body.advisor_choice_key.partition("@")
        if part not in ADVISOR_CHOICE_PART_LABELS or scope not in ("", "tichon", "chativa") or not body.advisor_ids:
            raise HTTPException(status_code=400, detail="בחירה לא תקינה")
    elif body.meeting_service_type != "gefen_current" or body.coordinator_type not in ("gefen", "current"):
        raise HTTPException(status_code=400, detail="בחירה לא תקינה")
    db = get_admin_client()
    task_rows = (
        db.table("org_tasks").select("id, meeting_overrides, round_id")
        .eq("id", task_id).eq("org_id", user["org_id"]).execute().data
    )
    if not task_rows:
        raise HTTPException(status_code=404, detail="משימה לא נמצאה")
    school_rows = db.table("schools").select("id").eq("id", school_id).eq("org_id", user["org_id"]).execute().data
    if not school_rows:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    overrides = dict(task_rows[0].get("meeting_overrides") or {})
    school_overrides = dict(overrides.get(school_id) or {})
    if is_advisor_choice:
        card_ids: set[str] = set()
        for t in ("gefen", "current") if part == "gefen_current" else (part,):
            card_ids |= {r["advisor_id"] for r in db.table(_TYPED_ADVISOR_TABLES[t]).select("advisor_id").eq("school_id", school_id).execute().data or []}
        if not set(body.advisor_ids) <= card_ids:
            raise HTTPException(status_code=400, detail="היועץ אינו מוגדר כיועץ מלווה בבית הספר")
        choice = {body.advisor_choice_key: list(dict.fromkeys(body.advisor_ids))}
        school_overrides["advisor_choices"] = {**(school_overrides.get("advisor_choices") or {}), **choice}
    else:
        type_override = dict(school_overrides.get(body.meeting_service_type) or {})
        type_override["coordinator_type"] = body.coordinator_type
        school_overrides[body.meeting_service_type] = type_override
    overrides[school_id] = school_overrides
    db.table("org_tasks").update({"meeting_overrides": overrides}).eq("id", task_id).execute()
    if is_advisor_choice:
        _merge_round_advisor_choices(db, user["org_id"], task_rows[0].get("round_id"), {school_id: choice})
    return {"ok": True}


SELF_SCHEDULED_LINK_CLOSED_MESSAGE = "אין צורך לקבוע פגישה דרך קישור זה — היועץ/ת יתאמו איתכם את הפגישה ישירות. תודה!"
NOT_NEEDED_LINK_CLOSED_MESSAGE = "אין צורך לקבוע פגישה דרך קישור זה. תודה!"


def _range_part_not_needed(range_row: dict, excluded_parts: list[str] | None) -> bool:
    """A request asking for a part the round no longer needs from the school — a combined
    גפן+שוטף request too when either part is (its other part, if still missing, is asked again)."""
    return bool(excluded_parts) and any(p in excluded_parts for p in task_logic.meeting_parts(range_row.get("service_type")))


def _drop_self_scheduled_ranges(db, task_id: str, exclusions: dict, part_exclusions: dict | None = None,
                                school_id: str | None = None) -> int:
    """Removes from the task's links every request not booked yet whose advisors all book it
    themselves (booking_requests.range_is_self_scheduled), or that asks for a part the round no
    longer needs from that school (part_exclusions, "פגישה לא נדרשת בסבב"), so the school is no
    longer offered it and reconcile_booked_ranges never reopens it (it only reads keys still in
    date_ranges). A link left with no request is closed (closed_message). Booked requests stay:
    they record what was booked. school_id limits it to one school's links. Returns how many
    requests were removed."""
    if not exclusions and not part_exclusions:
        return 0
    q = db.table("meeting_booking_tokens").select("id, school_id, date_ranges, booked_ranges, closed_message").eq("task_id", task_id)
    if school_id:
        q = q.eq("school_id", school_id)
    tokens = q.execute().data or []
    removed = 0
    for t in tokens:
        ranges = t.get("date_ranges") or []
        if t.get("closed_message") or not ranges:
            continue
        booked = set(t.get("booked_ranges") or [])
        not_needed = (part_exclusions or {}).get(str(t.get("school_id")))
        dropped = [r for r in ranges if r.get("key") not in booked and (
            booking_requests.range_is_self_scheduled(r, exclusions) or _range_part_not_needed(r, not_needed))]
        if not dropped:
            continue
        kept = [r for r in ranges if r not in dropped]
        patch: dict = {"date_ranges": kept}
        if not kept:
            self_only = all(booking_requests.range_is_self_scheduled(r, exclusions) for r in dropped)
            patch["closed_message"] = SELF_SCHEDULED_LINK_CLOSED_MESSAGE if self_only else NOT_NEEDED_LINK_CLOSED_MESSAGE
        db.table("meeting_booking_tokens").update(patch).eq("id", t["id"]).execute()
        removed += len(dropped)
    return removed


@router.patch("/{task_id}/advisor-exclusions")
def set_task_advisor_exclusions(
    task_id: str, body: AdvisorExclusionsIn, user: Annotated[dict, Depends(get_current_user)],
):
    """Replaces the "יועצים שקובעים לעצמם" list of an existing meeting task — e.g. one created
    before the list existed, or whose round's list changed since ("עדכן לפי הסבב" in
    RoundDashboard). Stamped like _prepare_meeting_conditions does at creation, so progress, sends
    and the pre-check follow it at once; the requests its links still offer for excluded advisors
    are removed (_drop_self_scheduled_ranges). The audience (matched_school_ids) is unchanged: a
    school left with nothing to ask counts as done (task_logic.expand_for_school_detail)."""
    _require_tasks_manage(user)
    db = get_admin_client()
    task = _get_task_or_404(db, task_id, user["org_id"])
    if not task.get("is_meeting_task"):
        raise HTTPException(status_code=400, detail="המשימה אינה משימת פגישות")
    cleaned = _org_advisor_exclusions(user["org_id"], body.advisor_exclusions)
    criteria = copy.deepcopy(task.get("success_criteria") or {})
    if task.get("round_id"):
        rounds = db.table("meeting_rounds").select("*").eq("id", task["round_id"]).eq("org_id", user["org_id"]).execute().data or []
        if rounds and round_conflicts.missing_exclusions(rounds[0], cleaned):
            raise HTTPException(status_code=422, detail="הרשימה חייבת לכלול את היועצים שהסבב מגדיר כ\"קובעים לעצמם\"")
    for g in criteria.get("groups") or []:
        for c in g.get("conditions") or []:
            if c.get("type") != "meeting":
                continue
            c.pop("exclude_advisor_ids", None)
            c.pop("also_matches_types", None)
            if cleaned:
                c["advisor_exclusions"] = cleaned
            else:
                c.pop("advisor_exclusions", None)
    patch = {"advisor_exclusions": cleaned or None, "success_criteria": criteria}
    db.table("org_tasks").update(patch).eq("id", task_id).eq("org_id", user["org_id"]).execute()
    removed = _drop_self_scheduled_ranges(db, task_id, cleaned)
    try:
        task_logic.recompute_task_status_and_cache(db, user["org_id"], {**task, **patch})
    except Exception as exc:
        logger.warning("set_task_advisor_exclusions progress refresh failed (non-fatal, next cron run): %s", exc)
    return {"advisor_exclusions": cleaned, "removed_requests": removed}


class MeetingProblemRowIn(BaseModel):
    school_id: str
    school_name: str
    symbol: str | None = None
    authority: str | None = None
    kind: str  # "coordinator" | "participant" | "advisor" | "duration"
    detail: str | None = None  # role (participant) or meeting_service_type (advisor/duration)


class ExportMissingMeetingsIn(BaseModel):
    rows: list[MeetingProblemRowIn]


_MEETING_PROBLEM_KIND_LABELS = {
    "coordinator": "אחראי/ת תיאום פגישות חסר/ה", "participant": "איש קשר חסר",
    "advisor": "יועץ מבצע חסר", "duration": "משך פגישה חסר",
    "coordinator_conflict": "אחראי/ת תיאום שונה לגפן ולשוטף",
    "missing_service_type": "לא הוגדר סוג שירות בכרטיס",
    "missing_field_days": "אין ימי שטח ליועץ בטווח (פגישה פיזית)",
    "advisor_choice": "יותר מיועץ מלווה אחד — לא נבחר עבור מי הפגישה",
    "advisor_pending": "יועץ מלווה טרם הוגדר",
}


@router.post("/meetings/export-missing")
def export_missing_meetings(body: ExportMissingMeetingsIn, user: Annotated[dict, Depends(get_current_user)]):
    """Excel export of the TaskMeetingResolutionModal's unified problem list — one row per
    issue (a school can appear more than once if it has several gaps), mirrors
    export_missing_contacts' pattern."""
    _require_tasks_manage(user)
    wb = Workbook()
    ws = wb.active
    ws.title = "בעיות תיאום פגישה"
    ws.sheet_view.rightToLeft = True
    ws.append(["שם מוסד", "סמל מוסד", "בעלות", "סוג בעיה", "פרט"])
    for r in body.rows:
        kind_label = _MEETING_PROBLEM_KIND_LABELS.get(r.kind, r.kind)
        if r.kind == "advisor_choice":
            detail_label = r.detail or ""
        elif r.kind in ("advisor", "duration", "advisor_pending"):
            detail_label = _MEETING_TYPE_LABELS.get(r.detail, r.detail)
        elif r.kind == "participant":
            detail_label = _PARTICIPANT_ROLE_LABELS.get(r.detail, r.detail)
        else:
            detail_label = ""
        ws.append([r.school_name, r.symbol, r.authority, kind_label, detail_label])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = "בתי_ספר_עם_בעיות_תיאום_פגישה.xlsx"
    encoded_name = urllib.parse.quote(filename)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=\"missing-meetings.xlsx\"; filename*=UTF-8''{encoded_name}"},
    )


_STAGE_SCOPE_VALUES = {"tichon", "chativa", "both", "separate"}


def _prepare_meeting_conditions(success_criteria: dict | None, org_id: str, advisor_exclusions: dict | None = None) -> None:
    """Prepares a new task's meeting conditions in place. Stamps each with
    explicit_stage_scope_only, the coverage rule of task_logic.stage_scope_is_covered: only new
    tasks get it, so a task created before that rule never changes its results after the fact.
    Validates stage_scope_by_school: every value must be a known choice, and a default stage_scope
    must exist because it's what any school without an entry receives. Keys are narrowed to this
    org's active six-year schools, so a stored override can never refer to another org's school.
    Schools that merely left the audience stay valid: a scheduled task re-evaluates its audience."""
    for g in (success_criteria or {}).get("groups") or []:
        for c in g.get("conditions") or []:
            if c.get("type") == "meeting":
                c["explicit_stage_scope_only"] = True
                # Physical/remote decides how a new meeting is offered, never whether one held the
                # other way counts (task_logic._matching_meetings) — the round's and booking page's rule.
                c["count_any_meeting_type"] = True
                # Always from the cleaned task-level list (never trusted from the condition body).
                c.pop("exclude_advisor_ids", None)
                c.pop("also_matches_types", None)
                c.pop("school_part_exclusions", None)  # from the round only (_stamp_round_plan)
                c.pop("school_part_additions", None)
                c.pop("added_by_round", None)
                c.pop("gefen_current_same_split", None)  # גפן+שוטף choices: from the round only
                c.pop("gefen_current_split_by_school", None)
                if advisor_exclusions:
                    c["advisor_exclusions"] = advisor_exclusions
                else:
                    c.pop("advisor_exclusions", None)
                # "יומן יעיל" — required in the wizard; a creator that doesn't send them (older
                # clients, the agent) gets the original earliest-slot behavior.
                if c.get("min_free_window_minutes") is not None and c["min_free_window_minutes"] not in slot_policy.MIN_FREE_WINDOW_OPTIONS:
                    raise HTTPException(status_code=422, detail="ערך לא תקין בשאלה \"שמירה על יומן יעיל\"")
                if c.get("start_grid_minutes") is not None and c["start_grid_minutes"] not in slot_policy.START_GRID_OPTIONS:
                    raise HTTPException(status_code=422, detail="ערך לא תקין בשאלה \"שעת התחלה של הפגישה\"")
                c["ask_advisor_choice"] = True  # see MeetingRequirementIn.ask_advisor_choice
                if c.get("participant_source") not in (None, "roles", "card"):
                    raise HTTPException(status_code=422, detail="ערך לא תקין בשאלה \"משתתפים מצד בית הספר\"")
                if c.get("participant_source") == "card" and not c.get("participant_roles"):
                    # "עדיפות 2" is what a school with no fixed participants for the type gets.
                    raise HTTPException(status_code=422, detail="יש לבחור את מי להזמין בבתי ספר שלא הוגדרו להם משתתפים קבועים")
                if c.get("use_field_days"):
                    c["meeting_type"] = "physical"  # field days are for in-person meetings only
                if c.get("meeting_service_type") == task_logic.BY_SERVICE:
                    if c.get("gefen_current_split") not in task_logic.GEFEN_CURRENT_SPLIT_VALUES:
                        raise HTTPException(status_code=422, detail="יש לבחור איך לקבוע לבתי ספר גפן+שוטף עם יועצים שונים")
                    # Each school's advisor and length come from its own card, per meeting type.
                    c["advisor_mode"], c["advisor_ids"] = "default", []
                    c["duration_mode"], c["duration_minutes"] = "default", None
    conditions = [
        c for g in (success_criteria or {}).get("groups") or [] for c in g.get("conditions") or []
        if c.get("type") == "meeting" and c.get("stage_scope_by_school")
    ]
    if not conditions:
        return
    for c in conditions:
        if c.get("stage_scope") not in _STAGE_SCOPE_VALUES:
            raise HTTPException(status_code=422, detail="יש לבחור אפשרות עבור בתי הספר השש-שנתיים שלא נבחרו בהתאמה האישית")
        overrides = c["stage_scope_by_school"]
        if not isinstance(overrides, dict) or not set(overrides.values()) <= _STAGE_SCOPE_VALUES:
            raise HTTPException(status_code=422, detail="בחירת חטיבה לא תקינה בהתאמה האישית")
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("schools").select("id")
                .eq("org_id", org_id).eq("stage", "sheshshnati").eq("status", "active")
                .execute().data or []
            )
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("_prepare_meeting_conditions attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
            else:
                logger.error("_prepare_meeting_conditions failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    allowed = {r["id"] for r in rows}
    for c in conditions:
        c["stage_scope_by_school"] = {sid: scope for sid, scope in c["stage_scope_by_school"].items() if sid in allowed}


def _task_by_client_request_id(org_id: str, client_request_id: str | None) -> dict | None:
    if not client_request_id:
        return None
    try:
        rows = (
            get_admin_client().table("org_tasks").select("*")
            .eq("org_id", org_id).eq("client_request_id", client_request_id).execute().data or []
        )
        return rows[0] if rows else None
    except Exception as exc:
        logger.warning("_task_by_client_request_id failed (non-fatal): %s", exc)
        return None


def _round_task_with_name(org_id: str, round_id: str | None, name: str, exclude_task_id: str | None = None) -> dict | None:
    """Another task of the same round (whatever its status) holding exactly this name, ignoring
    spaces at its ends. The caller raises the 409: a repeated create may be its own task."""
    if not round_id:
        return None
    for attempt in range(2):
        try:
            rows = (
                get_admin_client().table("org_tasks").select("id, name")
                .eq("org_id", org_id).eq("round_id", round_id).execute().data or []
            )
            match = next((t for t in rows if t["id"] != exclude_task_id and (t.get("name") or "").strip() == name.strip()), None)
            if not match:
                return None
            full = get_admin_client().table("org_tasks").select("*").eq("id", match["id"]).eq("org_id", org_id).execute().data
            return full[0] if full else None
        except Exception as exc:
            if attempt == 0:
                logger.warning("_round_task_with_name attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
            else:
                logger.error("_round_task_with_name failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


def _round_name_lock(round_id: str | None):
    """Held around the final name check + write, so two tasks of a round saved at the same moment
    (on any worker) can't both pass the check — booking_lock.py."""
    return booking_lock.booking_locks([f"round-task-name:{round_id}"]) if round_id else nullcontext()


def _repeated_round_create(org_id: str, round_id: str | None, name: str, client_request_id: str | None) -> dict | None:
    """409 when the name is taken in the round. The one exception is a task the same wizard already
    created (an earlier click, saved since create_task's first check): it is returned."""
    same_name = _round_task_with_name(org_id, round_id, name)
    if same_name and not (client_request_id and same_name.get("client_request_id") == client_request_id):
        raise _task_name_taken(name)
    return same_name


def _task_name_taken(name: str) -> HTTPException:
    return HTTPException(status_code=409, detail={
        "code": "task_name_taken",
        "message": f'השם "{name.strip()}" כבר תפוס על ידי משימה אחרת בסבב הזה. יש להגדיר שם אחר למשימה.',
    })


@router.post("/")
def create_task(body: TaskCreateIn, user: Annotated[dict, Depends(get_current_user)]):
    """Round-2 redesign: creation now immediately queues messages to whoever matches (see
    plan "יצירת משימה = שליחה מיידית") — the old flow only computed matched_school_ids and
    left sending to a separate manual click. The interactive contact-resolution flow
    (TaskContactResolutionModal, driven by POST /tasks/contacts/check) runs client-side
    BEFORE this endpoint is called, so by the time we get here the manager has already
    resolved/skipped/completed missing contacts — this endpoint doesn't need to know about
    that flow, it just queues to whatever final audience it's given."""
    _require_tasks_manage(user)
    client_request_id = str(body.client_request_id) if body.client_request_id else None
    existing = _task_by_client_request_id(user["org_id"], client_request_id)
    if existing:
        return {**existing, "missing_contact_school_ids": []}
    criteria = body.criteria.model_dump()
    manual_ids = body.manual_school_ids
    if not (criteria.get("groups") or manual_ids):
        raise HTTPException(status_code=422, detail="יש לבחור קריטריון סינון או לבחור בתי ספר ידנית")
    success_criteria = body.success_criteria.model_dump() if body.success_criteria else None
    advisor_exclusions = _org_advisor_exclusions(user["org_id"], body.advisor_exclusions)
    _prepare_meeting_conditions(success_criteria, user["org_id"], advisor_exclusions)

    round_members = _round_member_ids(get_admin_client(), user["org_id"], body.round_id, body.include_open_requests)
    existing = _repeated_round_create(user["org_id"], body.round_id, body.name, client_request_id)
    if existing:
        return {**existing, "missing_contact_school_ids": []}
    _require_inside_round(get_admin_client(), user["org_id"], body.round_id, success_criteria if body.is_meeting_task else None,
                          advisor_exclusions)
    _stamp_round_plan(get_admin_client(), user["org_id"], body.round_id, success_criteria)
    meeting_overrides = _clean_request_caps(_clean_override_advisor_choices(get_admin_client(), user["org_id"], body.meeting_overrides))

    scheduled_for_dt = _parse_dt(body.scheduled_for)
    is_future_scheduled = bool(scheduled_for_dt and scheduled_for_dt > datetime.now(timezone.utc))
    if is_future_scheduled:
        matched_school_ids = []
        status = "scheduled"
    else:
        matched = task_logic.find_matching_schools(user["org_id"], criteria, body.academic_year, manual_school_ids=manual_ids)
        excluded = set(body.excluded_school_ids or [])
        matched_school_ids = [m["school_id"] for m in matched if m["school_id"] not in excluded
                              and (round_members is None or m["school_id"] in round_members)]
        if advisor_exclusions:
            self_scheduled = _self_scheduled_school_ids(
                get_admin_client(), {"success_criteria": success_criteria, "academic_year": body.academic_year},
                matched_school_ids,
            )
            matched_school_ids = [sid for sid in matched_school_ids if sid not in self_scheduled]
        status = "active"

    channel = body.message_config.channel
    if not is_future_scheduled and channel == "email_outlook" and len(matched_school_ids) > OUTLOOK_SEND_WARN_THRESHOLD and not body.confirm_outlook_limit:
        raise HTTPException(status_code=409, detail={
            "outlook_limit_exceeded": True,
            "message": (
                f"פעולה זו תשלח {len(matched_school_ids)} מיילים דרך Outlook הארגוני, מעל לסף האזהרה "
                f"המוגדר ({OUTLOOK_SEND_WARN_THRESHOLD}). מגבלות Microsoft בפועל: עד 30 הודעות "
                f"בדקה ועד 10,000 נמענים ביום (משותף לכל השליחות בארגון, לא רק למשימה זו)."
            ),
            "count": len(matched_school_ids),
            "threshold": OUTLOOK_SEND_WARN_THRESHOLD,
        })

    task = None
    with _round_name_lock(body.round_id):
        existing = _repeated_round_create(user["org_id"], body.round_id, body.name, client_request_id)
        if existing:
            return {**existing, "missing_contact_school_ids": []}
        for attempt in range(2):
            try:
                db = get_admin_client()
                row = (
                    db.table("org_tasks")
                    .insert({
                        "org_id": user["org_id"],
                        "created_by": user["id"],
                        "name": body.name.strip(),
                        "status": status,
                        "criteria": criteria,
                        "matched_school_ids": matched_school_ids,
                        "message_config": body.message_config.model_dump(),
                        "scheduled_for": scheduled_for_dt.isoformat() if is_future_scheduled else None,
                        "academic_year": body.academic_year,
                        "manual_school_ids": manual_ids,
                        "success_criteria": success_criteria,
                        "track_success": body.track_success,
                        "is_meeting_task": body.is_meeting_task,
                        "meeting_overrides": meeting_overrides,
                        "excluded_school_ids": list(dict.fromkeys(body.removed_school_ids or [])) or None,
                        "round_id": body.round_id,
                        "round_include_open_requests": bool(body.round_id and body.include_open_requests),
                        "advisor_exclusions": advisor_exclusions or None,
                        "client_request_id": client_request_id,
                    })
                    .execute()
                )
                task = row.data[0]
                break
            except Exception as exc:
                # A concurrent identical request won the unique (org_id, client_request_id) index.
                existing = _task_by_client_request_id(user["org_id"], client_request_id)
                if existing:
                    return {**existing, "missing_contact_school_ids": []}
                if attempt == 0:
                    logger.warning("create_task attempt 1 failed: %s — resetting and retrying", exc)
                    reset_admin_client()
                else:
                    logger.error("create_task failed after 2 attempts: %s", exc, exc_info=True)
                    raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    _merge_round_advisor_choices(
        get_admin_client(), user["org_id"], body.round_id,
        {sid: (o or {}).get("advisor_choices") for sid, o in (meeting_overrides or {}).items()},
    )

    missing_contact_school_ids = []
    capacity_held: list = []  # schools held back: an advisor short of time (round_capacity_daily)
    if not is_future_scheduled and len(matched_school_ids) > INLINE_SEND_MAX_SCHOOLS:
        _send_in_background(task, user["org_id"], matched_school_ids, skip_done=body.track_success)
        return {**task, "missing_contact_school_ids": [], "sending_in_background": True}
    if not is_future_scheduled and matched_school_ids:
        if body.track_success:
            # Never send a "please do the thing" reminder to a school that already satisfies
            # success on day one (e.g. a manually-picked school that happens to already have
            # the meeting) — see plan decision #2.
            progress = _progress_for_send(user["org_id"], task)
            send_targets = [r["school_id"] for r in progress["schools"] if not r["done"]]
            _mark_already_done_schools(db, task["id"], matched_school_ids, send_targets)
        else:
            send_targets = matched_school_ids
        if send_targets:
            missing_contact_school_ids, _skipped_broadcast = _queue_messages_for_schools(
                db, task, user["org_id"], send_targets, capacity_held=capacity_held)

    return {**task, "missing_contact_school_ids": missing_contact_school_ids, "capacity_held": capacity_held}


@router.get("/")
def list_tasks(
    user: Annotated[dict, Depends(get_current_user)],
    status: str | None = None,
    is_meeting_task: bool | None = None,
    created_by: str | None = None,
    track_success: bool | None = None,
    has_meeting_send_problems: bool | None = None,
    channel: str | None = None,
    created_from: str | None = None,
    created_to: str | None = None,
    academic_year: str | None = None,
):
    """Redesigned "משימות" table (see plan doc) — the list view is a pure read of stored
    columns (status, cached_total_schools/cached_actions_needed/cached_actions_completed/
    cached_progress_pct), never a live compute_task_progress loop over every org task
    (Architecture Invariant #7). Those cached columns are kept correct by task_logic.
    recompute_task_status_and_cache, called at the mutation touchpoints in this file and every
    5 minutes for all tasks by POST /tasks/recompute-progress. Server-side filters below are all either plain
    column `.eq()`/range chains or (for `channel`, nested inside the message_config JSONB) a
    post-fetch Python filter over the single already org-scoped result set — never a per-row
    query loop."""
    _require_tasks_view(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            query = db.table("org_tasks").select("*").eq("org_id", user["org_id"])
            if status:
                query = query.eq("status", status)
            if is_meeting_task is not None:
                query = query.eq("is_meeting_task", is_meeting_task)
            if created_by:
                query = query.eq("created_by", created_by)
            if track_success is not None:
                query = query.eq("track_success", track_success)
            if has_meeting_send_problems is not None:
                query = query.eq("has_meeting_send_problems", has_meeting_send_problems)
            if created_from:
                query = query.gte("created_at", created_from)
            if created_to:
                query = query.lte("created_at", created_to)
            if academic_year:
                query = query.eq("academic_year", academic_year)
            rows = query.order("created_at", desc=True).execute().data or []
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("list_tasks attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
            else:
                logger.error("list_tasks failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    if channel:
        rows = [r for r in rows if (r.get("message_config") or {}).get("channel") == channel]

    try:
        db = get_admin_client()
        creator_ids = list({r["created_by"] for r in rows if r.get("created_by")})
        names_map = {}
        if creator_ids:
            p_rows = db.table("profiles").select("id, full_name").in_("id", creator_ids).execute().data or []
            names_map = {p["id"]: p["full_name"] for p in p_rows}
        for r in rows:
            r["created_by_name"] = names_map.get(r.get("created_by"))
    except Exception as exc:
        logger.warning("list_tasks creator-name enrichment failed (non-fatal): %s", exc)

    try:
        db = get_admin_client()
        task_ids = [r["id"] for r in rows]
        pins_map = {}
        if task_ids:
            pin_rows = (
                db.table("task_pins").select("task_id, pinned_at")
                .eq("user_id", user["id"]).in_("task_id", task_ids).execute().data or []
            )
            pins_map = {p["task_id"]: p["pinned_at"] for p in pin_rows}
        for r in rows:
            r["pinned_at"] = pins_map.get(r["id"])
    except Exception as exc:
        logger.warning("list_tasks pin enrichment failed (non-fatal): %s", exc)

    return rows


def _get_task_or_404(db, task_id: str, org_id: str) -> dict:
    rows = db.table("org_tasks").select("*").eq("id", task_id).eq("org_id", org_id).execute().data or []
    if not rows:
        raise HTTPException(status_code=404, detail="משימה לא נמצאה")
    return rows[0]


class TaskOptOutIn(BaseModel):
    email: str
    token: str


# Registered before "/{task_id}" (a literal path segment would otherwise be swallowed by
# that catch-all pattern under the same HTTP method — same reason /field-options, /templates,
# /preview etc. all sit above the "/{task_id}" routes too).
@router.patch("/opt-out")
def opt_out_task_contact(body: TaskOptOutIn):
    """Public endpoint (no auth) — same HMAC-token convention as
    signup_router.unsubscribe_marketing/PATCH /signup/unsubscribe. A contact who clicks the
    opt-out link in a task message (only sent to inactive-client contacts, see
    _queue_messages_for_schools) lands here via TaskOptOutPage.jsx and is suppressed from all
    future task messages, across every task, until manually removed from the table."""
    email = body.email.strip().lower()
    expected = task_logic.make_optout_token(email)
    if not hmac.compare_digest(expected, body.token):
        raise HTTPException(status_code=400, detail="קישור לא תקין")
    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("task_opted_out_contacts").upsert({"email": email}, on_conflict="email").execute()
            return {"ok": True}
        except Exception as exc:
            if attempt == 0:
                logger.warning("opt_out_task_contact attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("opt_out_task_contact failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


@router.get("/{task_id}")
def get_task(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_view(user)
    for attempt in range(2):
        try:
            db = get_admin_client()
            task = _get_task_or_404(db, task_id, user["org_id"])
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                logger.warning("get_task attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("get_task failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    progress = task_logic.compute_task_progress(user["org_id"], task, task.get("academic_year") or DEFAULT_ACADEMIC_YEAR)

    # Round-2 redesign: success_criteria is now an independent tree from criteria (targeting).
    # The frontend needs to know the ACTUAL conditions condition_results reflects (whichever
    # tree compute_task_progress walked) to label the results-table columns correctly —
    # describing them from task["criteria"] would show the wrong (targeting) conditions once
    # the two trees diverge. None when track_success is off (no success tree at all).
    effective_success_criteria = None
    if task.get("track_success", True):
        effective_success_criteria = task.get("success_criteria") or task_logic.invert_criteria(task.get("criteria") or {})

    # Real send-status per school (bug #3): org_task_messages.status is already truthful
    # (process_message_queue only marks "sent" after the channel call succeeds) — the gap was
    # that nothing surfaced it to the manager. Non-fatal: a failure here must not break the
    # main progress view (Architecture Invariant #6).
    message_summary = {"queued": 0, "sent": 0, "failed": 0, "pending": 0, "skipped": 0, "outlook_pending": 0}
    try:
        msg_rows = (
            db.table("org_task_messages")
            .select("school_id, status, sent_at, created_at, error, channel, booking_token_id, fallback_used, outlook_sent_at")
            .eq("task_id", task_id)
            .order("created_at", desc=True)
            .execute()
            .data or []
        )
        rows_by_school: dict[str, list[dict]] = {}
        for m in msg_rows:
            rows_by_school.setdefault(m["school_id"], []).append(m)
        # One send can create several messages per school at the same instant (one per
        # coordinator) — the same choice as the round dashboard, never a coin toss.
        latest_by_school = {sid: meeting_rounds.school_request_message(rows) for sid, rows in rows_by_school.items()}

        # Round 7: "link clicked" / "meeting booked" — the two reliable (non-pixel) send-status
        # signals for TaskPanel's tooltip. Batched, not N+1.
        token_ids = list({m["booking_token_id"] for m in latest_by_school.values() if m.get("booking_token_id")})
        tokens_by_id = {}
        if token_ids:
            try:
                token_rows = (
                    db.table("meeting_booking_tokens")
                    .select("id, first_viewed_at, booked_ranges, date_ranges")
                    .in_("id", token_ids).execute().data or []
                )
                tokens_by_id = {t["id"]: t for t in token_rows}
            except Exception as exc:
                logger.warning("get_task booking-token enrichment failed (non-fatal): %s", exc)

        for row in progress["schools"]:
            latest = latest_by_school.get(row["school_id"])
            if not latest:
                row["send_status"] = None
                continue
            send_status = {
                "status": latest["status"],
                "sent_at": latest.get("sent_at"),
                "error": latest.get("error"),
                "channel": latest.get("channel"),
                "link_viewed_at": None,
                "meeting_progress": None,
                # Round 15 — "outlook_pending" means Graph accepted the send but delivery isn't
                # confirmed yet (bounce-check grace window); fallback_used means a bounce was
                # detected and Resend sent it instead.
                "fallback_used": bool(latest.get("fallback_used")),
                "outlook_sent_at": latest.get("outlook_sent_at"),
            }
            token = tokens_by_id.get(latest.get("booking_token_id"))
            if token:
                send_status["link_viewed_at"] = token.get("first_viewed_at")
                total = len(token.get("date_ranges") or [])
                done = len(token.get("booked_ranges") or [])
                # The school's real progress when available — the latest token alone covers just
                # one coordinator's ranges, so a two-coordinator school could read 1/1 of 2.
                counted = [res for res in (row.get("condition_results") or []) if res.get("required_count")]
                if counted:
                    total = sum(res["required_count"] for res in counted)
                    done = sum(min(res["actual_count"] or 0, res["required_count"]) for res in counted)
                send_status["meeting_progress"] = {"done": done, "total": total}
            row["send_status"] = send_status
        for m in latest_by_school.values():
            message_summary["queued"] += 1
            if m["status"] in message_summary:
                message_summary[m["status"]] += 1
    except Exception as exc:
        logger.warning("get_task message-status enrichment failed (non-fatal): %s", exc)

    # Per-school notes/excluded-emails (bugs #9/#10) — non-fatal, same reasoning as above.
    try:
        school_ids = [r["school_id"] for r in progress["schools"]]
        notes_map = _fetch_school_notes_map(db, task_id, school_ids)
        _today = date.today()
        for row in progress["schools"]:
            note_row = notes_map.get(row["school_id"])
            row["note"] = (note_row or {}).get("note")
            row["excluded_emails"] = (note_row or {}).get("excluded_emails") or []
            row["skip_reason"] = (note_row or {}).get("skip_reason")
            row["broadcast_skip"] = {
                "mode": (note_row or {}).get("broadcast_skip_mode"),
                "until": (note_row or {}).get("broadcast_skip_until"),
                "active": _broadcast_skip_active(note_row, _today),
            }
    except Exception as exc:
        logger.warning("get_task notes/exclusions enrichment failed (non-fatal): %s", exc)

    # Self-heals the cached status/progress columns list_tasks reads (see task_logic.
    # recompute_task_status_and_cache) every time a manager actually opens this task — on top
    # of the write-time touchpoints elsewhere, this guarantees the Tasks table can never drift
    # from what this exact detail view is showing for more than one open of the task.
    cache_patch = task_logic.recompute_task_status_and_cache(db, user["org_id"], task)
    if cache_patch:
        task = {**task, **cache_patch}

    return {**task, "progress": progress, "message_summary": message_summary, "effective_success_criteria": effective_success_criteria}


@router.patch("/{task_id}")
def patch_task(task_id: str, body: TaskPatchIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    db = get_admin_client()
    task = _get_task_or_404(db, task_id, user["org_id"])
    patch = {}
    if body.name is not None:
        patch["name"] = body.name.strip()
    if body.status is not None:
        patch["status"] = body.status
    if body.message_config is not None:
        patch["message_config"] = body.message_config.model_dump()
    if not patch:
        return _get_task_or_404(db, task_id, user["org_id"])
    renamed = "name" in patch and patch["name"] != (task.get("name") or "").strip()
    with _round_name_lock(task.get("round_id") if renamed else None):
        if renamed and _round_task_with_name(user["org_id"], task.get("round_id"), patch["name"], exclude_task_id=task_id):
            raise _task_name_taken(patch["name"])
        row = db.table("org_tasks").update(patch).eq("id", task_id).eq("org_id", user["org_id"]).execute()
    return row.data[0]


@router.delete("/{task_id}")
def delete_task(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    db = get_admin_client()
    _get_task_or_404(db, task_id, user["org_id"])
    db.table("org_tasks").delete().eq("id", task_id).eq("org_id", user["org_id"]).execute()
    return {"ok": True}


def _school_facing_name(school: dict) -> str:
    """{school_name} as the school sees it: the official directory name
    (school_directory.with_official_names), never the org's internal nickname."""
    return school.get("official_name") or school.get("name") or ""


def _render_template(template: str, school: dict, booking_link: str | None = None, opt_out_link: str | None = None,
                      meetings_list: str | None = None, recipient_name: str | None = None,
                      advisor_names: str | None = None, keep_tokens: bool = False) -> str:
    """keep_tokens=True leaves {meetings_list}/{booking_link} untouched in the output — used when
    the caller (_wrap_email_html) still needs to substitute them itself (meetings_list as trusted
    pre-built HTML, booking_link as a styled button rather than a raw URL). {advisor_names} is
    plain text (like {recipient_name}/{school_name}) so it's always substituted directly here,
    regardless of keep_tokens — just the raw comma-joined advisor name(s) ("עם" belongs in the
    template text itself, e.g. "מבוקש לתאם עם {advisor_names} את"). Effectively always non-empty
    for meeting tasks in practice — _build_meeting_ranges refuses to build a booking link at
    all when no advisor resolves for any range, so ranges_data never reaches this function empty."""
    text = (template or "").replace("{school_name}", _school_facing_name(school))
    if "{recipient_name}" in text:
        text = text.replace("{recipient_name}", recipient_name or "")
    if "{advisor_names}" in text:
        text = text.replace("{advisor_names}", advisor_names or "")
    if not keep_tokens:
        if "{meetings_list}" in text:
            text = text.replace("{meetings_list}", meetings_list or "")
        if "{booking_link}" in text:
            text = text.replace("{booking_link}", booking_link or "")
    if opt_out_link:
        text = f"{text}\n\nלהסרה מרשימת התפוצה: {opt_out_link}"
    return text


_EMAIL_BODY_TOKEN_RE = re.compile(r"(\{meetings_list\}|\{booking_link\})")


def _wrap_email_html(rendered_text: str, booking_url: str | None, meetings_list_html: str | None, branded: bool = True) -> str:
    """Wraps a manager-authored body (rendered via _render_template(..., keep_tokens=True), so
    {meetings_list}/{booking_link} are still literal tokens here). Free-text segments are
    HTML-escaped and \\n\\n/\\n converted to real paragraph/line breaks — fixing the long-standing
    bug where plain-text task bodies were sent as literal (unescaped) HTML, so newlines never
    rendered for the recipient. {meetings_list}'s value is trusted, pre-built HTML (from
    booking_logic.format_ranges_html) and is never escaped.

    branded=True (default, used for email_resend) wraps the body in the same branded card used
    by booking_logic.build_direct_coordination_email_html — "גפן AI" header bar + footer.
    branded=False (used for email_outlook) skips that chrome entirely — an Outlook send goes out
    under the actual sender's own name/mailbox and is meant to read as a personal email from
    them, not as automated system mail; the blue "גפן AI" branding looked out of place there
    (confirmed live)."""
    parts = _EMAIL_BODY_TOKEN_RE.split(rendered_text)
    html_parts = []
    for part in parts:
        if part == "{meetings_list}":
            if meetings_list_html:
                html_parts.append(meetings_list_html)
        elif part == "{booking_link}":
            if booking_url:
                html_parts.append(
                    f'<div style="text-align: center; margin: 8px 0 16px 0;">'
                    f'<a href="{booking_url}" style="display: inline-block; background: #0070F3; color: white; '
                    f'font-size: 14px; font-weight: 700; padding: 12px 28px; border-radius: 8px; '
                    f'text-decoration: none;">קביעת מועד</a></div>'
                )
        elif part:
            for paragraph in part.split("\n\n"):
                if not paragraph.strip():
                    continue
                escaped = html.escape(paragraph).replace("\n", "<br/>")
                html_parts.append(f'<p style="margin: 0 0 16px 0; color: #334155; line-height: 1.8;">{escaped}</p>')
    return _email_shell("".join(html_parts), branded)


def _email_shell(body_html: str, branded: bool) -> str:
    if not branded:
        return f"""
<html>
<body dir="rtl" style="font-family: Arial, sans-serif; font-size: 14px; color: #1e293b; margin: 0; padding: 0;">
  {body_html}
</body>
</html>"""

    return f"""
<html>
<body dir="rtl" style="font-family: Arial, sans-serif; font-size: 14px; color: #1e293b;
                       background: #f8fafc; margin: 0; padding: 24px;">
  <div style="max-width: 560px; margin: 0 auto; background: white;
              border-radius: 12px; border: 1px solid #e2e8f0; overflow: hidden;">
    <div style="background: #0070F3; padding: 20px 24px;">
      <p style="margin: 0; color: white; font-size: 14px; font-weight: 700;">גפן AI</p>
    </div>
    <div style="padding: 28px 24px;">{body_html}</div>
    <div style="background: #f1f5f9; padding: 12px 24px; text-align: center;">
      <p style="margin: 0; font-size: 11px; color: #94a3b8;">נשלח אוטומטית מגפן AI</p>
    </div>
  </div>
</body>
</html>"""



def _booking_button_html(booking_url: str) -> str:
    return (
        f'<div style="text-align: center; margin: 8px 0 16px 0;">'
        f'<a href="{html.escape(booking_url, quote=True)}" style="display: inline-block; background: #0070F3; color: white; '
        f'font-size: 14px; font-weight: 700; padding: 12px 28px; border-radius: 8px; '
        f'text-decoration: none;">קביעת מועד</a></div>'
    )


# Inline styles for the formatted (TipTap) body: email clients ignore stylesheets, so each tag
# gets the look it has in the editor (.rich-note in index.css). The tag's own style (colour,
# alignment, font size the user picked) is appended after these, so it wins.
_RICH_EMAIL_STYLES = {
    "p": "margin: 0; line-height: 1.7;",
    "h1": "font-size: 18px; font-weight: 700; margin: 8px 0 5px 0;",
    "h2": "font-size: 16px; font-weight: 700; margin: 7px 0 4px 0;",
    "h3": "font-size: 14px; font-weight: 700; margin: 6px 0 3px 0;",
    "ul": "margin: 4px 0 8px 0; padding: 0 22px 0 0;",
    "ol": "margin: 4px 0 8px 0; padding: 0 22px 0 0;",
    "blockquote": "margin: 6px 0; padding: 5px 10px; border-right: 3px solid #93c5fd; background: #eff6ff; color: #334155;",
    "hr": "border: 0; border-top: 1.5px solid #cbd5e1; margin: 10px 0;",
    "table": "border-collapse: collapse; width: 100%; margin: 6px 0;",
    "th": "border: 1px solid #cbd5e1; padding: 4px 6px; vertical-align: top; background: #f1f5f9; font-weight: 700;",
    "td": "border: 1px solid #cbd5e1; padding: 4px 6px; vertical-align: top;",
    "a": "color: #2563eb; text-decoration: underline;",
    "mark": "padding: 0 2px;",
}
_VOID_TAGS = {"br", "hr", "img", "input", "col"}
_RGB_RE = re.compile(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*[\d.]+\s*)?\)")
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")


def _rgb_to_hex(style: str) -> str:
    """The browser stores picked colours as rgb(r, g, b), which not every Outlook version reads."""
    return _RGB_RE.sub(lambda m: "#%02x%02x%02x" % tuple(min(int(v), 255) for v in m.groups()), style)


class _RichEmailRewriter(HTMLParser):
    """Re-emits already-sanitized TipTap HTML with inline styles, and turns task-list items
    (checkboxes, which no email client can show) into ☐ / ☑ text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip_depth = 0          # inside a task item's <label> (its checkbox)
        self._pending_mark: str | None = None
        self._li_checked = False
        self._task_stack: list[bool] = []  # per open <ul>: is it a task list?

    def _emit_start(self, tag, attrs, self_closing=False):
        attrs = dict(attrs)
        base = _RICH_EMAIL_STYLES.get(tag, "")
        if tag == "mark":
            # A highlight goes out as a <span> with its background: Outlook (Word renderer) and
            # Exchange drop <mark>, so the highlight vanished there (2026-12-25, גפני שלו).
            tag = "span"
            color = (attrs.pop("data-color", None) or "").strip()
            own_style = attrs.get("style") or ""
            if "background" not in own_style:
                bg = color if _HEX_RE.match(color) else "#fef08a"
                attrs["style"] = f"background-color: {bg};" + (f" {own_style}" if own_style else "")
        if tag == "ul" and attrs.get("data-type") == "taskList":
            base = "margin: 4px 0 8px 0; padding: 0; list-style: none;"
        if tag == "div" and attrs.get("data-task-checked") == "true":
            base = "color: #94a3b8; text-decoration: line-through;"
        if tag == "div" and attrs.get("data-type") == "signature":
            # The sender's signature (NoteEmailComposer): set apart by a light line, like Outlook.
            base = "margin-top: 12px; padding-top: 8px; border-top: 1px solid #cbd5e1;"
        own = _rgb_to_hex((attrs.pop("style", None) or "").strip())
        # "color: inherit" (TipTap's highlight) isn't understood by every email client.
        own = re.sub(r"(?:^|(?<=;))\s*color\s*:\s*inherit\s*;?", "", own).strip()
        style = " ".join(x for x in (base, own + (";" if own and not own.endswith(";") else "")) if x)
        attrs.pop("class", None)
        attrs.pop("data-task-checked", None)
        if style:
            attrs["style"] = style
        rendered = "".join(
            f' {k}' if v is None else f' {k}="{html.escape(v, quote=True)}"' for k, v in attrs.items()
        )
        self.out.append(f"<{tag}{rendered}{' /' if self_closing else ''}>")

    def handle_starttag(self, tag, attrs):
        if self._skip_depth:
            if tag not in _VOID_TAGS:
                self._skip_depth += 1
            return
        a = dict(attrs)
        if tag == "ul":
            self._task_stack.append(a.get("data-type") == "taskList")
        if tag == "li" and self._task_stack and self._task_stack[-1]:
            checked = a.get("data-checked") == "true"
            self._pending_mark = "☑" if checked else "☐"
            self._li_checked = checked
        if tag == "label" and self._pending_mark is not None:
            self._skip_depth = 1
            return
        if tag == "div" and self._pending_mark is not None and self._li_checked:
            attrs = list(attrs) + [("data-task-checked", "true")]
        self._emit_start(tag, attrs, self_closing=tag in _VOID_TAGS)
        if tag in ("p", "h1", "h2", "h3") and self._pending_mark is not None:
            self.out.append(f"{self._pending_mark}&nbsp;")
            self._pending_mark = None

    def handle_startendtag(self, tag, attrs):
        if self._skip_depth:
            return
        self._emit_start(tag, attrs, self_closing=True)

    def handle_endtag(self, tag):
        if self._skip_depth:
            if tag not in _VOID_TAGS:
                self._skip_depth -= 1
            return
        if tag in _VOID_TAGS:
            return
        if tag == "ul" and self._task_stack:
            self._task_stack.pop()
        if tag == "li":
            self._pending_mark = None
        self.out.append(f"</{'span' if tag == 'mark' else tag}>")

    def handle_data(self, data):
        if not self._skip_depth:
            self.out.append(html.escape(data, quote=False))


_RICH_BLOCK_TOKEN_RE = re.compile(r"<p\b[^>]*>\s*(\{meetings_list\}|\{booking_link\})\s*</p>")


def _rich_body_to_email_html(rich_body: str, school: dict, *, recipient_name: str | None = None,
                             advisor_names: str | None = None, booking_url: str | None = None,
                             meetings_list_html: str | None = None, opt_out_link: str | None = None) -> str:
    """The email body for a task whose message was written with formatting (message_config.
    body_html, already sanitized when the task was saved). Mirrors _render_template +
    _wrap_email_html for the plain body: the same placeholders, the same meetings block and
    booking button, the same opt-out line — only the free text keeps its formatting. Returns
    the inner HTML; the caller wraps it with _email_shell."""
    def esc(v):
        return html.escape(v or "", quote=False)
    body = (rich_body.replace("{school_name}", esc(_school_facing_name(school)))
            .replace("{recipient_name}", esc(recipient_name))
            .replace("{advisor_names}", esc(advisor_names)))
    rewriter = _RichEmailRewriter()
    rewriter.feed(body)
    rewriter.close()
    out = "".join(rewriter.out)
    # An empty paragraph is a blank line in the editor; email clients collapse it.
    out = re.sub(r"(<p\b[^>]*>)\s*</p>", r"\1<br /></p>", out)

    blocks = {
        "{meetings_list}": meetings_list_html or "",
        "{booking_link}": _booking_button_html(booking_url) if booking_url else "",
    }
    out = _RICH_BLOCK_TOKEN_RE.sub(lambda m: blocks[m.group(1)], out)
    for token, block in blocks.items():
        out = out.replace(token, block)
    if opt_out_link:
        safe = html.escape(opt_out_link, quote=True)
        out += (f'<p style="margin: 16px 0 0 0; font-size: 12px; color: #64748b;">להסרה מרשימת התפוצה: '
                f'<a href="{safe}" style="color: #64748b;">{safe}</a></p>')
    return out

def _first_meeting_condition(criteria: dict) -> dict | None:
    for group in (criteria or {}).get("groups") or []:
        for c in group.get("conditions") or []:
            if c.get("type") == "meeting":
                return c
    return None


PLAIN_LINK_DEFAULT_DAYS = 30


def _plain_booking_link(db, org_id: str, school_id: str, advisor_ids: list[str], criteria: dict | None,
                        service_type: str | None, task_id: str) -> tuple[str, str | None]:
    """A general task's {booking_link} (one that isn't a structured meeting-scheduling task —
    _build_meeting_ranges handles those), on the advisors _plain_link_advisors resolved from the
    school's card. One advisor: the reusable per-(school, advisor) monthly link, as always. Several
    ("כלל היועצים המלווים"): a one-range link with all of them, over the "אין פגישה" filter's dates
    (else the next PLAIN_LINK_DEFAULT_DAYS days) — the monthly link holds a single advisor.
    Returns (link, token id — set only for the multi-advisor link)."""
    meeting_cond = _first_meeting_condition(criteria or {}) or {}
    if len(advisor_ids) == 1:
        months = [meeting_cond["date_from"][:7]] if meeting_cond.get("date_from") else []
        window = {**work_hours.link_window(work_hours.fetch(db, org_id)), "duration_minutes": 60}
        # draft_id is nullable on meeting_booking_tokens (FK -> meeting_booking_drafts, which this
        # generalized Tasks feature intentionally does not create rows in). Passing None reuses/
        # creates a token keyed only on (school, advisor) — reusable whichever task asked for it.
        token_row = booking_token_logic.get_or_create_booking_token(db, org_id, school_id, advisor_ids[0], None, months, window)
        return f"{os.getenv('APP_URL', '')}/book/{token_row['token']}", None
    today = date.today()
    start = max(today, date.fromisoformat(meeting_cond["date_from"][:10])) if meeting_cond.get("date_from") else today
    end = date.fromisoformat(meeting_cond["date_to"][:10]) if meeting_cond.get("date_to") else None
    return multi_advisor_range_link(db, org_id, school_id, advisor_ids, service_type, start, end, 60, task_id)


def multi_advisor_range_link(db, org_id: str, school_id: str, advisor_ids: list[str], service_type: str | None,
                             start: date, end: date | None, duration_minutes: int, task_id: str) -> tuple[str, str]:
    """A one-range booking link offering only times when ALL these advisors are free — the
    "כלל היועצים המלווים" answer of a plain link (general task, "סוכן ניהול"). An end before the
    start (or none) = the next PLAIN_LINK_DEFAULT_DAYS days."""
    start = max(start, date.today())
    if not end or end < start:
        end = start + timedelta(days=PLAIN_LINK_DEFAULT_DAYS)
    range_row = {
        "key": f"r0-{secrets.token_urlsafe(6)}",
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "segments": [{"start_date": start.isoformat(), "end_date": end.isoformat()}],
        "service_type": service_type, "duration_minutes": duration_minutes,
        "label": f"פגישת {_MEETING_TYPE_LABELS.get(service_type, '')}".strip(), "participants": [],
        "advisor_ids": advisor_ids, "meeting_type": "remote", "allow_time_range_search": False,
        "min_free_window_minutes": None, "start_grid_minutes": None, "require_additional_meeting": False,
        "requested_upload_years": None, "stage_scope": None, "explicit_stage_scope_only": False,
    }
    return _mint_meeting_booking_link(db, org_id, school_id, [range_row], task_id)


def _meeting_conditions_from_success_criteria(task: dict) -> list[dict]:
    success_criteria = task.get("success_criteria") or {}
    groups = success_criteria.get("groups") or []
    if not groups:
        return []
    return [c for c in (groups[0].get("conditions") or []) if c.get("type") == "meeting"]


def _coordinator_slot_candidates(school: dict, service_type: str, stage_scope: str | None) -> list[str]:
    """Candidate coordination slots for one meeting range, in preference order — mirrors
    schools_router.py's per-range slot resolution in send_direct_coordination_request. A range
    whose stage_scope spans both divisions ("both"/unset — a single merged meeting) has no one
    well-defined slot; try the תיכון coordinator first, then חט"ב, since one merged meeting can
    only go to a single recipient either way. A combined "גפן+שוטף" meeting may go to either
    division's coordinator (see _resolve_range_coordinator for which one)."""
    if service_type == "gefen_current":
        return (_coordinator_slot_candidates(school, "gefen", stage_scope)
                + _coordinator_slot_candidates(school, "current", stage_scope))
    base = "gefen" if service_type == "takuma" else service_type
    if base == "district" or school.get("stage") != "sheshshnati":
        return [base]
    if stage_scope == "chativa":
        return [f"{base}_beinayim"]
    if stage_scope == "tichon":
        return [f"{base}_tichon"]
    return [f"{base}_tichon", f"{base}_beinayim"]


def _first_slot_coordinator(school: dict, service_type: str, stage_scope: str | None) -> dict | None:
    for slot in _coordinator_slot_candidates(school, service_type, stage_scope):
        c = _schools_router._resolve_meeting_coordinator_for_slot(school, slot)
        if c and c.get("email"):
            return c
    return None


def _same_coordinator(a: dict, b: dict) -> bool:
    return (a.get("email") or "").strip().lower() == (b.get("email") or "").strip().lower()


def _gefen_current_coordinators(school: dict, stage_scope: str | None) -> tuple[dict | None, dict | None]:
    """(גפן coordinator, שוטף coordinator) for one combined-meeting range."""
    return (_first_slot_coordinator(school, "gefen", stage_scope),
            _first_slot_coordinator(school, "current", stage_scope))


COORDINATOR_CONFLICT_MESSAGE = (
    "לפגישת גפן+שוטף נשלחת בקשת תיאום אחת, אבל לגפן ולשוטף מוגדרים בבית הספר אחראי/ות תיאום שונים "
    "— יש לבחור למי לשלוח"
)


def _coordinator_conflict_scope(school: dict, stage_scope: str | None) -> dict | None:
    """A combined "גפן+שוטף" range whose גפן and שוטף coordinators are different people — the
    manager must choose who gets its one link (coordinator_type). None when there is no conflict."""
    gefen_c, current_c = _gefen_current_coordinators(school, stage_scope)
    if not (gefen_c and current_c) or _same_coordinator(gefen_c, current_c):
        return None
    return {
        "stage_scope": stage_scope,
        "gefen": {k: gefen_c.get(k) for k in ("name", "email", "phone", "role_label")},
        "current": {k: current_c.get(k) for k in ("name", "email", "phone", "role_label")},
    }


def _unchosen_coordinator_conflicts(school: dict, ranges_data: list[dict]) -> list[dict] | None:
    """When a school's ranges can't all be given a coordinator ONLY because a combined meeting's
    coordinators differ and nobody chose between them, the conflict scopes (shown to the manager
    as a choice). None when any range lacks a coordinator for another reason (a real missing
    contact). Typically reached when the card changed after the task was created."""
    scopes: list[dict] = []
    for r in ranges_data:
        if _resolve_range_coordinator(school, r):
            continue
        if r.get("service_type") != "gefen_current":
            return None
        stage_scope = r.get("stage_scope") if school.get("stage") == "sheshshnati" else None
        conflict = _coordinator_conflict_scope(school, stage_scope)
        if not conflict:
            return None
        if all(s["stage_scope"] != stage_scope for s in scopes):
            scopes.append(conflict)
    return scopes or None


def _resolve_range_coordinator(school: dict, r: dict) -> dict | None:
    if r["service_type"] == "gefen_current":
        # One combined meeting = one recipient. When the גפן and שוטף coordinators are different
        # people, the manager picks one in TaskMeetingResolutionModal (stored on the range as
        # coordinator_type); without that choice the school is never sent to a guessed person.
        gefen_c, current_c = _gefen_current_coordinators(school, r.get("stage_scope"))
        if gefen_c and current_c and not _same_coordinator(gefen_c, current_c):
            return {"gefen": gefen_c, "current": current_c}.get(r.get("coordinator_type"))
        return gefen_c or current_c
    for slot in _coordinator_slot_candidates(school, r["service_type"], r.get("stage_scope")):
        c = _schools_router._resolve_meeting_coordinator_for_slot(school, slot)
        if c and c.get("email"):
            return c
    return None


def _group_ranges_by_coordinator(school: dict, ranges_data: list[dict]) -> list[dict] | None:
    """Groups a school's meeting ranges by distinct resolved coordinator email, so
    _queue_messages_for_schools can send one message per distinct coordinator instead of
    assuming a single school-wide recipient — mirrors send_direct_coordination_request's
    grouping for the "תיאום ישיר" flow. Returns None if ANY range's coordinator can't be
    resolved (caller treats the whole school as a missing-contact case, same as before)."""
    groups: dict[str, dict] = {}
    for r in ranges_data:
        c = _resolve_range_coordinator(school, r)
        if not c:
            return None
        g = groups.setdefault(c["email"], {"coordinator": c, "ranges": []})
        g["ranges"].append(r)
    return list(groups.values())


_DIVISION_LABELS = {"tichon": "תיכון", "chativa": 'חט"ב', "both": 'תיכון וחט"ב'}


def _build_meeting_ranges(
    school: dict, meeting_conditions: list[dict],
    advisor_map: dict[str, list[str]], duration_row: dict, school_overrides: dict | None = None,
    field_days: dict[str, list[str]] | None = None, field_exempt: set[str] | None = None,
    field_visitors: list[str] | None = None, advisor_choices: dict | None = None,
    card_participants: dict | None = None,
) -> list[dict] | None:
    """Structured, per-meeting-requirement booking link for 'קביעת פגישות' tasks (round 5) —
    mirrors schools_router.send_direct_coordination_request's ranges_data construction
    (label/key building, participants fixed up front), but resolved per-school from each
    meeting requirement's advisor_mode/duration_mode/participant_roles instead of a manager
    interactively picking advisors/participants for one specific school. advisor_map =
    {"gefen":[ids],"current":[ids],"district":[ids]} — that school's typed advisor
    assignments; duration_row = that school's school_year_admin_data row (for
    meeting_duration_gefen/current/district). school_overrides (round 6) =
    {service_type: {"advisor_ids":[...], "duration_minutes": int}} — the task's own
    per-school "קבע אחר לפגישה זו בלבד" overrides (org_tasks.meeting_overrides[school_id]),
    which never get written back to the school's own card. Resolution priority per field:
    condition-level "manual" value (shared by every school) > this school's override > the
    school's own card default. Returns None (falls back to no link in the message) if nothing
    usable could be resolved — should not normally happen since POST /tasks/meetings/check runs
    first and lets the manager fix/override/skip every gap before creation; the 60-minute
    duration fallback below is a defensive last resort only, not a real UX path. Each range
    carries its own resolved advisor_ids (round-7 bug fix — the token-level advisor list used to
    be one flat union shared across every range, so a school booking one meeting type ended up
    inviting every advisor from every OTHER meeting type too; meeting_booking_router.py prefers a
    range's own advisor_ids over the token-level union when present). Token minting is a separate
    step (_mint_meeting_booking_link) so the caller can group ranges by resolved coordinator
    (_group_ranges_by_coordinator) and mint one token per group instead of always one per school.
    advisor_choices = the school's {choice key: [advisor ids]} (_effective_advisor_choices) — which
    of several card advisors of a type a range is for; an unanswered part keeps them all."""
    school_overrides = school_overrides or {}
    valid_conditions = [c for c in meeting_conditions if c.get("meeting_service_type") in _MEETING_TYPE_LABELS]
    type_counts: dict[str, int] = {}
    for c in valid_conditions:
        type_counts[c["meeting_service_type"]] = type_counts.get(c["meeting_service_type"], 0) + 1

    type_seen: dict[str, int] = {}
    ranges_data = []
    advisor_ids_union: list[str] = []
    for c in valid_conditions:
        service_type = c["meeting_service_type"]
        override = school_overrides.get(service_type) or {}
        segments = [
            {"start_date": s["date_from"], "end_date": s["date_to"]}
            for s in (c.get("date_segments") or [])
            if s.get("date_from") and s.get("date_to")
        ]
        if not segments:
            continue
        start_date = min(s["start_date"] for s in segments)
        end_date = max(s["end_date"] for s in segments)
        if c.get("duration_mode") == "manual":
            duration_minutes = c.get("duration_minutes") or 60
        else:
            duration_minutes = override.get("duration_minutes") or _default_duration_minutes(duration_row, service_type)
            if not duration_minutes:
                # A combined meeting with a guessed length would be booked wrong, so it gets no
                # range at all (the pre-check reports the missing field before it gets here).
                if service_type == "gefen_current":
                    continue
                duration_minutes = 60

        # The school's own fixed participants when the condition asks "לפי כרטיס בית הספר"
        # (card_participants = meeting_participants of this school, inherited across years).
        roles, participants_info = _effective_participant_roles(c, school, card_participants)
        stage_scope = task_logic.effective_stage_scope(c, school)
        # Round 16 — "separate" builds TWO independent ranges (one per principal) instead of one
        # merged range with both principals as participants, mirroring StageScopeModal.jsx's
        # existing "שתי פגישות נפרדות" option for the general (non-task) scheduling flow.
        #
        # BUG FIX: a meeting-requirement condition is defined ONCE for the whole task, shared by
        # every matched school — but stage_scope (tichon/chativa/both/separate) only means
        # anything for a six-year school. Without the six-year guard (_range_split_scopes), a task with stage_scope="separate" used to split into two ranges
        # (tichon + chativa) for EVERY matched school, including plain יסודי/other schools that
        # have only one principal — _role_slots_for_school already collapses stage_scope to a
        # single slot for those (same contact either way), so the result was two separate
        # booking requests sent to the SAME person for the SAME meeting. For a non-six-year
        # school, stage_scope is meaningless — always exactly one merged range, regardless of
        # what was selected at the condition level.
        # Whatever the roles: progress requires 2 for any "separate" on a six-year school, and a
        # single range tagged "separate" could never fulfil either division.
        split_scopes = _range_split_scopes(school, stage_scope)

        counted_for_label = False
        for split_scope in split_scopes:
            if split_scope in (c.get("skip_split_scopes") or ()):
                continue  # this division's meeting is already booked (_still_missing_conditions)
            # Advisors per range: a six-year school's two divisions may each have their own
            # (the manager's advisor choice, _chosen_default_advisors).
            if c.get("advisor_mode") == "manual":
                advisor_ids = c.get("advisor_ids")
            elif override.get("advisor_ids"):
                advisor_ids = override["advisor_ids"]
                if service_type == "gefen_current":
                    # A combined meeting's override only fills the side missing from the card
                    # (TaskMeetingResolutionModal), so it joins the card's advisors, not replaces them.
                    advisor_ids = list(dict.fromkeys(_default_advisor_ids(advisor_map, service_type) + override["advisor_ids"]))
            else:
                advisor_ids, _ = _chosen_default_advisors(
                    advisor_map, service_type, c.get("exclude_advisor_ids"), split_scope, advisor_choices,
                )
            # Advisors who book this part themselves (task_logic.apply_advisor_exclusions).
            advisor_ids = [a for a in advisor_ids or [] if a not in (c.get("exclude_advisor_ids") or [])]
            if c.get("advisor_swap"):
                # The round's own advisor for this meeting ("להחיל" of "מה אם" — meeting_rounds.plan_advisors).
                advisor_ids = list(dict.fromkeys(c["advisor_swap"].get(a, a) for a in advisor_ids))
            if not advisor_ids:
                continue
            range_segments, range_start, range_end = segments, start_date, end_date
            held_remotely = False
            label_suffix = c.get("label_suffix")
            if c.get("use_field_days"):
                # A physical meeting is offered only on its visiting advisors' field days (in the same
                # windows); with no visiting advisor (e.g. the שוטף meeting of a separate גפן+שוטף
                # pair where only the גפן advisor goes out) it's held remotely on the regular dates.
                if not _visiting_advisors(advisor_ids, field_exempt, field_visitors):
                    held_remotely = True
                else:
                    windows = [(s["start_date"], s["end_date"]) for s in segments]
                    if c.get("field_day_dates") is not None:
                        # The round assigned this meeting its own field days ("ימי שטח" board): only those.
                        windows = [(d, d) for d in c["field_day_dates"] if any(lo <= d <= hi for lo, hi in windows)]
                    range_segments = _field_day_segments(windows, advisor_ids, field_days or {}, field_exempt, field_visitors) if windows else []
                    for seg in range_segments:
                        # The hours the round gave this day (one-day segments) — meeting_booking_router._day_hours.
                        hours = (c.get("field_day_hours") or {}).get(seg["start_date"]) if seg["start_date"] == seg["end_date"] else None
                        if hours:
                            seg["start_time"], seg["end_time"] = hours[0], hours[1]
                    rest = None if c.get("field_day_dates") is not None else c.get("round_rest")
                    if not range_segments and rest:
                        range_segments = _field_day_segments([(rest["date_from"], rest["date_to"])], advisor_ids, field_days or {}, field_exempt, field_visitors)
                        if range_segments:
                            label_suffix = _window_label(date.fromisoformat(rest["date_from"]), date.fromisoformat(rest["date_to"]))
                    if not range_segments:
                        continue
                    range_start, range_end = range_segments[0]["start_date"], range_segments[-1]["end_date"]

            participants = _build_school_contacts(school, roles, split_scope, service_type)
            if not participants and participants_info["source"] == "card":
                # Nobody of the card's fixed participants can be invited any more (e.g. the card
                # changed after a scheduled task was checked): "עדיפות 2", never a silently dropped meeting.
                participants = _build_school_contacts(school, list(c.get("participant_roles") or []), split_scope, service_type)
            if not participants:
                continue

            if not counted_for_label:
                type_seen[service_type] = type_seen.get(service_type, 0) + 1
                counted_for_label = True
            label = f"פגישת {_MEETING_TYPE_LABELS[service_type]}"
            if type_counts[service_type] > 1:
                label = f"{label} ({type_seen[service_type]})"
            # A six-year school's recipient must see which division each meeting is for: most
            # have one principal for both, so the participants alone don't tell.
            if split_scope in _DIVISION_LABELS:
                label = f"{label} — {_DIVISION_LABELS[split_scope]}"
            if label_suffix:
                label = f"{label} — {label_suffix}"
            range_row = {
                "key": f"r{len(ranges_data)}-{secrets.token_urlsafe(6)}",
                "start_date": range_start, "end_date": range_end, "segments": range_segments,
                "service_type": service_type, "duration_minutes": duration_minutes,
                "label": label, "participants": participants, "advisor_ids": advisor_ids,
                "meeting_type": "remote" if held_remotely else (c.get("meeting_type") or "remote"),
                # Mirrors DirectCoordinationRangeIn.allow_time_range_search — the UI (ConditionGroupsEditor.jsx)
                # blocks saving until this is explicitly answered, so bool(...) here is a defensive
                # fallback for a legacy/malformed condition, not a real UX path.
                "allow_time_range_search": bool(c.get("allow_time_range_search")),
                # "יומן יעיל" (slot_policy) — None keeps the link on the original earliest-slot
                # behavior (meeting_booking_router._uses_slot_policy).
                "min_free_window_minutes": c.get("min_free_window_minutes"),
                "start_grid_minutes": c.get("start_grid_minutes"),
                # "בקש לקבוע פגישה נוספת" — when true, meeting_booking_router.py must not treat
                # a pre-existing meeting as already satisfying this range (the school still gets
                # offered "בחר מועד"), and task_logic.compute_task_progress must not count a
                # pre-existing meeting as fulfilling it either — only one booked through this
                # range's own token counts (see booking_token_id/task_id threading).
                "require_additional_meeting": bool(c.get("require_additional_meeting")),
                # Mirrors DirectCoordinationRangeIn.requested_upload_years — set via
                # ConditionGroupsEditor.jsx when service_type != "current"; null otherwise
                # (resolved lazily from the booked meeting's date, see academic_years.py).
                "requested_upload_years": c.get("requested_upload_years") if service_type != "current" else None,
                # Round 17 — tags this range with which principal slot it's for (or the
                # condition's original stage_scope when not splitting), so the booked `meetings`
                # row can carry it too — without this, two ranges from the same "separate"
                # condition are indistinguishable at the DB level and booking either one
                # incorrectly satisfies (and duplicate-blocks) the other.
                "stage_scope": split_scope,
                # Which live check meeting_booking_router uses for this range — see
                # _prepare_meeting_conditions. Follows the condition, so a resend of an older
                # task keeps that task's own rule.
                "explicit_stage_scope_only": bool(c.get("explicit_stage_scope_only")),
            }
            if c.get("round_plan_request"):
                # One of several requests of a round "לפי תוכנית": open until the school's need in
                # the round is met, however its meetings were booked (meeting_booking_router).
                range_row["round_plan_request"] = True
                range_row["round_id"] = c.get("round_id")
                range_row["round_month"] = c.get("round_month")  # decides physical / remote (round_requests)
            if service_type == "gefen_current" and override.get("coordinator_type"):
                # Which coordinator gets a combined meeting when גפן and שוטף have different
                # ones — see _resolve_range_coordinator.
                range_row["coordinator_type"] = override["coordinator_type"]
            ranges_data.append(range_row)
            for aid in advisor_ids:
                if aid not in advisor_ids_union:
                    advisor_ids_union.append(aid)

    if not ranges_data or not advisor_ids_union:
        return None
    return ranges_data


def _mint_meeting_booking_link(db, org_id: str, school_id: str, ranges_data: list[dict], task_id: str) -> tuple[str, str]:
    """Mints a booking token covering exactly the given ranges (a subset of a school's full
    range list when split across multiple coordinators — see _group_ranges_by_coordinator) and
    returns (booking_link, booking_token_id). task_id tags the token so
    task_logic.compute_task_progress can recognize meetings booked through it — see
    require_additional_meeting in _build_meeting_ranges above."""
    advisor_ids_union = list(dict.fromkeys(aid for r in ranges_data for aid in r.get("advisor_ids") or []))
    token_row = booking_token_logic.create_direct_booking_token(db, org_id, school_id, advisor_ids_union, ranges_data, task_id=task_id)
    return f"{os.getenv('APP_URL', '')}/book/{token_row['token']}", token_row["id"]


def _broadcast_skip_active(note_row: dict | None, today: date) -> bool:
    """Single source of truth for "is this school currently excluded from a broadcast reminder".
    'once'  — always active until it's consumed by the next broadcast send.
    'until' — active while broadcast_skip_until >= today (inclusive).
    'forever' — always.
    Note: this is purely about *reminder delivery* — it has ZERO effect on task
    progress/completion (compute_task_progress / recompute_task_status_and_cache never read it).
    """
    if not note_row:
        return False
    mode = note_row.get("broadcast_skip_mode")
    if mode in ("once", "forever"):
        return True
    if mode == "until":
        u = note_row.get("broadcast_skip_until")
        return bool(u) and str(u)[:10] >= today.isoformat()
    return False


def _fetch_school_notes_map(db, task_id: str, school_ids: list[str]) -> dict[str, dict]:
    """Non-fatal by design at the call sites — a lookup failure here should degrade to
    'no exclusions known' rather than block sending, per Architecture Invariant #6."""
    if not school_ids:
        return {}
    rows = (
        db.table("org_task_school_notes")
        .select("school_id, note, excluded_emails, skip_reason, broadcast_skip_mode, broadcast_skip_until")
        .eq("task_id", task_id)
        .in_("school_id", school_ids)
        .execute()
        .data or []
    )
    return {r["school_id"]: r for r in rows}


# Above this many schools, a send is built and dispatched in the background (_send_in_background)
# and the request returns at once: building each school's booking link and emailing it one by
# one took ~2 minutes for 472 schools (2026-11-12), far past the browser's 45 s timeout — the
# manager saw "failed" while it was still sending, and created the task a second time.
INLINE_SEND_MAX_SCHOOLS = 20
QUEUE_INSERT_CHUNK = 25
# A send of this task still being built/sent (rows pending or sending, due, created this recently)
# blocks another bulk send of it — otherwise a click on "שלח תזכורת" right after creating a large
# task would email every school twice.
SEND_IN_PROGRESS_WINDOW_MINUTES = 15
# Resend's per-second rate limit — a background drain spaces its sends at least this far apart.
BACKGROUND_SEND_MIN_INTERVAL_SECONDS = 0.55
# A message Resend refused for quota stays "pending" with this note; the queue retries it later.
QUOTA_PENDING_NOTE = "מכסת שליחת המיילים היומית מוצתה — ההודעה תישלח אוטומטית כשהמכסה תתחדש"


def _send_message_now(db, org_id: str, school_id: str, channel: str, subject: str, body: str,
                       recipient_email: str | None, recipient_phone: str | None,
                       attachment_keys: list[dict] | None, created_by: str | None = None) -> tuple[str, str | None]:
    """Round-7 — actually dispatches one message through its channel. Shared by
    process_message_queue's cron-drained batches AND _queue_messages_for_schools' own
    immediate-send path below (email_resend/whatsapp no longer wait for the cron at all — see
    that call site's comment for why). Returns ("sent"|"outlook_pending", None) or
    ("failed", error_str); never raises, so callers can always safely write the returned status
    straight into a row. ("quota", note) means Resend's daily/monthly quota is used up: the row
    must stay pending, and the caller stops sending further email in this run.

    Round 15: email_outlook returns "outlook_pending", not "sent" — Graph accepting the send
    only means the request was queued for delivery, not that it arrived (a real bounce/NDR can
    still come back minutes later, confirmed live). The caller (process_message_queue) is
    responsible for later confirming/falling-back via graph_client.find_bounce_for_subject; this
    function itself never blocks waiting for that.

    created_by: the task's creator (org_tasks.created_by) — for email_outlook this is WHOSE
    mailbox actually sends the message. Previously this looked up the school's assigned advisor
    instead (advisor_schools), which sent from a possibly-unrelated, possibly low-reputation/
    newly-created mailbox instead of the (usually senior, established) manager who authored the
    task — confirmed live to be the wrong mailbox. Required for email_outlook; other channels
    ignore it.

    attachment_keys: list of {"key": storage_key, "filename": original_filename} — the display
    filename travels alongside the (ASCII-only) storage key rather than being derived from it
    (round 13.1 — see upload_task_attachment's docstring for why the key can't carry it)."""
    try:
        attachments = None
        if attachment_keys:
            attachments = []
            for a in attachment_keys:
                content = db.storage.from_("check-files").download(a["key"])
                attachments.append({"filename": a.get("filename") or a["key"].rsplit("/", 1)[-1], "content_b64": base64.b64encode(content).decode("ascii")})

        if channel == "email_outlook":
            capability = get_org_mailbox_capability(org_id)
            if not capability["connected"]:
                raise RuntimeError("הארגון אינו מחובר ל-Outlook")
            if not _outlook_daily_count_ok_and_increment(org_id):
                raise RuntimeError("מגבלת השליחה היומית של Outlook הארגוני הושגה להיום — ההודעה תישלח מחר או שכדאי לעבור זמנית לערוץ מייל אחר")
            if not created_by:
                raise RuntimeError("לא ידוע יוצר המשימה לצורך שליחה מ-Outlook")
            graph_client.send_mail_as_advisor(db, org_id, created_by, subject or "", body or "", recipient_email, attachments=attachments)
            return "outlook_pending", None
        elif channel == "whatsapp_twilio":
            whatsapp_twilio.send_whatsapp_message(org_id, recipient_phone, body or "", attachment_keys)
        else:  # email_resend (default)
            send_resend_email(recipient_email, subject or "", body or "", attachments=attachments,
                              org_id=org_id, kind="task")
        return "sent", None
    except ResendQuotaExceeded:
        return "quota", QUOTA_PENDING_NOTE
    except Exception as exc:
        return "failed", str(exc)


def _mark_already_done_schools(db, task_id: str, matched_school_ids: list[str], send_targets: list[str]) -> None:
    """Schools excluded from send_targets because they already satisfied success at the moment
    send_targets was computed (see track_success filtering in create_task/
    _try_activate_scheduled_task) get no org_task_messages row at all — from TaskPanel.jsx's
    point of view that's indistinguishable from "not sent yet"/"missing contact". Persists the
    same skip_reason marker _queue_messages_for_schools already uses for its own skip cases, so
    get_task can surface it and the UI can show "אין צורך" instead of a bare "—"."""
    already_done = set(matched_school_ids) - set(send_targets)
    for school_id in already_done:
        try:
            db.table("org_task_school_notes").upsert(
                {"task_id": task_id, "school_id": school_id, "skip_reason": "already_done"},
                on_conflict="task_id,school_id",
            ).execute()
        except Exception as exc:
            logger.warning("_mark_already_done_schools: failed to persist skip_reason (non-fatal): %s", exc)


def _skip_advisor_pending(db, task: dict, school_id: str, missing: list, preview: dict | None = None,
                          reason: str = "advisor_pending") -> None:
    """A school left out of a send because of its accompanying advisor: "טרם הוגדר"
    (advisor_pending), none on the card for a plain link (no_card_advisor), or 2+ of a type with no
    answer to "which of them" (advisor_choice_open)."""
    missing.append(school_id)
    if preview is not None:
        preview[school_id] = {"skipped": reason}
        return
    try:
        db.table("org_task_school_notes").upsert(
            {"task_id": task["id"], "school_id": school_id, "skip_reason": reason},
            on_conflict="task_id,school_id",
        ).execute()
    except Exception as exc:
        logger.warning("_queue_messages_for_schools: failed to persist skip_reason (non-fatal): %s", exc)


def _open_advisor_choices(school: dict, conditions: list[dict], advisor_map: dict, school_overrides: dict | None,
                          advisor_choices: dict | None) -> list[dict]:
    """"Which of the card's advisors" questions a send must not answer by itself: a condition stamped
    ask_advisor_choice whose part has 2+ card advisors and no answer (task, round or filter) — e.g. a
    second advisor added to the card after the task was created. Mirrors _build_meeting_ranges'
    advisor resolution, so a school is held exactly when its link would offer every advisor."""
    out: list[dict] = []
    for c in conditions:
        t = c.get("meeting_service_type")
        if (not c.get("ask_advisor_choice") or c.get("advisor_mode") == "manual" or c.get("added_by_round")
                or t not in _MEETING_TYPE_LABELS or ((school_overrides or {}).get(t) or {}).get("advisor_ids")):
            continue
        for scope in _range_split_scopes(school, task_logic.effective_stage_scope(c, school)):
            if scope in (c.get("skip_split_scopes") or ()):
                continue
            out += _chosen_default_advisors(advisor_map, t, c.get("exclude_advisor_ids"), scope, advisor_choices)[1]
    return out


def _queue_messages_for_schools(db, task: dict, org_id: str, school_ids: list[str],
                                 scheduled_at: datetime | None = None, send_now: bool = True,
                                 conflicts: dict | None = None, capacity_mode: str = "wait",
                                 capacity_held: list | None = None, preview: dict | None = None,
                                 advisor_choice_held: list | None = None,
                                 no_advisor_held: list | None = None) -> tuple[list[str], list[dict]]:
    """Builds and inserts org_task_messages rows. Returns
    ``(missing_contact_ids, broadcast_skipped)`` where:
    - ``missing_contact_ids`` — school_ids missing the contact info required by the chosen
      channel/recipient_role, or whose resolved recipient is excluded/opted-out (surfaced the
      same way as a missing contact so the manager sees them in the same "couldn't send" list).
    - ``broadcast_skipped`` — ``[{"id", "name"}]`` of schools deliberately skipped because they
      have an active broadcast-reminder exclusion (see _broadcast_skip_active). NOT an error —
      reported so the caller can tell the manager "sent, but N schools were excluded". A 'once'
      exclusion is consumed here (cleared) since this send is its "next broadcast".
    ``capacity_held`` (optional, filled in place) — schools of a round task held back because an
    advisor of their request is short of time that month (round_capacity_daily.short_keys — the
    round's last daily check, minus a manager's "לאפשר בכל זאת"): [{school_id, school_name,
    advisors, months, partial, sent_rest}]. A school whose other requests are fine waits too
    (capacity_mode "wait", one email later), or gets those now ("send_rest"). Not "missing".
    ``conflicts`` (optional, filled in place) — {school_id: {school_id, school_name, scopes}} for
    the missing schools whose only problem is an unchosen גפן/שוטף coordinator (skip_reason
    'coordinator_conflict'); they are still listed in ``missing_contact_ids``.

    Round 7: only email_outlook (real 30/min Graph rate limit) and future-scheduled messages
    (scheduled_at set) actually wait for process-message-queue's cron drain — email_resend and
    whatsapp_twilio have no such constraint and are sent synchronously, right here, exactly
    like the existing "תיאום ישיר" feature already does. Previously every channel queued
    uniformly regardless of rate-limit need, which is what caused a single-school Resend
    message to sit "pending" for however long it took the next GitHub Actions cron tick to
    fire (up to ~5 min nominally, more in practice) instead of sending immediately.

    send_now=False only builds the rows (all "pending") — _send_in_background then drains them
    one by one, so a large send never runs inside a request.

    ``preview`` (a dict, filled in place) = a dry run of the very same steps for a task not
    created yet (POST /tasks/round-requests-preview): nothing is written, no link is minted and
    nothing is sent; each school gets {ranges, coordinators, held_months} or {skipped: reason}."""
    message_config = task.get("message_config") or {}
    recipient_role = message_config.get("recipient_role")
    channel = message_config.get("channel")
    body_template = message_config.get("body_template") or ""
    # Email only — WhatsApp can't show formatting and keeps the plain body_template.
    body_html_template = message_config.get("body_html") or None
    # Both come from the same editor; should they ever disagree on the link / meetings list, the
    # plain body wins rather than sending a request without its link.
    if body_html_template and any(t in body_template and t not in body_html_template
                                  for t in ("{booking_link}", "{meetings_list}")):
        body_html_template = None
    needs_booking_link = "{booking_link}" in body_template
    academic_year = task.get("academic_year") or DEFAULT_ACADEMIC_YEAR

    schools = db.table("schools").select("*").in_("id", school_ids).execute().data or []
    school_directory.with_official_names(db, org_id, schools)
    year_rows = (
        db.table("school_year_admin_data")
        .select("school_id, client_status, meeting_duration_gefen, meeting_duration_current, meeting_duration_district, "
                "meeting_plan")
        .eq("academic_year", academic_year).in_("school_id", school_ids).execute().data or []
    )
    separate_ids = {r["school_id"] for r in year_rows if task_logic.gefen_current_separate(r)}
    inherited_year_admin = resolve_inherited_year_admin(db, school_ids, academic_year)
    client_status_map = {sid: fields.get("client_status") for sid, fields in inherited_year_admin.items()}
    # "לפי סוג שירות בכרטיס" meeting conditions resolve per school from this.
    service_type_map = {sid: fields.get("service_type") for sid, fields in inherited_year_admin.items()}
    duration_map = {r["school_id"]: r for r in year_rows}

    # Only fetched when actually needed — a structured meeting-scheduling task's booking link
    # (round 5) needs each school's typed advisor assignments, batched once here rather than
    # per-school inside the loop below (Architecture Invariant #7 — no N+1 queries).
    is_meeting_task = task.get("is_meeting_task", False)
    meeting_conditions = _meeting_conditions_from_success_criteria(task) if is_meeting_task else []
    meeting_overrides = task.get("meeting_overrides") or {}
    advisor_map: dict[str, dict[str, list[str]]] = {}
    # Any link needs them: also the plain {booking_link} path, for its "טרם הוגדר" check.
    if needs_booking_link:
        for service_type, table_name in _TYPED_ADVISOR_TABLES.items():
            rows = db.table(table_name).select("school_id, advisor_id").in_("school_id", school_ids).execute().data or []
            for r in rows:
                advisor_map.setdefault(r["school_id"], {}).setdefault(service_type, []).append(r["advisor_id"])
        # "takuma" reuses the school's גפן advisor list — see identical comment above.
        for school_id, by_type in advisor_map.items():
            by_type["takuma"] = by_type.get("gefen", [])
    field_days = None
    # A round may mark single meetings as in person, whatever the task's own conditions say.
    if needs_booking_link and (task.get("round_id") or any(c.get("use_field_days") for c in meeting_conditions)):
        candidate_ids = {aid for by_type in advisor_map.values() for ids in by_type.values() for aid in ids}
        candidate_ids |= {aid for c in meeting_conditions for aid in (c.get("advisor_ids") or [])}
        candidate_ids |= {aid for o in meeting_overrides.values() for k, t in (o or {}).items() if k != "advisor_choices" for aid in ((t or {}).get("advisor_ids") or [])}
        field_days = _field_days_by_advisor(db, task["org_id"], list(candidate_ids))
    field_exempt, field_visitors = _round_field_rules(db, task["org_id"], task.get("round_id")) if field_days is not None else (set(), {})
    round_choices = _round_advisor_choices(db, task.get("org_id"), task.get("round_id")) if needs_booking_link else {}
    filter_choices = _task_filter_choices(task) if needs_booking_link else {}
    access_map = _access_advisor_map(db, school_ids) if needs_booking_link and not meeting_conditions else {}
    # "לפי המשתתפים הקבועים בכרטיס בית הספר" — each school's fixed participants (one query; a
    # failure fails the send rather than quietly inviting everyone by "עדיפות 2").
    card_participants = (
        {sid: v["participants"] for sid, v in meeting_participants.effective_for_schools(db, school_ids, academic_year).items()}
        if needs_booking_link and any(c.get("participant_source") == "card" for c in meeting_conditions) else {}
    )
    # What each school already booked — a reminder's link asks only for what's still missing.
    booked = _booked_meetings_for_send(task, org_id, school_ids) if needs_booking_link and meeting_conditions else None
    # A task of a round "לפי תוכנית": each school is asked its own number of meetings, each with its dates.
    plan_round = task_logic.plan_round_for_task(task) if booked is not None else None
    # A task of a round asks only what the round still needs (meeting_rounds.school_rule).
    round_ctx = None
    if task.get("round_id"):
        try:
            round_ctx = meeting_rounds.load_context(db, task["round_id"], org_id)
            if round_ctx and booked is None and needs_booking_link and meeting_conditions:
                raise RuntimeError("the schools' meetings could not be read")
        except Exception as exc:
            logger.error("_queue_messages_for_schools: round lookup failed for task %s: %s", task.get("id"), exc, exc_info=True)
            raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — ההודעות לא נשלחו, נסו שוב בעוד מספר שניות")

    # "שעות ליועצים": the round's lines short of time (none for a round without a check).
    short_lines = round_capacity_daily.short_keys(round_ctx["round"]) if round_ctx else set()
    if capacity_held is None:
        capacity_held = []
    if advisor_choice_held is None:
        advisor_choice_held = []
    if no_advisor_held is None:
        no_advisor_held = []

    try:
        notes_map = _fetch_school_notes_map(db, task["id"], school_ids) if preview is None else {}
    except Exception as exc:
        logger.warning("_queue_messages_for_schools: exclusion lookup failed (non-fatal, treated as no exclusions): %s", exc)
        notes_map = {}

    # Cascade (round-2 redesign) — must match exactly what the pre-creation contact-resolution
    # flow (POST /tasks/contacts/check) showed the manager, or a school that resolved via a
    # fallback role there would fail to find a contact again here at actual send time.
    resolved = {s["id"]: _resolve_recipient_with_cascade(s, recipient_role, is_meeting_task, channel) for s in schools}
    resolved_recipients = {sid: r["recipient"] for sid, r in resolved.items()}
    try:
        opted_out_map = task_logic.opted_out_recipients(
            db, academic_year, {sid: r.get("email") for sid, r in resolved_recipients.items()},
        )
    except Exception as exc:
        logger.warning("_queue_messages_for_schools: opt-out lookup failed (non-fatal, treated as none opted out): %s", exc)
        opted_out_map = {}

    missing = []
    skipped_broadcast = []
    queue_rows = []
    queued_ids: set[str] = set()  # schools that got a message in this send
    quota_hit = False  # Resend quota used up — the remaining rows stay pending for the queue
    _today = date.today()
    for school in schools:
        if meeting_rounds.is_round_closed(round_ctx, task):
            break  # a closed round's tasks send nothing (its endpoints say so: _require_open_round)
        if meeting_rounds.is_out_of_round(round_ctx, task, school["id"]):
            continue
        # Broadcast-reminder exclusion — deliberate manager choice, checked FIRST so an excluded
        # school is never counted as a missing-contact problem and never flips a "בעיות" flag.
        if _broadcast_skip_active(notes_map.get(school["id"]), _today):
            skipped_broadcast.append({"id": school["id"], "name": school.get("name")})
            continue

        ranges_data = None
        held_months = []  # preview only: months of this school's requests held for "שעות ליועצים"
        pending_marked = school.get("advisor_pending_types")
        if needs_booking_link and not meeting_conditions and pending_marked and advisor_pending.pending_types(
                pending_marked, advisor_map.get(school["id"], {})):
            # A plain {booking_link} is built on one advisor's calendar — never for a school whose
            # accompanying advisor is "טרם הוגדר" (it would be whoever added the school).
            _skip_advisor_pending(db, task, school["id"], missing, preview)
            continue
        plain_link_advisors = None
        if needs_booking_link and not meeting_conditions:
            # A plain {booking_link} is built on the card's accompanying advisors of the meeting's type.
            plain_link_advisors, questions = _plain_link_advisors(
                advisor_map.get(school["id"], {}),
                _plain_link_service_type(task.get("criteria"), service_type_map.get(school["id"])),
                _effective_advisor_choices(school["id"], meeting_overrides, None, filter_choices),
            )
            plain_link_advisors = _plain_link_fallback(plain_link_advisors, access_map.get(school["id"]))
            if questions:
                if preview is None:
                    advisor_choice_held.append({"school_id": school["id"], "school_name": school.get("name") or ""})
                _skip_advisor_pending(db, task, school["id"], [], preview, "advisor_choice_open")
                continue
            if not plain_link_advisors:
                # Not a missing contact either: the fix is an advisor on the card, not a contact.
                if preview is None:
                    no_advisor_held.append({"school_id": school["id"], "school_name": school.get("name") or ""})
                _skip_advisor_pending(db, task, school["id"], [], preview, "no_card_advisor")
                continue
        if needs_booking_link and meeting_conditions:
            school_conditions = _school_meeting_conditions(
                meeting_conditions, advisor_map.get(school["id"], {}), service_type_map.get(school["id"]), school["id"],
                school["id"] in separate_ids,
            )
            if _is_self_scheduled(meeting_conditions, school_conditions):
                if preview is not None:
                    preview[school["id"]] = {"skipped": "self_scheduled"}
                continue  # its advisors book every meeting themselves — nothing to request
            if school_conditions and pending_marked:
                blocked = advisor_pending.blocked_parts(
                    [c.get("meeting_service_type") for c in school_conditions if not c.get("added_by_round")],
                    advisor_map.get(school["id"], {}), pending_marked,
                )
                if blocked:
                    # No link for a meeting whose advisor is "טרם הוגדר"; the school's other meetings still go.
                    school_conditions = [c for c in school_conditions if c.get("meeting_service_type") not in blocked]
                    if not school_conditions:
                        _skip_advisor_pending(db, task, school["id"], missing, preview)
                        continue
            if school_conditions and booked is not None:
                school_meetings = booked[0].get(school["id"], [])
                plan_school = booked[2].get(school["id"])
                plan_year_row = booked[3].get(school["id"])
                if plan_round and plan_school:
                    school_conditions = task_logic.apply_combined_split(
                        [meeting_rounds.with_round_plan(plan_round, c, plan_school, school_meetings, plan_year_row)
                         for c in school_conditions])
                if plan_school:
                    rule = meeting_rounds.school_rule(round_ctx, task, plan_school, school_meetings, plan_year_row)
                    school_conditions = [c for c in (meeting_rounds.apply_round_rule(rule, c) for c in school_conditions)
                                         if not meeting_rounds.has_no_dates(c.get("date_segments"), "date_from")]
                school_conditions = _still_missing_conditions(
                    school_conditions, school, school_meetings, booked[1],
                )
                if plan_round and plan_school and school_conditions:
                    school_conditions = _round_plan_requests(
                        plan_round, school_conditions, plan_school, school_meetings, plan_year_row, date.today(),
                    )
                if not school_conditions:
                    if preview is not None:
                        preview[school["id"]] = {"skipped": "booked"}
                    continue  # already booked everything the task asks for — nothing to remind about
            school_choices = _effective_advisor_choices(school["id"], meeting_overrides, round_choices, filter_choices)
            # Not in a dry run ("צור משימה לסבב"): the wizard's pre-check asks these questions next,
            # so the school WILL get its request — the preview must not say it won't.
            if preview is None and school_conditions and _open_advisor_choices(
                    school, school_conditions, advisor_map.get(school["id"], {}), meeting_overrides.get(school["id"]), school_choices):
                # 2+ card advisors of a type and nobody chose — never offer all their calendars by guess.
                # Not a missing contact (its own list): the reply says which schools wait for a choice.
                advisor_choice_held.append({"school_id": school["id"], "school_name": school.get("name") or ""})
                _skip_advisor_pending(db, task, school["id"], [], preview, "advisor_choice_open")
                continue
            ranges_data = school_conditions and _build_meeting_ranges(
                school, school_conditions,
                advisor_map.get(school["id"], {}), duration_map.get(school["id"], {}),
                meeting_overrides.get(school["id"]), field_days, field_exempt, field_visitors.get(school["id"]),
                school_choices, card_participants.get(school["id"]),
            )
            caps = (meeting_overrides.get(school["id"]) or {}).get("request_caps")
            if ranges_data and caps:
                ranges_data = _apply_request_caps(ranges_data, caps)
                if not ranges_data:
                    # The manager asked this school for none of its meetings in this task.
                    if preview is not None:
                        preview[school["id"]] = {"skipped": "capped"}
                    continue
            if ranges_data and round_ctx and ((task.get("round_exceptions") or {}).get(school["id"]) or {}).get("follow_location"):
                # The round moved this school's meeting to in person / remote after it was asked here.
                ranges_data = [r for r in ranges_data if r["meeting_type"] == round_requests.expected_location(
                    round_ctx["round"], school["id"], r.get("advisor_ids"), r)]
                if not ranges_data:
                    continue
            if ranges_data and short_lines and preview is not None:
                held_months = sorted({r.get("round_month") or "" for r in ranges_data
                                      if round_capacity_daily.blocked_range(r, short_lines)})
            elif ranges_data and short_lines:
                held = [round_capacity_daily.blocked_range(r, short_lines) for r in ranges_data]
                if any(held):
                    partial = not all(held)
                    entry = {"school_id": school["id"], "school_name": school.get("name") or "",
                             "advisor_ids": sorted({a for h in held for a in h}),
                             "months": sorted({r.get("round_month") for r, h in zip(ranges_data, held) if h}),
                             "partial": partial, "sent_rest": partial and capacity_mode == "send_rest"}
                    capacity_held.append(entry)
                    if entry["sent_rest"]:
                        ranges_data = [r for r, h in zip(ranges_data, held) if not h]
                    else:
                        try:
                            db.table("org_task_school_notes").upsert(
                                {"task_id": task["id"], "school_id": school["id"], "skip_reason": "capacity_short"},
                                on_conflict="task_id,school_id").execute()
                        except Exception as exc:
                            logger.warning("_queue_messages_for_schools: failed to persist skip_reason (non-fatal): %s", exc)
                        continue
            ranges_data = ranges_data or None
            if ranges_data is None and preview is not None:
                preview[school["id"]] = {"skipped": "incomplete_meeting_config"}
                continue
            if ranges_data is None:
                # Defensive hardening (round 6) — POST /tasks/meetings/check + the resolution
                # modal's blocking gate should make this unreachable in practice, but a school
                # must never receive a message with a dead {booking_link} placeholder.
                missing.append(school["id"])
                try:
                    db.table("org_task_school_notes").upsert(
                        {"task_id": task["id"], "school_id": school["id"], "skip_reason": "incomplete_meeting_config"},
                        on_conflict="task_id,school_id",
                    ).execute()
                except Exception as exc:
                    logger.warning("_queue_messages_for_schools: failed to persist skip_reason (non-fatal): %s", exc)
                continue

        # Build this school's list of (recipient, ranges subset) "sends". A meeting-coordinator
        # recipient on a meeting task with multiple ranges can resolve to MULTIPLE distinct
        # coordinators (e.g. a six-year school with separate תיכון/ביניים contacts) — exactly
        # the scenario the multi-coordinator redesign exists to support, mirroring
        # send_direct_coordination_request's grouping. Every other recipient_role, and
        # meeting-coordinator tasks where every range shares one coordinator, still produce
        # exactly one send, same as before.
        if preview is not None:
            groups = _group_ranges_by_coordinator(school, ranges_data) if ranges_data else None
            preview[school["id"]] = {
                "ranges": ranges_data or [],
                # One email + link per coordinator; None = a coordinator can't be resolved (the
                # meetings check shows how to fix it).
                "coordinators": [{"name": g["coordinator"].get("name"), "email": g["coordinator"].get("email"),
                                  "range_keys": [r["key"] for r in g["ranges"]]} for g in groups] if groups else None,
                "held_months": held_months,
            }
            continue
        if recipient_role == "meeting_coordinator" and ranges_data is not None:
            groups = _group_ranges_by_coordinator(school, ranges_data)
            if groups is None:
                missing.append(school["id"])
                conflict_scopes = _unchosen_coordinator_conflicts(school, ranges_data)
                if conflict_scopes and conflicts is not None:
                    conflicts[school["id"]] = {
                        "school_id": school["id"], "school_name": school.get("name"), "scopes": conflict_scopes,
                    }
                try:
                    db.table("org_task_school_notes").upsert(
                        {"task_id": task["id"], "school_id": school["id"],
                         "skip_reason": "coordinator_conflict" if conflict_scopes else "missing_contact"},
                        on_conflict="task_id,school_id",
                    ).execute()
                except Exception as exc:
                    logger.warning("_queue_messages_for_schools: failed to persist skip_reason (non-fatal): %s", exc)
                continue
            sends = [{"recipient": g["coordinator"], "ranges_data": g["ranges"], "own_opt_out_check": len(groups) > 1} for g in groups]
        else:
            recipient = resolved_recipients[school["id"]]
            if _channel_missing_contact(channel, recipient):
                missing.append(school["id"])
                try:
                    db.table("org_task_school_notes").upsert(
                        {"task_id": task["id"], "school_id": school["id"], "skip_reason": "missing_contact"},
                        on_conflict="task_id,school_id",
                    ).execute()
                except Exception as exc:
                    logger.warning("_queue_messages_for_schools: failed to persist skip_reason (non-fatal): %s", exc)
                continue
            sends = [{"recipient": recipient, "ranges_data": ranges_data, "own_opt_out_check": False}]

        for send in sends:
            recipient = send["recipient"]
            send_ranges = send["ranges_data"]
            recipient_email = (recipient.get("email") or "").strip().lower()
            excluded_emails = {e.lower() for e in (notes_map.get(school["id"], {}).get("excluded_emails") or [])}

            # Multi-coordinator sends weren't covered by the batched opted_out_map computed once
            # above (that map only knows about resolved_recipients' single email per school) —
            # check this send's own email individually. Rare path (only six-year schools with
            # genuinely split coordinators), so the extra per-send query is acceptable.
            is_opted_out = school["id"] in opted_out_map
            if send["own_opt_out_check"] and recipient_email:
                try:
                    is_opted_out = school["id"] in task_logic.opted_out_recipients(db, academic_year, {school["id"]: recipient_email})
                except Exception as exc:
                    logger.warning("_queue_messages_for_schools: per-send opt-out lookup failed (non-fatal): %s", exc)
                    is_opted_out = False

            if recipient_email and is_opted_out:
                missing.append(school["id"])
                try:
                    db.table("org_task_school_notes").upsert(
                        {"task_id": task["id"], "school_id": school["id"], "skip_reason": "opted_out"},
                        on_conflict="task_id,school_id",
                    ).execute()
                except Exception as exc:
                    logger.warning("_queue_messages_for_schools: failed to persist skip_reason (non-fatal): %s", exc)
                continue
            if recipient_email and recipient_email in excluded_emails:
                missing.append(school["id"])
                continue

            opt_out_link = None
            if client_status_map.get(school["id"]) != "active" and recipient_email:
                opt_out_link = f"{APP_URL}/tasks/opt-out?email={recipient_email}&token={task_logic.make_optout_token(recipient_email)}"

            booking_link, booking_token_id = None, None
            if send_ranges:
                booking_link, booking_token_id = _mint_meeting_booking_link(db, org_id, school["id"], send_ranges, task["id"])
            elif needs_booking_link and not meeting_conditions and preview is None:
                booking_link, booking_token_id = _plain_booking_link(
                    db, org_id, school["id"], plain_link_advisors, task.get("criteria"),
                    _plain_link_service_type(task.get("criteria"), service_type_map.get(school["id"])), task["id"],
                )

            # Round 12: the manager's typed body_template is now always what's actually sent — a
            # new {meetings_list} placeholder is substituted with the same per-range date/
            # duration/participants block "תיאום ישיר" already renders (booking_logic.
            # format_ranges_html/format_ranges_text), instead of silently discarding
            # body_template in favor of a fixed HTML template (round 9's behavior). Email
            # channels (Resend/Outlook) get the free text wrapped in the branded HTML card via
            # _wrap_email_html (which also fixes a pre-existing bug where plain-text bodies were
            # sent as literal unescaped HTML, so \n never rendered). WhatsApp doesn't render
            # HTML, so it keeps the plain-text path with plain bullets.
            advisor_names_value = ""
            if send_ranges:
                advisor_ids_for_names = list({aid for r in send_ranges for aid in (r.get("advisor_ids") or [])})
                if advisor_ids_for_names:
                    try:
                        prof_rows = db.table("profiles").select("id, full_name").in_("id", advisor_ids_for_names).execute().data or []
                        names = [p["full_name"] for p in prof_rows if p.get("full_name")]
                        if names:
                            advisor_names_value = ", ".join(names)
                    except Exception as exc:
                        logger.warning("_queue_messages_for_schools: advisor-name lookup failed (non-fatal): %s", exc)

            if channel == "whatsapp_twilio":
                meetings_list_text = format_ranges_text(send_ranges) if send_ranges else None
                body = _render_template(body_template, school, booking_link, opt_out_link,
                                         meetings_list=meetings_list_text, recipient_name=recipient.get("name"),
                                         advisor_names=advisor_names_value)
            elif body_html_template:
                body = _email_shell(_rich_body_to_email_html(
                    body_html_template, school, recipient_name=recipient.get("name"),
                    advisor_names=advisor_names_value, booking_url=booking_link,
                    meetings_list_html=format_ranges_html(send_ranges) if send_ranges else None,
                    opt_out_link=opt_out_link,
                ), branded=(channel != "email_outlook"))
            else:
                meetings_list_html = format_ranges_html(send_ranges) if send_ranges else None
                rendered = _render_template(body_template, school, opt_out_link=opt_out_link,
                                             recipient_name=recipient.get("name"), advisor_names=advisor_names_value,
                                             keep_tokens=True)
                body = _wrap_email_html(rendered, booking_link, meetings_list_html, branded=(channel != "email_outlook"))

            row = {
                "task_id": task["id"],
                "school_id": school["id"],
                "recipient_name": recipient.get("name"),
                "recipient_email": recipient.get("email"),
                "recipient_phone": recipient.get("phone"),
                "recipient_role": recipient_role,
                "channel": channel,
                "subject": _render_template(message_config.get("subject") or "", school),
                "body": body,
                "attachment_keys": message_config.get("attachment_keys") or [],
                "status": "pending",
                "booking_token_id": booking_token_id,
            }
            if scheduled_at:
                row["scheduled_at"] = scheduled_at.isoformat()
            elif send_now and channel != "email_outlook" and not quota_hit:
                status, error = _send_message_now(
                    db, org_id, school["id"], channel, row["subject"], row["body"],
                    row.get("recipient_email"), row.get("recipient_phone"), row.get("attachment_keys"),
                    created_by=task.get("created_by"),
                )
                if status == "quota":
                    quota_hit = True
                    row["error"] = error
                else:
                    row["status"] = status
                    if status == "sent":
                        row["sent_at"] = datetime.now(timezone.utc).isoformat()
                    else:
                        row["error"] = error
            queue_rows.append(row)
            queued_ids.add(row["school_id"])
            if len(queue_rows) >= QUEUE_INSERT_CHUNK:
                # Written as they're built: a large send shows up as "pending" within seconds
                # (and _send_in_running guards against a second send), and a crash mid-way never
                # loses the record of messages already sent inline.
                db.table("org_task_messages").insert(queue_rows).execute()
                queue_rows = []

    if queue_rows:
        db.table("org_task_messages").insert(queue_rows).execute()

    # Consume 'once' exclusions — this broadcast was their "next" one. Cleared for every school
    # in this batch that carried mode='once' (whether or not it ended up skipped above — a
    # done/not-targeted school simply won't be in `school_ids`). Non-fatal.
    once_ids = [s["id"] for s in schools if (notes_map.get(s["id"]) or {}).get("broadcast_skip_mode") == "once"]
    if once_ids:
        try:
            db.table("org_task_school_notes").update(
                {"broadcast_skip_mode": None, "broadcast_skip_until": None},
            ).eq("task_id", task["id"]).in_("school_id", once_ids).execute()
        except Exception as exc:
            logger.warning("_queue_messages_for_schools: failed to consume 'once' exclusions (non-fatal): %s", exc)

    # A school held earlier for its advisor ("which of them" / none) got its message now — its row
    # must stop saying "יש לבחור יועץ" / "אין יועץ מלווה" (TaskDetailContent shows these even after
    # an older send). Non-fatal.
    cleared = [sid for sid in queued_ids
               if (notes_map.get(sid) or {}).get("skip_reason") in ("advisor_choice_open", "no_card_advisor")]
    if cleared and preview is None:
        try:
            db.table("org_task_school_notes").update({"skip_reason": None}).eq("task_id", task["id"]).in_("school_id", cleared).execute()
        except Exception as exc:
            logger.warning("_queue_messages_for_schools: clearing advisor skip notes failed (non-fatal): %s", exc)

    if capacity_held:
        # The advisors' names, for the manager's message.
        try:
            ids = sorted({a for e in capacity_held for a in e["advisor_ids"]})
            names = {p["id"]: p.get("full_name") or p.get("email") or "" for p in
                     db.table("profiles").select("id, full_name, email").in_("id", ids).execute().data or []}
            for e in capacity_held:
                e["advisors"] = [names.get(a, "") for a in e["advisor_ids"]]
        except Exception as exc:
            logger.warning("_queue_messages_for_schools: advisor names failed (non-fatal): %s", exc)
    return missing, skipped_broadcast


def _send_in_running(db, task_id: str) -> bool:
    """True while an immediate send of this task is still going (see SEND_IN_PROGRESS_WINDOW_MINUTES).
    Rows held back for a future time, or left pending for longer (e.g. Resend quota), don't count."""
    now = datetime.now(timezone.utc)
    rows = (
        db.table("org_task_messages").select("id")
        .eq("task_id", task_id).in_("status", ["pending", "sending"])
        .lte("scheduled_at", now.isoformat())
        .gte("created_at", (now - timedelta(minutes=SEND_IN_PROGRESS_WINDOW_MINUTES)).isoformat())
        .limit(1).execute().data or []
    )
    return bool(rows)


def _drain_task_messages(task_id: str) -> None:
    """Sends a task's pending, due, non-Outlook messages one by one — each claimed first, exactly
    like process_message_queue (which stays the backstop: it picks up whatever is left if this
    worker dies, and resets rows stuck in "sending"). Stops at a Resend quota refusal, leaving
    the rest pending. Outlook rows stay with the queue, which paces them for Graph."""
    last_send = 0.0
    while True:
        db = get_admin_client()
        rows = (
            db.table("org_task_messages").select("*")
            .eq("task_id", task_id).eq("status", "pending").neq("channel", "email_outlook")
            .lte("scheduled_at", datetime.now(timezone.utc).isoformat())
            .order("created_at").limit(50).execute().data or []
        )
        progressed = False
        for row in rows:
            if not _schools_router.claim_queue_row(db, "org_task_messages", row["id"], {"claimed_at": datetime.now(timezone.utc).isoformat()}):
                continue
            wait = BACKGROUND_SEND_MIN_INTERVAL_SECONDS - (time.monotonic() - last_send)
            if wait > 0:
                time.sleep(wait)
            outcome = _send_queued_row(db, row)
            last_send = time.monotonic()
            if outcome == "quota":
                return
            progressed = True
        if not progressed:
            return


def _progress_for_send(org_id: str, task: dict) -> dict:
    """The task's progress for deciding who gets a message. Unlike the screen, a failed lookup of
    its round stops the send: without it, schools the round no longer asks would be asked again."""
    try:
        return task_logic.compute_task_progress(
            org_id, task, task.get("academic_year") or DEFAULT_ACADEMIC_YEAR, strict_round=True)
    except Exception as exc:
        logger.error("_progress_for_send failed for task %s: %s", task.get("id"), exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — ההודעות לא נשלחו, נסו שוב בעוד מספר שניות")


OUT_OF_ROUND_MESSAGE = "בית הספר הוצא מהסבב של המשימה — לא נשלחה הודעה"


def _require_open_round(db, task: dict, org_id: str) -> dict | None:
    """The task's round (None = not in one); 409 when it was closed and the task wasn't kept going."""
    if not task.get("round_id"):
        return None
    try:
        rows = db.table("meeting_rounds").select("*").eq("id", task["round_id"]).eq("org_id", org_id).execute().data or []
    except Exception as exc:
        logger.error("round lookup failed for task %s: %s", task.get("id"), exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — ההודעות לא נשלחו, נסו שוב בעוד מספר שניות")
    ctx = {"round": rows[0], "members": set(meeting_rounds.round_school_ids(rows[0]))} if rows else None
    if meeting_rounds.is_round_closed(ctx, task):
        raise HTTPException(status_code=409, detail={
            "message": "הסבב של המשימה סגור — לא נשלחות ממנו הודעות. אפשר לפתוח אותו מחדש ממסך הסבב.", "round_closed": True})
    return ctx


def _send_in_background(task: dict, org_id: str, school_ids: list[str],
                        scheduled_at: datetime | None = None, skip_done: bool = False,
                        capacity_mode: str = "wait") -> None:
    """A send to more than INLINE_SEND_MAX_SCHOOLS schools: builds the messages (booking links
    included) and sends them on a background thread, so the request returns at once.
    skip_done leaves out schools that already meet the task's success condition (as create_task
    does inline). Rows are written before anything is sent, so a send cut short (deploy, crash)
    is finished by process_message_queue — never sent twice."""
    def run():
        try:
            db = get_admin_client()
            targets = school_ids
            if skip_done:
                progress = _progress_for_send(org_id, task)
                targets = [r["school_id"] for r in progress["schools"] if not r["done"]]
                _mark_already_done_schools(db, task["id"], school_ids, targets)
            if targets:
                _queue_messages_for_schools(db, task, org_id, targets, scheduled_at, send_now=False,
                                            capacity_mode=capacity_mode)
            if not scheduled_at:
                _drain_task_messages(task["id"])
        except Exception as exc:
            logger.error("_send_in_background failed for task %s: %s", task.get("id"), exc, exc_info=True)
        finally:
            try:
                task_logic.recompute_task_status_and_cache(get_admin_client(), org_id, task)
            except Exception as exc:
                logger.warning("_send_in_background: status recompute failed (non-fatal): %s", exc)

    # copy_context: a send started in support mode stays in it (support_mode.py — who / what may be sent).
    threading.Thread(target=contextvars.copy_context().run, args=(run,),
                     name=f"task-send-{task.get('id')}", daemon=True).start()


@router.post("/{task_id}/send")
def send_task_bulk(task_id: str, body: SendIn, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    db = get_admin_client()
    task = _get_task_or_404(db, task_id, user["org_id"])
    scheduled_at = _parse_dt(body.scheduled_at)
    round_ctx = _require_open_round(db, task, user["org_id"])

    if body.only_school_ids:
        # Only the task's own schools — _queue_messages_for_schools reads any school id it gets,
        # so an unchecked list could send this org's message to another org's school.
        members = set(task.get("matched_school_ids") or [])
        target_ids = [sid for sid in dict.fromkeys(body.only_school_ids)
                      if sid in members and not meeting_rounds.is_out_of_round(round_ctx, task, sid)]
    else:
        progress = _progress_for_send(user["org_id"], task)
        target_ids = [r["school_id"] for r in progress["schools"] if not r["done"]]

    if not target_ids:
        return {"queued": 0, "missing_contact_school_ids": []}
    if _send_in_running(db, task_id):
        raise HTTPException(status_code=409, detail={
            "send_in_progress": True,
            "message": "שליחת ההודעות של המשימה עדיין מתבצעת — אפשר לשלוח תזכורת אחרי שתסתיים (הסטטוס מתעדכן בטבלה).",
        })

    channel = (task.get("message_config") or {}).get("channel")
    if channel == "email_outlook" and len(target_ids) > OUTLOOK_SEND_WARN_THRESHOLD and not body.confirm_outlook_limit:
        raise HTTPException(status_code=409, detail={
            "outlook_limit_exceeded": True,
            "message": (
                f"פעולה זו תשלח {len(target_ids)} מיילים דרך Outlook הארגוני, מעל לסף האזהרה "
                f"המוגדר ({OUTLOOK_SEND_WARN_THRESHOLD}). מגבלות Microsoft בפועל: עד 30 הודעות "
                f"בדקה ועד 10,000 נמענים ביום (משותף לכל השליחות בארגון, לא רק למשימה זו)."
            ),
            "count": len(target_ids),
            "threshold": OUTLOOK_SEND_WARN_THRESHOLD,
        })

    if len(target_ids) > INLINE_SEND_MAX_SCHOOLS:
        if task.get("needs_outlook_confirmation"):
            db.table("org_tasks").update({"needs_outlook_confirmation": False}).eq("id", task_id).execute()
        _send_in_background(task, user["org_id"], target_ids, scheduled_at, capacity_mode=body.capacity_mode)
        return {"queued": len(target_ids), "missing_contact_school_ids": [], "broadcast_skipped_schools": [],
                "sending_in_background": True}

    conflicts: dict = {}
    capacity_held: list = []
    advisor_choice_held: list = []
    no_advisor_held: list = []
    missing, broadcast_skipped = _queue_messages_for_schools(db, task, user["org_id"], target_ids, scheduled_at,
                                                             conflicts=conflicts, capacity_mode=body.capacity_mode,
                                                             capacity_held=capacity_held, advisor_choice_held=advisor_choice_held,
                                                             no_advisor_held=no_advisor_held)
    queued = (len(target_ids) - len(missing) - len(broadcast_skipped) - len(advisor_choice_held) - len(no_advisor_held)
              - sum(1 for h in capacity_held if not h["sent_rest"]))
    if task.get("needs_outlook_confirmation"):
        # Manual confirmation via this endpoint (the banner's "אשר שליחה" button, see
        # process_scheduled_tasks) resolves the flag regardless of channel — a manager who
        # explicitly clicked send has made their decision either way.
        db.table("org_tasks").update({"needs_outlook_confirmation": False}).eq("id", task_id).execute()
    task_logic.recompute_task_status_and_cache(db, user["org_id"], task)
    if missing:
        missing_contact = [sid for sid in missing if sid not in conflicts]
        raise HTTPException(status_code=409, detail={
            "message": ("לחלק מבתי הספר חסרים פרטי קשר מתאימים לערוץ שנבחר" if missing_contact
                        else COORDINATOR_CONFLICT_MESSAGE),
            "missing_contact_school_ids": missing_contact,
            "coordinator_conflicts": list(conflicts.values()),
            "broadcast_skipped_schools": broadcast_skipped,
            "queued": queued,
            "capacity_held": capacity_held,
            "advisor_choice_held": advisor_choice_held, "no_advisor_held": no_advisor_held,
        })
    return {"queued": queued, "missing_contact_school_ids": [], "broadcast_skipped_schools": broadcast_skipped,
            "capacity_held": capacity_held, "advisor_choice_held": advisor_choice_held, "no_advisor_held": no_advisor_held}


@router.post("/{task_id}/retry-failed")
def retry_failed_messages(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """"שלח שוב לנכשלים": sends the task's failed messages again — the very same rows (same
    recipient, same booking link), not newly built ones, so nobody who was already reached gets
    a second email. Per recipient only the latest failed row is retried, and only when no other
    message of this task reached that recipient; schools that already meet the task's success
    condition are left alone. Sending runs in the background (_drain_task_messages)."""
    _require_tasks_manage(user)
    db = get_admin_client()
    task = _get_task_or_404(db, task_id, user["org_id"])
    _require_open_round(db, task, user["org_id"])
    rows = (
        db.table("org_task_messages")
        .select("id, school_id, recipient_email, recipient_phone, status, created_at")
        .eq("task_id", task_id).order("created_at", desc=True).execute().data or []
    )

    def recipient_key(r):
        return r["school_id"], (r.get("recipient_email") or r.get("recipient_phone") or "").strip().lower()

    reached = {recipient_key(r) for r in rows if r["status"] in ("sent", "outlook_pending", "pending", "sending")}
    done_ids: set[str] = set()
    if task.get("track_success", True):
        progress = _progress_for_send(user["org_id"], task)
        done_ids = {r["school_id"] for r in progress["schools"] if r["done"]}
    retry_ids, seen = [], set()
    for r in rows:  # newest first
        key = recipient_key(r)
        if r["status"] != "failed" or key in reached or key in seen or r["school_id"] in done_ids:
            continue
        seen.add(key)
        retry_ids.append(r["id"])
    if retry_ids:
        db.table("org_task_messages").update({
            "status": "pending", "error": None, "scheduled_at": datetime.now(timezone.utc).isoformat(),
        }).in_("id", retry_ids).eq("status", "failed").execute()
        _send_in_background(task, user["org_id"], [])
    return {"retried": len(retry_ids)}


@router.post("/{task_id}/schools/{school_id}/send")
def send_task_single(task_id: str, school_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_manage(user)
    db = get_admin_client()
    task = _get_task_or_404(db, task_id, user["org_id"])
    if school_id not in set(task.get("matched_school_ids") or []):
        raise HTTPException(status_code=404, detail="בית הספר אינו חלק מהמשימה")

    # A manual per-row send respects an active broadcast-reminder exclusion (does NOT consume a
    # 'once' — consumption is tied to an actual broadcast send). The manager must clear the
    # exclusion in the "החרגות" cell first.
    skip_note = (
        db.table("org_task_school_notes").select("broadcast_skip_mode, broadcast_skip_until")
        .eq("task_id", task_id).eq("school_id", school_id).execute().data or []
    )
    if skip_note and _broadcast_skip_active(skip_note[0], date.today()):
        raise HTTPException(status_code=409, detail={
            "message": "בית הספר מוחרג מתזכורות גורפות — יש להסיר את ההחרגה כדי לשלוח לו תזכורת",
            "broadcast_skipped": True,
            "mode": skip_note[0].get("broadcast_skip_mode"),
        })

    if meeting_rounds.is_out_of_round(_require_open_round(db, task, user["org_id"]), task, school_id):
        raise HTTPException(status_code=409, detail={"message": OUT_OF_ROUND_MESSAGE, "out_of_round": True})

    if task.get("is_meeting_task") and task.get("track_success", True):
        year = task.get("academic_year") or DEFAULT_ACADEMIC_YEAR
        try:
            prefetched = task_logic._fetch_schools_and_meetings(user["org_id"], year, only_school_ids=[school_id])
            progress = task_logic.compute_task_progress(user["org_id"], task, year, prefetched)
            already_done = any(r["school_id"] == school_id and r["done"] for r in progress["schools"])
        except Exception as exc:
            logger.warning("send_task_single: done check failed (non-fatal): %s", exc)
            already_done = False
        if already_done:
            raise HTTPException(status_code=409, detail={
                "message": "בית הספר כבר קבע את כל הפגישות שהתבקשו — לא נשלחה תזכורת",
                "already_done": True,
            })

    conflicts: dict = {}
    capacity_held: list = []
    advisor_choice_held: list = []
    no_advisor_held: list = []
    missing, _skipped_broadcast = _queue_messages_for_schools(db, task, user["org_id"], [school_id], conflicts=conflicts,
                                                              capacity_held=capacity_held,
                                                              advisor_choice_held=advisor_choice_held,
                                                              no_advisor_held=no_advisor_held)
    task_logic.recompute_task_status_and_cache(db, user["org_id"], task)
    if no_advisor_held:
        raise HTTPException(status_code=409, detail={
            "code": "no_card_advisor",
            "message": "לא נשלח: לא מוגדר יועץ מלווה בכרטיס בית הספר, ולכן אין יומן לפתוח עליו קישור. הגדירו יועץ מלווה בכרטיס ושלחו שוב.",
        })
    if advisor_choice_held:
        raise HTTPException(status_code=409, detail={
            "code": "advisor_choice_open", "advisor_choice_held": advisor_choice_held,
            "message": ("לא נשלח: בכרטיס בית הספר מוגדר יותר מיועץ מלווה אחד מאותו סוג, ולא נבחר עם מי "
                        "הפגישה. בחרו ב\"בעיות\" ושלחו שוב."),
        })
    if capacity_held and not capacity_held[0]["sent_rest"]:
        held = capacity_held[0]
        raise HTTPException(status_code=409, detail={
            "code": "capacity_short", "capacity_held": capacity_held,
            "message": (f"לא נשלח: ל{' ול'.join(held.get('advisors') or ['יועץ'])} חסר זמן לפגישות בחודש הזה בסבב. "
                        "אפשר לאשר שליחה בכל זאת בלוח הסבב, באזור \"שעות ליועצים\"."),
        })
    if school_id in conflicts:
        raise HTTPException(status_code=409, detail={
            "message": COORDINATOR_CONFLICT_MESSAGE,
            "coordinator_conflicts": [conflicts[school_id]],
        })
    if missing:
        note_rows = (
            db.table("org_task_school_notes").select("skip_reason")
            .eq("task_id", task_id).eq("school_id", school_id).execute().data or []
        )
        if note_rows and note_rows[0].get("skip_reason") == "opted_out":
            raise HTTPException(status_code=409, detail={
                "message": "בית הספר ביקש הסרה מרשימת התפוצה — ההודעה לא נשלחה, עד ששדה 'סטטוס לקוח' שלו יהפוך ל'פעיל'",
                "opted_out": True,
            })
        raise HTTPException(status_code=409, detail={
            "message": "לבית הספר חסרים פרטי קשר מתאימים לערוץ שנבחר",
            "missing_contact_school_ids": missing,
        })
    return {"ok": True}


class ContactInfoIn(BaseModel):
    email: str | None = None
    phone: str | None = None


@router.put("/{task_id}/schools/{school_id}/contact-info")
def put_school_contact_info(task_id: str, school_id: str, body: ContactInfoIn, user: Annotated[dict, Depends(get_current_user)],
                            background_tasks: BackgroundTasks):
    """Fills in the email/phone for whichever contact role the task's recipient_role actually
    resolves to on this school — needed because 'meeting_coordinator' is an indirection (it
    points at a *different* fixed role per school), so the missing-contact modal can't know
    which schools.<role>_email/<role>_phone column to write to without asking the backend."""
    _require_tasks_manage(user)
    db = get_admin_client()
    task = _get_task_or_404(db, task_id, user["org_id"])
    school_rows = db.table("schools").select("*").eq("id", school_id).eq("org_id", user["org_id"]).execute().data or []
    if not school_rows:
        raise HTTPException(status_code=404, detail="בית הספר לא נמצא")
    school = school_rows[0]

    recipient_role = (task.get("message_config") or {}).get("recipient_role")
    if recipient_role == "meeting_coordinator":
        coordinators = school.get("meeting_coordinators") or {}
        resolved_role = next((v for v in coordinators.values() if v), None) or school.get("meeting_coordinator")
    else:
        resolved_role = recipient_role
    patch = {}
    if resolved_role in _ROLE_CONTACT_FIELDS:
        _name_f, email_f, phone_f = _ROLE_CONTACT_FIELDS[resolved_role]
        if body.email:
            patch[email_f] = body.email.strip()
        if body.phone:
            patch[phone_f] = body.phone.strip()
    elif (resolved_role or "").startswith("extra:"):
        # The coordinator is one of the card's extra contacts ("אנשי קשר נוספים").
        try:
            idx = int(resolved_role.split(":", 1)[1])
        except ValueError:
            idx = -1
        extras = [dict(c) for c in (school.get("extra_contacts") or [])]
        if not 0 <= idx < len(extras):
            raise HTTPException(status_code=422, detail="איש הקשר שמוגדר כאחראי/ת התיאום לא נמצא בפרטי בית הספר — יש לעדכן אותו בכרטיס")
        if body.email:
            extras[idx]["email"] = body.email.strip()
        if body.phone:
            extras[idx]["phone"] = body.phone.strip()
        if body.email or body.phone:
            patch["extra_contacts"] = extras
    else:
        raise HTTPException(status_code=422, detail="לא ניתן לקבוע לאיזה איש קשר לשייך את הפרטים — יש להגדיר קודם 'אחראי/ת לתיאום פגישות' בפרטי בית הספר")
    if patch:
        db.table("schools").update(patch).eq("id", school_id).eq("org_id", user["org_id"]).execute()
        school_activity.log_school_activity(
            db, school_id=school_id, org_id=user["org_id"], actor_id=user["id"],
            source="task_resolution", action="updated", before=school, after=patch,
        )
        _resync_calls_if_phones_changed(background_tasks, user["org_id"], school, patch)
    return {"ok": True, "resolved_role": resolved_role}


class TaskSchoolNoteIn(BaseModel):
    note: str | None = None
    excluded_emails: list[str] | None = None


@router.put("/{task_id}/schools/{school_id}/note")
def put_task_school_note(task_id: str, school_id: str, body: TaskSchoolNoteIn, user: Annotated[dict, Depends(get_current_user)]):
    """Upserts per-(task, school) free-text notes and/or excluded-email addresses. Both fields
    share one row (org_task_school_notes) since they're both small per-task-per-school
    manager-entered annotations — only the fields provided in the body are updated."""
    _require_tasks_manage(user)
    db = get_admin_client()
    _get_task_or_404(db, task_id, user["org_id"])
    patch = {"task_id": task_id, "school_id": school_id, "updated_by": user["id"], "updated_at": "now()"}
    if body.note is not None:
        patch["note"] = body.note
    if body.excluded_emails is not None:
        patch["excluded_emails"] = [e.strip().lower() for e in body.excluded_emails if e.strip()]
    db.table("org_task_school_notes").upsert(patch, on_conflict="task_id,school_id").execute()
    return {"ok": True}


class BroadcastSkipIn(BaseModel):
    mode: str | None = None   # 'once' | 'until' | 'forever' | None (= clear the exclusion)
    until: str | None = None  # 'YYYY-MM-DD' — required when mode == 'until'


@router.put("/{task_id}/schools/{school_id}/broadcast-skip")
def put_broadcast_skip(task_id: str, school_id: str, body: BroadcastSkipIn, user: Annotated[dict, Depends(get_current_user)]):
    """Sets (or clears, mode=None) a per-(task, school) exclusion from broadcast reminder sends.
    Separate from PUT .../note so a NULL can be written explicitly. Purely about reminder
    delivery — never affects task progress/completion."""
    _require_tasks_manage(user)
    if body.mode not in (None, "once", "until", "forever"):
        raise HTTPException(status_code=422, detail="ערך לא חוקי")
    until_val = None
    if body.mode == "until":
        try:
            until_val = date.fromisoformat((body.until or "")[:10])
        except ValueError:
            raise HTTPException(status_code=422, detail="יש לבחור תאריך תקין")
        if until_val < date.today():
            raise HTTPException(status_code=422, detail="התאריך שנבחר כבר עבר")
    db = get_admin_client()
    _get_task_or_404(db, task_id, user["org_id"])
    db.table("org_task_school_notes").upsert(
        {
            "task_id": task_id, "school_id": school_id,
            "broadcast_skip_mode": body.mode,
            "broadcast_skip_until": until_val.isoformat() if until_val else None,
            "updated_by": user["id"], "updated_at": "now()",
        },
        on_conflict="task_id,school_id",
    ).execute()
    return {"ok": True}


class TaskSchoolFilterIn(BaseModel):
    criteria: ConditionsIn


@router.post("/{task_id}/schools/filter")
def filter_task_schools(task_id: str, body: TaskSchoolFilterIn, user: Annotated[dict, Depends(get_current_user)]):
    """Backs the redesigned Tasks table's in-row "סנן בתי ספר" — full parity with every field
    category the audience-criteria builder supports (school/contact/financial/goals/control-
    letters/meetings), which is why this needs a real server-side evaluation rather than a
    client-side filter over already-fetched (partial) row data. Reuses find_matching_schools
    exactly as-is (same evaluate_tree pass over every org school) and intersects the result with
    this task's own matched_school_ids — no duplicated evaluation logic, no per-school-in-a-loop
    queries beyond what find_matching_schools already does for a single compute_task_progress-
    equivalent call. A read (POST only for the criteria body) — open to view-only access too."""
    _require_tasks_view(user)
    db = get_admin_client()
    task = _get_task_or_404(db, task_id, user["org_id"])
    matched_ids = set(task.get("matched_school_ids") or [])
    if not matched_ids:
        return {"school_ids": []}
    academic_year = task.get("academic_year") or DEFAULT_ACADEMIC_YEAR
    all_matches = task_logic.find_matching_schools(user["org_id"], body.criteria.model_dump(), academic_year)
    return {"school_ids": [m["school_id"] for m in all_matches if m["school_id"] in matched_ids]}


@router.post("/{task_id}/pin")
def pin_task(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Personal per-manager pin (task_pins) — floats a task to the very top of the redesigned
    Tasks table regardless of its status tier, visible only to the manager who pinned it."""
    _require_tasks_view(user)
    db = get_admin_client()
    _get_task_or_404(db, task_id, user["org_id"])
    db.table("task_pins").upsert({"task_id": task_id, "user_id": user["id"]}, on_conflict="task_id,user_id").execute()
    return {"ok": True}


@router.delete("/{task_id}/pin")
def unpin_task(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_tasks_view(user)
    db = get_admin_client()
    db.table("task_pins").delete().eq("task_id", task_id).eq("user_id", user["id"]).execute()
    return {"ok": True}


@router.post("/attachments/upload")
async def upload_task_attachment(
    user: Annotated[dict, Depends(get_current_user)],
    file: UploadFile = File(...),
):
    """Round 13 — deliberately NOT scoped to an existing task_id (unlike the old
    /{task_id}/attachments this replaces, the only caller of which was TaskCreateWizard.jsx).
    Task creation queues/sends the first wave of messages immediately (round 2), so the wizard
    must be able to upload attachments and get real storage_keys *before* POST /tasks/ — otherwise
    that first wave goes out with an empty attachment_keys list.

    Round 13.1 fix: the storage_key itself must stay ASCII-only — Supabase Storage rejects keys
    containing non-ASCII characters (confirmed directly: a Hebrew filename raised
    storage3.exceptions.StorageApiError 400 "Invalid key"), which is exactly what a filename in
    Hebrew (routine in this app) produces. The real filename is returned separately in the
    response and threaded through as message_config.attachment_keys' own {key, filename} shape
    (see _send_message_now) instead of being embedded in the storage path."""
    _require_tasks_manage(user)
    db = get_admin_client()

    run_dir = Path(tempfile.mkdtemp(prefix="task_attachment_"))
    try:
        suffix = Path(file.filename or "").suffix
        dest = run_dir / f"attachment{suffix}"
        dest.write_bytes(await file.read())
        storage_key = f"tasks/pending/{secrets.token_hex(8)}{suffix}"
        db.storage.from_("check-files").upload(storage_key, dest.read_bytes())
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)

    return {"storage_key": storage_key, "filename": file.filename}


def _link_has_nothing_open(db, token_id: str) -> bool:
    """True when the message's booking link asks for nothing anymore: closed by the staff, or
    every request already booked or filled by a meeting — by the booking page's own rule
    (_range_blocking_meeting). Non-fatal: False (send as before) on failure."""
    try:
        rows = db.table("meeting_booking_tokens").select("*").eq("id", token_id).execute().data or []
        if not rows:
            return False
        token = rows[0]
        if token.get("closed_message"):
            return True
        _meeting_booking_router._limit_to_round(db, token)
        ranges = token.get("date_ranges") or []
        booked = set(token.get("booked_ranges") or [])
        return bool(ranges) and all(
            r["key"] in booked or _meeting_booking_router._range_blocking_meeting(db, token, r) for r in ranges
        )
    except Exception as exc:
        logger.warning("_link_has_nothing_open failed for token %s (non-fatal, sending): %s", token_id, exc)
        return False


def _held_for_capacity(db, round_id: str, org_id: str, token_id: str) -> bool:
    """A queued message's link asks for a meeting of an advisor short of time that month."""
    rnd = db.table("meeting_rounds").select("id, capacity_snapshot, capacity_overrides").eq("id", round_id).eq("org_id", org_id).execute().data or []
    short = round_capacity_daily.short_keys(rnd[0] if rnd else None)
    if not short:
        return False
    tok = db.table("meeting_booking_tokens").select("date_ranges, booked_ranges").eq("id", token_id).execute().data or []
    if not tok:
        return False
    booked = set(tok[0].get("booked_ranges") or [])
    return any(round_capacity_daily.blocked_range(r, short) for r in tok[0].get("date_ranges") or [] if r.get("key") not in booked)


def _send_queued_row(db, row: dict) -> str:
    """Sends one already-claimed ("sending") org_task_messages row and writes its outcome:
    "sent" | "failed" | "skipped" | "quota" (Resend quota used up — the row goes back to
    "pending" with QUOTA_PENDING_NOTE). Shared by process_message_queue and
    _drain_task_messages. Never raises."""
    try:
        task = db.table("org_tasks").select("org_id, created_by, academic_year, round_id").eq("id", row["task_id"]).execute().data
        org_id = task[0]["org_id"] if task else None
        created_by = task[0]["created_by"] if task else None
        task_academic_year = (task[0].get("academic_year") if task else None) or DEFAULT_ACADEMIC_YEAR
        if not org_id:
            raise ValueError(f"task {row['task_id']} not found for queued message {row['id']}")

        # Belt-and-suspenders re-check (bugs #10/#13): a row can have been queued before an
        # exclusion/opt-out was recorded, or the school's client_status could have changed
        # since queue-time, so this is checked again right before the actual send, not only
        # at queue-time in _queue_messages_for_schools.

        # Broadcast-reminder exclusion — a 'forever'/'until' exclusion may have been added
        # after this row was queued, or an 'until' date may have "activated" between queue
        # time and now (never 'once' — those never enter the queue). No email needed.
        skip_note_rows = (
            db.table("org_task_school_notes").select("broadcast_skip_mode, broadcast_skip_until")
            .eq("task_id", row["task_id"]).eq("school_id", row["school_id"]).execute().data or []
        )
        if skip_note_rows and _broadcast_skip_active(skip_note_rows[0], date.today()):
            db.table("org_task_messages").update({"status": "skipped"}).eq("id", row["id"]).execute()
            return "skipped"

        # Everything its link asks for was booked since it was queued (a scheduled reminder, or a
        # long background send), or the link was closed — sending would only ask again.
        if row.get("booking_token_id") and _link_has_nothing_open(db, row["booking_token_id"]):
            db.table("org_task_messages").update({"status": "skipped"}).eq("id", row["id"]).execute()
            return "skipped"

        # "שעות ליועצים": since it was queued, an advisor of its request turned out short of time
        # that month (the round's daily check) — it doesn't go out; the school is marked like a
        # send-time hold (round_capacity_daily.blocked_range).
        if row.get("booking_token_id") and task[0].get("round_id") and _held_for_capacity(db, task[0]["round_id"], org_id, row["booking_token_id"]):
            db.table("org_task_messages").update({"status": "skipped"}).eq("id", row["id"]).execute()
            try:
                db.table("org_task_school_notes").upsert(
                    {"task_id": row["task_id"], "school_id": row["school_id"], "skip_reason": "capacity_short"},
                    on_conflict="task_id,school_id").execute()
            except Exception as exc:
                logger.warning("_send_queued_row: failed to persist skip_reason (non-fatal): %s", exc)
            return "skipped"

        recipient_email = (row.get("recipient_email") or "").strip().lower()
        if recipient_email:
            is_opted_out = bool(task_logic.opted_out_recipients(
                db, task_academic_year, {row["school_id"]: recipient_email},
            ))
            note_rows = (
                db.table("org_task_school_notes").select("excluded_emails")
                .eq("task_id", row["task_id"]).eq("school_id", row["school_id"]).execute().data or []
            )
            excluded = {e.lower() for e in (note_rows[0].get("excluded_emails") or [])} if note_rows else set()
            if is_opted_out or recipient_email in excluded:
                db.table("org_task_messages").update({"status": "skipped"}).eq("id", row["id"]).execute()
                return "skipped"

        status, error = _send_message_now(
            db, org_id, row["school_id"], row["channel"], row["subject"], row["body"],
            row.get("recipient_email"), row.get("recipient_phone"), row.get("attachment_keys"),
            created_by=created_by,
        )
        if status == "quota":
            db.table("org_task_messages").update({"status": "pending", "error": error}).eq("id", row["id"]).execute()
            return "quota"
        if status == "sent":
            db.table("org_task_messages").update({"status": "sent", "sent_at": "now()", "error": None}).eq("id", row["id"]).execute()
            return "sent"
        if status == "outlook_pending":
            # Round 15 — Graph accepted the send, but that's not confirmed delivery (a bounce
            # can still arrive minutes later). Held in this interim status until
            # process_message_queue's grace-window check confirms it or falls back to Resend.
            db.table("org_task_messages").update({"status": "outlook_pending", "outlook_sent_at": "now()"}).eq("id", row["id"]).execute()
            return "sent"
        logger.warning("_send_queued_row: failed to send row %s: %s", row["id"], error)
        db.table("org_task_messages").update({"status": "failed", "error": error}).eq("id", row["id"]).execute()
        return "failed"
    except Exception as exc:
        logger.warning("_send_queued_row: failed to send row %s: %s", row["id"], exc)
        try:
            db.table("org_task_messages").update({"status": "failed", "error": str(exc)}).eq("id", row["id"]).execute()
        except Exception as log_exc:
            logger.error("_send_queued_row: failed to mark row %s failed: %s", row["id"], log_exc)
        return "failed"


@router.post("/process-message-queue")
def process_message_queue(request: Request):
    """Cron-triggered (same GitHub Actions convention as process-booking-email-queue in
    schools_router.py:2432) — drains a small batch of pending org_task_messages rows."""
    if not CRON_SECRET or request.headers.get("X-Cron-Secret") != CRON_SECRET:
        raise HTTPException(status_code=401, detail="unauthorized")

    db = get_admin_client()
    BATCH_SIZE = 20
    # A row stays "sending" only if the run handling it was killed (e.g. a deploy restarting
    # the backend) — almost always before its message went out, so it goes back to the queue.
    try:
        stuck_before = (datetime.now(timezone.utc) - timedelta(minutes=_schools_router.QUEUE_SENDING_STALE_MINUTES)).isoformat()
        db.table("org_task_messages").update({"status": "pending"}) \
            .eq("status", "sending").lt("claimed_at", stuck_before).execute()
    except Exception as exc:
        logger.warning("process_message_queue: stuck-row recovery failed (non-fatal): %s", exc)
    rows = (
        db.table("org_task_messages")
        .select("*")
        .eq("status", "pending")
        .lte("scheduled_at", datetime.now(timezone.utc).isoformat())
        .order("created_at")
        .limit(BATCH_SIZE)
        .execute()
        .data or []
    )

    sent, failed, skipped = 0, 0, 0
    touched_task_ids: set[str] = set()  # recomputed once each at the end (not per-row — see below)
    last_outlook_send_at = None  # monotonic clock — paces real email_outlook sends only (see
    # OUTLOOK_SEND_MIN_INTERVAL_SECONDS); other channels in the same batch are unaffected.
    quota_hit = False
    for row in rows:
        if quota_hit and row["channel"] == "email_resend":
            continue  # Resend refused for quota earlier in this run — leave it pending
        # Claim the row first (pending → sending, atomically), so two overlapping runs can
        # never both send it.
        if not _schools_router.claim_queue_row(db, "org_task_messages", row["id"], {"claimed_at": datetime.now(timezone.utc).isoformat()}):
            continue
        if row["channel"] == "email_outlook" and last_outlook_send_at is not None:
            # Real pacing (not just the incidental cron-cadence/batch-size protection) —
            # measured from actual elapsed time so Graph's own response latency counts
            # toward the interval instead of stacking on top of a blind sleep.
            wait = OUTLOOK_SEND_MIN_INTERVAL_SECONDS - (time.monotonic() - last_outlook_send_at)
            if wait > 0:
                time.sleep(wait)
        outcome = _send_queued_row(db, row)
        touched_task_ids.add(row["task_id"])
        if row["channel"] == "email_outlook" and outcome != "skipped":
            last_outlook_send_at = time.monotonic()
        if outcome == "quota":
            quota_hit = True
        elif outcome == "skipped":
            skipped += 1
        elif outcome == "failed":
            failed += 1
        else:
            sent += 1

    # Round 15 — second pass: confirm or fall back any Outlook sends that cleared their grace
    # window (find_bounce_for_subject relies on a real NDR that empirically arrives within ~1
    # minute of send, so 5 minutes leaves generous margin without materially delaying
    # confirmation for the common case).
    OUTLOOK_BOUNCE_GRACE_MINUTES = 5
    confirmed, fell_back = 0, 0
    outlook_pending_rows = (
        db.table("org_task_messages")
        .select("*")
        .eq("status", "outlook_pending")
        .lte("outlook_sent_at", (datetime.now(timezone.utc) - timedelta(minutes=OUTLOOK_BOUNCE_GRACE_MINUTES)).isoformat())
        .order("outlook_sent_at")
        .limit(BATCH_SIZE)
        .execute()
        .data or []
    )
    for row in outlook_pending_rows:
        try:
            task = db.table("org_tasks").select("org_id, created_by").eq("id", row["task_id"]).execute().data
            org_id = task[0]["org_id"] if task else None
            created_by = task[0]["created_by"] if task else None
            if not org_id:
                raise ValueError(f"task {row['task_id']} not found for outlook_pending message {row['id']}")
            touched_task_ids.add(row["task_id"])

            if not created_by:
                # Can't check for a bounce without a mailbox to inspect — best-effort finalize.
                db.table("org_task_messages").update({"status": "sent", "sent_at": "now()"}).eq("id", row["id"]).execute()
                confirmed += 1
                continue

            # The message was actually sent from the task creator's own mailbox (see
            # _send_message_now) — so that's whose Inbox the NDR would land in, not the
            # school's assigned advisor's.
            bounced = graph_client.find_bounce_for_subject(db, org_id, created_by, row.get("subject") or "", row["outlook_sent_at"])
            if bounced is None:
                continue  # couldn't check (missing Mail.Read consent / transient error) — retried next tick

            if not bounced:
                db.table("org_task_messages").update({"status": "sent", "sent_at": "now()"}).eq("id", row["id"]).execute()
                confirmed += 1
                continue

            attachments = None
            if row.get("attachment_keys"):
                attachments = []
                for a in row["attachment_keys"]:
                    content = db.storage.from_("check-files").download(a["key"])
                    attachments.append({"filename": a.get("filename") or a["key"].rsplit("/", 1)[-1], "content_b64": base64.b64encode(content).decode("ascii")})
            try:
                send_resend_email(row.get("recipient_email"), row.get("subject") or "", row.get("body") or "", attachments=attachments,
                                  org_id=org_id, kind="task")
                db.table("org_task_messages").update({"status": "sent", "sent_at": "now()", "fallback_used": True}).eq("id", row["id"]).execute()
                fell_back += 1
            except Exception as exc:
                logger.warning("process_message_queue: Outlook bounced and Resend fallback also failed for row %s: %s", row["id"], exc)
                db.table("org_task_messages").update({
                    "status": "failed", "error": f"השליחה נכשלה גם דרך Outlook (bounce) וגם דרך הגיבוי (Resend): {exc}",
                }).eq("id", row["id"]).execute()
                failed += 1
        except Exception as exc:
            logger.warning("process_message_queue: outlook_pending confirmation failed for row %s (non-fatal, retried next tick): %s", row["id"], exc)

    # Recompute status/cache once PER DISTINCT TASK touched in this tick (never per message row —
    # Architecture Invariant #7) — bounded by BATCH_SIZE (<=20 rows across both passes, so at
    # most 20 distinct tasks, typically far fewer).
    if touched_task_ids:
        try:
            touched_tasks = db.table("org_tasks").select("*").in_("id", list(touched_task_ids)).execute().data or []
            for t in touched_tasks:
                task_logic.recompute_task_status_and_cache(db, t["org_id"], t)
        except Exception as exc:
            logger.warning("process_message_queue: batch status/cache recompute failed (non-fatal): %s", exc)

    return {
        "ok": True, "sent": sent, "failed": failed, "skipped": skipped, "batch_size": len(rows),
        "outlook_confirmed": confirmed, "outlook_fallback": fell_back,
    }


def _hold_back_scheduled_task(db, task: dict, meeting_wording: bool) -> dict:
    """Shared false→true/true→false transition + one-time notification logic for both problem
    kinds (meeting-requirement problems and general-task contact problems) — see
    _try_activate_scheduled_task. Reuses the same has_meeting_send_problems boolean column for
    both task types: a given org_tasks row is always exclusively meeting or general, never both,
    so there's no collision risk in sharing one column rather than adding a second."""
    if not task.get("has_meeting_send_problems"):
        db.table("org_tasks").update({"has_meeting_send_problems": True}).eq("id", task["id"]).execute()
        title = (
            "קיימות בעיות שמונעות ביצוע משימה לקביעת פגישות שתוזמנה להיום. אנא היכנס בכדי לפתור אותן."
            if meeting_wording else
            "קיימות בעיות שמונעות ביצוע משימה שתוזמנה להיום. אנא היכנס בכדי לפתור אותן."
        )
        try:
            _schools_router._create_notifications(db, [{
                "recipient_id": task["created_by"],
                "type": "task_send_problems",
                "data": {"title": title, "task_id": task["id"], "task_name": task.get("name")},
            }])
        except Exception as exc:
            logger.warning("_try_activate_scheduled_task: notification failed (non-fatal) for task %s: %s", task["id"], exc)
    return {"activated": False, "has_problems": True}


def _try_activate_scheduled_task(db, task: dict) -> dict:
    """Attempts to activate a single 'scheduled' task whose scheduled_for has arrived (also
    reused for a manager-triggered immediate retry — see /retry-now below). Before activating,
    re-validates whatever would block the send against CURRENT data (not the stale snapshot the
    wizard checked at creation time — this is the whole point: something can have broken in
    between): for meeting-scheduling tasks, coordinator/participant/meeting-default/advisor-
    access problems (_check_meeting_problems); for general tasks, recipient-contact
    resolvability (_check_contact_problems) — the exact same cascade /tasks/contacts/check
    already uses pre-creation, just re-run live. If any matched school currently has a problem,
    activation is held entirely: status stays 'scheduled', nothing is sent to ANY school (not
    just the problem ones), and — only on the false→true transition of has_meeting_send_problems,
    to avoid renotifying every cron tick — a single notification is created for the task's
    creator. Once the underlying data is fixed (via the dedicated 'בעיות' screen for meeting
    tasks, a direct fix on the school card, or /retry-now), the very next call naturally proceeds
    past this check and sends — no separate 'resolved' bookkeeping needed, it self-heals by
    construction. Returns {"activated": bool, "has_problems": bool}."""
    org_id = task["org_id"]

    if task.get("round_id"):
        rounds = db.table("meeting_rounds").select("*").eq("id", task["round_id"]).eq("org_id", org_id).execute().data or []
        if rounds and round_conflicts.round_problems(rounds[0], task):
            # Goes beyond its round (the round changed since) — decided in the round's "בעיות".
            return _hold_back_scheduled_task(db, task, meeting_wording=True)

    if task.get("is_meeting_task"):
        meeting_requirements = _meeting_requirements_from_task(task)
        channel = (task.get("message_config") or {}).get("channel") or "email_resend"
        academic_year = task.get("academic_year") or DEFAULT_ACADEMIC_YEAR
        check = _check_meeting_problems(
            org_id, task.get("criteria") or {}, task.get("manual_school_ids"),
            meeting_requirements, channel, academic_year, task.get("meeting_overrides"), task.get("round_id"),
            excluded_school_ids=task.get("excluded_school_ids"),
        )
        # opted_out-only entries are informational (see _check_meeting_problems) and must never
        # hold back activation on their own — only real coordinator/participants/meeting_defaults/
        # advisor_access problems do.
        if any(_has_blocking_meeting_problem(s) for s in check["schools"]):
            return _hold_back_scheduled_task(db, task, meeting_wording=True)
        elif task.get("has_meeting_send_problems"):
            db.table("org_tasks").update({"has_meeting_send_problems": False}).eq("id", task["id"]).execute()
    else:
        message_config = task.get("message_config") or {}
        recipient_role = message_config.get("recipient_role")
        channel = message_config.get("channel") or "email_resend"
        academic_year = task.get("academic_year") or DEFAULT_ACADEMIC_YEAR
        check = _check_contact_problems(
            org_id, task.get("criteria") or {}, task.get("manual_school_ids"), recipient_role,
            channel, False, None, academic_year, task.get("excluded_school_ids"),
        )
        if any(not s["has_contact"] for s in check["schools"]):
            return _hold_back_scheduled_task(db, task, meeting_wording=False)
        elif task.get("has_meeting_send_problems"):
            db.table("org_tasks").update({"has_meeting_send_problems": False}).eq("id", task["id"]).execute()

    matched = task_logic.find_matching_schools(
        org_id, task.get("criteria") or {}, task.get("academic_year") or DEFAULT_ACADEMIC_YEAR,
        manual_school_ids=task.get("manual_school_ids"),
    )
    round_members = _round_member_ids(db, org_id, task.get("round_id"), bool(task.get("round_include_open_requests")))
    excluded = set(task.get("excluded_school_ids") or [])
    matched_school_ids = [m["school_id"] for m in matched if m["school_id"] not in excluded
                          and (round_members is None or m["school_id"] in round_members)]
    self_scheduled = _self_scheduled_school_ids(db, task, matched_school_ids)
    matched_school_ids = [sid for sid in matched_school_ids if sid not in self_scheduled]
    task["matched_school_ids"] = matched_school_ids
    # Before it turns active: a failed lookup leaves the task scheduled, so the next run tries again.
    progress = _progress_for_send(org_id, task) if matched_school_ids and task.get("track_success", True) else None
    db.table("org_tasks").update({
        "matched_school_ids": matched_school_ids,
        "status": "active",
    }).eq("id", task["id"]).execute()
    task["status"] = "active"

    if matched_school_ids:
        if progress is not None:
            send_targets = [r["school_id"] for r in progress["schools"] if not r["done"]]
            _mark_already_done_schools(db, task["id"], matched_school_ids, send_targets)
        else:
            send_targets = matched_school_ids

        channel = (task.get("message_config") or {}).get("channel")
        if send_targets and channel == "email_outlook" and len(send_targets) > OUTLOOK_SEND_WARN_THRESHOLD:
            db.table("org_tasks").update({"needs_outlook_confirmation": True}).eq("id", task["id"]).execute()
        elif len(send_targets) > INLINE_SEND_MAX_SCHOOLS:
            _send_in_background(task, org_id, send_targets)
        elif send_targets:
            _queue_messages_for_schools(db, task, org_id, send_targets)

    task_logic.recompute_task_status_and_cache(db, org_id, task)
    return {"activated": True, "has_problems": False}


@router.post("/recompute-progress")
def recompute_tasks_progress(request: Request):
    """Keeps every task's status and cached progress current without anyone opening or sending
    anything (primary trigger: Supabase pg_cron job 'tasks-recompute-progress', every 5 minutes;
    .github/workflows/task-progress-recompute.yml is only a backup). Runs on a schedule rather
    than from each write because many paths change the data a task depends on. A failure in one
    org doesn't stop the others, and that org is retried on the next run. Sequential — no
    ThreadPoolExecutor on the shared Supabase client."""
    if not CRON_SECRET or request.headers.get("X-Cron-Secret") != CRON_SECRET:
        raise HTTPException(status_code=403, detail="אין הרשאה")

    for attempt in range(2):
        try:
            db = get_admin_client()
            tasks = db.table("org_tasks").select("*").neq("status", "scheduled").execute().data or []
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("recompute_tasks_progress attempt 1 failed: %s — resetting and retrying", exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("recompute_tasks_progress failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    tasks_by_org: dict[str, list[dict]] = {}
    for t in tasks:
        tasks_by_org.setdefault(t["org_id"], []).append(t)

    # Reopen requests whose meeting was cancelled/postponed/deleted (and close ones a meeting
    # fills) on every live booking link — any org with live links, tasks or not. Before progress,
    # non-fatal per org. See booking_requests.reconcile_booked_ranges.
    reopened_links = 0
    try:
        link_orgs = {
            r["org_id"] for r in get_admin_client().table("meeting_booking_tokens").select("org_id")
            .gt("expires_at", datetime.now(timezone.utc).isoformat()).execute().data or []
        }
    except Exception as exc:
        logger.warning("recompute_tasks_progress: live-link orgs lookup failed (non-fatal): %s", exc)
        link_orgs = set()
    for org_id in link_orgs:
        try:
            reopened_links += booking_requests.reconcile_booked_ranges(get_admin_client(), org_id)
        except Exception as exc:
            logger.warning("reconcile_booked_ranges failed for org %s (retried next run): %s", org_id, exc)

    changed = failed_orgs = 0
    for org_id, org_tasks in tasks_by_org.items():
        try:
            changed += task_logic.refresh_task_progress_for_org(get_admin_client(), org_id, org_tasks)
        except Exception as exc:
            failed_orgs += 1
            logger.warning("recompute_tasks_progress failed for org %s (retried next run): %s", org_id, exc)
    # "סבבי פגישות" list numbers (meeting_rounds.py) — non-fatal per round.
    rounds_changed = 0
    try:
        rounds_changed = meeting_rounds.refresh_round_caches(get_admin_client())
    except Exception as exc:
        logger.warning("recompute_tasks_progress: round cache refresh failed (non-fatal): %s", exc)
    # Daily "בוטלה — טרם נבדקה" alerts (opt-in per org; see cancel_review_alerts.py) — non-fatal.
    try:
        cancel_review = cancel_review_alerts.run_cancel_review_alerts(get_admin_client())
        if cancel_review.get("sent") or cancel_review.get("resolved") or cancel_review.get("failed_orgs"):
            logger.info("recompute_tasks_progress: cancel review alerts %s", cancel_review)
    except Exception as exc:
        logger.warning("recompute_tasks_progress: cancel review alerts failed (non-fatal): %s", exc)
    # "פגישות שהתאריך שלהן עבר ועדיין נקבעה" alerts (opt-in per org; see overdue_status_alerts.py) — non-fatal.
    try:
        overdue = overdue_status_alerts.run_overdue_status_alerts(get_admin_client())
        if overdue.get("sent") or overdue.get("summaries") or overdue.get("failed_orgs"):
            logger.info("recompute_tasks_progress: overdue status alerts %s", overdue)
    except Exception as exc:
        logger.warning("recompute_tasks_progress: overdue status alerts failed (non-fatal): %s", exc)
    # Daily "שעון נוכחות" reminder for past days of the month (opt-in per org; attendance_reminders.py) — non-fatal.
    try:
        import attendance_reminders
        attendance = attendance_reminders.run_attendance_reminders(get_admin_client())
        if attendance.get("sent") or attendance.get("failed_orgs"):
            logger.info("recompute_tasks_progress: attendance reminders %s", attendance)
    except Exception as exc:
        logger.warning("recompute_tasks_progress: attendance reminders failed (non-fatal): %s", exc)
    # "יועץ מלווה טרם הוגדר" daily alert to owners/managers (always on; advisor_pending_alerts.py) — non-fatal.
    try:
        pending = advisor_pending_alerts.run_advisor_pending_alerts(get_admin_client())
        if pending.get("sent") or pending.get("failed_orgs"):
            logger.info("recompute_tasks_progress: advisor pending alerts %s", pending)
    except Exception as exc:
        logger.warning("recompute_tasks_progress: advisor pending alerts failed (non-fatal): %s", exc)
    # Reminders on personal notes (אזור אישי → פתקים; personal_note_reminders.py) — non-fatal.
    try:
        import personal_note_reminders
        note_reminders = personal_note_reminders.run(get_admin_client())
        if note_reminders.get("sent") or note_reminders.get("failed"):
            logger.info("recompute_tasks_progress: personal note reminders %s", note_reminders)
    except Exception as exc:
        logger.warning("recompute_tasks_progress: personal note reminders failed (non-fatal): %s", exc)
    # Did a meeting-note email bounce? (note_emails.py; 10–60 minutes after sending) — non-fatal.
    try:
        import note_emails
        bounces = note_emails.run_bounce_checks(get_admin_client())
        if bounces.get("bounced"):
            logger.info("recompute_tasks_progress: note email bounce checks %s", bounces)
    except Exception as exc:
        logger.warning("recompute_tasks_progress: note email bounce checks failed (non-fatal): %s", exc)
    # Error reports to support (error_reports.py): pending emails a dead worker never sent +
    # the hourly summary of repeated errors — non-fatal.
    try:
        import error_reports
        errors = error_reports.run_periodic(get_admin_client())
        if errors.get("flushed") or errors.get("digest_groups"):
            logger.info("recompute_tasks_progress: error reports %s", errors)
    except Exception as exc:
        logger.warning("recompute_tasks_progress: error reports failed (non-fatal): %s", exc)
    # The daily "היצע מול ביקוש" check of active rounds (round_capacity_daily.py; Sun–Thu 07:00–08:00,
    # a few rounds a tick) — non-fatal.
    try:
        import round_capacity_daily
        capacity = round_capacity_daily.run(get_admin_client())
        if capacity.get("checked"):
            logger.info("recompute_tasks_progress: round capacity checks %s", capacity)
    except Exception as exc:
        logger.warning("recompute_tasks_progress: round capacity checks failed (non-fatal): %s", exc)
    return {"ok": True, "orgs": len(tasks_by_org), "tasks": len(tasks), "changed": changed, "failed_orgs": failed_orgs,
            "links_reconciled": reopened_links, "rounds_changed": rounds_changed}


@router.post("/process-scheduled-tasks")
def process_scheduled_tasks(request: Request):
    """Cron-triggered (same convention as process-message-queue). Evaluates tasks that were
    created with a future scheduled_for — computing the school-match snapshot now (on/after the
    scheduled date) instead of at creation time, then flipping them to 'active' so they behave
    like any other task from that point on. Round-2 redesign: also immediately queues the
    first-wave messages on activation (same "creation = send" principle as create_task), since
    there's no separate manual click for a scheduled task either.

    No user is present at cron time, so the Outlook-limit interactive 3-way choice (continue/
    switch channel/cancel) is impossible here — if activation would exceed the warning
    threshold on an Outlook-channel task, messages are deliberately left unqueued and
    `needs_outlook_confirmation` is set so TaskPanel.jsx can surface a banner requiring a
    manager to explicitly confirm before anything sends (see plan decision #1).

    Per-task activation logic lives in _try_activate_scheduled_task (also reused by the
    manager-triggered /retry-now endpoint for an immediate re-attempt after fixing a problem
    that was blocking a scheduled meeting-task's send — see that function's docstring)."""
    if not CRON_SECRET or request.headers.get("X-Cron-Secret") != CRON_SECRET:
        raise HTTPException(status_code=401, detail="unauthorized")

    db = get_admin_client()

    try:
        _schools_router.process_temp_advisor_access(db)
    except Exception as exc:
        logger.warning("process_scheduled_tasks: temp advisor access processing failed (non-fatal): %s", exc)

    # Housekeeping — clear expired 'until' broadcast-reminder exclusions. Display/send already
    # treat them as inactive live (via _broadcast_skip_active), so this only keeps the data tidy
    # and covers the "check the date once a day" requirement. Non-fatal.
    try:
        db.table("org_task_school_notes").update(
            {"broadcast_skip_mode": None, "broadcast_skip_until": None},
        ).eq("broadcast_skip_mode", "until").lt("broadcast_skip_until", date.today().isoformat()).execute()
    except Exception as exc:
        logger.warning("process_scheduled_tasks: expired broadcast-skip cleanup failed (non-fatal): %s", exc)

    now_iso = datetime.now(timezone.utc).isoformat()
    rows = (
        db.table("org_tasks")
        .select("*")
        .eq("status", "scheduled")
        .lte("scheduled_for", now_iso)
        .execute()
        .data or []
    )

    evaluated = 0
    for task in rows:
        try:
            _try_activate_scheduled_task(db, task)
            evaluated += 1
        except Exception as exc:
            logger.warning("process_scheduled_tasks: failed to evaluate task %s: %s", task["id"], exc)

    return {"ok": True, "evaluated": evaluated, "batch_size": len(rows)}


@router.post("/{task_id}/retry-now")
def retry_task_now(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Manual immediate retry for a scheduled task currently held back by has_meeting_send_
    problems — called right after the manager fixes the underlying issue via the 'בעיות' screen,
    so they don't have to wait for the next cron tick even though the scheduled time already
    passed. No-op (returns current state) if the task isn't in 'scheduled' status."""
    _require_tasks_manage(user)
    db = get_admin_client()
    task_row = db.table("org_tasks").select("*").eq("id", task_id).eq("org_id", user["org_id"]).execute().data
    if not task_row:
        raise HTTPException(status_code=404, detail="משימה לא נמצאה")
    task = task_row[0]
    if task["status"] != "scheduled":
        task_logic.recompute_task_status_and_cache(db, user["org_id"], task)
        return {"activated": task["status"] == "active", "has_problems": False}
    return _try_activate_scheduled_task(db, task)
