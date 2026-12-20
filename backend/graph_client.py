"""Microsoft Graph API client for the Outlook calendar integration.

Uses app-only (client-credentials) auth against a tenant that has granted
org-wide admin consent — no per-advisor login is required. All calls are
non-fatal from the caller's perspective: failures are logged and reflected
in the returned sync-status map, never raised, so a calendar outage never
blocks meeting scheduling in the app itself.
"""
import contextlib
import json
import logging
import os
import random
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
from cryptography.fernet import Fernet

from supabase_client import get_admin_client, reset_admin_client

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
MS_CLIENT_ID = os.getenv("MS_CLIENT_ID")
MS_CLIENT_SECRET = os.getenv("MS_CLIENT_SECRET")
MS_REDIRECT_URI = os.getenv("MS_REDIRECT_URI")
BACKEND_PUBLIC_URL = os.getenv("BACKEND_PUBLIC_URL")


def _fernet() -> Fernet:
    key = os.getenv("CALENDAR_TOKEN_ENCRYPTION_KEY")
    if not key:
        raise RuntimeError("CALENDAR_TOKEN_ENCRYPTION_KEY not configured")
    return Fernet(key.encode())


def _encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def _decrypt(value: str) -> str:
    return _fernet().decrypt(value.encode()).decode()


# Public aliases for use by calendar_router.py when persisting a delegated
# (per-user) connection's tokens directly.
encrypt_token = _encrypt
decrypt_token = _decrypt


# ---------------------------------------------------------------------------
# OAuth state token (used to carry org_id/user_id through the Microsoft
# admin-consent redirect, which is a plain browser navigation with no
# Authorization header). Reuses the same Fernet key as token encryption —
# Fernet's own TTL check on decrypt gives us tamper protection + expiry.
# ---------------------------------------------------------------------------

def make_state_token(org_id: str, user_id: str) -> str:
    payload = json.dumps({"org_id": org_id, "user_id": user_id}).encode()
    return _fernet().encrypt(payload).decode()


def parse_state_token(state: str) -> dict:
    payload = _fernet().decrypt(state.encode(), ttl=600)
    return json.loads(payload.decode())


# ---------------------------------------------------------------------------
# Admin consent / connection setup
# ---------------------------------------------------------------------------

def get_admin_consent_url(state: str) -> str:
    """URL that starts the org-wide admin-consent flow (tenant unknown in advance)."""
    return (
        "https://login.microsoftonline.com/common/adminconsent"
        f"?client_id={MS_CLIENT_ID}&redirect_uri={MS_REDIRECT_URI}&state={state}"
    )


def get_personal_oauth_url(state: str) -> str:
    """Delegated per-user OAuth URL — fallback for solo advisors without an org tenant/admin."""
    scope = "offline_access Calendars.ReadWrite"
    return (
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
        f"?client_id={MS_CLIENT_ID}&response_type=code&redirect_uri={MS_REDIRECT_URI}"
        f"&scope={scope}&state={state}"
    )


def exchange_personal_code(code: str) -> dict:
    """Delegated flow: exchange an auth code for access/refresh tokens."""
    resp = httpx.post(
        "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        data={
            "client_id": MS_CLIENT_ID,
            "client_secret": MS_CLIENT_SECRET,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": MS_REDIRECT_URI,
        },
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


# ---------------------------------------------------------------------------
# Connection lookup
# ---------------------------------------------------------------------------

def get_org_connection(db, org_id: str) -> dict | None:
    res = (
        db.table("calendar_connections")
        .select("*")
        .eq("org_id", org_id)
        .eq("scope", "org")
        .eq("provider", "microsoft")
        .execute()
    )
    return res.data[0] if res.data else None


def get_user_connection(db, org_id: str, user_id: str) -> dict | None:
    res = (
        db.table("calendar_connections")
        .select("*")
        .eq("org_id", org_id)
        .eq("scope", "user")
        .eq("provider", "microsoft")
        .eq("user_id", user_id)
        .execute()
    )
    return res.data[0] if res.data else None


def _get_app_only_token(db, org_id: str) -> str:
    """Client-credentials flow, cached in calendar_connections until near expiry.

    Retries once with a freshly-fetched Supabase client on a transient failure.
    Under the concurrent load this function now sees (many freebusy checks firing
    at once across a table full of rows), the shared httpx/HTTP2 client can end up
    in a corrupted state — the same class of issue documented elsewhere in this
    project for the Supabase singleton under load. Without this retry, a single such
    hiccup used to surface as "advisor is free" to the end user, which is exactly the
    failure mode this function's callers must never produce.
    """
    last_exc = None
    for attempt in range(2):
        try:
            if attempt == 1:
                db = get_admin_client()
            conn = get_org_connection(db, org_id)
            if not conn or conn.get("status") != "connected" or not conn.get("tenant_id"):
                raise RuntimeError("no active org-level Microsoft calendar connection")

            now = datetime.now(timezone.utc)
            if conn.get("access_token") and conn.get("expires_at"):
                expires_at = datetime.fromisoformat(conn["expires_at"].replace("Z", "+00:00"))
                if expires_at - now > timedelta(minutes=5):
                    return _decrypt(conn["access_token"])

            resp = httpx.post(
                f"https://login.microsoftonline.com/{conn['tenant_id']}/oauth2/v2.0/token",
                data={
                    "client_id": MS_CLIENT_ID,
                    "client_secret": MS_CLIENT_SECRET,
                    "scope": "https://graph.microsoft.com/.default",
                    "grant_type": "client_credentials",
                },
                timeout=15,
            )
            resp.raise_for_status()
            token_data = resp.json()
            access_token = token_data["access_token"]
            new_expires_at = now + timedelta(seconds=token_data.get("expires_in", 3600))

            db.table("calendar_connections").update({
                "access_token": _encrypt(access_token),
                "expires_at": new_expires_at.isoformat(),
                "updated_at": now.isoformat(),
            }).eq("id", conn["id"]).execute()

            return access_token
        except RuntimeError:
            raise  # "no active connection" is a real state, not transient — never retry/mask it
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                logger.warning("_get_app_only_token attempt 1 failed for org %s, retrying: %s", org_id, exc)
                reset_admin_client()
                time.sleep(0.2)
    raise last_exc


