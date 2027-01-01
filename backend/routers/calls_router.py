import json
import logging
import os
import secrets
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field

import admin_access
import call_conversations
import school_activity
from auth import get_current_user
from integrations.calls import exm_adapter, voicenter_adapter
from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)
router = APIRouter()

# date_from/date_to passed into _pull_org_calls are naive strings representing
# Asia/Jerusalem wall-clock time throughout this codebase (matches the frontend's calendar
# pickers and schools_router's academic-year/meeting-date ranges, which are always Israel
# calendar dates). Any UTC-based "now" used to build such a window (the cron here, the
# known-agents live top-up) must be converted through this timezone before formatting —
# see exm_adapter._to_exm_timestamp for why: EXM interprets an offset-less string as
# Israel-local, so a bare UTC-valued string silently shifts the window ~3 hours early.
_IL_TZ = ZoneInfo("Asia/Jerusalem")

_MANAGER_ROLES = ("owner", "manager")
_PROVIDERS = ("voicenter", "exm")
_TRANSCRIPTS_BUCKET = "voicenter-transcripts"
CRON_SECRET = os.getenv("CRON_SECRET", "")

# Minimum call length (seconds) for an unknown-number call to be worth prompting the
# advisor about — filters out missed calls / hang-ups.
UNKNOWN_CALL_MIN_SECONDS = 10
# How many further calls from the same unknown number (to the same advisor) must arrive
# after that advisor answered "not a school" before we prompt them about it again.
UNKNOWN_CALL_REPROMPT_AFTER = 3


def _build_webhook_url(org_id: str, secret_value: str) -> str:
    base_url = os.getenv("BACKEND_PUBLIC_URL", "").rstrip("/")
    return f"{base_url}/calls/webhook/{org_id}/{secret_value}"


def _require_manager(user: dict) -> None:
    if user["role"] not in _MANAGER_ROLES:
        raise HTTPException(status_code=403, detail="אין הרשאה")


def _require_owner(user: dict) -> None:
    if user["role"] != "owner":
        raise HTTPException(status_code=403, detail="פעולה זו מותרת לבעלים בלבד")


def _phone_suffix(raw) -> str | None:
    """Normalize a phone number to its Israeli national number without the trunk zero,
    so '972524399715', '0524399715' and '524399715' all compare equal — and so do
    landlines ('+97235531905' / '035531905' -> '35531905'). A plain "last 9 digits" rule
    broke landlines: they're only 8 digits after the trunk zero, so the e164 form kept a
    country-code digit ('235531905') while the local form kept the zero ('035531905').
    Mobile numbers normalize exactly as they did under the old rule, so persisted suffixes
    (calls_unknown_number_state, calls_call_contact_resolutions) stay valid."""
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if digits.startswith("972") and len(digits) >= 11:
        digits = digits[3:]
    digits = digits.lstrip("0")
    return digits or None


# (name field, phone field, role, its חט"ב row's "same person" flag | the row's own flag)
_CONTACT_ROWS = (
    ("principal_name", "principal_phone", "מנהל/ת", None),
    ("principal_chativa_name", "principal_chativa_phone", "מנהל/ת חט\"ב", "principal_same_person"),
    ("secretary_name", "secretary_phone", "מנהלנ/ית", None),
    ("secretary_chativa_name", "secretary_chativa_phone", "מנהלנ/ית חט\"ב", "secretary_same_person"),
    ("finance_contact_name", "finance_contact_phone", "אחראי/ת כספים", None),
    ("finance_contact_chativa_name", "finance_contact_chativa_phone", "אחראי/ת כספים חט\"ב", "finance_same_person"),
)


def _visible_contact_rows(school: dict) -> list[tuple[str, str, str]]:
    """The card's contact rows as the card shows them — the one rule for which of a school's
    numbers identify a call (contact map, a school's own EXM pull, contact-phone-change checks).
    A חט"ב row counts only in a six-year school not marked "same person": otherwise the card
    hides it and its columns may hold stale values (5 schools, 2026-12-17). A six-year "same
    person" row covers both divisions, so its role names both — a joined role gives meeting
    attribution no tichon/chativa signal, and the call is placed by time."""
    six_year = school.get("stage") == "sheshshnati"
    rows = []
    for i, (name_field, phone_field, role, same_flag) in enumerate(_CONTACT_ROWS):
        if same_flag:
            if six_year and not school.get(same_flag):
                rows.append((name_field, phone_field, role))
            continue
        chativa = _CONTACT_ROWS[i + 1]
        if six_year and school.get(chativa[3]):
            role = f"{role}, {chativa[2]}"
        rows.append((name_field, phone_field, role))
    return rows


def _build_contact_map(org_id: str) -> dict:
    """OUR OWN data (schools/contacts) — not the provider's — used to resolve the
    counterpart phone number of a call to known person(s), their role, and school(s).
    Returns dict[phone_suffix] -> list of matches (usually one; more than one means the
    same phone number is a contact at multiple schools — an ambiguity the caller must
    resolve, not silently pick a "winner")."""
    contact_map: dict = {}
    try:
        db = get_admin_client()
        rows = (
            db.table("schools")
            .select("id, name, stage, school_phone, principal_name, principal_phone, "
                     "principal_chativa_name, principal_chativa_phone, "
                     "secretary_name, secretary_phone, "
                     "secretary_chativa_name, secretary_chativa_phone, "
                     "finance_contact_name, finance_contact_phone, "
                     "finance_contact_chativa_name, finance_contact_chativa_phone, extra_contacts, "
                     "principal_same_person, secretary_same_person, finance_same_person")
            .eq("org_id", org_id)
            .execute()
        ).data or []
        for s in rows:
            school_id = s.get("id")
            school_name = s.get("name")
            for name_field, phone_field, role_label in _visible_contact_rows(s):
                suffix = _phone_suffix(s.get(phone_field))
                if suffix and s.get(name_field):
                    contact_map.setdefault(suffix, []).append(
                        {"name": s[name_field], "role": role_label, "school_id": school_id, "school_name": school_name}
                    )
            for ec in (s.get("extra_contacts") or []):
                suffix = _phone_suffix(ec.get("phone"))
                if suffix and ec.get("name"):
                    contact_map.setdefault(suffix, []).append(
                        {"name": ec["name"], "role": ec.get("role") or "", "school_id": school_id, "school_name": school_name}
                    )
            # The school's own main line (פרטי מוסד → "טלפון בית הספר") belongs to the school
            # just as certainly as any named contact. Register it as a synthetic contact so
            # calls from that number resolve to the school. Skip if it duplicates a number
            # already mapped to THIS school (otherwise it would look ambiguous within one school).
            school_suffix = _phone_suffix(s.get("school_phone"))
            if school_suffix and not any(
                m["school_id"] == school_id for m in contact_map.get(school_suffix, [])
            ):
                contact_map.setdefault(school_suffix, []).append(
                    {"name": school_name, "role": "טלפון בית הספר", "school_id": school_id, "school_name": school_name}
                )
    except Exception as exc:
        logger.warning("calls: contact map enrichment failed (non-fatal): %s", exc)
    return contact_map


def _org_phone_display(label: str | None, org_name: str | None) -> str:
    """How an office phone (org_phones) is named in call tables: "{label} – {org name}"."""
    label = (label or "").strip() or "טלפון משרד"
    return f"{label} – {org_name}" if org_name else label


def _load_org_phones(org_id: str) -> tuple[dict, str | None]:
    """(org_phones rows by id, org name) — non-fatal, ({}, None) on failure."""
    try:
        db = get_admin_client()
        rows = db.table("org_phones").select("id, label, phone, handler_ids").eq("org_id", org_id).execute().data or []
        org_rows = db.table("organizations").select("name").eq("id", org_id).limit(1).execute().data or []
        return {r["id"]: r for r in rows}, (org_rows[0].get("name") if org_rows else None)
    except Exception as exc:
        logger.warning("calls: org phones lookup failed (non-fatal) for org=%s: %s", org_id, exc)
        return {}, None


def _build_profile_phone_map(org_id: str) -> dict:
    """Fallback phone map for calls with no school-contact match: resolves the
    counterpart phone to one of OUR OWN users (profiles), via either their assigned
    calls line (calls_agent_mappings.agent_key — meaningful mainly for EXM, where
    agent_key IS the line's phone number) or their work_phone, or to one of the org's
    office phones (org_phones.phone, or a phone-shaped line assigned to one). Returns
    dict[phone_suffix] -> {"name", "kind": "user" | "org_phone"}. Priority (later wins):
    work_phone < user's line < office phone."""
    phone_map: dict = {}
    office_lines: list = []
    try:
        db = get_admin_client()
        p_rows = (
            db.table("profiles")
            .select("id, full_name, work_phone")
            .eq("org_id", org_id)
            .execute()
        ).data or []
        profiles_by_id = {p["id"]: p for p in p_rows}

        # Lower priority first (work_phone), so agent_key overwrites on collision.
        for p in p_rows:
            suffix = _phone_suffix(p.get("work_phone"))
            if suffix and p.get("full_name"):
                phone_map[suffix] = {"name": p["full_name"], "kind": "user", "user_id": p["id"]}

        m_rows = (
            db.table("calls_agent_mappings")
            .select("agent_key, advisor_id, org_phone_id")
            .eq("org_id", org_id)
            .execute()
        ).data or []
        for m in m_rows:
            raw_key = m.get("agent_key") or ""
            digits = "".join(ch for ch in raw_key if ch.isdigit())
            if len(digits) < 9:
                continue  # not phone-shaped (e.g. a Voicenter rep code) — skip
            suffix = _phone_suffix(raw_key)
            if m.get("org_phone_id"):
                office_lines.append((suffix, m["org_phone_id"]))
                continue
            advisor = profiles_by_id.get(m.get("advisor_id"))
            if suffix and advisor and advisor.get("full_name"):
                phone_map[suffix] = {"name": advisor["full_name"], "kind": "user", "user_id": advisor["id"]}
    except Exception as exc:
        logger.warning("calls: profile phone map enrichment failed (non-fatal): %s", exc)

    org_phones, org_name = _load_org_phones(org_id)
    for op in org_phones.values():
        suffix = _phone_suffix(op.get("phone"))
        if suffix:
            phone_map[suffix] = {"name": _org_phone_display(op.get("label"), org_name), "kind": "org_phone"}
    for suffix, op_id in office_lines:
        op = org_phones.get(op_id)
        if suffix and op:
            phone_map[suffix] = {"name": _org_phone_display(op.get("label"), org_name), "kind": "org_phone"}
    return phone_map


def _get_call_resolutions(org_id: str, call_ids: list[str]) -> dict:
    """Existing calls_call_contact_resolutions rows for the given call_ids, keyed by call_id."""
    if not call_ids:
        return {}
    try:
        return _get_call_resolutions_or_raise(org_id, call_ids)
    except Exception as exc:
        logger.warning("calls: call resolutions lookup failed (non-fatal): %s", exc)
        return {}


def _get_call_resolutions_or_raise(org_id: str, call_ids: list[str]) -> dict:
    """Same lookup as _get_call_resolutions, but propagates failures instead of swallowing
    them. Used by process_new_calls: if this check can't be trusted, treating it as "nothing
    tracked yet" would re-create and re-send notifications for calls already resolved —
    skipping this org for the current run (see call site) is safer than that."""
    db = get_admin_client()
    rows = (
        db.table("calls_call_contact_resolutions")
        .select("*")
        .eq("org_id", org_id)
        .in_("call_id", call_ids)
        .execute()
    ).data or []
    return {r["call_id"]: r for r in rows}


def _get_manual_school_overrides(org_id: str, call_ids: list[str]) -> tuple[dict, dict]:
    """Manual per-school overrides for the given call_ids (calls_call_school_links).
    Two independent, per-call kinds of override:
    - 'linked' — manually attaches a call to a school's שיחות tab, IN ADDITION to (never
      instead of) any auto-detected contact match. A call can be linked to any number of
      schools.
    - 'excluded' — hides a call from ONE specific school's שיחות tab only (e.g. an owner/
      manager removed a row from that school's card). This is purely local to that school's
      tab: it never touches the underlying call/AI data, never affects any other school's
      tab, and never affects the admin "ניהול-שיחות" table, which always shows every call
      regardless of any school's exclusion.
    Returns (linked_by_call_id, excluded_by_call_id, link_owners): the first two call_id -> list
    of school_ids; link_owners call_id -> {school_id: linked_by} of the 'linked' rows (who may
    undo them — see _can_undo_link)."""
    if not call_ids:
        return {}, {}, {}
    try:
        db = get_admin_client()
        rows = (
            db.table("calls_call_school_links")
            .select("call_id, school_id, state, linked_by")
            .eq("org_id", org_id)
            .in_("call_id", call_ids)
            .execute()
        ).data or []
        linked: dict = {}
        excluded: dict = {}
        owners: dict = {}
        for r in rows:
            target = excluded if r.get("state") == "excluded" else linked
            target.setdefault(r["call_id"], []).append(r["school_id"])
            if r.get("state") != "excluded":
                owners.setdefault(r["call_id"], {})[r["school_id"]] = r.get("linked_by")
        return linked, excluded, owners
    except Exception as exc:
        logger.warning("calls: manual school overrides lookup failed (non-fatal): %s", exc)
        return {}, {}, {}


def _linked_card_names(org_id: str, school_ids: set) -> dict:
    """school_id -> {id, name, client_type} for manually linked cards (schools, directory copies,
    districts/ownerships). Deleted cards are left out. Non-fatal enrichment."""
    if not school_ids:
        return {}
    try:
        db = get_admin_client()
        rows = (
            db.table("schools").select("id, name, client_type, status")
            .eq("org_id", org_id).in_("id", list(school_ids)).execute()
        ).data or []
        return {
            r["id"]: {"id": r["id"], "name": r.get("name"), "client_type": r.get("client_type") or "school"}
            for r in rows if r.get("status") not in ("deleted", "pending_deletion")
        }
    except Exception as exc:
        logger.warning("calls: linked card names lookup failed (non-fatal): %s", exc)
        return {}


def _resolve_contact_for_call(contact_map: dict, profile_phone_map: dict, resolutions_by_call_id: dict, call_id: str, counterpart: str) -> dict:
    """Resolves a single call's contact/school given the org-wide contact_map and any
    persisted resolutions. Returns a dict with contact_name/contact_role/school_id/
    school_name (all possibly None) plus pending_school_resolution + candidate_schools
    for the ambiguous-and-unresolved case.

    When no school contact matches at all, falls back to profile_phone_map (our own
    users' work_phone / assigned calls line) so internal calls between users resolve to
    a name too — contact_role/school_id/school_name stay None in that case, same as the
    no-match case."""
    matches = contact_map.get(_phone_suffix(counterpart)) or []
    options = _contact_options(matches)
    if len(options) <= 1:
        m = options[0] if options else None
        if not m:
            profile_match = profile_phone_map.get(_phone_suffix(counterpart))
            if profile_match:
                # One of our own numbers (a colleague or an office phone) — never an
                # "unknown number" to prompt about.
                return {
                    "contact_name": profile_match["name"],
                    "contact_role": None,
                    "school_id": None,
                    "school_name": None,
                    "pending_school_resolution": False,
                    "candidate_schools": None,
                    "internal_counterpart": True,
                    "counterpart_kind": profile_match.get("kind") or "user",
                }
        return {
            "contact_name": m["name"] if m else None,
            "contact_role": m["role"] if m else None,
            "school_id": m["school_id"] if m else None,
            "school_name": m["school_name"] if m else None,
            "pending_school_resolution": False,
            "candidate_schools": None,
            "candidate_contacts": None,
        }

    resolution = resolutions_by_call_id.get(call_id)
    if resolution and resolution.get("resolved_school_id"):
        resolved_id = resolution["resolved_school_id"]
        in_school = [o for o in options if o["school_id"] == resolved_id]
        chosen_name = _normalize_contact_name(resolution.get("resolved_contact_name"))
        chosen = next((o for o in in_school if chosen_name and o["name"] == chosen_name), None)
        if chosen is None and len(in_school) == 1:
            chosen = in_school[0]
        if chosen is None and in_school:
            # Answered by school only (an older tab, or a manual link) while that school has
            # several people on this number — show them all rather than guess one.
            chosen = {
                "name": " / ".join(o["name"] for o in in_school),
                "role": _join_roles(r for o in in_school for r in o["roles"]),
                "school_name": in_school[0]["school_name"],
            }
        return {
            "contact_name": chosen["name"] if chosen else (resolution.get("resolved_contact_name") or resolution.get("contact_name")),
            "contact_role": chosen["role"] if chosen else resolution.get("resolved_contact_role"),
            "school_id": resolved_id,
            # Not a certain match: someone answered "which school?" (perhaps by a manual link).
            # One school with several people on the number is certain — only the person was asked.
            "school_from_resolution": len(_unique_schools(options)) > 1,
            "school_name": chosen["school_name"] if chosen else None,
            "pending_school_resolution": False,
            "candidate_schools": None,
            "candidate_contacts": None,
        }

    schools = _unique_schools(options)
    if len(schools) == 1:
        # One school, several people on the number: the SCHOOL is certain — the call belongs to
        # it right away (its calls tab, meeting "בפועל"), and only the person is still asked.
        return {
            "contact_name": " / ".join(o["name"] for o in options),
            "contact_role": _join_roles(r for o in options for r in o["roles"]),
            "school_id": schools[0]["id"],
            "school_name": schools[0]["name"],
            "pending_school_resolution": False,
            "pending_contact_resolution": True,
            "candidate_schools": schools,
            "candidate_contacts": options,
        }
    return {
        "contact_name": options[0]["name"],
        "contact_role": None,
        "school_id": None,
        "school_name": None,
        "pending_school_resolution": True,
        "candidate_schools": schools,
        "candidate_contacts": options,
    }


