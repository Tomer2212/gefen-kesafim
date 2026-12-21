"""A contact's email left the card while they are still a participant of a future meeting.

A meeting participant is a frozen snapshot of the contact picked (meetings.participants:
key + name + email + phone), so replacing a principal on the card left the old one invited:
he got the day-before reminder and the Outlook invite, the new one got nothing (school 541268,
2026-12-21). BEFORE a save that removes an email from the card, the user is shown every future
meeting that still lists it (POST .../meetings/contact-change-preview) and decides per meeting:
keep / remove / replace with the role's new contact — or cancels the save altogether. The
answers are applied right after the save (POST .../meetings/contact-change-decisions).
"""
from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

# Statuses that still get a reminder / an invite (a postponed meeting may come back to a date).
OPEN_STATUSES = ("scheduled", "postponed")

# Participant key (buildSchoolContacts / tasks_router spellings) → card column prefix.
_KEY_PREFIX = {
    "principal": "principal",
    "principal_chativa": "principal_chativa",
    "secretary": "secretary",
    "secretary_chativa": "secretary_chativa",
    "finance": "finance_contact",
    "finance_contact": "finance_contact",
    "finance_contact_chativa": "finance_contact_chativa",
}

EMAIL_FIELDS = (
    "principal_email", "principal_chativa_email", "secretary_email", "secretary_chativa_email",
    "finance_contact_email", "finance_contact_chativa_email",
)
NAME_FIELDS = tuple(f.replace("_email", "_name") for f in EMAIL_FIELDS)
CONTACT_PHONE_FIELDS = tuple(f.replace("_email", "_phone") for f in EMAIL_FIELDS)
VISIBILITY_FIELDS = ("stage", "principal_same_person", "secretary_same_person", "finance_same_person")
# Everything card_emails / replacement_for read.
SELECT = ", ".join(EMAIL_FIELDS + NAME_FIELDS + CONTACT_PHONE_FIELDS + VISIBILITY_FIELDS) + ", extra_contacts"


def _norm(email) -> str:
    return (email or "").strip().lower() if isinstance(email, str) else ""


def _visible_prefixes(school: dict) -> list[str]:
    """Column prefixes of the contact rows the card shows — calls_router._visible_contact_rows
    (the one rule), so a hidden חט"ב row with a stale value never counts as "still on the card"."""
    from routers.calls_router import _visible_contact_rows
    return [name_field[: -len("_name")] for name_field, _p, _r in _visible_contact_rows(school)]


def card_emails(school: dict | None) -> set[str]:
    """Every email on the card as it shows it, lower-cased."""
    if not school:
        return set()
    emails = {_norm(school.get(f"{p}_email")) for p in _visible_prefixes(school)}
    emails |= {_norm(ec.get("email")) for ec in (school.get("extra_contacts") or []) if isinstance(ec, dict)}
    emails.discard("")
    return emails


def removed_emails(before: dict | None, after: dict | None) -> set[str]:
    """Emails on the card before a save and nowhere on it after (replaced, cleared, row deleted).
    An email that only moved to another contact of the card is not removed."""
    return card_emails(before) - card_emails(after)


def replacement_for(school: dict, participant: dict) -> dict | None:
    """The role's current contact as a participant snapshot, or None (an extra contact — its
    key is a row index that shifts — or a role with no name/email now). A חט"ב key whose row
    the card hides (one person for both divisions) falls back to the main row."""
    prefix = _KEY_PREFIX.get(participant.get("key") or "")
    if not prefix:
        return None
    visible = _visible_prefixes(school)
    if prefix not in visible and prefix.endswith("_chativa"):
        prefix = prefix[: -len("_chativa")]
    if prefix not in visible:
        return None
    name = (school.get(f"{prefix}_name") or "").strip()
    email = (school.get(f"{prefix}_email") or "").strip()
    if not name or not email:
        return None
    out = {"key": participant.get("key"), "name": name, "email": email,
           "phone": (school.get(f"{prefix}_phone") or "").strip()}
    for f in ("role_label", "label"):
        if participant.get(f):
            out[f] = participant[f]
    return out