def _resolve_advisor_email(db, org_id: str, advisor_id: str) -> str | None:
    """org_id is required so a cross-org advisor_id (e.g. slipped through to a meeting via a
    stale/direct API call) can never resolve to another org's real mailbox for Outlook sync."""
    for attempt in range(2):
        try:
            if attempt == 1:
                db = get_admin_client()
            res = db.table("profiles").select("email, calendar_sync_email").eq("id", advisor_id).eq("org_id", org_id).execute()
            if not res.data:
                return None
            row = res.data[0]
            return row.get("calendar_sync_email") or row.get("email")
        except Exception as exc:
            if attempt == 0:
                logger.warning("_resolve_advisor_email attempt 1 failed for advisor %s, retrying: %s", advisor_id, exc)
                reset_admin_client()
                time.sleep(0.2)
            else:
                logger.warning("_resolve_advisor_email failed for advisor %s: %s", advisor_id, exc)
                return None


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _request_with_retry(method: str, url: str, max_attempts: int = 2, max_delay: float = 3.0, **kwargs) -> httpx.Response:
    """Retries transient network/5xx failures and 429 throttling (honors Retry-After when
    present, else a short exponential backoff with jitter), so a brief Graph hiccup or
    rate-limit response doesn't instantly mark a meeting's calendar sync as failed.

    max_attempts defaults to 2 (one retry) and max_delay caps any single sleep at 3s — this
    function is also called from the INLINE single-meeting sync path (create_meeting /
    update_meeting), which runs synchronously inside a user-facing HTTP request, so it must
    stay bounded regardless of what Graph's Retry-After asks for. The bulk-import queue
    (process_calendar_sync_queue) doesn't need a more patient retry here: a row that still
    fails after this gets marked 'pending' again (if the failure looks transient — see
    _create_event_for_advisor) and simply retried on a later cron tick, which is a much
    safer place to absorb a longer backoff than sleeping inside a request thread."""
    last_exc = None
    for attempt in range(max_attempts):
        is_last = attempt == max_attempts - 1
        try:
            resp = httpx.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            last_exc = exc
            if is_last:
                raise
            time.sleep(min(0.5, max_delay))
            continue

        if resp.status_code == 429 and not is_last:
            retry_after = resp.headers.get("Retry-After")
            if retry_after is not None:
                try:
                    delay = float(retry_after)
                except ValueError:
                    delay = 2.0 ** attempt
            else:
                delay = 2.0 ** attempt
            delay = min(delay + random.uniform(0, 0.5), max_delay)
            time.sleep(delay)
            continue

        if resp.status_code >= 500 and not is_last:
            time.sleep(min(0.5, max_delay))
            continue

        return resp
    raise last_exc


def _is_retryable_graph_error(exc: Exception) -> bool:
    """True for failures a later attempt (e.g. a future cron tick) could plausibly fix on its
    own — throttling, server-side 5xx, or a network blip. False for failures that won't change
    just by waiting (bad request, auth/permission errors, the event/mailbox genuinely not
    existing) — those should surface immediately rather than silently retry forever."""
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or status >= 500
    if isinstance(exc, httpx.HTTPError):
        return True  # connection/timeout/etc — transient by nature
    return False


# Sentinel returned by get_event() when the check itself couldn't be completed
# (network/5xx/no connection) — distinct from a confirmed 404 (event genuinely
# gone), so callers never mistake "couldn't verify" for "deleted".
EVENT_CHECK_SKIPPED = "__skipped__"


def get_event(db, org_id: str, advisor_id: str, event_id: str) -> dict | str | None:
    """Fetch a single event's current state, for reconciling Outlook-side edits/deletes
    back into our own meetings table. Returns:
    - dict {start, end, subject} if the event still exists
    - None if it's confirmed gone (404, or Outlook marked it cancelled)
    - EVENT_CHECK_SKIPPED if the check itself failed (never treat this as "deleted")
    """
    try:
        token = _get_app_only_token(db, org_id)
    except Exception as exc:
        logger.info("get_event skipped for org %s: %s", org_id, exc)
        return EVENT_CHECK_SKIPPED

    email = _resolve_advisor_email(db, org_id, advisor_id)
    if not email:
        return EVENT_CHECK_SKIPPED

    try:
        resp = httpx.get(
            f"{GRAPH_BASE}/users/{email}/events/{event_id}",
            headers={**_headers(token), "Prefer": 'outlook.timezone="Israel Standard Time"'},
            params={"$select": "id,subject,start,end,isCancelled,lastModifiedDateTime"},
            timeout=15,
        )
    except httpx.HTTPError as exc:
        logger.warning("get_event request failed for advisor %s event %s: %s", advisor_id, event_id, exc)
        return EVENT_CHECK_SKIPPED

    if resp.status_code == 404:
        return None
    if resp.status_code >= 500:
        logger.warning("get_event got %s for advisor %s event %s — skipping this round", resp.status_code, advisor_id, event_id)
        return EVENT_CHECK_SKIPPED
    try:
        resp.raise_for_status()
        e = resp.json()
    except Exception as exc:
        logger.warning("get_event failed to parse response for advisor %s event %s: %s", advisor_id, event_id, exc)
        return EVENT_CHECK_SKIPPED

    if e.get("isCancelled"):
        return None
    return {"start": e["start"]["dateTime"], "end": e["end"]["dateTime"], "subject": e.get("subject"), "modified": e.get("lastModifiedDateTime")}


def list_events_in_range(db, org_id: str, advisor_id: str, start_iso: str, end_iso: str) -> dict | None:
    """Bulk counterpart of get_event, for the periodic reconciliation poll: ONE calendarView
    walk per advisor instead of one GET per synced meeting, so the poll's Graph-call count
    scales with the number of advisors, not the number of meetings.

    Returns {event_id: get_event-shaped result} — the same {start, end, subject} dict, or
    None for an event Outlook marked cancelled. Returns None (not {}) if the listing could
    not be completed in full (token/network/Graph error, or the page cap was hit), so the
    caller never reads "absent from a partial listing" as anything.

    Absence of an event id from a COMPLETE listing still does not mean "deleted" — it may
    have been moved outside the window — callers must confirm absences via get_event.
    """
    try:
        token = _get_app_only_token(db, org_id)
    except Exception as exc:
        logger.info("list_events_in_range skipped for org %s: %s", org_id, exc)
        return None

    email = _resolve_advisor_email(db, org_id, advisor_id)
    if not email:
        return None

    url = f"{GRAPH_BASE}/users/{email}/calendarView"
    params = {
        "startDateTime": start_iso,
        "endDateTime": end_iso,
        "$select": "id,subject,start,end,isCancelled,lastModifiedDateTime",
        "$top": 500,
    }
    headers = {**_headers(token), "Prefer": 'outlook.timezone="Israel Standard Time"'}
    results = {}
    try:
        # 40 pages x 500 = 20,000 events per advisor window — far beyond any real calendar.
        for _ in range(40):
            resp = _request_with_retry("GET", url, headers=headers, params=params, timeout=30)
            resp.raise_for_status()
            payload = resp.json()
            for e in payload.get("value", []):
                if e.get("isCancelled"):
                    results[e["id"]] = None
                else:
                    results[e["id"]] = {"start": e["start"]["dateTime"], "end": e["end"]["dateTime"], "subject": e.get("subject"), "modified": e.get("lastModifiedDateTime")}
            next_link = payload.get("@odata.nextLink")
            if not next_link:
                return results
            url, params = next_link, None  # nextLink already carries all query params
        logger.warning("list_events_in_range hit the page cap for advisor %s — treating listing as incomplete", advisor_id)
        return None
    except Exception as exc:
        logger.warning("list_events_in_range failed for advisor %s: %s", advisor_id, exc)
        return None