def _normalize_contact_name(name) -> str:
    return " ".join(str(name or "").split())


def _join_roles(roles) -> str | None:
    """One person in several roles → "מנהלנ/ית, אחראי/ת כספים". A joined label never equals a
    single principal role, so it gives no tichon/chativa signal to meeting attribution."""
    out: list[str] = []
    for r in roles:
        if r and r not in out:
            out.append(r)
    return ", ".join(out) or None


def _contact_options(matches: list[dict]) -> list[dict]:
    """Contact-map matches of one number grouped into PEOPLE: one option per (school, name).
    The same person saved under several roles of one school is one option — asking "which
    school?" with the same school twice is what this prevents (2026-12-17, 107 of 223 prompts).
    Only 2+ options (several schools, or one school with different names) need a question."""
    options: dict = {}
    for m in matches:
        name = _normalize_contact_name(m.get("name"))
        key = f"{m.get('school_id')}|{name}"
        opt = options.get(key)
        if opt is None:
            opt = options[key] = {"key": key, "school_id": m.get("school_id"),
                                  "school_name": m.get("school_name"), "name": name, "roles": []}
        if m.get("role") and m["role"] not in opt["roles"]:
            opt["roles"].append(m["role"])
    out = list(options.values())
    for o in out:
        o["role"] = _join_roles(o["roles"])
    return out


def _unique_school_list(schools) -> list[dict]:
    """A stored candidate_schools list with each school once (rows saved before 2026-12-17
    could hold one school twice)."""
    seen: dict = {}
    for s in (schools or []):
        if s.get("id"):
            seen.setdefault(s["id"], s)
    return list(seen.values())


def _unique_schools(options: list[dict]) -> list[dict]:
    """Candidate schools of the options, each once ({id, name} — the shape old tabs read)."""
    seen: dict = {}
    for o in options:
        seen.setdefault(o["school_id"], {"id": o["school_id"], "name": o["school_name"]})
    return list(seen.values())


def _upsert_known_agents(org_id: str, provider: str, calls: list[dict]) -> None:
    """Records every (agent_key, agent_label) pair seen in a batch of already-enriched
    calls (as returned by _pull_org_calls) — feeds the known-agents picker in
    ניהול-משתמשים. Called both by the scheduled scan (process_new_calls) and live from
    list_known_reps, so the picker never depends solely on the cron having already run
    (important right after connecting a brand-new line/number that's never been scanned)."""
    seen = {c["representative_code"]: c.get("representative_name") for c in calls if c.get("representative_code")}
    if not seen:
        return
    try:
        db = get_admin_client()
        now_iso = datetime.now(timezone.utc).isoformat()
        db.table("calls_known_agents").upsert(
            [
                {"org_id": org_id, "provider": provider, "agent_key": key, "agent_label": label, "last_seen_at": now_iso}
                for key, label in seen.items()
            ],
            on_conflict="org_id,provider,agent_key",
        ).execute()
    except Exception as exc:
        logger.warning("calls: known-agents upsert failed (non-fatal) for org=%s: %s", org_id, exc)


def _get_integration_config(org_id: str) -> dict | None:
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("calls_integrations")
                .select("*")
                .eq("org_id", org_id)
                .limit(1)
                .execute()
            ).data
            return rows[0] if rows else None
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("calls: failed to load integration config: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")


# ---------------------------------------------------------------------------
# Settings — authenticated (owner + manager). Stores ONLY our own credentials
# for calling the provider's Calls API (bearer token / API key) — never any
# call data itself. One provider per org: the first successful save locks it
# in; switching providers requires an explicit disconnect first.
# ---------------------------------------------------------------------------

class CallsSettingsIn(BaseModel):
    provider: str | None = None  # only used/required when connecting for the first time
    enabled: bool | None = None
    api_code: str | None = None          # voicenter
    api_bearer_token: str | None = None  # voicenter
    api_key: str | None = None           # exm


def _settings_response(row: dict) -> dict:
    provider = row["provider"]
    config = row.get("config") or {}
    resp = {
        "provider": provider,
        "enabled": row["enabled"],
    }
    if provider == "voicenter":
        resp["has_api_code"] = bool(config.get("api_code"))
        resp["has_bearer_token"] = bool(config.get("api_bearer_token"))
        resp["webhook_url"] = _build_webhook_url(row["org_id"], row["webhook_secret"])
    else:
        resp["has_api_key"] = bool(config.get("api_key"))
        resp["webhook_url"] = None
    return resp


@router.get("/settings")
def get_settings(user: Annotated[dict, Depends(get_current_user)]):
    _require_manager(user)

    row = _get_integration_config(user["org_id"])
    if not row:
        return {"provider": None, "enabled": False, "webhook_url": None}

    if row["provider"] == "voicenter" and not row.get("webhook_secret"):
        # Existing rows created before the webhook_secret column existed
        new_secret = secrets.token_urlsafe(32)
        for attempt in range(2):
            try:
                db = get_admin_client()
                db.table("calls_integrations").update({"webhook_secret": new_secret}).eq("org_id", user["org_id"]).execute()
                row["webhook_secret"] = new_secret
                break
            except Exception as exc:
                if attempt == 0:
                    reset_admin_client()
                    time.sleep(0.1)
                else:
                    logger.error("calls get_settings: failed to backfill webhook_secret: %s", exc, exc_info=True)
                    raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    return _settings_response(row)