def _israel_now() -> datetime:
    return datetime.now(ZoneInfo("Asia/Jerusalem"))


def israel_today() -> str:
    return _israel_now().date().isoformat()


def _not_started(meeting: dict, today: str, now_hm: str) -> bool:
    """A meeting of today that already started is no longer asked about (its reminder went
    out, the conversation happened); one with no start time stays."""
    if meeting.get("meeting_date") != today:
        return True
    start = (meeting.get("start_time") or "")[:5]
    return not start or start > now_hm


def open_future_meetings(db, school_id: str, meeting_ids: list[str] | None = None) -> list[dict]:
    now = _israel_now()
    today, now_hm = now.date().isoformat(), now.strftime("%H:%M")
    q = (
        db.table("meetings")
        .select("id, school_id, meeting_date, start_time, meeting_service_type, status, participants, primary_contact_key, reminder_enabled")
        .eq("school_id", school_id).in_("status", list(OPEN_STATUSES)).gte("meeting_date", today)
    )
    if meeting_ids is not None:
        q = q.in_("id", meeting_ids)
    rows = q.order("meeting_date").execute().data or []
    return [m for m in rows if _not_started(m, today, now_hm)]


def affected_meetings(db, school_id: str, removed: set[str], school_after: dict) -> list[dict]:
    """One item per (future open meeting, participant whose email left the card). Never raises:
    a failure only means no window is shown (the save itself already succeeded)."""
    if not removed:
        return []
    try:
        meetings = open_future_meetings(db, school_id)
    except Exception as exc:
        logger.warning("contact-change meetings lookup failed (non-fatal) school=%s: %s", school_id, exc)
        return []
    out = []
    for m in meetings:
        seen = set()
        for p in m.get("participants") or []:
            email = _norm(p.get("email"))
            if email not in removed or email in seen:
                continue
            seen.add(email)
            out.append({
                "meeting_id": m["id"],
                "meeting_date": m.get("meeting_date"),
                "start_time": m.get("start_time"),
                "meeting_service_type": m.get("meeting_service_type"),
                "participant": {k: p.get(k) for k in ("key", "name", "email", "role_label", "label") if p.get(k)},
                "replacement": replacement_for(school_after, p),
            })
    return out


# Card fields a contact save may change (stage is server-maintained — never taken from a draft).
EDITABLE_FIELDS = set(EMAIL_FIELDS + NAME_FIELDS + CONTACT_PHONE_FIELDS + VISIBILITY_FIELDS + ("extra_contacts",)) - {"stage"}


def preview(db, school_id: str, school: dict, changes: dict) -> list[dict]:
    """The window's items for a save about to apply `changes` (a card draft, a client's
    contacts, an update request's approved fields) to `school` (its current contact fields)."""
    after = {**school, **{k: v for k, v in (changes or {}).items() if k in EDITABLE_FIELDS}}
    return affected_meetings(db, school_id, removed_emails(school, after), after)


def apply_decision(meeting: dict, email: str, action: str, school: dict) -> dict | None:
    """The meeting patch for one decision, or None when there is nothing to change. Pure.
    `action` is "remove" or "replace"; the replacement comes from the CURRENT card only."""
    target = _norm(email)
    participants = meeting.get("participants") or []
    old = [p for p in participants if _norm(p.get("email")) == target]
    if not old:
        return None
    kept = [p for p in participants if _norm(p.get("email")) != target]
    patch: dict = {}
    if action == "replace":
        new = replacement_for(school, old[0])
        if not new:
            raise ValueError("no_replacement")
        if not any(_norm(p.get("email")) == _norm(new["email"]) for p in kept):
            idx = participants.index(old[0])
            kept = [p for p in participants[:idx] if p in kept] + [new] + [p for p in participants[idx:] if p in kept]
    elif action != "remove":
        raise ValueError("bad_action")
    patch["participants"] = kept
    if not kept:
        patch["reminder_enabled"] = False
    removed_keys = {p.get("key") for p in old}
    if meeting.get("primary_contact_key") in removed_keys and not any(p.get("key") == meeting.get("primary_contact_key") for p in kept):
        patch["primary_contact_key"] = None
    return patch