def _event_payload(meeting: dict, subject: str | None, show_as: str | None = None, clear_attendees: bool = False) -> dict:
    subject = subject or "פגישת ליווי כלכלי"
    date = meeting.get("meeting_date")
    start_time = meeting.get("start_time") or "09:00"
    end_time = meeting.get("end_time")
    # A missing end_time defaults to one hour after start, not a fixed clock time — a meeting
    # starting at e.g. 23:00 or 11:30 defaulting to a hardcoded "10:00" would put the computed
    # end BEFORE the start (see the midnight-crossing case below), which Graph rejects outright.
    if not end_time:
        try:
            start_dt = datetime.strptime(start_time, "%H:%M")
            end_time = (start_dt + timedelta(hours=1)).strftime("%H:%M")
        except Exception:
            end_time = "10:00"
    # Meetings spanning midnight (e.g. 23:00 start, 00:30 end) have an end clock-time that's
    # numerically earlier than the start, but both are stored against the SAME meeting_date —
    # building both datetimes off that one date put "end" before "start" on the calendar,
    # which Graph's events API rejects with 400 (confirmed in production: every real 400 from
    # a bulk import's calendar sync was exactly this shape). Roll the end date forward a day
    # whenever the end clock-time is earlier than the start clock-time (equal times are left
    # as a same-day zero-duration event rather than rolled into a bizarre 24-hour block).
    end_date = date
    try:
        if date and end_time < start_time:
            end_date = (datetime.strptime(date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    except Exception:
        pass
    payload = {
        "subject": subject,
        "body": {"contentType": "text", "content": meeting.get("notes") or ""},
        "start": {"dateTime": f"{date}T{start_time}:00", "timeZone": "Israel Standard Time"},
        "end": {"dateTime": f"{end_date}T{end_time}:00", "timeZone": "Israel Standard Time"},
    }
    if show_as:
        payload["showAs"] = show_as
    # meeting["participants"] is already the full contact objects the frontend selects
    # from (schoolContacts.js's {key, label, name, email}) — no extra lookup needed here.
    # A real Outlook meeting invite (with attendees) gets sent by Graph/Exchange
    # automatically on create/update; no separate Mail.Send permission required for this.
    if clear_attendees:
        # Removing attendees from an existing event via PATCH triggers Exchange's standard
        # cancellation notice to them, without deleting the event itself for the organizer —
        # used for soft-cancel (status cancelled/postponed) so the event survives as a record.
        payload["attendees"] = []
    else:
        # One invite per address, even when a person is listed twice (e.g. picked by role and
        # again as "מתאם פגישות", or two roles sharing one email).
        attendees, seen_emails = [], set()
        for p in meeting.get("participants") or []:
            email = (p.get("email") or "").strip()
            if not email or email.lower() in seen_emails:
                continue
            seen_emails.add(email.lower())
            attendees.append({"emailAddress": {"address": email, "name": p.get("name") or email}, "type": "required"})
        if attendees:
            payload["attendees"] = attendees
    return payload


def written_event_time(meeting: dict) -> list[str] | None:
    """[date, start, end] an event of this meeting carries in a calendar (incl. the default hours
    of a meeting without any)."""
    if not meeting.get("meeting_date"):
        return None
    payload = _event_payload(meeting, None)
    start, end = payload["start"]["dateTime"], payload["end"]["dateTime"]
    return [start[:10], start[11:16], end[11:16]]


def mailbox_changed(db, org_id: str, advisor_id: str, entry: dict) -> bool:
    """The advisor's calendar address isn't the one the event was written to — its absence there
    says nothing."""
    return bool(entry.get("mailbox")) and _resolve_advisor_email(db, org_id, advisor_id) != entry["mailbox"]


# ---------------------------------------------------------------------------
# Free/Busy
# ---------------------------------------------------------------------------

def get_freebusy(db, org_id: str, advisor_id: str, start_iso: str, end_iso: str) -> list[dict] | None:
    """Returns busy time blocks (with subject) for one advisor.

    Uses calendarView (not getSchedule) so the response includes the event subject —
    the secretary needs to see *what* the advisor is booked for, not just that he's busy.
    The `Prefer: outlook.timezone` header makes Graph return times already converted to
    Israel local time, avoiding manual UTC conversion entirely.

    Returns:
    - list[dict] of busy blocks — including an empty list if the advisor genuinely has
      nothing booked, or isn't connected to a calendar at all (a stable, known state).
    - None if the check itself failed (token/network/Graph error) — never conflate this
      with "confirmed free"; callers must treat it as "couldn't determine," not as an
      empty calendar. A transient failure silently rendering as green/free would be a
      real safety issue for a scheduling tool.
    """
    try:
        token = _get_app_only_token(db, org_id)
    except Exception as exc:
        logger.info("freebusy skipped for org %s: %s", org_id, exc)
        return None

    email = _resolve_advisor_email(db, org_id, advisor_id)
    if not email:
        return []

    try:
        events = []
        url = f"{GRAPH_BASE}/users/{email}/calendarView"
        params = {
            "startDateTime": start_iso,
            "endDateTime": end_iso,
            "$select": "id,subject,start,end,showAs,sensitivity",
            "$orderby": "start/dateTime",
            "$top": 200,
        }
        # Follows @odata.nextLink until exhausted. A single-day range (the original use case)
        # never comes close to needing a second page, but callers that widen the range to cover
        # many days for one advisor at once (e.g. a bulk meeting-import's batched conflict
        # pre-check) can realistically have an advisor with 200+ events in that wider window —
        # without this, events past the first page would silently never be checked, which could
        # miss a real conflict. Capped at 20 pages (~4,000 events) as a sanity bound against a
        # pathological range/account; no legitimate caller needs more than that.
        for _ in range(20):
            resp = httpx.get(url, headers={**_headers(token), "Prefer": 'outlook.timezone="Israel Standard Time"'},
                              params=params, timeout=15)
            resp.raise_for_status()
            payload = resp.json()
            events.extend(payload.get("value", []))
            next_link = payload.get("@odata.nextLink")
            if not next_link:
                break
            url, params = next_link, None  # nextLink already carries all query params
        return [
            {
                "id": e.get("id"),
                "start": e["start"]["dateTime"],
                "end": e["end"]["dateTime"],
                "subject": e.get("subject") or "(ללא כותרת)",
                # A private / confidential event: its title is never stored or shown by us.
                "private": e.get("sensitivity") in ("private", "confidential"),
            }
            for e in events
            if e.get("showAs", "busy") not in ("free", "workingElsewhere")
        ]
    except Exception as exc:
        logger.warning("freebusy fetch failed for advisor %s: %s", advisor_id, exc)
        return None


def reconcile_busy_blocks(db, busy_blocks: list[dict]) -> list[dict]:
    """Cross-checks Graph busy blocks against our own meetings' status via calendar_event_index
    (external_event_id -> meeting_id). A Graph event can outlive its meeting's real state —
    e.g. a postponed meeting whose Outlook event wasn't cleaned up, or a cancel-sync that
    silently failed (calendar_sync calls are non-fatal by design) — so blindly trusting
    Graph's "busy" flag can report a slot as taken when the app itself no longer considers
    the meeting to be happening. Filters out only blocks that map to a meeting whose status
    isn't "scheduled"; a Graph event with no match in calendar_event_index (a personal/
    unrelated Outlook event) is left untouched and still counts as busy — this only ever
    frees up a slot when we hold positive evidence the underlying meeting isn't real anymore.
    Never fatal — a failure here returns busy_blocks unchanged, since showing a slot as busy
    when it's actually free is a minor inconvenience, while the reverse is a double-booking risk."""
    event_ids = [b["id"] for b in busy_blocks if b.get("id")]
    if not event_ids:
        return busy_blocks
    try:
        idx_rows = db.table("calendar_event_index").select("external_event_id, meeting_id").in_("external_event_id", event_ids).execute().data or []
        if not idx_rows:
            return busy_blocks
        meeting_ids = list({r["meeting_id"] for r in idx_rows})
        status_rows = db.table("meetings").select("id, status").in_("id", meeting_ids).execute().data or []
        status_by_meeting = {r["id"]: r["status"] for r in status_rows}
        meeting_by_event = {r["external_event_id"]: r["meeting_id"] for r in idx_rows}
    except Exception as exc:
        logger.warning("reconcile_busy_blocks failed (non-fatal, keeping all blocks as busy): %s", exc)
        return busy_blocks

    return [
        b for b in busy_blocks
        if b.get("id") not in meeting_by_event or status_by_meeting.get(meeting_by_event[b["id"]]) == "scheduled"
    ]


def persist_calendar_sync(db, meeting_id: str, sync_map: dict) -> None:
    """Single place that writes calendar_sync onto a meeting. Also keeps
    calendar_event_index up to date — a reverse lookup (external_event_id ->
    meeting_id) used by the webhook handler so an incoming Graph notification
    can find its meeting with one indexed query instead of scanning meetings.

    Clears out the meeting's old index rows first: an advisor removed from the
    meeting, or an event recreated with a new id, must not leave a stale row
    that would misroute a future webhook notification to this meeting.

    This write is the single most safety-critical one in the whole sync flow: by
    the time this function runs, the Graph-side event has *already* been
    created/updated. If this DB write silently fails (confirmed to happen under
    concurrent load — see the retry patterns elsewhere in this file), the meeting
    row is left pointing at the old/no event while a new real one now exists in
    Outlook, orphaned and invisible to us forever. Retries with a fresh client
    before giving up, matching this project's established resilience pattern.
    """
    last_exc = None
    for attempt in range(2):
        try:
            if attempt == 1:
                db = get_admin_client()
            db.table("meetings").update({"calendar_sync": sync_map}).eq("id", meeting_id).execute()
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                logger.warning("persist_calendar_sync attempt 1 failed for meeting %s, retrying: %s", meeting_id, exc)
                reset_admin_client()
                time.sleep(0.2)
    if last_exc:
        logger.error("persist_calendar_sync failed for meeting %s after retry: %s", meeting_id, last_exc, exc_info=True)
        raise last_exc

    try:
        db.table("calendar_event_index").delete().eq("meeting_id", meeting_id).execute()
        rows = [
            {"meeting_id": meeting_id, "advisor_id": aid, "external_event_id": entry["external_event_id"]}
            for aid, entry in sync_map.items() if entry.get("external_event_id")
        ]
        if rows:
            db.table("calendar_event_index").upsert(rows, on_conflict="external_event_id").execute()
    except Exception as exc:
        logger.warning("calendar_event_index update failed for meeting %s (non-fatal): %s", meeting_id, exc)


_LOCK_STALE_SECONDS = 60   # worst case: token fetch + per-advisor Graph calls + persist retry
_LOCK_POLL_INTERVAL = 0.2  # seconds between poll attempts
_LOCK_MAX_WAIT = 4.0       # total bounded wait before giving up


@contextlib.contextmanager
def calendar_sync_lock(db, meeting_id: str):
    """Serializes the read-previous-sync -> Graph call -> persist_calendar_sync
    critical section per meeting_id, across all workers, via a Postgres-backed
    lock (never in-process — two concurrent requests for the same meeting, e.g.
    MeetingRow's onChange + onBlur autosaves, must not both independently decide
    "no event yet, create one", which is what caused real duplicate Outlook
    events in production).

    Yields True if the lock was acquired (caller should run its sync normally)
    or False if it couldn't be acquired within _LOCK_MAX_WAIT (caller must skip
    its own calendar sync for this attempt — the meeting's own DB save is
    unaffected either way, since this lock only ever wraps the calendar-sync
    side effect, never the meeting row's save itself). A future edit or the
    existing poll/webhook reconciler will catch up the sync later.

    Never raises: lock acquire/release failures are logged and treated as
    "lock unavailable", never fatal to the HTTP request.
    """
    token = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    acquired = False
    deadline = time.monotonic() + _LOCK_MAX_WAIT
    try:
        while time.monotonic() < deadline:
            try:
                db = get_admin_client()
                db.table("calendar_sync_locks").insert(
                    {"meeting_id": meeting_id, "locked_by": token}
                ).execute()
                acquired = True
                break
            except Exception:
                # Row already exists (PK conflict) — check whether it's stale enough to steal.
                try:
                    db = get_admin_client()
                    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=_LOCK_STALE_SECONDS)).isoformat()
                    stolen = (
                        db.table("calendar_sync_locks")
                        .update({"locked_at": datetime.now(timezone.utc).isoformat(), "locked_by": token})
                        .eq("meeting_id", meeting_id)
                        .lt("locked_at", cutoff)
                        .execute()
                    )
                    if stolen.data:
                        acquired = True
                        break
                except Exception as exc:
                    logger.warning("calendar_sync_lock: steal check failed for meeting %s: %s", meeting_id, exc)
            time.sleep(_LOCK_POLL_INTERVAL)

        if not acquired:
            logger.warning(
                "calendar_sync_lock: could not acquire for meeting %s within %.1fs, skipping sync",
                meeting_id, _LOCK_MAX_WAIT,
            )
        yield acquired
    finally:
        if acquired:
            try:
                db = get_admin_client()
                db.table("calendar_sync_locks").delete().eq("meeting_id", meeting_id).eq("locked_by", token).execute()
            except Exception as exc:
                logger.warning(
                    "calendar_sync_lock: release failed for meeting %s (will self-expire via stale-lock steal): %s",
                    meeting_id, exc,
                )