@router.put("/settings")
def update_settings(user: Annotated[dict, Depends(get_current_user)], body: CallsSettingsIn):
    _require_manager(user)

    row = _get_integration_config(user["org_id"])

    if not row:
        provider = body.provider
        if provider not in _PROVIDERS:
            raise HTTPException(status_code=400, detail="יש לבחור ספק שיחות (VOICENTER או EXM)")
        config: dict = {}
        if provider == "voicenter":
            if body.api_code:
                config["api_code"] = body.api_code
            if body.api_bearer_token:
                config["api_bearer_token"] = body.api_bearer_token
        else:
            if body.api_key:
                config["api_key"] = body.api_key
        insert_row = {
            "org_id": user["org_id"],
            "provider": provider,
            "enabled": body.enabled if body.enabled is not None else True,
            "config": config,
            "webhook_secret": secrets.token_urlsafe(32) if provider == "voicenter" else None,
        }
        for attempt in range(2):
            try:
                db = get_admin_client()
                row = db.table("calls_integrations").insert(insert_row).execute().data[0]
                break
            except Exception as exc:
                if attempt == 0:
                    reset_admin_client()
                    time.sleep(0.1)
                else:
                    logger.error("calls update_settings: failed to create integration: %s", exc, exc_info=True)
                    raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
        return _settings_response(row)

    provider = row["provider"]
    if body.provider and body.provider != provider:
        raise HTTPException(status_code=400, detail="יש לנתק את הספק המחובר כרגע לפני חיבור ספק אחר")

    config = dict(row.get("config") or {})
    if provider == "voicenter":
        if body.api_code is not None:
            if body.api_code:
                config["api_code"] = body.api_code
            else:
                config.pop("api_code", None)
        if body.api_bearer_token is not None:
            if body.api_bearer_token:
                config["api_bearer_token"] = body.api_bearer_token
            else:
                config.pop("api_bearer_token", None)
    else:
        if body.api_key is not None:
            if body.api_key:
                config["api_key"] = body.api_key
            else:
                config.pop("api_key", None)

    updates: dict = {"config": config, "updated_at": datetime.now(timezone.utc).isoformat()}
    if body.enabled is not None:
        updates["enabled"] = body.enabled

    for attempt in range(2):
        try:
            db = get_admin_client()
            row = db.table("calls_integrations").update(updates).eq("org_id", user["org_id"]).execute().data[0]
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("calls update_settings failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    return _settings_response(row)


@router.delete("/settings")
def disconnect_integration(user: Annotated[dict, Depends(get_current_user)]):
    """Fully removes the org's calls integration — required before connecting a different
    provider (keeps call_id/agent_key namespaces from ever mixing across providers)."""
    _require_manager(user)

    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("calls_integrations").delete().eq("org_id", user["org_id"]).execute()
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("calls disconnect_integration failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    return {"ok": True}


# ---------------------------------------------------------------------------
# Webhook — PUBLIC, no Supabase-JWT auth (Voicenter calls this directly).
# Voicenter-only: captures ONLY the AI summary + transcript, since that's the
# one thing NOT available via the Call Log (pull) API. Every other call field
# continues to come live from the pull API above — nothing else is ever
# written here. EXM's package has no AI component, so it never reaches this.
# ---------------------------------------------------------------------------

@router.post("/webhook/{org_id}/{secret}")
async def calls_webhook(org_id: str, secret: str, request: Request):
    try:
        body = await request.json()
    except Exception:
        return {"err": 2, "errdesc": "invalid JSON body"}

    for attempt in range(2):
        try:
            db = get_admin_client()
            cfg_rows = (
                db.table("calls_integrations")
                .select("id, provider, enabled, webhook_secret")
                .eq("org_id", org_id)
                .limit(1)
                .execute()
            ).data
            cfg = cfg_rows[0] if cfg_rows else None
            break
        except Exception as exc:
            if attempt == 0:
                logger.warning("calls_webhook: DB attempt 1 failed for org=%s: %s — retrying", org_id, exc)
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("calls_webhook: DB unreachable for org=%s: %s", org_id, exc, exc_info=True)
                return {"err": 2, "errdesc": "temporary server error"}

    if not cfg or cfg.get("provider") != "voicenter" or cfg.get("webhook_secret") != secret or not cfg.get("enabled"):
        logger.warning("calls_webhook: rejected org=%s (missing config, secret mismatch, wrong provider, or disabled)", org_id)
        return {"err": 2, "errdesc": "unauthorized or disabled"}

    call_id = body.get("ivruniqueid")
    if not call_id:
        logger.warning("calls_webhook: payload missing ivruniqueid for org=%s", org_id)
        return {"err": 2, "errdesc": "missing ivruniqueid"}

    ai_data = body.get("aiData") or {}
    summary = ((ai_data.get("insights") or {}).get("summary"))
    transcript = ai_data.get("transcript")

    transcript_path = None
    if transcript:
        transcript_path = f"{org_id}/{call_id}.json"
        try:
            db.storage.from_(_TRANSCRIPTS_BUCKET).upload(
                transcript_path,
                json.dumps(transcript, ensure_ascii=False).encode("utf-8"),
                {"content-type": "application/json", "upsert": "true"},
            )
        except Exception as exc:
            logger.warning("calls_webhook: transcript upload failed (non-fatal) for call=%s: %s", call_id, exc)
            transcript_path = None

    try:
        db.table("voicenter_call_ai").upsert(
            {"org_id": org_id, "call_id": call_id, "summary": summary, "transcript_path": transcript_path},
            on_conflict="org_id,call_id",
        ).execute()
    except Exception as exc:
        logger.error("calls_webhook: upsert failed for org=%s call_id=%s: %s", org_id, call_id, exc, exc_info=True)
        return {"err": 2, "errdesc": "storage failure"}

    return {"err": 0, "errdesc": "OK"}


# ---------------------------------------------------------------------------
# Calls — live pull from the connected provider's API on every request.
# Nothing about the calls themselves is ever written to Supabase (except the
# ambiguous-contact resolution rows in calls_call_contact_resolutions).
#
# A single provider request is implicitly capped (exm_adapter._MAX_PAGES — 5,000 calls);
# a wide requested range (e.g. list_school_calls's full academic year) could silently exceed
# that in one shot. _pull_raw_calls below splits any multi-day range into Israel-local
# calendar-day requests instead, so no single provider request ever needs to cover more than
# one day's volume — the page cap stays a safety margin, not a real ceiling. Already-ended
# days are additionally cached in-process (bounded TTL, never forever — see
# _pull_raw_calls_for_day_cached) so repeatedly re-pulling the same range (e.g. switching the
# advisor filter in ניהול without changing dates) doesn't re-hit the provider every time.
# Today's own data is always pulled live, uncached — it can still change within the day.
# ---------------------------------------------------------------------------

_HISTORICAL_DAY_CACHE_TTL_SECONDS = 6 * 3600  # bounded, not forever — see module note above
_RAW_CALLS_CACHE_MAX_ENTRIES = 500
_raw_calls_day_cache: "OrderedDict[tuple[str, str, str], tuple[list[dict], float]]" = OrderedDict()
# Days of one range are pulled concurrently (see _pull_raw_calls), so cache access is locked.
_raw_calls_day_cache_lock = threading.Lock()
# How many days of one range are requested from the provider at once. These threads only
# talk to the provider over their own HTTP requests — never to the shared Supabase client,
# so this doesn't conflict with the no-ThreadPoolExecutor-on-Supabase rule.
_PARALLEL_DAY_PULLS = 6


def _provider_pull_calls(provider: str, provider_config: dict, date_from: str, date_to: str) -> list[dict]:
    if provider == "voicenter":
        return _voicenter_pull_split(provider_config, date_from, date_to)
    elif provider == "exm":
        return _exm_pull_split(provider_config, date_from, date_to)
    raise HTTPException(status_code=500, detail="ספק שיחות לא נתמך")


_VOICENTER_MAX_RESULTS = 10_000  # per-request cap, per the Call Log API docs


def _voicenter_pull_split(provider_config: dict, date_from: str, date_to: str) -> list[dict]:
    """Voicenter pull over [date_from, date_to]; a response that comes back full (possibly
    truncated) is re-pulled as two halves, so a wide range can never silently lose calls."""
    calls = voicenter_adapter.pull_calls(provider_config, date_from, date_to)
    if len(calls) < _VOICENTER_MAX_RESULTS:
        return calls
    dt_from, dt_to = datetime.fromisoformat(date_from), datetime.fromisoformat(date_to)
    if dt_to - dt_from < timedelta(hours=1):
        logger.warning("voicenter pull: %s..%s still full after splitting — results may be truncated", date_from, date_to)
        return calls
    mid = dt_from + (dt_to - dt_from) / 2
    fmt = "%Y-%m-%dT%H:%M:%S"
    return (
        _voicenter_pull_split(provider_config, date_from, mid.strftime(fmt))
        + _voicenter_pull_split(provider_config, (mid + timedelta(seconds=1)).strftime(fmt), date_to)
    )


def _pull_raw_calls_for_day_cached(provider: str, provider_config: dict, org_id: str, day, chunk_from: str, chunk_to: str) -> list[dict]:
    """Pulls one full, already-ended Israel-local calendar day, cached in-process with a
    bounded TTL. Cache miss (TTL expired, or this worker process never saw this day/org
    combination — each of the deployment's workers holds its own cache) just falls back to a
    live pull, same as if caching didn't exist at all — the only cost of a miss is speed, never
    a wrong or stale-forever result, which is why this doesn't run into the multi-worker
    correctness problem that ruled out in-memory run state elsewhere in this codebase."""
    key = (org_id, provider, day.isoformat())
    with _raw_calls_day_cache_lock:
        cached = _raw_calls_day_cache.get(key)
        if cached and (time.monotonic() - cached[1]) < _HISTORICAL_DAY_CACHE_TTL_SECONDS:
            _raw_calls_day_cache.move_to_end(key)
            return cached[0]

    calls = _provider_pull_calls(provider, provider_config, chunk_from, chunk_to)
    with _raw_calls_day_cache_lock:
        _raw_calls_day_cache[key] = (calls, time.monotonic())
        _raw_calls_day_cache.move_to_end(key)
        while len(_raw_calls_day_cache) > _RAW_CALLS_CACHE_MAX_ENTRIES:
            _raw_calls_day_cache.popitem(last=False)
    return calls


# Widest range any legitimate caller ever needs is one academic year (~300 days,
# list_school_calls); this leaves a generous margin while still bounding how many
# sequential outbound requests one HTTP request to our own API can trigger — list_calls
# takes date_from/date_to straight from query params, so this is also a cheap guard against
# an authenticated manager (accidentally or not) requesting an enormous range.
_MAX_CHUNK_RANGE_DAYS = 400


def _pull_raw_calls(provider: str, provider_config: dict, org_id: str, date_from: str, date_to: str) -> list[dict]:
    """Entry point for fetching raw provider calls for [date_from, date_to] (naive
    Israel-local wall-clock strings). Ranges spanning a single day (e.g. the 15-min cron's
    narrow rolling window) are passed straight through, unchunked — chunking/caching only
    kicks in for genuinely wide ranges, where the page-cap risk and repeat-query cost
    actually exist."""
    dt_from = datetime.fromisoformat(date_from)
    dt_to = datetime.fromisoformat(date_to)
    # Calls can't exist in the future — never ask the provider for those days (a school
    # card asking for the whole academic year used to fire ~300 pointless requests).
    now_il = datetime.now(_IL_TZ).replace(tzinfo=None, microsecond=0)
    if dt_from > now_il:
        return []
    dt_to = min(dt_to, now_il)
    date_to = dt_to.strftime("%Y-%m-%dT%H:%M:%S")

    # Voicenter returns up to 10,000 calls per request but allows only 30 requests a minute
    # (Call Log API docs), so day-by-day chunking would trip its rate limit on any wide range
    # (a school card's academic year = dozens of requests). One request for the whole range,
    # split only if it actually comes back full (_voicenter_pull_split).
    if dt_to.date() == dt_from.date() or provider == "voicenter":
        return _provider_pull_calls(provider, provider_config, date_from, date_to)

    if (dt_to.date() - dt_from.date()).days > _MAX_CHUNK_RANGE_DAYS:
        raise HTTPException(status_code=400, detail=f"טווח התאריכים רחב מדי (מעל {_MAX_CHUNK_RANGE_DAYS} ימים) — יש לצמצם אותו")

    today = datetime.now(_IL_TZ).date()
    chunks = []
    day = dt_from.date()
    while day <= dt_to.date():
        day_start = datetime.combine(day, datetime.min.time())
        day_end = datetime.combine(day, datetime.max.time().replace(microsecond=0))
        chunk_from = max(day_start, dt_from)
        chunk_to = min(day_end, dt_to)
        cacheable = day < today and chunk_from == day_start and chunk_to == day_end
        chunks.append((day, chunk_from.strftime("%Y-%m-%dT%H:%M:%S"), chunk_to.strftime("%Y-%m-%dT%H:%M:%S"), cacheable))
        day += timedelta(days=1)

    def _pull_chunk(chunk) -> list[dict]:
        chunk_day, chunk_from_str, chunk_to_str, cacheable = chunk
        if cacheable:
            return _pull_raw_calls_for_day_cached(provider, provider_config, org_id, chunk_day, chunk_from_str, chunk_to_str)
        return _provider_pull_calls(provider, provider_config, chunk_from_str, chunk_to_str)

    # Days are independent requests, so they're pulled concurrently: total time ≈ the busiest
    # day instead of the sum of all days. map() keeps day order and re-raises any failure.
    with ThreadPoolExecutor(max_workers=min(_PARALLEL_DAY_PULLS, len(chunks))) as pool:
        per_day = list(pool.map(_pull_chunk, chunks))
    return [c for day_calls in per_day for c in day_calls]


def _pull_org_calls(org_id: str, date_from: str, date_to: str) -> dict:
    """Shared puller: provider Calls API fetch + advisor/AI/contact enrichment. Used by the
    admin /calls endpoint, the per-school /schools/{id}/calls endpoint, and the scheduled
    process-new-calls job. Raises HTTPException on hard failures (bad/missing config,
    provider API errors) — callers that want a soft-fail (e.g. the cron job) should catch it."""
    cfg = _get_integration_config(org_id)
    if not cfg or not cfg.get("enabled"):
        raise HTTPException(status_code=400, detail="אינטגרציית שיחות אינה מוגדרת או כבויה")

    provider = cfg["provider"]
    provider_config = cfg.get("config") or {}
    raw_calls = _pull_raw_calls(provider, provider_config, org_id, date_from, date_to)
    return {"calls": _enrich_raw_calls(org_id, provider, raw_calls), "provider": provider}


def _enrich_raw_calls(org_id: str, provider: str, raw_calls: list[dict]) -> list[dict]:
    """Advisor/AI/contact enrichment of raw provider calls — shared by the org-wide pull
    (_pull_org_calls) and the per-school number search (_pull_school_calls)."""
    # Agent (advisor) mapping is OUR OWN data (not the provider's), stored locally — non-fatal
    # enrichment. agent_key is representative_code for Voicenter, or the line's e164 for EXM
    # (EXM's call log has no per-call "agent" field — only which line the call went through).
    agent_keys = list({c["agent_key"] for c in raw_calls if c.get("agent_key")})
    mapping_by_key: dict = {}
    office_phone_by_key: dict = {}  # agent_key -> org_phones row (a line assigned to an office phone)
    profiles_map: dict = {}
    if agent_keys:
        try:
            db = get_admin_client()
            m_rows = (
                db.table("calls_agent_mappings")
                .select("agent_key, advisor_id, org_phone_id")
                .eq("org_id", org_id)
                .eq("provider", provider)
                .in_("agent_key", agent_keys)
                .execute()
            ).data or []
            mapping_by_key = {m["agent_key"]: m["advisor_id"] for m in m_rows if m.get("advisor_id")}
            if any(m.get("org_phone_id") for m in m_rows):
                org_phones, org_name = _load_org_phones(org_id)
                for m in m_rows:
                    op = org_phones.get(m.get("org_phone_id"))
                    if op:
                        office_phone_by_key[m["agent_key"]] = {
                            **op, "display": _org_phone_display(op.get("label"), org_name),
                        }
            advisor_ids = list(set(mapping_by_key.values()))
            if advisor_ids:
                p_rows = db.table("profiles").select("id, full_name, email").in_("id", advisor_ids).execute()
                profiles_map = {p["id"]: p for p in (p_rows.data or [])}
        except Exception as exc:
            logger.warning("calls _pull_org_calls: advisor mapping enrichment failed (non-fatal): %s", exc)

    # AI summary/transcript come only from the Voicenter webhook capture (voicenter_call_ai) —
    # EXM's package has no AI component, so this is skipped entirely for it.
    call_ids = [c.get("call_id") for c in raw_calls if c.get("call_id")]
    ai_by_call_id: dict = {}
    if provider == "voicenter" and call_ids:
        try:
            db = get_admin_client()
            ai_rows = (
                db.table("voicenter_call_ai")
                .select("call_id, summary, transcript_path")
                .eq("org_id", org_id)
                .in_("call_id", call_ids)
                .execute()
            ).data or []
            ai_by_call_id = {r["call_id"]: r for r in ai_rows}
        except Exception as exc:
            logger.warning("calls _pull_org_calls: AI summary enrichment failed (non-fatal): %s", exc)

    # Contact matching is OUR OWN data (schools/contacts), not the provider's — resolves the
    # counterpart phone number to known person(s)/role/school(s). Non-fatal enrichment.
    contact_map = _build_contact_map(org_id)
    profile_phone_map = _build_profile_phone_map(org_id)
    resolutions_by_call_id = _get_call_resolutions(org_id, call_ids)
    manual_links_by_call_id, manual_exclusions_by_call_id, link_owners_by_call_id = _get_manual_school_overrides(org_id, call_ids)
    linked_card_by_id = _linked_card_names(org_id, {sid for ids in manual_links_by_call_id.values() for sid in ids})

    calls = []
    for c in raw_calls:
        call_id = c.get("call_id")
        agent_key = c.get("agent_key")
        mapped_advisor_id = mapping_by_key.get(agent_key)
        office_phone = office_phone_by_key.get(agent_key)
        counterpart = c.get("counterpart_phone")
        ai_row = ai_by_call_id.get(call_id)
        contact = _resolve_contact_for_call(contact_map, profile_phone_map, resolutions_by_call_id, call_id, counterpart)
        # Who the counterpart is among our own users — even when their number is also saved as a
        # school contact, which wins for the display above. See call_conversations.
        counterpart_user_id = (profile_phone_map.get(_phone_suffix(counterpart)) or {}).get("user_id")
        own_digits = "".join(ch for ch in (agent_key or "") if ch.isdigit())
        calls.append({
            "call_id": call_id,
            "counterpart_user_id": counterpart_user_id,
            "own_key": call_conversations.user_key(mapped_advisor_id)
            or (call_conversations.phone_key(_phone_suffix(agent_key)) if len(own_digits) >= 9 else None),
            "other_key": call_conversations.user_key(counterpart_user_id)
            or call_conversations.phone_key(_phone_suffix(counterpart)),
            "direction": c.get("direction"),
            "counterpart_phone": counterpart,
            "contact_name": contact["contact_name"],
            "contact_role": contact["contact_role"],
            "school_id": contact["school_id"],
            "school_name": contact["school_name"],
            "pending_school_resolution": contact["pending_school_resolution"],
            "pending_contact_resolution": bool(contact.get("pending_contact_resolution")),
            "candidate_schools": contact["candidate_schools"],
            "candidate_contacts": contact.get("candidate_contacts"),
            "linked_school_ids": manual_links_by_call_id.get(call_id, []),
            # Names of the manually linked cards, for the "שם מוסד" column.
            "linked_schools": [linked_card_by_id[sid] for sid in manual_links_by_call_id.get(call_id, []) if sid in linked_card_by_id],
            # school_id -> who linked it (mark_unlinkable decides from it who may undo the link).
            "link_owners": link_owners_by_call_id.get(call_id, {}),
            "school_from_resolution": bool(contact.get("school_from_resolution")),
            "excluded_school_ids": manual_exclusions_by_call_id.get(call_id, []),
            # Kept as representative_code/representative_name in the response (rather than
            # agent_key/agent_label) so the existing frontend keeps working unmodified.
            "representative_code": agent_key,
            "representative_name": c.get("agent_label"),
            "advisor_id": mapped_advisor_id,
            "advisor_profile": profiles_map.get(mapped_advisor_id),
            # Line assigned to an office phone (org_phones) instead of a user.
            "org_phone_id": office_phone["id"] if office_phone else None,
            "org_phone_label": office_phone["display"] if office_phone else None,
            "handler_ids": list(office_phone.get("handler_ids") or []) if office_phone else [],
            # Counterpart is one of our own numbers (colleague / office phone).
            "internal_counterpart": bool(contact.get("internal_counterpart")),
            "counterpart_kind": contact.get("counterpart_kind"),
            "start_time": c.get("start_time"),
            "duration_seconds": c.get("duration_seconds") or 0,
            "status": c.get("status"),
            "recording_available": c.get("recording_available", False),
            "ai_summary": ai_row["summary"] if ai_row else None,
            "ai_summary_available": c.get("ai_summary_available", False),
            "ai_transcript_available": bool(ai_row and ai_row.get("transcript_path")),
        })

    return calls


def _israel_naive(call_start_iso: str | None) -> str:
    """Normalized call start_time (UTC ISO) -> naive Israel-local 'YYYY-MM-DDTHH:MM:SS',
    comparable with the naive date_from/date_to strings callers pass in."""
    try:
        dt = datetime.fromisoformat((call_start_iso or "").replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_IL_TZ).strftime("%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return ""


def _exm_pull_split(provider_config: dict, date_from: str, date_to: str, freetext: str | None = None) -> list[dict]:
    """EXM pull over [date_from, date_to] (optionally free-text filtered). If a single request
    hits the provider's page cap, the range is split in halves and each half re-pulled, so a
    busy day or number can never silently lose calls."""
    calls, truncated = exm_adapter.pull_calls_checked(provider_config, date_from, date_to, freetext=freetext)
    if not truncated:
        return calls
    dt_from, dt_to = datetime.fromisoformat(date_from), datetime.fromisoformat(date_to)
    if dt_to - dt_from < timedelta(hours=1):
        return calls  # can't usefully split further — keep what we have (logged by the adapter)
    mid = dt_from + (dt_to - dt_from) / 2
    fmt = "%Y-%m-%dT%H:%M:%S"
    return (
        _exm_pull_split(provider_config, date_from, mid.strftime(fmt), freetext)
        + _exm_pull_split(provider_config, (mid + timedelta(seconds=1)).strftime(fmt), date_to, freetext)
    )


def collapse_school_calls(calls: list[dict]) -> list[dict]:
    """One school's calls for display: the second record of an internal call is dropped
    (mirror_call_ids on the kept one) and each carries counted_seconds — what it adds to the
    school's total (a conference's overlapping legs are counted once)."""
    kept, dropped = call_conversations.collapse_mirrors(calls)
    seconds = call_conversations.counted_seconds(kept)
    return [
        {**c, "mirror_call_ids": dropped.get(c["call_id"], []), "counted_seconds": seconds[c["call_id"]]}
        for c in kept
    ]


def _can_undo_link(user: dict, linked_by) -> bool:
    """"הסר שיוך שיחה": owners/managers undo any manual link of the org, anyone else only their own."""
    return user["role"] in _MANAGER_ROLES or (bool(linked_by) and linked_by == user["id"])


def _certainly_matched(call: dict, school_id: str) -> bool:
    """The call belongs to the card by its contact numbers alone — undoing a manual link would
    change nothing there, so it isn't offered."""
    return call.get("school_id") == school_id and not call.get("school_from_resolution")


def mark_unlinkable(calls: list[dict], user: dict) -> list[dict]:
    """Personal area: each card in `linked_schools` gets `can_unlink` for this user."""
    for c in calls:
        owners = c.get("link_owners") or {}
        c["linked_schools"] = [
            {**s, "can_unlink": s["id"] in owners and _can_undo_link(user, owners[s["id"]]) and not _certainly_matched(c, s["id"])}
            for s in (c.get("linked_schools") or [])
        ]
    return calls


def mark_school_unlinkable(calls: list[dict], school_calls: list[dict], user: dict, school_id: str) -> list[dict]:
    """A card's calls tab (`calls` = collapse_school_calls of `school_calls`): `unlink_call_ids` =
    the records of the row (itself + its mirrors) that are manually linked to this card, when the
    user may undo every one of them and no record belongs to the card by its numbers — otherwise
    the row would stay after the undo. Empty = no "הסר שיוך שיחה"."""
    by_id = {c["call_id"]: c for c in school_calls}
    for c in calls:
        records = [by_id[i] for i in [c["call_id"], *(c.get("mirror_call_ids") or [])] if i in by_id]
        linked = [r for r in records if school_id in (r.get("link_owners") or {})]
        ok = bool(linked) and not any(_certainly_matched(r, school_id) for r in records) and all(
            _can_undo_link(user, r["link_owners"][school_id]) for r in linked
        )
        c["unlink_call_ids"] = [r["call_id"] for r in linked] if ok else []
    return calls


# Fields of a provider call (before enrichment) kept on a manual link — see _pull_school_calls.
_LINK_SNAPSHOT_FIELDS = (
    "call_id", "direction", "counterpart_phone", "agent_key", "agent_label", "start_time",
    "duration_seconds", "status", "recording_available", "ai_summary_available",
)
# EXM requests of one school's pull run at most this many at once (it answers bursts with 429).
_PARALLEL_EXM_REQUESTS = 3


def _link_snapshot(call: dict) -> dict:
    """A call as the provider returned it, from either a raw or an enriched call (the enriched
    shape renamed agent_key/agent_label to representative_code/representative_name)."""
    raw = {
        **call,
        "agent_key": call.get("agent_key", call.get("representative_code")),
        "agent_label": call.get("agent_label", call.get("representative_name")),
    }
    return {k: raw.get(k) for k in _LINK_SNAPSHOT_FIELDS}


# A call is snapshotted only this long after it ended: a recording may still be processing,
# and a snapshot taken too early would show "no recording" for good. Before that the link is
# simply fetched again (it is in today's range anyway).
_SNAPSHOT_MIN_AGE = timedelta(hours=1)


def _snapshot_is_final(call: dict) -> bool:
    try:
        start = datetime.fromisoformat(str(call.get("start_time")).replace("Z", "+00:00"))
    except ValueError:
        return False
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    ended = start + timedelta(seconds=call.get("duration_seconds") or 0)
    return datetime.now(timezone.utc) - ended >= _SNAPSHOT_MIN_AGE


def _store_link_snapshots(org_id: str, calls: list[dict]) -> None:
    """Saves each call's snapshot + time on its manual links (every card it is linked to), so
    it is never asked from the provider again: an ended call doesn't change. Non-fatal."""
    try:
        db = get_admin_client()
        for c in calls:
            if not c.get("call_id") or not c.get("start_time") or not _snapshot_is_final(c):
                continue
            db.table("calls_call_school_links").update({
                "call_time": c["start_time"], "call_snapshot": _link_snapshot(c),
            }).eq("org_id", org_id).eq("call_id", c["call_id"]).execute()
    except Exception as exc:
        logger.warning("calls: saving manual-link snapshots failed (non-fatal): %s", exc)


def _pull_school_calls(org_id: str, school_id: str, date_from: str, date_to: str) -> list[dict]:
    """One school's calls for [date_from, date_to] (naive Israel-local), same shape and
    same filtering as taking _pull_org_calls and keeping c.school_id == school_id or
    manually-linked, minus manually-excluded.

    For EXM it asks the provider only about the school's own contact numbers instead of
    pulling the whole org's volume — a few requests of ~0.5s each, independent of how many
    calls the org makes. Every returned call is then re-checked against the school's numbers,
    since free-text search may over-match. A manually-linked call comes from the snapshot
    saved on its link (calls_call_school_links.call_snapshot); only a link without one is
    asked from the provider, once, and only when its time (if known) is in the range — a
    district card with ~65 linked calls used to send ~70 requests per load and got 429s
    (2026-12-01). Providers whose number search isn't verified yet (Voicenter) fall back to
    the org-wide pull. Raises HTTPException(400) when the integration isn't configured/enabled."""
    from routers.schools_router import _CONTACT_PHONES_SELECT, _school_phone_suffixes

    cfg = _get_integration_config(org_id)
    if not cfg or not cfg.get("enabled"):
        raise HTTPException(status_code=400, detail="אינטגרציית שיחות אינה מוגדרת או כבויה")
    provider = cfg["provider"]

    def _for_school(calls: list[dict]) -> list[dict]:
        return [
            c for c in calls
            if school_id not in (c.get("excluded_school_ids") or [])
            and (c.get("school_id") == school_id or school_id in (c.get("linked_school_ids") or []))
        ]

    if provider != "exm":
        return _for_school(_pull_org_calls(org_id, date_from, date_to)["calls"])

    now_il = datetime.now(_IL_TZ).replace(tzinfo=None, microsecond=0)
    if datetime.fromisoformat(date_from) > now_il:
        return []
    date_to = min(datetime.fromisoformat(date_to), now_il).strftime("%Y-%m-%dT%H:%M:%S")

    db = get_admin_client()
    school_rows = (
        db.table("schools").select(f"id, {_CONTACT_PHONES_SELECT}")
        .eq("id", school_id).eq("org_id", org_id).limit(1).execute()
    ).data or []
    suffixes = _school_phone_suffixes(school_rows[0] if school_rows else None)
    link_rows = (
        db.table("calls_call_school_links").select("call_id, call_time, call_snapshot")
        .eq("org_id", org_id).eq("school_id", school_id).eq("state", "linked").execute()
    ).data or []

    def _in_range(call_time) -> bool:
        return date_from <= _israel_naive(call_time) <= date_to

    raw_by_id: dict = {}
    to_fetch: list[str] = []
    for r in link_rows:
        # An unreadable stored time counts as unknown (fetched), never as "out of range".
        if _israel_naive(r.get("call_time")) and not _in_range(r.get("call_time")):
            continue
        snapshot = r.get("call_snapshot")
        if snapshot and snapshot.get("call_id") == r["call_id"] and snapshot.get("start_time"):
            raw_by_id[r["call_id"]] = snapshot
        else:
            to_fetch.append(r["call_id"])

    provider_config = cfg.get("config") or {}

    def _search_number(suffix: str) -> list[dict]:
        return [
            c for c in _exm_pull_split(provider_config, date_from, date_to, freetext="0" + suffix)
            if _phone_suffix(c.get("counterpart_phone")) == suffix
        ]

    def _fetch_linked(call_id: str) -> list[dict]:
        return [
            c for c in exm_adapter.pull_calls(provider_config, date_from, date_to, call_id=call_id)
            if c.get("call_id") == call_id and _in_range(c.get("start_time"))
        ]

    # Short codes (e.g. "*3") would free-text-match half the call log — real numbers only.
    # Each number / linked call is an independent provider request, so they run concurrently
    # (provider-only threads, same as _pull_raw_calls).
    tasks = [(_search_number, s) for s in sorted(s for s in suffixes if len(s) >= 7)]
    tasks += [(_fetch_linked, cid) for cid in to_fetch]
    fetched_linked: list[dict] = []
    if tasks:
        with ThreadPoolExecutor(max_workers=min(_PARALLEL_EXM_REQUESTS, len(tasks))) as pool:
            for (fn, _arg), found in zip(tasks, pool.map(lambda t: t[0](t[1]), tasks)):
                for c in found:
                    raw_by_id[c["call_id"]] = c
                if fn is _fetch_linked:
                    fetched_linked.extend(found)
    if fetched_linked:
        _store_link_snapshots(org_id, fetched_linked)

    raw_calls = sorted(raw_by_id.values(), key=lambda c: c.get("start_time") or "", reverse=True)
    return _for_school(_enrich_raw_calls(org_id, provider, raw_calls))


# ניהול-שיחות (day/week view) and ביצועים (Sun–Fri week) never need more than a week —
# an org-wide pull grows with every extra day, so wider ranges are refused up front.
_ADMIN_CALLS_MAX_SPAN_DAYS = 6
# אזור אישי keeps its free date range; a month is the most that still loads in reasonable time.
_MY_CALLS_MAX_SPAN_DAYS = 30


def _require_span_within(date_from: str, date_to: str, max_span_days: int, detail: str) -> None:
    try:
        span_days = (datetime.fromisoformat(date_to).date() - datetime.fromisoformat(date_from).date()).days
    except ValueError:
        raise HTTPException(status_code=400, detail="תאריך לא תקין")
    if span_days > max_span_days:
        raise HTTPException(status_code=400, detail=detail)


@router.get("/calls")
def list_calls(
    user: Annotated[dict, Depends(get_current_user)],
    date_from: str,
    date_to: str,
    advisor_id: str | None = None,
    include_meetings: bool = False,
):
    """include_meetings: ניהול → שיחות's "שיוך לפגישה" column (ביצועים doesn't need it).
    Owner/manager, or an advisor granted the שיחות or ביצועים tab (admin_access)."""
    db = get_admin_client()
    admin_access.require_any_admin_access(db, user, ["admin_tab_calls", "admin_tab_performance"])
    _require_span_within(date_from, date_to, _ADMIN_CALLS_MAX_SPAN_DAYS, "ניתן להציג עד שבוע אחד בכל פעם")
    result = _pull_org_calls(user["org_id"], date_from, date_to)
    org_calls = result["calls"]
    if advisor_id:
        result["calls"] = [c for c in org_calls if c["advisor_id"] == advisor_id]
    # What was SAID in a colleague's call (AI summary / transcript) is part of
    # "שמיעת הקלטות, קריאת סיכומים ותמלולים" — an advisor without it gets the call without
    # its content. Their own calls keep it (they see it in אזור אישי anyway).
    if user["role"] == "advisor" and not admin_access.has_admin_access(db, user, "admin_calls_recordings"):
        result["calls"] = [
            c if user["id"] in (c.get("advisor_id"), c.get("counterpart_user_id"))
            else {**c, "ai_summary": None, "ai_transcript_available": False}
            for c in result["calls"]
        ]
    if include_meetings:
        # Mirrors are looked up among all the org's calls, so a colleague's linked record
        # is still found when the list is filtered to one advisor.
        result["calls"] = _with_linked_meetings(user["org_id"], result["calls"], org_calls)
    return result


@router.get("/integration-status")
def get_calls_integration_status(user: Annotated[dict, Depends(get_current_user)]):
    """Lightweight check (no provider API call) used by the personal area to decide
    whether to show the "שיחות" tab at all — available to every role, not just managers."""
    cfg = _get_integration_config(user["org_id"])
    return {"enabled": bool(cfg and cfg.get("enabled"))}


@router.get("/my-calls")
def list_my_calls(
    user: Annotated[dict, Depends(get_current_user)],
    date_from: str,
    date_to: str,
):
    """Personal-area variant of /calls — any authenticated user, scoped to their own calls
    only (advisor_id resolved server-side from the JWT, same friendly-empty-state pattern
    as schools_router.list_school_calls)."""
    # Checked before the pull: the except below maps every 400 to "integration disabled".
    _require_span_within(date_from, date_to, _MY_CALLS_MAX_SPAN_DAYS, "ניתן להציג עד 31 ימים בכל פעם — יש לצמצם את טווח התאריכים")
    try:
        result = _pull_org_calls(user["org_id"], date_from, date_to)
    except HTTPException as exc:
        if exc.status_code == 400:
            return {"calls": [], "calls_enabled": False}
        raise
    calls = [
        c for c in result["calls"]
        if c["advisor_id"] == user["id"] or user["id"] in (c.get("handler_ids") or [])
    ]
    calls = mark_unlinkable(_with_linked_meetings(user["org_id"], calls, result["calls"]), user)
    return {"calls": calls, "calls_enabled": True}


_LINKED_MEETING_SELECT = (
    "id, school_id, meeting_date, status, start_time, end_time, advisor_ids, advisor_id, "
    "advisor_name_text, participants, meeting_type, meeting_service_type, stage_scope, "
    "calls_start_time, calls_duration_seconds, offline_work_entries, schools!inner(name, org_id)"
)


def _with_linked_meetings(org_id: str, calls: list[dict], org_calls: list[dict]) -> list[dict]:
    """Adds `linked_meeting` (the meeting a call counts in, or None) for the "שיוך לפגישה"
    column (אזור אישי + ניהול → שיחות). An internal call is two provider records and only one
    of them is linked (meeting_call_links is unique per call), so a call whose own record isn't
    linked shows its mirror's meeting (`via_mirror` + the colleague's name). Non-fatal."""
    out = [{**c, "linked_meeting": None} for c in calls]
    if not calls:
        return out
    try:
        db = get_admin_client()
        mirrors = {}
        # Only records with both side keys can be mirrors (is_mirror) — keeps an org-wide week cheap.
        internal = [o for o in org_calls if o.get("own_key") and o.get("other_key")]
        for c in calls:
            if c.get("counterpart_user_id"):
                twin = call_conversations.find_mirror(c, internal)
                if twin:
                    mirrors[c["call_id"]] = twin
        ids = list({c["call_id"] for c in calls} | {t["call_id"] for t in mirrors.values()})
        links = (
            db.table("meeting_call_links").select("call_id, meeting_id")
            .eq("org_id", org_id).in_("call_id", ids).execute()
        ).data or []
        meeting_by_call = {r["call_id"]: r["meeting_id"] for r in links}
        if not meeting_by_call:
            return out
        meetings = (
            db.table("meetings").select(_LINKED_MEETING_SELECT)
            .in_("id", list(set(meeting_by_call.values()))).eq("schools.org_id", org_id).execute()
        ).data or []
        meetings_by_id = {m["id"]: m for m in meetings}

        names = {}
        advisor_ids = list({a for m in meetings for a in (m.get("advisor_ids") or [m.get("advisor_id")]) if a})
        if advisor_ids:
            try:
                names = {
                    p["id"]: p.get("full_name") or p.get("email")
                    for p in db.table("profiles").select("id, full_name, email").in_("id", advisor_ids).execute().data or []
                }
            except Exception as exc:
                logger.warning("linked meetings: advisor names failed (non-fatal): %s", exc)

        for c in out:
            twin = mirrors.get(c["call_id"])
            via_mirror = c["call_id"] not in meeting_by_call and twin is not None
            m = meetings_by_id.get(meeting_by_call.get(twin["call_id"] if via_mirror else c["call_id"]))
            if not m:
                continue
            ids_ = [a for a in (m.get("advisor_ids") or [m.get("advisor_id")]) if a]
            c["linked_meeting"] = {
                **{k: v for k, v in m.items() if k != "schools"},
                "school_name": (m.get("schools") or {}).get("name"),
                "advisor_names": [names[a] for a in ids_ if names.get(a)],
                "via_mirror": via_mirror,
                "mirror_advisor_name": ((twin or {}).get("advisor_profile") or {}).get("full_name") if via_mirror else None,
            }
    except Exception as exc:
        logger.warning("linked meetings enrichment failed (non-fatal): %s", exc)
    return out


class LinkCallSchoolIn(BaseModel):
    school_id: str
    # The call's start_time — required from a non-manager (to verify the call is theirs);
    # optional for owners/managers, where it only enables the same-day meeting recompute.
    call_time: str | None = None


def _link_time_fields(call: dict | None) -> dict:
    """Snapshot + time for a manual link row, only from the provider's own data — a link's
    call_time decides which days it is looked up for, so a client-sent time (unverified for a
    manager) is never stored: a wrong one would hide the call from the card for good."""
    if call and call.get("start_time") and _snapshot_is_final(call):
        return {"call_time": call["start_time"], "call_snapshot": _link_snapshot(call)}
    return {}


def _is_own_call(call: dict, user_id: str) -> bool:
    """Same rule as /my-calls: the user's own line, or an office line they handle."""
    return call.get("advisor_id") == user_id or user_id in (call.get("handler_ids") or [])


def _find_call_on_day(org_id: str, call_id: str, call_time_iso: str) -> tuple[dict | None, list[dict]]:
    """The call with this id among the org's calls of its Israel-local day, plus that day's calls."""
    date_str = _call_date_il(call_time_iso)
    if not date_str:
        raise HTTPException(status_code=400, detail="מועד השיחה אינו תקין")
    day_calls = _pull_org_calls(org_id, f"{date_str}T00:00:00", f"{date_str}T23:59:59")["calls"]
    return next((c for c in day_calls if c.get("call_id") == call_id), None), day_calls


def _write_manual_link(db, org_id: str, call_id: str, school_id: str, user_id: str,
                       extra: dict | None = None, answered_resolution_id: str | None = None) -> tuple[bool, str | None]:
    """Writes the manual 'linked' row of (call, card). A link that already exists keeps its
    linker — nobody takes over a colleague's link, and with it the right to undo it; only
    `extra` (time/snapshot) is refreshed. A link over an exclusion remembers it
    (previous_state), so undoing the link hides the call again. Returns (made by this call,
    who the link belongs to)."""
    existing = (
        db.table("calls_call_school_links").select("id, state, linked_by")
        .eq("org_id", org_id).eq("call_id", call_id).eq("school_id", school_id).limit(1).execute()
    ).data or []
    if existing and existing[0].get("state") == "linked":
        if extra:
            db.table("calls_call_school_links").update(extra).eq("id", existing[0]["id"]).execute()
        return False, existing[0].get("linked_by")
    db.table("calls_call_school_links").upsert({
        "org_id": org_id,
        "call_id": call_id,
        "school_id": school_id,
        "linked_by": user_id,
        "linked_at": datetime.now(timezone.utc).isoformat(),
        "state": "linked",
        "previous_state": "excluded" if existing else None,
        "answered_resolution_id": answered_resolution_id,
        **(extra or {}),
    }, on_conflict="org_id,call_id,school_id").execute()
    return True, user_id


def _close_prompt_answered_by_link(db, org_id: str, call_id: str, school_id: str, user_id: str) -> str | None:
    """A manual link that answers the call's open "which school?" question closes it, so its
    popup/bell stop asking: any school answers an 'unknown' one, a candidate an 'ambiguous' one.
    Returns the closed question's id (kept on the link, so undoing the link reopens it).
    Non-fatal — the link itself is already saved."""
    try:
        rows = (
            db.table("calls_call_contact_resolutions").select("*")
            .eq("org_id", org_id).eq("call_id", call_id).is_("resolved_school_id", "null")
            .limit(1).execute()
        ).data or []
        if not rows:
            return None
        resolution = rows[0]
        if (resolution.get("kind") or "ambiguous") != "unknown":
            if school_id not in [s.get("id") for s in (resolution.get("candidate_schools") or [])]:
                return None
        now_iso = datetime.now(timezone.utc).isoformat()
        updated = (
            db.table("calls_call_contact_resolutions")
            .update({"resolved_school_id": school_id, "resolved_by": user_id, "resolved_at": now_iso})
            .eq("id", resolution["id"]).is_("resolved_school_id", "null").execute()
        ).data
        if updated:
            _mark_call_notifications_read(db, call_id, _resolution_readers(resolution, user_id), now_iso)
            return resolution["id"]
    except Exception as exc:
        logger.warning("link_call_school: closing the open prompt failed (non-fatal): %s", exc)
    return None


def _already_counted_via(org_id: str, call_id: str, body: LinkCallSchoolIn, day_calls: list[dict] | None) -> str | None:
    """Name of the colleague through whom this same conversation is already linked to the school
    (so it isn't counted again), or None. A manager's day is pulled only when the school has
    another call linked since this one took place. Informational only — never raises."""
    try:
        if day_calls is None:
            if not body.call_time:
                return None
            rows = (
                get_admin_client().table("calls_call_school_links").select("call_id")
                .eq("org_id", org_id).eq("school_id", body.school_id).eq("state", "linked")
                .neq("call_id", call_id).gte("linked_at", body.call_time).limit(1).execute()
            ).data
            if not rows:
                return None
            _, day_calls = _find_call_on_day(org_id, call_id, body.call_time)
        call = next((c for c in day_calls if c.get("call_id") == call_id), None)
        if not call:
            return None
        twin = call_conversations.find_mirror(call, [
            c for c in day_calls
            if body.school_id not in (c.get("excluded_school_ids") or [])
            and (c.get("school_id") == body.school_id or body.school_id in (c.get("linked_school_ids") or []))
        ])
        if not twin:
            return None
        return (twin.get("advisor_profile") or {}).get("full_name") or "הצד השני בשיחה"
    except Exception as exc:
        logger.warning("link_call_school: counted-already lookup failed (non-fatal): %s", exc)
        return None


@router.post("/calls/{call_id}/link-school")
def link_call_school(
    call_id: str,
    body: LinkCallSchoolIn,
    user: Annotated[dict, Depends(get_current_user)],
    background_tasks: BackgroundTasks,
):
    """Manually attaches a call to a school's שיחות tab — independent of (and in addition
    to) any auto-detected contact match. A call can be linked to any number of schools;
    linking to one never removes it from another. The target may be any card of the org
    (school, directory copy, district/ownership). Owners/managers may link any call; anyone
    else only their own calls (personal area) — verified here against the provider's data."""
    is_manager = user["role"] in _MANAGER_ROLES
    if not is_manager and not body.call_time:
        raise HTTPException(status_code=400, detail="חסר מועד השיחה")

    db = get_admin_client()
    school_row = db.table("schools").select("id").eq("id", body.school_id).eq("org_id", user["org_id"]).execute()
    if not school_row.data:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")

    # Cross-org hijack guard: if this call_id is already linked to a school in a
    # DIFFERENT org, it genuinely belongs to that org's call data (calls themselves live
    # only in the provider's system, scoped by that org's own API credentials/webhook —
    # see calls_router module docstring on org-scoping) — refuse to attach it here rather
    # than silently creating a second, cross-org link to the same call_id.
    hijack_check = db.table("calls_call_school_links").select("org_id").eq("call_id", call_id).neq("org_id", user["org_id"]).limit(1).execute()
    if hijack_check.data:
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")

    # A non-manager may link only a call of their own — checked against the provider's data
    # of the call's day, never trusted from the client. A manager's day is pulled only after
    # the write (for the meeting recompute), so their link never waits on the provider.
    day_calls = None
    call = None
    if not is_manager:
        call, day_calls = _find_call_on_day(user["org_id"], call_id, body.call_time)
        if not call or not _is_own_call(call, user["id"]):
            raise HTTPException(status_code=404, detail="השיחה לא נמצאה ברשימת השיחות שלך")

    for attempt in range(2):
        try:
            db = get_admin_client()
            created, owner = _write_manual_link(db, user["org_id"], call_id, body.school_id, user["id"], _link_time_fields(call))
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("link_call_school failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    answered_id = _close_prompt_answered_by_link(get_admin_client(), user["org_id"], call_id, body.school_id, user["id"])
    if created and answered_id:
        try:
            get_admin_client().table("calls_call_school_links").update({"answered_resolution_id": answered_id}) \
                .eq("org_id", user["org_id"]).eq("call_id", call_id).eq("school_id", body.school_id).execute()
        except Exception as exc:
            logger.warning("link_call_school: recording the answered prompt failed (non-fatal): %s", exc)
    counted_via = _already_counted_via(user["org_id"], call_id, body, day_calls)

    if body.call_time:
        if day_calls is not None:
            # Reflect the link just written instead of pulling the day again.
            for c in day_calls:
                if c.get("call_id") == call_id and body.school_id not in (c.get("linked_school_ids") or []):
                    c["linked_school_ids"] = [*(c.get("linked_school_ids") or []), body.school_id]
        # After the response: a manager's link would otherwise wait on the provider pull.
        background_tasks.add_task(_after_manual_school_attribution, user["org_id"], body.school_id, body.call_time, day_calls)

    # A link a colleague made before stays theirs — this user may then not undo it ("הסר שיוך שיחה").
    return {"ok": True, "already_counted_via": counted_via, "can_unlink": _can_undo_link(user, owner)}


class ExcludeCallSchoolIn(BaseModel):
    school_id: str
    # The same conversation's other records (collapse_school_calls) — removed with it, or the
    # twin would appear in its place.
    mirror_call_ids: list[str] = Field(default_factory=list, max_length=10)


@router.post("/calls/{call_id}/exclude-from-school")
def exclude_call_from_school(
    call_id: str,
    body: ExcludeCallSchoolIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Hides a call from ONE specific school's שיחות tab — purely local to that school's
    card. Never deletes the underlying call/AI data, never affects any other school's tab,
    and never affects the admin 'ניהול-שיחות' table (which keeps showing every call
    regardless). Owner/manager always allowed; advisor only if explicitly granted the
    can_remove_call_from_school permission (role default or per-user override — see
    schools_router.PERMISSION_DEFAULTS)."""
    from routers.schools_router import _advisor_has_access_to_school_row, _check_permission

    db = get_admin_client()
    # Org check applies to BOTH branches below (owner/manager included) — previously only
    # the advisor branch filtered school_id by org_id, so a manager of org B could pass a
    # school_id belonging to org A and silently exclude a call from org A's school tab.
    school_row = db.table("schools").select("id, restrict_access_to").eq("id", body.school_id).eq("org_id", user["org_id"]).execute()
    if not school_row.data:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
    if user["role"] not in _MANAGER_ROLES:
        if not _check_permission(db, user, "can_remove_call_from_school"):
            raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")
        if not _advisor_has_access_to_school_row(db, user["id"], school_row.data[0]):
            raise HTTPException(status_code=403, detail="אין הרשאה לצפות בבית ספר זה")

    call_ids = list(dict.fromkeys([call_id, *body.mirror_call_ids]))
    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("calls_call_school_links").upsert([{
                "org_id": user["org_id"],
                "call_id": cid,
                "school_id": body.school_id,
                "linked_by": user["id"],
                "state": "excluded",
            } for cid in call_ids], on_conflict="org_id,call_id,school_id").execute()
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("exclude_call_from_school failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    # The school's meeting must stop counting it too.
    try:
        from routers.schools_router import _recompute_meeting_aggregates
        db = get_admin_client()
        removed = (
            db.table("meeting_call_links").delete()
            .eq("org_id", user["org_id"]).eq("school_id", body.school_id).in_("call_id", call_ids).execute()
        ).data or []
        for mid in {r["meeting_id"] for r in removed}:
            _recompute_meeting_aggregates(db, mid)
    except Exception as exc:
        logger.warning("exclude_call_from_school: meeting update failed (non-fatal): %s", exc)

    return {"ok": True}


class UnlinkCallSchoolIn(BaseModel):
    school_id: str
    # The same conversation's other records linked to this card (mark_school_unlinkable) —
    # undone with it, or the twin would keep the row in the tab.
    mirror_call_ids: list[str] = Field(default_factory=list, max_length=10)
    # Only picks the day whose meetings are recomputed when the link has no stored time.
    call_time: str | None = None


def _within_seconds(a_iso, b_iso, seconds: int) -> bool:
    try:
        a, b = (datetime.fromisoformat(str(x).replace("Z", "+00:00")) for x in (a_iso, b_iso))
    except ValueError:
        return False
    return abs((a - b).total_seconds()) <= seconds


def _reopen_prompt_answered_by_link(db, org_id: str, call_id: str, school_id: str, link: dict) -> dict | None:
    """Undoing a link that answered the call's "which school?" question asks it again — unless
    another manual link of the call still answers it. A link without answered_resolution_id (made
    before it was recorded, or one that closed nothing): an 'unknown' question resolved to this
    card (only a link answers one), or an 'ambiguous' one the same user resolved to it within
    seconds of the link — the link closed it; an answer given in the popup stays. Returns the
    reopened question, or None. Non-fatal."""
    try:
        rows = (
            db.table("calls_call_contact_resolutions").select("id, kind, resolved_school_id, resolved_by, resolved_at, candidate_schools")
            .eq("org_id", org_id).eq("call_id", call_id).limit(1).execute()
        ).data or []
        if not rows or rows[0].get("resolved_school_id") != school_id:
            return None
        resolution = rows[0]
        kind = resolution.get("kind") or "ambiguous"
        if link.get("answered_resolution_id"):
            if link["answered_resolution_id"] != resolution["id"]:
                return None
        elif kind != "unknown" and not (
            resolution.get("resolved_by") == link.get("linked_by")
            and _within_seconds(link.get("linked_at"), resolution.get("resolved_at"), 60)
        ):
            return None
        others = [
            r["school_id"] for r in (
                db.table("calls_call_school_links").select("school_id")
                .eq("org_id", org_id).eq("call_id", call_id).eq("state", "linked").execute()
            ).data or []
        ]
        candidates = {s.get("id") for s in (resolution.get("candidate_schools") or [])}
        still_answered = bool(others) if kind == "unknown" else any(o in candidates for o in others)
        if still_answered:
            return None
        reopened = (
            db.table("calls_call_contact_resolutions").update({
                "resolved_school_id": None, "resolved_by": None, "resolved_at": None,
                "resolved_contact_name": None, "resolved_contact_role": None,
            }).eq("id", resolution["id"]).eq("resolved_school_id", school_id).execute()
        ).data
        return resolution if reopened else None
    except Exception as exc:
        logger.warning("unlink_call_school: reopening the prompt failed (non-fatal): %s", exc)
        return None


def _after_unlink(org_id: str, call_ids: list[str], school_id: str, call_time_iso) -> None:
    """The cards the call still belongs to (by its numbers, or other links) get it back on that
    day's meeting — the undo removed it from the card's meeting. The card itself too: the other
    side's record of the same conversation may still be linked to it (an internal call), and the
    meeting must keep counting it through that record. Non-fatal."""
    date_str = _call_date_il(call_time_iso)
    if not date_str:
        return
    try:
        day_calls = _pull_org_calls(org_id, f"{date_str}T00:00:00", f"{date_str}T23:59:59")["calls"]
        school_ids = {school_id} | {
            sid for c in day_calls if c.get("call_id") in call_ids
            for sid in [c.get("school_id"), *(c.get("linked_school_ids") or [])]
            if sid and sid not in (c.get("excluded_school_ids") or [])
        }
        for sid in school_ids:
            _after_manual_school_attribution(org_id, sid, call_time_iso, day_calls)
    except Exception as exc:
        logger.warning("unlink_call_school: re-attribution failed (non-fatal): %s", exc)


@router.post("/calls/{call_id}/unlink-school")
def unlink_call_school(
    call_id: str,
    body: UnlinkCallSchoolIn,
    user: Annotated[dict, Depends(get_current_user)],
    background_tasks: BackgroundTasks,
):
    """"הסר שיוך שיחה": undoes a manual link of a call to a card (a "שייך שיחה" or an "unknown
    number" answer) — back to how it was before: the row is removed (or hidden again, when the
    link was made over an exclusion), the question it answered is asked again, and the card's
    meeting stops counting the call. Owners/managers undo any link of the org, anyone else only
    links they made. A certain (contact-number) match is never a link, so it can't be undone."""
    call_ids = list(dict.fromkeys([call_id, *body.mirror_call_ids]))
    for attempt in range(2):
        try:
            db = get_admin_client()
            links = (
                db.table("calls_call_school_links")
                .select("id, call_id, linked_by, linked_at, state, previous_state, answered_resolution_id, call_time")
                .eq("org_id", user["org_id"]).eq("school_id", body.school_id).in_("call_id", call_ids)
                .eq("state", "linked").execute()
            ).data or []
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("unlink_call_school failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    if not any(l["call_id"] == call_id for l in links):
        raise HTTPException(status_code=404, detail="השיוך לא נמצא — ייתכן שכבר הוסר")
    if not all(_can_undo_link(user, l.get("linked_by")) for l in links):
        raise HTTPException(status_code=403, detail="ניתן להסיר רק שיוך שביצעת בעצמך")

    removed = []
    for link in links:
        try:
            db = get_admin_client()
            q = db.table("calls_call_school_links")
            if link.get("previous_state") == "excluded":
                q = q.update({"state": "excluded", "previous_state": None, "answered_resolution_id": None})
            else:
                q = q.delete()
            if q.eq("id", link["id"]).eq("state", "linked").execute().data:
                removed.append(link)
        except Exception as exc:
            logger.error("unlink_call_school: removing link %s failed: %s", link["id"], exc, exc_info=True)
            raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    if not removed:
        raise HTTPException(status_code=404, detail="השיוך לא נמצא — ייתכן שכבר הוסר")

    db = get_admin_client()
    reopened = None
    for link in removed:
        reopened = _reopen_prompt_answered_by_link(db, user["org_id"], link["call_id"], body.school_id, link) or reopened

    # The card's meeting stops counting it (same as exclude-from-school).
    removed_ids = [l["call_id"] for l in removed]
    try:
        from routers.schools_router import _recompute_meeting_aggregates
        dropped = (
            db.table("meeting_call_links").delete()
            .eq("org_id", user["org_id"]).eq("school_id", body.school_id).in_("call_id", removed_ids).execute()
        ).data or []
        for mid in {r["meeting_id"] for r in dropped}:
            _recompute_meeting_aggregates(db, mid)
    except Exception as exc:
        logger.warning("unlink_call_school: meeting update failed (non-fatal): %s", exc)

    call_time = next((l["call_time"] for l in removed if l.get("call_time")), None) or body.call_time
    if call_time:
        background_tasks.add_task(_after_unlink, user["org_id"], removed_ids, body.school_id, call_time)
    # What the row shows again: an ambiguous call "ממתין לשיוך" (with its candidates, so a new
    # link answers it); an unknown number nothing — its popup asks again.
    ambiguous = bool(reopened) and (reopened.get("kind") or "ambiguous") != "unknown"
    return {
        "ok": True,
        "prompt_reopened": bool(reopened),
        "pending_school_resolution": ambiguous,
        "candidate_schools": (reopened.get("candidate_schools") or []) if ambiguous else [],
    }


class ResolveCallContactSchoolIn(BaseModel):
    school_id: str
    # Which person of candidate_contacts the user talked to (optional: older tabs send only the school).
    contact_key: str | None = None


@router.patch("/calls/{call_id}/resolve-contact-school")
def resolve_call_contact_school(
    call_id: str,
    body: ResolveCallContactSchoolIn,
    user: Annotated[dict, Depends(get_current_user)],
):
    """Resolves which school a call belongs to. Handles two resolution kinds:
    - 'ambiguous' — same contact number is a contact at several schools; the chosen school
      must be one of the candidates. Resolution flows back through _resolve_contact_for_call.
    - 'unknown' — the counterpart number matches no school at all; any school in the org is
      a valid target. Resolution is persisted as a manual calls_call_school_links row so
      the call shows in that school's שיחות tab and is attributed to a same-day meeting.
    Only the notified recipient(s) or an owner/manager may decide."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("calls_call_contact_resolutions")
                .select("*")
                .eq("org_id", user["org_id"])
                .eq("call_id", call_id)
                .limit(1)
                .execute()
            ).data
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("resolve_call_contact_school failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    if not rows:
        raise HTTPException(status_code=404, detail="לא נמצאה שיחה הממתינה לשיוך")
    resolution = rows[0]
    kind = resolution.get("kind") or "ambiguous"

    is_recipient = user["id"] in (resolution.get("notified_recipient_ids") or [])
    if not is_recipient and user["role"] not in _MANAGER_ROLES:
        raise HTTPException(status_code=403, detail="אין הרשאה לשייך שיחה זו")

    if kind == "unknown":
        school_row = (
            db.table("schools").select("id, name")
            .eq("id", body.school_id).eq("org_id", user["org_id"]).limit(1).execute()
        ).data
        if not school_row:
            raise HTTPException(status_code=400, detail="בית הספר שנבחר אינו תקין")
    else:
        candidate_ids = [s["id"] for s in (resolution.get("candidate_schools") or [])]
        if body.school_id not in candidate_ids:
            raise HTTPException(status_code=400, detail="בית הספר שנבחר אינו אחד מהמועמדים לשיחה זו")
    chosen_contact = None
    if body.contact_key and kind != "unknown":
        chosen_contact = next((o for o in (resolution.get("candidate_contacts") or [])
                               if o.get("key") == body.contact_key), None)
        if not chosen_contact or chosen_contact.get("school_id") != body.school_id:
            raise HTTPException(status_code=400, detail="איש הקשר שנבחר אינו אחד מהאפשרויות לשיחה זו")

    now_iso = datetime.now(timezone.utc).isoformat()
    for attempt in range(2):
        try:
            db = get_admin_client()
            # Conditional on resolved_school_id still being unset — since the notification is
            # only cleared for the recipient who actually acts (see below), more than one
            # notified recipient can still have an actionable, unread copy of this same call
            # at once. Without this guard, a second person resolving later would silently
            # overwrite the first person's choice with a different school.
            update_result = (
                db.table("calls_call_contact_resolutions")
                .update({
                    "resolved_school_id": body.school_id,
                    "resolved_by": user["id"],
                    "resolved_at": now_iso,
                    **({"resolved_contact_name": chosen_contact.get("name"),
                        "resolved_contact_role": chosen_contact.get("role")} if chosen_contact else {}),
                })
                .eq("id", resolution["id"])
                .is_("resolved_school_id", "null")
                .execute()
            )
            if not update_result.data:
                raise HTTPException(status_code=400, detail="השיחה כבר שויכה לבית ספר על ידי משתמש/ת אחר/ת")
            if kind == "unknown":
                # Unknown numbers have no contact_map entry to flow through — persist the
                # school attribution as a manual per-call link (same mechanism as the admin
                # "שייך שיחה לבית ספר" action).
                _write_manual_link(
                    db, user["org_id"], call_id, body.school_id, user["id"],
                    # Server-stored from the provider at scan time (never from the client).
                    {"call_time": resolution["call_time"]} if resolution.get("call_time") else None,
                    answered_resolution_id=resolution["id"],
                )
            # Mark the notification tied to this call as read only for the recipient who
            # actually resolved it — other owners/managers notified as a fallback (unmapped
            # line) still see their own copy until they open and act on it themselves.
            # An office line's handlers share one question, so all their copies close.
            _mark_call_notifications_read(db, call_id, _resolution_readers(resolution, user["id"]), now_iso)
            break
        except HTTPException:
            raise
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("resolve_call_contact_school: update failed for call=%s: %s", call_id, exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    _after_manual_school_attribution(user["org_id"], body.school_id, resolution.get("call_time"))

    return {"ok": True}


def _call_date_il(call_time_iso) -> str | None:
    """A call's start time (UTC ISO) -> its Israel-local date 'YYYY-MM-DD' (None if unparsable)."""
    try:
        dt = datetime.fromisoformat(str(call_time_iso or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_IL_TZ).date().isoformat()


def _after_manual_school_attribution(org_id: str, school_id: str, call_time_iso, calls_for_day: list[dict] | None = None) -> None:
    """Immediately attributes a call just tied to a school (by hand) to a same-day meeting +
    runs the opt-in auto-completion check, so the effect is visible now — the scan already
    handled this call without that school, and the recompute cron only covers today/yesterday.
    `calls_for_day` = that day's enriched calls when the caller already has them — they must
    already reflect the new attribution. Non-fatal: the attribution itself is already saved."""
    date_str = _call_date_il(call_time_iso)
    if not date_str:
        return
    try:
        from routers.schools_router import (
            _maybe_auto_complete_meeting,
            _recompute_meeting_call_activity,
        )
        if calls_for_day is None:
            calls_for_day = _pull_org_calls(org_id, f"{date_str}T00:00:00", f"{date_str}T23:59:59")["calls"]
        calls_for_school = [
            c for c in calls_for_day
            if school_id not in (c.get("excluded_school_ids") or [])
            and (c.get("school_id") == school_id or school_id in (c.get("linked_school_ids") or []))
        ]
        _store_link_snapshots(org_id, [c for c in calls_for_school if school_id in (c.get("linked_school_ids") or [])])
        db = get_admin_client()
        affected = _recompute_meeting_call_activity(db, org_id, school_id, date_str, calls_for_school)
        for mid in affected:
            _maybe_auto_complete_meeting(db, org_id, mid)
    except Exception as exc:
        logger.warning("manual school attribution: inline meeting recompute failed (non-fatal): %s", exc)


# ---------------------------------------------------------------------------
# Unknown-number call prompts — the interrupting popup that asks the advisor
# whether an unrecognised number belongs to a school (and optionally saves it
# as a contact). Rows live in calls_call_contact_resolutions with kind='unknown'.
# ---------------------------------------------------------------------------

def _fmt_phone(raw) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(digits) == 12 and digits.startswith("972"):
        digits = "0" + digits[3:]
    return digits or str(raw or "")


@router.get("/calls/unknown/my-prompts")
def list_my_unknown_call_prompts(user: Annotated[dict, Depends(get_current_user)]):
    """Open 'unknown number' prompts addressed to the current user — feeds the Sidebar poll
    that raises the interrupting popup. Denormalised call fields on the row mean no provider
    round-trip is needed here."""
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("calls_call_contact_resolutions")
                .select("call_id, call_time, call_direction, call_duration_seconds, counterpart_phone")
                .eq("org_id", user["org_id"])
                .eq("kind", "unknown")
                .or_(_my_prompt_filter(user["id"]))
                .is_("resolved_school_id", "null")
                .is_("dismissed_at", "null")
                .order("call_time", desc=True)
                .execute()
            ).data or []
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("list_my_unknown_call_prompts failed after 2 attempts: %s", exc)
                return {"prompts": []}

    return {"prompts": [{
        "call_id": r["call_id"],
        "call_time": r.get("call_time"),
        "direction": r.get("call_direction"),
        "duration_seconds": r.get("call_duration_seconds") or 0,
        "counterpart_phone": r.get("counterpart_phone"),
        "counterpart_phone_display": _fmt_phone(r.get("counterpart_phone")),
    } for r in rows]}


def _needs_unknown_prompt(c: dict) -> bool:
    """Track B: should this (enriched) call raise "שיחה עם מספר לא מוכר"? Asked: the line's
    user, or the handlers of the office phone the line is assigned to. Never for one of our
    own numbers (a colleague / an office phone — internal_counterpart)."""
    return bool(
        (c.get("advisor_id") or (c.get("org_phone_id") and c.get("handler_ids")))
        and not c.get("school_id")
        and not c.get("pending_school_resolution")
        and not c.get("linked_school_ids")
        and not c.get("internal_counterpart")
        and c.get("direction") != "internal"
        and (c.get("duration_seconds") or 0) >= UNKNOWN_CALL_MIN_SECONDS
    )


def _my_prompt_filter(user_id: str) -> str:
    """PostgREST .or_() for prompts addressed to a user: calls on their own line, or calls on
    an office line they handle (org_phone_id set + listed in notified_recipient_ids). Owners/
    managers notified only as a fallback (no org_phone_id) are deliberately not matched."""
    return (
        f"caller_advisor_id.eq.{user_id},"
        f'and(org_phone_id.not.is.null,notified_recipient_ids.cs.["{user_id}"])'
    )


def _resolution_readers(resolution: dict, user_id: str) -> list[str]:
    """Whose notifications for the call get marked read when user_id answers it."""
    if resolution.get("org_phone_id"):
        return list({user_id, *(resolution.get("notified_recipient_ids") or [])})
    return [user_id]


def _mark_call_notifications_read(db, call_id: str, recipient_ids: list[str], now_iso: str) -> None:
    db.table("notifications").update({"read_at": now_iso}).in_(
        "recipient_id", recipient_ids
    ).contains("data", {"call_id": call_id}).execute()


def _ambiguous_prompt_wording(call: dict) -> tuple[str, str]:
    """Title + text of an ambiguous call's notification. One school with several people on the
    number asks WHO it was; several schools ask which school (each school named once)."""
    schools = call.get("candidate_schools") or []
    school_names = " ו-".join(s["name"] for s in schools if s.get("name"))
    per_school: dict = {}
    for c in (call.get("candidate_contacts") or []):
        per_school[c.get("school_id")] = per_school.get(c.get("school_id"), 0) + 1
    # "Who?" whenever a school has several people on the number (the buttons then list people).
    if len(schools) == 1 or any(n > 1 for n in per_school.values()):
        phone = _fmt_phone(call.get("counterpart_phone")) if call.get("counterpart_phone") else ""
        where = f"בבית הספר {school_names}" if len(schools) == 1 else f"בבתי הספר {school_names}"
        return (
            f"שיחה מהמספר {phone} — יש לבחור איש קשר",
            f"מספר הטלפון {phone} שאיתו התקיימה השיחה שמור אצל כמה אנשי קשר {where}. מיהו איש הקשר שאיתו דיברת?",
        )
    return (
        f"שיחה עם {call.get('contact_name')} — יש לשייך לבית ספר",
        f"{call.get('contact_name')} שאיתו/ה דיברת הוא/היא איש/אשת קשר גם ב{school_names}. יש לשייך את השיחה לבית הספר הנכון.",
    )


# Older open ambiguous calls stay in the notifications bell only — a popup about a call
# from days ago is noise (the advisor no longer remembers it either way).
AMBIGUOUS_PROMPT_MAX_AGE = timedelta(hours=48)


@router.get("/calls/ambiguous/my-prompts")
def list_my_ambiguous_call_prompts(user: Annotated[dict, Depends(get_current_user)]):
    """Open 'which school was this call with?' prompts for calls the current user made or
    received (contact number shared by several schools) — feeds the Sidebar poll that raises
    AmbiguousCallPopup. Owners/managers notified only as a fallback (unmapped line) keep
    the bell notification, not the popup."""
    since = (datetime.now(timezone.utc) - AMBIGUOUS_PROMPT_MAX_AGE).isoformat()
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("calls_call_contact_resolutions")
                .select("call_id, call_time, call_direction, call_duration_seconds, counterpart_phone, contact_name, candidate_schools, candidate_contacts")
                .eq("org_id", user["org_id"])
                .eq("kind", "ambiguous")
                .or_(_my_prompt_filter(user["id"]))
                .is_("resolved_school_id", "null")
                .gte("call_time", since)
                .order("call_time", desc=True)
                .execute()
            ).data or []
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.warning("list_my_ambiguous_call_prompts failed after 2 attempts: %s", exc)
                return {"prompts": [], "meeting_questions": []}

    # "Is your call related to X's meeting?" (meeting_call_questions) rides on this poll — no
    # timer of its own. Non-fatal.
    meeting_questions = []
    try:
        import meeting_call_questions as mcq
        q_since = (datetime.now(timezone.utc) - mcq.POPUP_MAX_AGE).isoformat()
        q_rows = (db.table(mcq.TABLE).select("*").eq("org_id", user["org_id"]).eq("status", "pending")
                  .contains("asked_user_ids", [user["id"]]).gte("call_time", q_since)
                  .order("call_time", desc=True).execute().data or [])
        meeting_questions = [q for q in mcq.describe(db, q_rows) if q["candidates"]]
    except Exception as exc:
        logger.warning("meeting call questions prompt feed failed (non-fatal): %s", exc)

    return {"meeting_questions": meeting_questions, "prompts": [{
        "call_id": r["call_id"],
        "call_time": r.get("call_time"),
        "direction": r.get("call_direction"),
        "duration_seconds": r.get("call_duration_seconds"),
        "contact_name": r.get("contact_name"),
        "counterpart_phone_display": _fmt_phone(r.get("counterpart_phone")) if r.get("counterpart_phone") else "",
        "candidate_schools": _unique_school_list(r.get("candidate_schools")),
        "candidate_contacts": r.get("candidate_contacts") or None,
    } for r in rows]}


@router.post("/calls/{call_id}/dismiss-unknown")
def dismiss_unknown_call(call_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """Advisor answered 'not a school'. Per-user: mutes this number for THIS advisor only,
    and re-prompts them after UNKNOWN_CALL_REPROMPT_AFTER further calls from it."""
    now_iso = datetime.now(timezone.utc).isoformat()
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("calls_call_contact_resolutions")
                .select("*")
                .eq("org_id", user["org_id"]).eq("call_id", call_id).eq("kind", "unknown")
                .limit(1).execute()
            ).data
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("dismiss_unknown_call failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    if not rows:
        raise HTTPException(status_code=404, detail="לא נמצאה שיחה הממתינה לשיוך")
    resolution = rows[0]
    is_handler = bool(resolution.get("org_phone_id")) and user["id"] in (resolution.get("notified_recipient_ids") or [])
    if resolution.get("caller_advisor_id") != user["id"] and not is_handler and user["role"] not in _MANAGER_ROLES:
        raise HTTPException(status_code=403, detail="אין הרשאה לפעולה זו")

    suffix = resolution.get("contact_phone_suffix") or _phone_suffix(resolution.get("counterpart_phone"))
    try:
        db = get_admin_client()
        db.table("calls_call_contact_resolutions").update({
            "dismissed_at": now_iso, "dismissed_by": user["id"],
        }).eq("id", resolution["id"]).execute()
        if suffix:
            db.table("calls_unknown_number_state").upsert({
                "org_id": user["org_id"],
                "advisor_id": user["id"],
                "phone_suffix": suffix,
                "muted": True,
                "calls_since_prompt": 0,
                "last_dismissed_at": now_iso,
                "updated_at": now_iso,
            }, on_conflict="org_id,advisor_id,phone_suffix").execute()
        _mark_call_notifications_read(db, call_id, _resolution_readers(resolution, user["id"]), now_iso)
    except Exception as exc:
        logger.error("dismiss_unknown_call: write failed for call=%s: %s", call_id, exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    return {"ok": True}


class SaveCallContactIn(BaseModel):
    school_id: str
    role: str | None = None
    name: str
    phone: str
    email: str | None = None


@router.post("/calls/{call_id}/save-contact")
def save_call_contact(
    call_id: str,
    body: SaveCallContactIn,
    user: Annotated[dict, Depends(get_current_user)],
    background_tasks: BackgroundTasks,
):
    """Optional follow-up after an unknown call was attributed: save the number as a contact
    of the chosen school. Immediate write if the user may edit the school directly (and, for
    an advisor, is assigned to it); otherwise a school_update_request for owner/manager review."""
    from routers.schools_router import (
        _advisor_has_access_to_school_row,
        _check_permission,
        _create_notifications,
        _get_approver_ids,
        _resync_school_meetings_after_contact_change,
    )

    db = get_admin_client()
    school_rows = (
        db.table("schools").select("id, name, extra_contacts, restrict_access_to")
        .eq("id", body.school_id).eq("org_id", user["org_id"]).limit(1).execute()
    ).data
    if not school_rows:
        raise HTTPException(status_code=404, detail="בית ספר לא נמצא")
    school = school_rows[0]

    existing = list(school.get("extra_contacts") or [])
    new_suffix = _phone_suffix(body.phone)
    if any(_phone_suffix(ec.get("phone")) == new_suffix for ec in existing):
        return {"mode": "duplicate", "detail": "המספר כבר קיים ברשימת אנשי הקשר"}
    new_contact = {
        "role": (body.role or "").strip(),
        "name": body.name.strip(),
        "phone": body.phone.strip(),
        "email": (body.email or "").strip(),
    }
    next_contacts = existing + [new_contact]

    is_manager = user["role"] in _MANAGER_ROLES
    can_direct = is_manager or (
        _check_permission(db, user, "can_edit_school_directly")
        and _advisor_has_access_to_school_row(db, user["id"], school)
    )

    if can_direct:
        try:
            db.table("schools").update({"extra_contacts": next_contacts}).eq("id", body.school_id).execute()
            school_activity.log_school_activity(
                db, school_id=body.school_id, org_id=user["org_id"], actor_id=user["id"], source="calls",
                action="updated", before={"extra_contacts": existing}, after={"extra_contacts": next_contacts},
            )
        except Exception as exc:
            logger.error("save_call_contact: direct update failed for school=%s: %s", body.school_id, exc, exc_info=True)
            raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
        # The new number may also belong to calls on the school's past meetings.
        background_tasks.add_task(_resync_school_meetings_after_contact_change, user["org_id"], body.school_id)
        return {"mode": "applied"}

    if not _check_permission(db, user, "can_request_school_update"):
        raise HTTPException(status_code=403, detail="אין הרשאה לשמור איש קשר לבית ספר זה")

    try:
        row = db.table("school_update_requests").insert({
            "school_id": body.school_id,
            "requester_id": user["id"],
            "proposed_changes": {"extra_contacts": next_contacts},
            "original_values": {"extra_contacts": existing},
            "status": "pending",
        }).execute()
        req_id = row.data[0]["id"]
        approver_ids = _get_approver_ids(db, user["org_id"])
        notif_rows = [{
            "recipient_id": aid,
            "type": "update_request_submitted",
            "ref_id": req_id,
            "school_id": body.school_id,
            "data": {
                "title": f'{user.get("full_name", "יועץ")} ביקש להוסיף איש קשר ל{school.get("name", "בית ספר")}',
                "school_name": school.get("name", ""),
                "sender_name": user.get("full_name", ""),
                "proposed_changes": {"extra_contacts": next_contacts},
                "current_values": {"extra_contacts": existing},
                "deeplink": "/notifications",
            },
        } for aid in approver_ids if aid != user["id"]]
        _create_notifications(db, notif_rows, pref_key="notify_update_request_submitted")
    except Exception as exc:
        logger.error("save_call_contact: update-request insert failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    return {"mode": "requested"}


@router.get("/calls/{call_id}/transcript")
def get_call_transcript(user: Annotated[dict, Depends(get_current_user)], call_id: str,
                        call_time: str | None = None):
    """Owner/manager, an advisor granted "שמיעת הקלטות, קריאת סיכומים ותמלולים", or the
    user's own call — the same rule as list_calls, which keeps ai_transcript_available on
    them. An own call is confirmed against the provider's record of its day (`call_time`),
    never on the client's word."""
    db = get_admin_client()
    if not admin_access.has_admin_access(db, user, "admin_calls_recordings"):
        if not call_time:
            raise HTTPException(status_code=403, detail="אין לך הרשאה לפעולה זו")
        call, _ = _find_call_on_day(user["org_id"], call_id, call_time)
        if not call or not (_is_own_call(call, user["id"]) or call.get("counterpart_user_id") == user["id"]):
            raise HTTPException(status_code=403, detail="אין לך הרשאה לפעולה זו")

    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("voicenter_call_ai")
                .select("transcript_path")
                .eq("org_id", user["org_id"])
                .eq("call_id", call_id)
                .limit(1)
                .execute()
            ).data
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("calls get_call_transcript failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    transcript_path = rows[0]["transcript_path"] if rows else None
    if not transcript_path:
        raise HTTPException(status_code=404, detail="לא נמצא תמלול לשיחה זו")

    try:
        signed = db.storage.from_(_TRANSCRIPTS_BUCKET).create_signed_url(transcript_path, 60)
        signed_url = signed.get("signedURL") or signed.get("signed_url")
    except Exception as exc:
        logger.error("calls get_call_transcript: failed to sign URL for %s: %s", transcript_path, exc, exc_info=True)
        raise HTTPException(status_code=503, detail="לא ניתן היה לטעון את התמלול כרגע")

    return {"url": signed_url}


@router.get("/calls/{call_id}/recording-url")
def get_call_recording_url(user: Annotated[dict, Depends(get_current_user)], call_id: str):
    """EXM-only: trades a call id for a short-lived signed recording URL (10 min). Voicenter
    calls have no recording pull path today — only AI transcript/summary, via the webhook."""
    admin_access.require_admin_access(get_admin_client(), user, "admin_calls_recordings")

    cfg = _get_integration_config(user["org_id"])
    if not cfg or not cfg.get("enabled") or cfg.get("provider") != "exm":
        raise HTTPException(status_code=400, detail="הורדת הקלטה נתמכת רק עבור אינטגרציית EXM")

    url = exm_adapter.get_recording_url(cfg.get("config") or {}, call_id)
    if not url:
        raise HTTPException(status_code=404, detail="לא נמצאה הקלטה לשיחה זו")
    return {"url": url}


@router.delete("/calls/{call_id}")
def delete_call_ai_data(user: Annotated[dict, Depends(get_current_user)], call_id: str):
    """Deletes only OUR captured AI summary/transcript for this call — the call itself
    lives permanently with the provider and is never affected by this."""
    _require_manager(user)

    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("voicenter_call_ai")
                .select("transcript_path")
                .eq("org_id", user["org_id"])
                .eq("call_id", call_id)
                .limit(1)
                .execute()
            ).data
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("calls delete_call_ai_data failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    transcript_path = rows[0]["transcript_path"] if rows else None
    if transcript_path:
        try:
            db.storage.from_(_TRANSCRIPTS_BUCKET).remove([transcript_path])
        except Exception as exc:
            logger.warning("calls delete_call_ai_data: transcript file removal failed (non-fatal): %s", exc)

    try:
        db.table("voicenter_call_ai").delete().eq("org_id", user["org_id"]).eq("call_id", call_id).execute()
    except Exception as exc:
        logger.error("calls delete_call_ai_data: row delete failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail="לא ניתן היה למחוק את הנתונים כרגע — נסה שוב")

    return {"ok": True}


# ---------------------------------------------------------------------------
# Agent (rep/line) → advisor mappings — OUR OWN data, authenticated (owner + manager).
# Exposed under the historical field names (representative_code/representative_name)
# so the frontend picker keeps working unmodified for both providers.
# ---------------------------------------------------------------------------

class RepMappingIn(BaseModel):
    representative_code: str
    representative_name: str | None = None
    advisor_id: str


def clear_unmapped_agent_alerts(org_id: str, provider: str, agent_keys: list[str]) -> None:
    """A line just got an owner (a user or an office phone): clear its "unmapped" alert marker
    (so a future gap re-alerts) and close open "agent unmapped" notifications for it. Non-fatal."""
    if not agent_keys:
        return
    try:
        db = get_admin_client()
        db.table("calls_known_agents").update({"unmapped_alert_sent_at": None}).eq(
            "org_id", org_id
        ).eq("provider", provider).in_("agent_key", agent_keys).execute()
        # Scoped to this org's recipients — representative codes are provider-local and can
        # repeat across orgs, so filtering by code alone would mark another org's alerts read.
        org_profile_ids = [
            p["id"] for p in (db.table("profiles").select("id").eq("org_id", org_id).execute().data or [])
        ]
        if org_profile_ids:
            now_iso = datetime.now(timezone.utc).isoformat()
            for key in agent_keys:
                db.table("notifications").update({"read_at": now_iso}).eq(
                    "type", "voicenter_rep_unmapped"
                ).contains("data", {"representative_code": key}).is_(
                    "read_at", "null"
                ).in_("recipient_id", org_profile_ids).execute()
    except Exception as exc:
        logger.warning("clear_unmapped_agent_alerts failed (non-fatal): %s", exc)


@router.get("/mappings")
def list_mappings(user: Annotated[dict, Depends(get_current_user)]):
    _require_manager(user)

    cfg = _get_integration_config(user["org_id"])
    provider = cfg["provider"] if cfg else "voicenter"

    rows: list = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("calls_agent_mappings")
                .select("*")
                .eq("org_id", user["org_id"])
                .eq("provider", provider)
                .order("agent_label")
                .execute()
            ).data or []
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("calls list_mappings failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    advisor_ids = list({r["advisor_id"] for r in rows if r.get("advisor_id")})
    profiles_map: dict = {}
    if advisor_ids:
        try:
            db = get_admin_client()
            p_rows = db.table("profiles").select("id, full_name, email").in_("id", advisor_ids).execute()
            profiles_map = {p["id"]: p for p in (p_rows.data or [])}
        except Exception as exc:
            logger.warning("calls list_mappings: advisor enrichment failed (non-fatal): %s", exc)

    return [{
        "id": r["id"],
        "representative_code": r["agent_key"],
        "representative_name": r.get("agent_label"),
        "advisor_id": r.get("advisor_id"),
        "advisor_profile": profiles_map.get(r.get("advisor_id")),
        "org_phone_id": r.get("org_phone_id"),
    } for r in rows]


@router.post("/mappings")
def upsert_mapping(user: Annotated[dict, Depends(get_current_user)], body: RepMappingIn):
    _require_manager(user)

    cfg = _get_integration_config(user["org_id"])
    if not cfg:
        raise HTTPException(status_code=400, detail="אין אינטגרציית שיחות מחוברת")
    provider = cfg["provider"]

    # A line belongs to a user OR to an office phone (ניהול → הגדרות), never both.
    try:
        db = get_admin_client()
        existing = (
            db.table("calls_agent_mappings").select("org_phone_id")
            .eq("org_id", user["org_id"]).eq("provider", provider)
            .eq("agent_key", body.representative_code).limit(1).execute()
        ).data or []
    except Exception as exc:
        logger.error("calls upsert_mapping: existing-mapping lookup failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")
    if existing and existing[0].get("org_phone_id"):
        raise HTTPException(status_code=409, detail="הקו משויך לטלפון משרד באזור 'הגדרות' — יש להסיר אותו משם תחילה")

    row = {
        "org_id": user["org_id"],
        "provider": provider,
        "agent_key": body.representative_code,
        "agent_label": body.representative_name,
        "advisor_id": body.advisor_id,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    result = None
    for attempt in range(2):
        try:
            db = get_admin_client()
            result = (
                db.table("calls_agent_mappings")
                .upsert(row, on_conflict="org_id,provider,agent_key")
                .execute()
            )
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("calls upsert_mapping failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    # This agent now has an advisor — clear the "unmapped" alert marker (so a future gap
    # re-alerts) and close any open "agent unmapped" notifications for it.
    clear_unmapped_agent_alerts(user["org_id"], provider, [body.representative_code])

    saved = result.data[0] if result.data else row
    return {
        "id": saved.get("id"),
        "representative_code": saved.get("agent_key"),
        "representative_name": saved.get("agent_label"),
        "advisor_id": saved.get("advisor_id"),
    }


@router.delete("/mappings/{mapping_id}")
def delete_mapping(user: Annotated[dict, Depends(get_current_user)], mapping_id: str):
    _require_manager(user)

    for attempt in range(2):
        try:
            db = get_admin_client()
            db.table("calls_agent_mappings").delete().eq("id", mapping_id).eq("org_id", user["org_id"]).execute()
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("calls delete_mapping failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    return {"ok": True}


@router.get("/known-reps")
def list_known_reps(user: Annotated[dict, Depends(get_current_user)]):
    """Every (agent_key, agent_label) pair ever seen in this org's calls — populated by
    process_new_calls (every 5 min) AND, right here, by a live top-up pull of the last
    7 days. The live top-up matters for a line/number that was JUST connected and has
    never been scanned by the cron yet (e.g. right after wiring up a brand-new EXM line)
    — without it, the mapping picker in ניהול-משתמשים would show an empty dropdown with
    no way to pick that line at all until the cron caught up. Non-fatal: if the live pull
    fails, this still falls back to whatever's already cached in calls_known_agents."""
    _require_manager(user)

    cfg = _get_integration_config(user["org_id"])
    provider = cfg["provider"] if cfg else "voicenter"

    if cfg and cfg.get("enabled"):
        try:
            now_il = datetime.now(_IL_TZ)
            date_from = (now_il - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S")
            date_to = now_il.strftime("%Y-%m-%dT%H:%M:%S")
            result = _pull_org_calls(user["org_id"], date_from, date_to)
            _upsert_known_agents(user["org_id"], provider, result["calls"])
        except Exception as exc:
            logger.warning("calls list_known_reps: live top-up pull failed (non-fatal) for org=%s: %s", user["org_id"], exc)

    rows: list = []
    for attempt in range(2):
        try:
            db = get_admin_client()
            rows = (
                db.table("calls_known_agents")
                .select("agent_key, agent_label, last_seen_at")
                .eq("org_id", user["org_id"])
                .eq("provider", provider)
                .order("agent_label")
                .execute()
            ).data or []
            break
        except Exception as exc:
            if attempt == 0:
                reset_admin_client()
                time.sleep(0.1)
            else:
                logger.error("calls list_known_reps failed after 2 attempts: %s", exc, exc_info=True)
                raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת — נסה שוב בעוד מספר שניות")

    return [{
        "representative_code": r["agent_key"],
        "representative_name": r.get("agent_label"),
        "last_seen_at": r.get("last_seen_at"),
    } for r in rows]


# ---------------------------------------------------------------------------
# Scheduled job — detects new calls with an ambiguous contact (same phone number
# is a contact at more than one school) and notifies who needs to resolve it, and
# attributes new calls to same-day meetings (+ the auto-completion check).
# Cron-secured. Primary trigger: Supabase pg_cron + pg_net, every 5 min (job
# 'calls-process-new-calls'); GitHub Actions (voicenter-poll-calls.yml) is only a
# backup — its schedule was measured lagging 3-7 hours. Safe to run concurrently
# or twice: a per-org lease (calls_integrations.scan_lock_until) prevents overlap
# and calls_scan_processed records every call already handled.
# ---------------------------------------------------------------------------

# A call only appears in the provider's log once it has ENDED, but the provider filters
# by start time — so each scan re-pulls a lookback long enough to cover a long call that
# was still in progress during the previous scan, then keeps only calls that ended
# recently. calls_scan_processed makes the resulting overlap harmless, so the end margin
# can be generous (covers a provider that logs a call a while after it ended).
_SCAN_LOOKBACK = timedelta(hours=3)
_SCAN_END_MARGIN = timedelta(minutes=30)
_SCAN_LOCK_TTL = timedelta(minutes=4)
_SCAN_PROCESSED_RETENTION = timedelta(days=3)


def _call_end_utc(call: dict) -> datetime | None:
    try:
        start = datetime.fromisoformat(str(call.get("start_time") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return start + timedelta(seconds=call.get("duration_seconds") or 0)


def _utc_filter_value(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _acquire_scan_lock(db, org_id: str, now: datetime) -> bool:
    """Takes the org's scan lease unless another run holds an unexpired one. Conditional
    update = atomic in Postgres, so two overlapping cron runs can't both get it."""
    res = (
        db.table("calls_integrations")
        .update({"scan_lock_until": (now + _SCAN_LOCK_TTL).isoformat()})
        .eq("org_id", org_id)
        .or_(f"scan_lock_until.is.null,scan_lock_until.lt.{_utc_filter_value(now)}")
        .execute()
    )
    return bool(res.data)


def _release_scan_lock(db, org_id: str) -> None:
    try:
        db.table("calls_integrations").update({"scan_lock_until": None}).eq("org_id", org_id).execute()
    except Exception as exc:
        logger.warning("process_new_calls: failed to release scan lock for org=%s (expires on its own): %s", org_id, exc)


@router.post("/process-new-calls")
def process_new_calls(request: Request):
    if not CRON_SECRET or request.headers.get("X-Cron-Secret") != CRON_SECRET:
        raise HTTPException(status_code=403, detail="אין הרשאה")

    db = get_admin_client()
    now = datetime.now(timezone.utc)
    try:
        orgs = db.table("calls_integrations").select("org_id, provider, enabled, last_call_scan_at").eq("enabled", True).execute().data or []
    except Exception as exc:
        logger.error("process_new_calls: failed to load integrations: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail="שגיאה זמנית בשרת")

    totals = {"processed_orgs": 0, "new_ambiguous_calls": 0, "new_unknown_calls": 0, "new_rep_unmapped": 0}

    for org in orgs:
        org_id = org["org_id"]
        # Fresh per org — earlier orgs' processing time must not shorten this org's lease.
        org_now = datetime.now(timezone.utc)
        try:
            locked = _acquire_scan_lock(db, org_id, org_now)
        except Exception as exc:
            logger.warning("process_new_calls: skipping org=%s (lock failed: %s)", org_id, exc)
            continue
        if not locked:
            logger.info("process_new_calls: skipping org=%s (another scan is still running)", org_id)
            continue
        started = time.monotonic()
        try:
            counts = _process_org_new_calls(db, org, org_now)
        finally:
            _release_scan_lock(db, org_id)
        logger.info("process_new_calls: org=%s took %.1fs", org_id, time.monotonic() - started)
        if counts is None:
            continue
        totals["processed_orgs"] += 1
        for key in ("new_ambiguous_calls", "new_unknown_calls", "new_rep_unmapped"):
            totals[key] += counts[key]

    try:
        db.table("calls_scan_processed").delete().lt(
            "processed_at", (now - _SCAN_PROCESSED_RETENTION).isoformat()
        ).execute()
    except Exception as exc:
        logger.warning("process_new_calls: calls_scan_processed cleanup failed (non-fatal): %s", exc)

    # Auto-dismiss stale 'unknown' prompts (>14 days, never acted on) — the underlying call
    # has likely aged out of the provider's log window, so the popup can no longer be useful.
    try:
        cutoff = (now - timedelta(days=14)).isoformat()
        db.table("calls_call_contact_resolutions").update(
            {"dismissed_at": now.isoformat()}
        ).eq("kind", "unknown").is_("resolved_school_id", "null").is_("dismissed_at", "null") \
         .lt("call_time", cutoff).execute()
    except Exception as exc:
        logger.warning("process_new_calls: stale unknown-prompt cleanup failed (non-fatal): %s", exc)

    return {"ok": True, **totals}


def _process_org_new_calls(db, org: dict, now: datetime) -> dict | None:
    """One org's share of process_new_calls (caller holds the org's scan lease). Returns
    the new-notification counts, or None when the org was skipped — in which case the
    cursor and calls_scan_processed are left untouched so the next run retries."""
    from routers.schools_router import (
        _attribute_new_calls_to_meetings,
        _create_notifications,
        _sweep_auto_complete_meetings,
        retry_failed_day_syncs,
    )

    org_id = org["org_id"]
    provider = org["provider"]
    last_scan = org.get("last_call_scan_at")
    counts = {"new_ambiguous_calls": 0, "new_unknown_calls": 0, "new_rep_unmapped": 0}

    # First run for this org: only look back 1 hour, to avoid a flood of historical
    # ambiguous-contact notifications on rollout.
    if last_scan:
        cursor = datetime.fromisoformat(last_scan)
        window_start = cursor - _SCAN_LOOKBACK
    else:
        cursor = window_start = now - timedelta(hours=1)
    date_from = window_start.astimezone(_IL_TZ).strftime("%Y-%m-%dT%H:%M:%S")
    date_to = now.astimezone(_IL_TZ).strftime("%Y-%m-%dT%H:%M:%S")

    try:
        result = _pull_org_calls(org_id, date_from, date_to)
    except HTTPException as exc:
        logger.warning("process_new_calls: skipping org=%s (pull failed: %s)", org_id, exc.detail)
        return None
    except Exception as exc:
        logger.warning("process_new_calls: skipping org=%s (unexpected error: %s)", org_id, exc)
        return None

    # Record every agent key/label seen in this scan window — feeds the option list for
    # the mapping picker in ניהול-משתמשים (see list_known_reps above, which also does
    # its own live top-up). Non-fatal: a failure here must never block the
    # ambiguous-contact notification logic below.
    _upsert_known_agents(org_id, provider, result["calls"])

    # Only calls that ended since (just before) the previous scan, minus any a previous
    # (overlapping) scan already handled.
    end_floor = cursor - _SCAN_END_MARGIN
    recent = [
        c for c in result["calls"]
        if c.get("call_id") and ((_call_end_utc(c) or now) > end_floor)
    ]
    try:
        seen = {
            r["call_id"]
            for r in (db.table("calls_scan_processed").select("call_id")
                      .eq("org_id", org_id).in_("call_id", [c["call_id"] for c in recent]).execute().data or [])
        } if recent else set()
    except Exception as exc:
        # Treating a failed lookup as "nothing seen" would re-count Track B calls — skip
        # this org for this run instead.
        logger.warning("process_new_calls: skipping org=%s (processed-calls lookup failed: %s)", org_id, exc)
        return None
    new_calls = [c for c in recent if c["call_id"] not in seen]
    # Calls whose ambiguous-contact row failed to save — left out of calls_scan_processed so
    # the next run retries them (safe: that row is unique per (org_id, call_id)).
    retry_call_ids: set[str] = set()

    ambiguous_calls = [c for c in new_calls if c.get("pending_school_resolution") or c.get("pending_contact_resolution")]
    if ambiguous_calls:
        call_ids = [c["call_id"] for c in ambiguous_calls]
        try:
            already_tracked = set(_get_call_resolutions_or_raise(org_id, call_ids).keys())
        except Exception as exc:
            # Treating a failed lookup as "nothing tracked yet" would re-notify every
            # already-resolved ambiguous call for this org — skip this org for this run
            # instead (the next run retries with a fresh lookup).
            logger.warning("process_new_calls: skipping org=%s (resolutions lookup failed: %s)", org_id, exc)
            return None

        managers_and_owners: list[str] = []
        try:
            rows = db.table("profiles").select("id").in_("role", ["owner", "manager"]).eq("org_id", org_id).execute().data or []
            managers_and_owners = [r["id"] for r in rows]
        except Exception as exc:
            logger.warning("process_new_calls: failed to load owners/managers for org=%s: %s", org_id, exc)

        for c in ambiguous_calls:
            if c["call_id"] in already_tracked:
                continue
            # A user's line → that user; an office line → its handlers; else owners/managers.
            office_handlers = list(c.get("handler_ids") or []) if c.get("org_phone_id") else []
            if c.get("advisor_id"):
                recipient_ids = [c["advisor_id"]]
            elif office_handlers:
                recipient_ids = office_handlers
            else:
                recipient_ids = managers_and_owners
            if not recipient_ids:
                continue

            try:
                # Unique (org_id, call_id): an empty result means the row already existed,
                # so the notification below was already sent.
                inserted = db.table("calls_call_contact_resolutions").upsert({
                    "org_id": org_id,
                    "call_id": c["call_id"],
                    "call_time": c["start_time"],
                    "contact_phone_suffix": _phone_suffix(c["counterpart_phone"]),
                    "contact_name": c["contact_name"],
                    "candidate_schools": c["candidate_schools"],
                    "candidate_contacts": c.get("candidate_contacts"),
                    "caller_advisor_id": c.get("advisor_id"),
                    "notified_recipient_ids": recipient_ids,
                    # Set only when the handlers were asked — feeds their popups (_my_prompt_filter).
                    "org_phone_id": c.get("org_phone_id") if not c.get("advisor_id") and office_handlers else None,
                    "call_direction": c.get("direction"),
                    "call_duration_seconds": c.get("duration_seconds") or 0,
                    "counterpart_phone": c.get("counterpart_phone"),
                }, on_conflict="org_id,call_id", ignore_duplicates=True).execute()
            except Exception as exc:
                logger.warning("process_new_calls: failed to insert resolution row for call=%s: %s", c["call_id"], exc)
                retry_call_ids.add(c["call_id"])
                continue
            if not inserted.data:
                continue

            title, text = _ambiguous_prompt_wording(c)
            notif_rows = [{
                "recipient_id": rid,
                "type": "call_contact_ambiguous",
                "data": {
                    "title": title,
                    "contact_name": c["contact_name"],
                    "call_id": c["call_id"],
                    "candidate_schools": c["candidate_schools"],
                    "candidate_contacts": c.get("candidate_contacts"),
                    "text": text,
                },
            } for rid in recipient_ids]
            _create_notifications(db, notif_rows, pref_key="notify_call_contact_ambiguous")
            counts["new_ambiguous_calls"] += 1

    # --- owners/managers for this org (shared by both tracks below) ---
    owners_managers: list[str] = []
    try:
        om_rows = db.table("profiles").select("id").in_("role", ["owner", "manager"]).eq("org_id", org_id).execute().data or []
        owners_managers = [r["id"] for r in om_rows]
    except Exception as exc:
        logger.warning("process_new_calls: failed to load owners/managers for org=%s: %s", org_id, exc)

    # --- Track A: org-side agent (rep code / line) not mapped to any user ---
    # An agent_key seen in calls but with no calls_agent_mappings row can't be attributed
    # to an advisor. Alert owners/managers once (they own ניהול-משתמשים → mapping); the
    # marker is cleared by upsert_mapping so a future gap re-alerts.
    try:
        seen_now = {}
        for c in new_calls:
            code = c.get("representative_code")
            if code and code not in seen_now:
                seen_now[code] = c
        codes = list(seen_now.keys())
        if codes:
            mapped = {
                m["agent_key"]
                for m in (db.table("calls_agent_mappings").select("agent_key")
                          .eq("org_id", org_id).eq("provider", provider).in_("agent_key", codes).execute().data or [])
            }
            known = {
                r["agent_key"]: r
                for r in (db.table("calls_known_agents").select("agent_key, unmapped_alert_sent_at")
                          .eq("org_id", org_id).eq("provider", provider).in_("agent_key", codes).execute().data or [])
            }
            to_alert = [
                code for code in codes
                if code not in mapped and not (known.get(code) or {}).get("unmapped_alert_sent_at")
            ]
            for code in to_alert:
                if not owners_managers:
                    break
                c = seen_now[code]
                notif_rows = [{
                    "recipient_id": rid,
                    "type": "voicenter_rep_unmapped",
                    "data": {
                        "title": "נרשמה שיחה ממספר ארגוני שאינו משויך לאף משתמש",
                        "representative_code": code,
                        "representative_name": c.get("representative_name"),
                        "call_id": c.get("call_id"),
                        "call_time": c.get("start_time"),
                        "counterpart_phone": c.get("counterpart_phone"),
                        "direction": c.get("direction"),
                        "text": f"נציג {c.get('representative_name') or code} אינו משויך למשתמש. יש לשייך אותו למשתמש באזור 'משתמשים', או לטלפון משרד באזור 'הגדרות'.",
                        "deeplink": "/admin?tab=users",
                    },
                } for rid in owners_managers]
                _create_notifications(db, notif_rows, pref_key="notify_voicenter_rep_unmapped")
                db.table("calls_known_agents").update(
                    {"unmapped_alert_sent_at": now.isoformat()}
                ).eq("org_id", org_id).eq("provider", provider).eq("agent_key", code).execute()
                counts["new_rep_unmapped"] += 1
    except Exception as exc:
        logger.warning("process_new_calls: Track A (agent unmapped) failed for org=%s: %s", org_id, exc)

    # --- Track B: counterpart number matches no school — prompt the advisor ---
    unknown_calls = [c for c in new_calls if _needs_unknown_prompt(c)]
    unknown_tracked = set(_get_call_resolutions(org_id, [c["call_id"] for c in unknown_calls]).keys())
    for c in unknown_calls:
        advisor_id = c.get("advisor_id")
        office_phone_id = None if advisor_id else c.get("org_phone_id")
        recipients = [advisor_id] if advisor_id else list(c.get("handler_ids") or [])
        suffix = _phone_suffix(c.get("counterpart_phone"))
        if not suffix or c["call_id"] in unknown_tracked:
            continue
        try:
            open_q = (
                db.table("calls_call_contact_resolutions")
                .select("id, missed_calls_since_prompt")
                .eq("org_id", org_id).eq("kind", "unknown").eq("contact_phone_suffix", suffix)
                .is_("resolved_school_id", "null").is_("dismissed_at", "null")
            )
            open_q = open_q.eq("caller_advisor_id", advisor_id) if advisor_id else open_q.eq("org_phone_id", office_phone_id)
            open_row = open_q.limit(1).execute().data
            if open_row:
                db.table("calls_call_contact_resolutions").update({
                    "missed_calls_since_prompt": (open_row[0].get("missed_calls_since_prompt") or 0) + 1,
                }).eq("id", open_row[0]["id"]).execute()
                continue

            # Mute state is per person: an office line counts as muted while any of its
            # handlers muted this number (whoever answered "not a school" for the team).
            states = (
                db.table("calls_unknown_number_state").select("*")
                .eq("org_id", org_id).in_("advisor_id", recipients).eq("phone_suffix", suffix)
                .execute()
            ).data or []
            muted = [
                st for st in states
                if st.get("muted") and (st.get("calls_since_prompt") or 0) < UNKNOWN_CALL_REPROMPT_AFTER
            ]
            if muted:
                for st in muted:
                    db.table("calls_unknown_number_state").update({
                        "calls_since_prompt": (st.get("calls_since_prompt") or 0) + 1,
                        "updated_at": now.isoformat(),
                    }).eq("id", st["id"]).execute()
                continue

            db.table("calls_unknown_number_state").upsert([{
                "org_id": org_id, "advisor_id": rid, "phone_suffix": suffix,
                "muted": False, "calls_since_prompt": 0,
                "last_prompt_at": now.isoformat(), "updated_at": now.isoformat(),
            } for rid in recipients], on_conflict="org_id,advisor_id,phone_suffix").execute()

            db.table("calls_call_contact_resolutions").insert({
                "org_id": org_id,
                "call_id": c["call_id"],
                "kind": "unknown",
                "call_time": c["start_time"],
                "contact_phone_suffix": suffix,
                "counterpart_phone": c.get("counterpart_phone"),
                "call_direction": c.get("direction"),
                "call_duration_seconds": c.get("duration_seconds") or 0,
                "candidate_schools": None,
                "caller_advisor_id": advisor_id,
                "notified_recipient_ids": recipients,
                "org_phone_id": office_phone_id,
            }).execute()

            line_note = f" (בקו {c.get('org_phone_label')})" if office_phone_id and c.get("org_phone_label") else ""
            _create_notifications(db, [{
                "recipient_id": rid,
                "type": "voicenter_unknown_call",
                "data": {
                    "title": "שיחה עם מספר לא מוכר — האם לשייך לבית ספר?",
                    "call_id": c["call_id"],
                    "counterpart_phone": c.get("counterpart_phone"),
                    "call_time": c.get("start_time"),
                    "text": f"זיהינו שיחה{line_note} עם מספר שאינו מופיע באנשי הקשר של אף בית ספר. ניתן לשייך אותה לבית ספר.",
                },
            } for rid in recipients], pref_key="notify_voicenter_unknown_call")
            counts["new_unknown_calls"] += 1
        except Exception as exc:
            logger.warning("process_new_calls: Track B (unknown call) failed for call=%s: %s", c.get("call_id"), exc)

    # --- Track C: attribute new calls to same-day meetings + auto-completion check ---
    # This scan is what keeps the meetings' 'בפועל' columns and status near-real-time; a failed
    # attribution is retried next run (safe: Tracks A/B dedupe, and neither acts on calls that
    # already have a school).
    retry_call_ids |= _attribute_new_calls_to_meetings(db, org_id, new_calls)
    _sweep_auto_complete_meetings(db, org_id)
    # Days whose call sync failed earlier (a meeting logged for a past day, provider 429).
    retry_failed_day_syncs(org_id)

    processed_rows =[{"org_id": org_id, "call_id": c["call_id"]} for c in new_calls if c["call_id"] not in retry_call_ids]
    if processed_rows:
        try:
            db.table("calls_scan_processed").upsert(
                processed_rows,
                on_conflict="org_id,call_id", ignore_duplicates=True,
            ).execute()
        except Exception as exc:
            # Next run re-sees these calls; ambiguous/unknown rows are deduped by their own
            # (org_id, call_id) unique index, so the worst case is a re-counted Track B call.
            logger.warning("process_new_calls: failed to record processed calls for org=%s: %s", org_id, exc)

    try:
        db.table("calls_integrations").update({"last_call_scan_at": now.isoformat()}).eq("org_id", org_id).execute()
    except Exception as exc:
        logger.warning("process_new_calls: failed to update cursor for org=%s: %s", org_id, exc)

    return counts