# ---------------------------------------------------------------------------
# Webhook subscriptions (Microsoft Graph change notifications) — one
# subscription per advisor mailbox, covering all of that advisor's events.
# Lets Microsoft push us a notification within seconds of a change instead of
# us polling on a schedule. Subscriptions expire after ~3 days (Graph's own
# hard limit for calendar resources) and must be renewed periodically — see
# renew_all_subscriptions_expiring_soon, called from a daily cron.
# ---------------------------------------------------------------------------

SUBSCRIPTION_MAX_MINUTES = 4230  # Graph's hard cap for calendar-resource subscriptions


def _get_subscription_row(db, org_id: str, advisor_id: str) -> dict | None:
    res = (
        db.table("calendar_subscriptions")
        .select("*")
        .eq("org_id", org_id)
        .eq("advisor_id", advisor_id)
        .execute()
    )
    return res.data[0] if res.data else None


def _ensure_subscription(db, org_id: str, advisor_id: str) -> None:
    """Non-fatal. Creates a webhook subscription for this advisor's calendar if
    one doesn't already exist with plenty of time left before it expires."""
    if not BACKEND_PUBLIC_URL:
        logger.info("_ensure_subscription skipped: BACKEND_PUBLIC_URL not configured")
        return
    try:
        now = datetime.now(timezone.utc)
        existing = _get_subscription_row(db, org_id, advisor_id)
        if existing:
            expires_at = datetime.fromisoformat(existing["expires_at"].replace("Z", "+00:00"))
            if expires_at - now > timedelta(hours=48):
                return  # still valid for a while, nothing to do

        token = _get_app_only_token(db, org_id)
        email = _resolve_advisor_email(db, org_id, advisor_id)
        if not email:
            return

        client_state = Fernet.generate_key().decode()
        expiration = now + timedelta(minutes=SUBSCRIPTION_MAX_MINUTES)
        # Unlike every other Graph call in this file, this one had zero retry — a single
        # transient blip (Graph 5xx, network hiccup) silently left an advisor's calendar
        # with no real-time sync until their next lucky edit re-triggered this function
        # (confirmed in production: a freshly-licensed advisor's subscription failed to
        # create on both the meeting-creation call AND a follow-up edit, yet the exact
        # same POST succeeded immediately when retried manually — a transient failure,
        # not a permission/mailbox-provisioning issue). Matches this file's established
        # one-retry-with-backoff pattern (_request_with_retry) used everywhere else.
        resp = _request_with_retry(
            "POST", f"{GRAPH_BASE}/subscriptions",
            headers=_headers(token),
            json={
                "changeType": "created,updated,deleted",
                "notificationUrl": f"{BACKEND_PUBLIC_URL.rstrip('/')}/calendar/webhook/microsoft",
                "resource": f"users/{email}/events",
                "expirationDateTime": expiration.isoformat(),
                "clientState": client_state,
            },
            timeout=15,
        )
        resp.raise_for_status()
        sub = resp.json()
        payload = {
            "org_id": org_id,
            "advisor_id": advisor_id,
            "subscription_id": sub["id"],
            "client_state": _encrypt(client_state),
            "expires_at": expiration.isoformat(),
            "updated_at": now.isoformat(),
        }
        if existing:
            db.table("calendar_subscriptions").update(payload).eq("id", existing["id"]).execute()
        else:
            db.table("calendar_subscriptions").insert(payload).execute()
    except Exception as exc:
        logger.warning("_ensure_subscription failed for advisor %s (non-fatal): %s", advisor_id, exc)


def renew_subscription(db, sub_row: dict) -> bool:
    """Non-fatal. Extends one subscription's expiry. If Graph no longer has it
    (404 — e.g. it silently expired already), recreates it from scratch via
    _ensure_subscription instead of failing. Returns True on success."""
    try:
        token = _get_app_only_token(db, sub_row["org_id"])
        now = datetime.now(timezone.utc)
        expiration = now + timedelta(minutes=SUBSCRIPTION_MAX_MINUTES)
        resp = httpx.patch(
            f"{GRAPH_BASE}/subscriptions/{sub_row['subscription_id']}",
            headers=_headers(token),
            json={"expirationDateTime": expiration.isoformat()},
            # Graph sometimes takes 15-30 s on a slow mailbox (2026-11-13); renewals run in a
            # cron, so waiting longer costs nothing.
            timeout=30,
        )
        if resp.status_code == 404:
            db.table("calendar_subscriptions").delete().eq("id", sub_row["id"]).execute()
            _ensure_subscription(db, sub_row["org_id"], sub_row["advisor_id"])
            return True
        resp.raise_for_status()
        db.table("calendar_subscriptions").update({
            "expires_at": expiration.isoformat(),
            "updated_at": now.isoformat(),
        }).eq("id", sub_row["id"]).execute()
        return True
    except Exception as exc:
        logger.warning("renew_subscription failed for %s (non-fatal): %s", sub_row.get("id"), exc)
        return False


def renew_all_subscriptions_expiring_soon(db) -> dict:
    """Cron entry point (daily). Renews any subscription expiring within 24h.
    Each row is independent/non-fatal — one failure never blocks the rest."""
    now = datetime.now(timezone.utc)
    cutoff = (now + timedelta(hours=24)).isoformat()
    rows = db.table("calendar_subscriptions").select("*").lte("expires_at", cutoff).execute().data or []
    renewed = failed = 0
    for row in rows:
        if renew_subscription(db, row):
            renewed += 1
        else:
            failed += 1
    return {"renewed": renewed, "failed": failed, "checked": len(rows)}


def verify_client_state(db, subscription_id: str, client_state: str) -> str | None:
    """Looks up the subscription by Graph's subscription_id and checks the
    clientState the notification carried matches what we generated when we
    created it. Returns the advisor_id on success, None otherwise (wrong/missing
    clientState, or an unknown subscription — never trust an unverified notification)."""
    res = db.table("calendar_subscriptions").select("advisor_id, client_state").eq("subscription_id", subscription_id).execute()
    if not res.data:
        return None
    row = res.data[0]
    try:
        if _decrypt(row["client_state"]) != client_state:
            return None
    except Exception:
        return None
    return row["advisor_id"]


# ---------------------------------------------------------------------------
# Meeting sync (create / update / cancel)
# ---------------------------------------------------------------------------

def _time_overlaps(a_start: str, a_end: str, b_start: str, b_end: str) -> bool:
    def to_min(hm: str) -> int:
        h, m = hm.split(":")
        return int(h) * 60 + int(m)
    try:
        s, e, bs, be = to_min(a_start), to_min(a_end), to_min(b_start), to_min(b_end)
    except Exception:
        return False
    return s < be and bs < e


def _check_meeting_conflict(
    db, org_id: str, advisor_id: str, meeting: dict, exclude_event_id: str | None,
    prefetched_blocks: list[dict] | None = None,
) -> bool:
    """Does this meeting's own time genuinely overlap another event already on the
    advisor's Outlook calendar that day (other than the meeting's own synced event)?
    Persisted into calendar_sync so the UI can show it immediately on load, instead of
    depending on a fresh live fetch finishing first (which flickers/looks momentary).

    `prefetched_blocks`: pass already-reconciled busy blocks (from a prior get_freebusy +
    reconcile_busy_blocks call covering this meeting's date) to skip the live Graph/DB round
    trip entirely. Exists for bulk callers (meeting-import validation) that fetch one wider
    date-range window per advisor ONCE up front instead of once per meeting — see
    _run_meeting_import_validation. Single-meeting callers (sync_meeting_create/update) omit
    this and keep doing a live per-call fetch, which is the right trade-off at that scale."""
    date, start, end = meeting.get("meeting_date"), meeting.get("start_time"), meeting.get("end_time")
    if not date or not start or not end:
        return False
    if prefetched_blocks is not None:
        blocks = prefetched_blocks
    else:
        try:
            day_start = datetime.strptime(date, "%Y-%m-%d")
        except Exception:
            return False
        start_iso = day_start.strftime("%Y-%m-%dT00:00:00.000Z")
        end_iso = (day_start + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00.000Z")
        blocks = get_freebusy(db, org_id, advisor_id, start_iso, end_iso)
        if blocks is None:
            return False  # couldn't check — don't claim a conflict we can't actually see
        blocks = reconcile_busy_blocks(db, blocks)
    for b in blocks:
        # A prefetched window spans many days for one advisor — only blocks landing on THIS
        # meeting's specific date are relevant to it (b["start"] is an ISO datetime string).
        if prefetched_blocks is not None and not str(b.get("start", "")).startswith(date):
            continue
        if exclude_event_id and b.get("id") == exclude_event_id:
            continue
        if _time_overlaps(start, end, b["start"][11:16], b["end"][11:16]):
            return True
    return False


def send_mail_as_advisor(db, org_id: str, advisor_id: str, subject: str, html_body: str, to_email: str | list[str],
                          attachments: list[dict] | None = None, cc_emails: list[str] | None = None) -> None:
    """Sends an email as the resolved advisor's real mailbox via Graph application-permission
    Mail.Send (POST /users/{email}/sendMail — same authorization model app-only Calendars.ReadWrite
    already uses for /users/{email}/events, just a different Graph permission).

    Unlike the calendar-sync functions in this file (which are deliberately non-fatal — a failed
    sync shouldn't block saving a meeting), this RAISES on failure so callers on a paid-action path
    (the booking-request email queue) can mark the row 'failed' with the real error instead of
    silently losing it.

    attachments: [{"filename": str, "content_b64": str}] — mapped to Graph's fileAttachment shape.
    to_email may be one address or a list; cc_emails = the "עותק" recipients (meeting-note emails).
    """
    token = _get_app_only_token(db, org_id)
    email = _resolve_advisor_email(db, org_id, advisor_id)
    if not email:
        raise RuntimeError(f"could not resolve mailbox for advisor {advisor_id}")

    message = {
        "subject": subject,
        "body": {"contentType": "HTML", "content": html_body},
        "toRecipients": [{"emailAddress": {"address": a}} for a in ([to_email] if isinstance(to_email, str) else to_email)],
    }
    if cc_emails:
        message["ccRecipients"] = [{"emailAddress": {"address": a}} for a in cc_emails]
    if attachments:
        message["attachments"] = [
            {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": a["filename"],
                "contentBytes": a["content_b64"],
            }
            for a in attachments
        ]

    payload = {"message": message, "saveToSentItems": True}
    resp = _request_with_retry(
        "POST", f"{GRAPH_BASE}/users/{email}/sendMail",
        headers=_headers(token), json=payload, timeout=30 if attachments else 15,
    )
    resp.raise_for_status()


def find_bounce_for_subject(db, org_id: str, advisor_id: str, original_subject: str, since_iso: str) -> bool | None:
    """Round 15 — checks the advisor's own mailbox Inbox for a non-delivery report (NDR)
    matching a specific send, so a failed Outlook send (a bounce arriving asynchronously,
    minutes after send_mail_as_advisor already returned success) can trigger an automatic
    Resend fallback in the caller (tasks_router._send_message_now's process_message_queue
    follow-up check).

    Confirmed empirically against 3 real bounces: the NDR subject always *contains* the English
    "Undeliverable: <original subject>" marker, but is NOT a plain prefix — a mailbox with a
    Hebrew display language gets a localized prefix first (e.g. "לא ניתן למסירה: Undeliverable:
    <subject>"), so this matches via contains(), not startswith().

    Mail.Read (application permission) — confirmed already granted/consented on this tenant's
    app registration (a live read against a real inbox succeeded), so this needs no separate
    admin-consent step here.

    Returns True if a bounce was found, False if confirmed none exists yet, or None if the
    check itself could not be performed (missing permission / transient error) — callers must
    NOT treat None as "no bounce", since that would wrongly finalize a message we never
    actually confirmed."""
    email = _resolve_advisor_email(db, org_id, advisor_id)
    if not email:
        return None
    try:
        token = _get_app_only_token(db, org_id)
    except Exception as exc:
        logger.info("find_bounce_for_subject: no token for advisor %s (non-fatal): %s", advisor_id, exc)
        return None

    bounce_marker = f"Undeliverable: {original_subject}"
    escaped = bounce_marker.replace("'", "''")
    filter_q = f"receivedDateTime ge {since_iso} and contains(subject,'{escaped}')"
    try:
        resp = _request_with_retry(
            "GET", f"{GRAPH_BASE}/users/{email}/mailFolders/inbox/messages",
            headers=_headers(token),
            params={"$filter": filter_q, "$top": "1", "$select": "id,subject"},
            timeout=15,
        )
        resp.raise_for_status()
        return bool(resp.json().get("value"))
    except Exception as exc:
        logger.warning("find_bounce_for_subject failed for advisor %s (non-fatal, treated as unknown): %s", advisor_id, exc)
        return None


def sync_meeting_create(db, org_id: str, meeting: dict, subject: str | None = None, show_as: str | None = None, clear_attendees: bool = False) -> dict:
    """Creates one event per advisor in meeting['advisor_ids']. Returns the calendar_sync map."""
    sync_map: dict = {}
    if not meeting.get("meeting_date"):
        return sync_map
    try:
        token = _get_app_only_token(db, org_id)
    except Exception as exc:
        logger.info("calendar sync (create) skipped for meeting %s: %s", meeting.get("id"), exc)
        return sync_map

    for advisor_id in meeting.get("advisor_ids") or []:
        entry = _create_event_for_advisor(db, org_id, token, advisor_id, meeting, subject, show_as, clear_attendees)
        if entry.get("status") == "synced" and show_as != "free":
            entry["conflict"] = _check_meeting_conflict(db, org_id, advisor_id, meeting, entry.get("external_event_id"))
        sync_map[advisor_id] = entry
    return sync_map


def _create_event_for_advisor(db, org_id: str, token: str, advisor_id: str, meeting: dict, subject: str | None, show_as: str | None = None, clear_attendees: bool = False) -> dict:
    email = _resolve_advisor_email(db, org_id, advisor_id)
    if not email:
        return {"provider": "microsoft", "status": "not_connected"}
    try:
        resp = _request_with_retry(
            "POST", f"{GRAPH_BASE}/users/{email}/events",
            headers=_headers(token),
            json=_event_payload(meeting, subject, show_as, clear_attendees),
            timeout=15,
        )
        resp.raise_for_status()
        event_id = resp.json()["id"]
        _ensure_subscription(db, org_id, advisor_id)
        return {
            "provider": "microsoft",
            "external_event_id": event_id,
            "status": "soft_cancelled" if show_as == "free" else "synced",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            # What this advisor's calendar now shows, and in which mailbox (see shared_meetings).
            "event_time": written_event_time(meeting),
            "mailbox": email,
        }
    except Exception as exc:
        logger.warning("calendar event create failed for advisor %s: %s", advisor_id, exc)
        return {"provider": "microsoft", "status": "error", "error": str(exc), "retryable": _is_retryable_graph_error(exc)}


def sync_meeting_update(db, org_id: str, meeting: dict, previous_sync: dict, subject: str | None = None, show_as: str | None = None, clear_attendees: bool = False, only: set | None = None) -> dict:
    """Reconciles calendar events against the current advisor_ids: updates existing,
    creates for newly-added advisors, deletes for removed ones. `only`: write to these advisors'
    calendars and leave every other entry exactly as it is."""
    if not meeting.get("meeting_date"):
        # Meeting has no date yet (e.g. still being filled in) — nothing to send Graph,
        # and leave any previously-synced events untouched rather than guessing.
        logger.info("calendar sync (update) skipped for meeting %s: no meeting_date", meeting.get("id"))
        return previous_sync

    current_ids = set(meeting.get("advisor_ids") or [])
    previous_ids = set(previous_sync.keys())

    try:
        token = _get_app_only_token(db, org_id)
    except Exception as exc:
        logger.info("calendar sync (update) skipped for meeting %s: %s", meeting.get("id"), exc)
        return previous_sync

    sync_map: dict = {}
    for advisor_id in current_ids:
        prior = previous_sync.get(advisor_id)
        if only is not None and advisor_id not in only:
            if prior:
                sync_map[advisor_id] = prior
            continue
        email = _resolve_advisor_email(db, org_id, advisor_id)
        if prior and prior.get("external_event_id") and email:
            entry = _update_event_for_advisor(db, org_id, token, advisor_id, email, prior["external_event_id"], meeting, subject, show_as, clear_attendees)
        else:
            entry = _create_event_for_advisor(db, org_id, token, advisor_id, meeting, subject, show_as, clear_attendees)
        if entry.get("status") == "synced" and show_as != "free":
            entry["conflict"] = _check_meeting_conflict(db, org_id, advisor_id, meeting, entry.get("external_event_id"))
        if entry.get("status") == "error" and entry.get("external_event_id"):
            # The write failed: the calendar still shows what it showed before.
            entry.update({k: prior[k] for k in ("event_time", "mailbox") if prior.get(k)})
        sync_map[advisor_id] = entry

    for advisor_id in (previous_ids - current_ids if only is None else ()):
        prior = previous_sync.get(advisor_id) or {}
        email = _resolve_advisor_email(db, org_id, advisor_id)
        if prior.get("external_event_id") and email:
            _delete_event_for_advisor(token, email, prior["external_event_id"])

    return sync_map


def _update_event_for_advisor(db, org_id: str, token: str, advisor_id: str, email: str, event_id: str, meeting: dict, subject: str | None, show_as: str | None = None, clear_attendees: bool = False) -> dict:
    try:
        resp = _request_with_retry(
            "PATCH", f"{GRAPH_BASE}/users/{email}/events/{event_id}",
            headers=_headers(token),
            json=_event_payload(meeting, subject, show_as, clear_attendees),
            timeout=15,
        )
        if resp.status_code == 404:
            # A single 404 on PATCH could mean the event was genuinely deleted in
            # Outlook, OR it could be a transient Graph inconsistency (e.g. under the
            # kind of concurrent load this function now sees) — recreating blindly on
            # an unverified 404 would create a real duplicate event while orphaning the
            # original id (persist_calendar_sync only ever remembers the latest id per
            # advisor, so the old one would never get cleaned up again). Verify via a
            # fresh GET first; only recreate once that independently confirms it's gone.
            check = get_event(db, org_id, advisor_id, event_id)
            if check is None:
                logger.info("calendar event %s confirmed gone on re-check — recreating", event_id)
                return _create_event_for_advisor(db, org_id, token, advisor_id, meeting, subject, show_as, clear_attendees)
            logger.warning(
                "calendar event %s returned 404 on PATCH but still exists (or check was inconclusive) on "
                "re-check — treating as transient, not recreating to avoid a duplicate", event_id,
            )
            return {"provider": "microsoft", "external_event_id": event_id, "status": "error", "error": "404 on PATCH, unconfirmed", "retryable": True}
        resp.raise_for_status()
        _ensure_subscription(db, org_id, advisor_id)
        return {
            "provider": "microsoft",
            "external_event_id": event_id,
            "status": "soft_cancelled" if show_as == "free" else "synced",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            # What this advisor's calendar now shows, and in which mailbox (see shared_meetings).
            "event_time": written_event_time(meeting),
            "mailbox": email,
        }
    except Exception as exc:
        logger.warning("calendar event update failed (event %s): %s", event_id, exc)
        return {"provider": "microsoft", "external_event_id": event_id, "status": "error", "error": str(exc), "retryable": _is_retryable_graph_error(exc)}


def _delete_event_for_advisor(token: str, email: str, event_id: str) -> None:
    try:
        resp = httpx.delete(f"{GRAPH_BASE}/users/{email}/events/{event_id}", headers=_headers(token), timeout=15)
        if resp.status_code not in (200, 202, 204, 404):
            resp.raise_for_status()
    except Exception as exc:
        logger.warning("calendar event delete failed (event %s): %s", event_id, exc)


# ---------------------------------------------------------------------------
# A user's own calendar (אזור אישי → ראשי → "יומן")
# ---------------------------------------------------------------------------
# Events that aren't meetings: listed with what the personal calendar needs to decide whether an
# event may be edited from the app, and written as plain events (no attendees, no subscription,
# never in calendar_event_index — the meeting reconciliation ignores them by design).

_PERSONAL_EVENT_SELECT = "id,subject,start,end,showAs,sensitivity,type,attendees,isOrganizer,isAllDay,isCancelled"


def _personal_event_view(e: dict) -> dict:
    return {
        "id": e.get("id"),
        "start": e["start"]["dateTime"],
        "end": e["end"]["dateTime"],
        "subject": e.get("subject") or "(ללא כותרת)",
        "private": e.get("sensitivity") in ("private", "confidential"),
        # singleInstance = a one-time event; occurrence / exception / seriesMaster = a recurring one.
        "recurring": (e.get("type") or "singleInstance") != "singleInstance",
        "attendees": len(e.get("attendees") or []),
        "is_organizer": e.get("isOrganizer", True),
        "all_day": bool(e.get("isAllDay")),
    }


def calendar_connected(db, org_id: str) -> bool:
    try:
        conn = get_org_connection(db, org_id)
    except Exception as exc:
        logger.warning("calendar_connected lookup failed for org %s: %s", org_id, exc)
        return False
    return bool(conn and conn.get("status") == "connected" and conn.get("tenant_id"))


def list_user_events(db, org_id: str, user_id: str, start_iso: str, end_iso: str) -> list[dict] | None:
    """The user's own events in the window (Israel local times), busy ones only — like
    get_freebusy, but with the fields the personal calendar needs. None = the check failed."""
    try:
        token = _get_app_only_token(db, org_id)
    except Exception as exc:
        logger.info("list_user_events skipped for org %s: %s", org_id, exc)
        return None
    email = _resolve_advisor_email(db, org_id, user_id)
    if not email:
        return []
    try:
        events = []
        url = f"{GRAPH_BASE}/users/{email}/calendarView"
        params = {"startDateTime": start_iso, "endDateTime": end_iso, "$select": _PERSONAL_EVENT_SELECT,
                  "$orderby": "start/dateTime", "$top": 200}
        for _ in range(20):
            resp = httpx.get(url, headers={**_headers(token), "Prefer": 'outlook.timezone="Israel Standard Time"'},
                             params=params, timeout=15)
            resp.raise_for_status()
            payload = resp.json()
            events.extend(payload.get("value", []))
            next_link = payload.get("@odata.nextLink")
            if not next_link:
                break
            url, params = next_link, None
        return [
            _personal_event_view(e) for e in events
            if not e.get("isCancelled") and e.get("showAs", "busy") not in ("free", "workingElsewhere")
        ]
    except Exception as exc:
        logger.warning("list_user_events failed for user %s: %s", user_id, exc)
        return None


def get_user_event(db, org_id: str, user_id: str, event_id: str) -> dict | str | None:
    """One event of the user's OWN mailbox (a 404 = not there, so another person's event id never
    resolves). dict | None (gone) | EVENT_CHECK_SKIPPED."""
    try:
        token = _get_app_only_token(db, org_id)
    except Exception as exc:
        logger.info("get_user_event skipped for org %s: %s", org_id, exc)
        return EVENT_CHECK_SKIPPED
    email = _resolve_advisor_email(db, org_id, user_id)
    if not email:
        return None
    try:
        resp = httpx.get(
            f"{GRAPH_BASE}/users/{email}/events/{event_id}",
            headers={**_headers(token), "Prefer": 'outlook.timezone="Israel Standard Time"'},
            params={"$select": _PERSONAL_EVENT_SELECT}, timeout=15,
        )
    except httpx.HTTPError as exc:
        logger.warning("get_user_event request failed for user %s: %s", user_id, exc)
        return EVENT_CHECK_SKIPPED
    if resp.status_code in (400, 404):
        return None
    if resp.status_code >= 300:
        logger.warning("get_user_event got %s for user %s", resp.status_code, user_id)
        return EVENT_CHECK_SKIPPED
    e = resp.json()
    if e.get("isCancelled"):
        return None
    return _personal_event_view(e)


def _plain_event_payload(event_date: str, start_time: str, end_time: str, subject: str, body: str | None) -> dict:
    return {
        "subject": subject,
        "body": {"contentType": "text", "content": body or ""},
        "start": {"dateTime": f"{event_date}T{start_time}:00", "timeZone": "Israel Standard Time"},
        "end": {"dateTime": f"{event_date}T{end_time}:00", "timeZone": "Israel Standard Time"},
        "showAs": "busy",
    }


def create_user_event(db, org_id: str, user_id: str, event_date: str, start_time: str, end_time: str,
                      subject: str, body: str | None = None) -> dict:
    """Creates a plain event in the user's own calendar. Returns {external_event_id, mailbox};
    raises on failure (the caller tells the user — nothing is saved as if it were in Outlook)."""
    token = _get_app_only_token(db, org_id)
    email = _resolve_advisor_email(db, org_id, user_id)
    if not email:
        raise RuntimeError("no calendar address for user")
    resp = _request_with_retry("POST", f"{GRAPH_BASE}/users/{email}/events", headers=_headers(token),
                               json=_plain_event_payload(event_date, start_time, end_time, subject, body), timeout=15)
    resp.raise_for_status()
    return {"external_event_id": resp.json()["id"], "mailbox": email}


def update_user_event(db, org_id: str, user_id: str, event_id: str, event_date: str, start_time: str,
                      end_time: str, subject: str) -> None:
    """Changes title + time of one event in the user's own calendar (body untouched). Raises on failure."""
    token = _get_app_only_token(db, org_id)
    email = _resolve_advisor_email(db, org_id, user_id)
    if not email:
        raise RuntimeError("no calendar address for user")
    payload = _plain_event_payload(event_date, start_time, end_time, subject, None)
    payload.pop("body")
    payload.pop("showAs")
    resp = _request_with_retry("PATCH", f"{GRAPH_BASE}/users/{email}/events/{event_id}", headers=_headers(token),
                               json=payload, timeout=15)
    resp.raise_for_status()


def delete_user_event(db, org_id: str, user_id: str, event_id: str) -> None:
    """Deletes one event from the user's own calendar (a 404 counts as done). Raises on failure."""
    token = _get_app_only_token(db, org_id)
    email = _resolve_advisor_email(db, org_id, user_id)
    if not email:
        raise RuntimeError("no calendar address for user")
    resp = _request_with_retry("DELETE", f"{GRAPH_BASE}/users/{email}/events/{event_id}", headers=_headers(token), timeout=15)
    if resp.status_code not in (200, 202, 204, 404):
        resp.raise_for_status()
