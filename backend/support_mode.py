"""Superadmin "support mode" — entering any org as its owner, silently (decided 2026-12-31).

Used for technical support, routine maintenance and onboarding an org behind the scenes.
The browser sends `X-Support-Org: <org_id>`; main.py's middleware verifies the caller is a
superadmin (auth.verify_support_request — from the DB profile, never from the browser) and
marks the request here. auth.get_current_user then answers with that org, role "owner".

Nothing may identify the superadmin inside the org (the user's requirement):
- Every DB write made while support mode is active goes through `scrub` (called from the
  postgrest execute() patch in supabase_client.py): the superadmin's id is removed from the
  payload — the row reads as made by "מערכת", exactly like an automatic/system action.
- Bell notifications (SILENT_TABLES) are never written in support mode.
- user["full_name"] is "מערכת", so any text built from the caller's name says "מערכת".

The marker is a contextvar set in the middleware BEFORE the app runs, so the sync
endpoints/dependencies (run in a threadpool with a copy of the context) and the request's
BackgroundTasks all see it. A thread started by hand (threading.Thread) does NOT — such code
must write with an explicit actor of None.
"""
import contextvars
import re
import threading

HEADER = "X-Support-Org"
VISIT_HEADER = "X-Support-Visit"  # the entry this tab is in (support_access_log.visit_id)
SYSTEM_NAME = "מערכת"

_current: contextvars.ContextVar = contextvars.ContextVar("support_mode", default=None)

# Tables that hold the superadmin's OWN state (never shown to the org) or internal run state
# that must keep the caller's id to work — written as is.
PRIVATE_TABLES = frozenset({
    "support_access_log",
    "run_states",
    "user_sessions",
    "trusted_devices",
    "task_pins",
    "person_task_pins",
    "personal_notes",
    "personal_calendar_events",
    "user_email_templates",
    "chatbot_usage_daily",
    "org_task_drafts",
    "meeting_booking_drafts",
    # "תקלות" (error_reports.py) — superadmin-only data: a crash met in support mode is reported
    # like any other (also during a view), with its real reporter, and is no action on the org.
    "error_reports",
    "error_groups",
})

# Bell notifications — the org must never get one because of support-mode work.
SILENT_TABLES = frozenset({"notifications", "mention_notifications"})

# Technical tables a view may still write: locks, calendar tokens (Microsoft rotates them — a
# refreshed token must be saved) and the calls scan lease. They carry no one's identity.
INFRA_TABLES = frozenset({
    "booking_slot_locks",
    "calendar_sync_locks",
    "calendar_connections",
    "calls_integrations",
})

# ---------------------------------------------------------------------------
# Outward sends — asked BEFORE anything runs (decided 2026-12-31)
# ---------------------------------------------------------------------------
CONFIRM_HEADER = "X-Support-Confirm-Send"
SCHOOL_MESSAGES = "school_messages"   # email / WhatsApp to schools and their contacts
ADVISOR_CALENDARS = "advisor_calendars"  # the org advisors' Outlook calendars
USER_INVITES = "user_invites"         # an invitation email to a (new) org user
CATEGORIES = (SCHOOL_MESSAGES, ADVISOR_CALENDARS, USER_INVITES)

_ID = r"[^/]+"
_UUID = r"[0-9a-fA-F-]{36}"  # where a bare id could clash with a static path (/schools/bulk-field)
# (methods, path regex, categories) — every endpoint that may send something outside the system
# (mainly or as a side effect). A request to one of them in support mode runs only after the
# superadmin confirmed its categories (CONFIRM_HEADER); otherwise main.py answers 409
# support_confirm_send before the endpoint runs. `outward_guard` below blocks any send that
# still gets through unconfirmed (and records it), so a missing line here never sends silently.
SEND_ROUTES = [
    ({"POST"}, rf"/tasks/?", {SCHOOL_MESSAGES}),
    ({"POST"}, rf"/tasks/{_ID}/send", {SCHOOL_MESSAGES}),
    ({"POST"}, rf"/tasks/{_ID}/schools/{_ID}/send", {SCHOOL_MESSAGES}),
    ({"POST"}, rf"/tasks/{_ID}/retry-failed", {SCHOOL_MESSAGES}),
    ({"POST"}, rf"/tasks/{_ID}/retry-now", {SCHOOL_MESSAGES}),
    ({"POST"}, rf"/schools/{_ID}/check-file-requests", {SCHOOL_MESSAGES}),
    ({"POST"}, rf"/schools/{_ID}/check-file-requests/{_ID}/request-missing", {SCHOOL_MESSAGES}),
    ({"POST"}, rf"/schools/meetings/{_ID}/request-missing-files", {SCHOOL_MESSAGES}),
    ({"POST"}, rf"/schools/{_ID}/meetings/direct-coordination", {SCHOOL_MESSAGES}),
    ({"POST"}, rf"/agent/ask", {SCHOOL_MESSAGES}),  # "סוכן ניהול" can create a task and send it
    ({"POST"}, rf"/schools/users/invite", {USER_INVITES}),
    ({"POST"}, rf"/schools/users/{_ID}/resend-invite", {USER_INVITES}),
    ({"POST"}, rf"/signup/requests/{_ID}/(approve|resend-welcome)", {USER_INVITES}),
    # Meetings — their Outlook events
    ({"POST"}, rf"/schools/{_ID}/meetings", {ADVISOR_CALENDARS}),
    ({"PUT", "PATCH", "DELETE"}, rf"/schools/{_ID}/meetings/{_ID}", {ADVISOR_CALENDARS}),
    ({"PATCH"}, rf"/schools/meetings/{_ID}/reassign-school", {ADVISOR_CALENDARS}),
    ({"POST"}, rf"/schools/{_ID}/meetings/{_ID}/merge-into/{_ID}", {ADVISOR_CALENDARS}),
    ({"POST"}, rf"/schools/{_ID}/meetings/{_ID}/(join|leave|end-report)", {ADVISOR_CALENDARS}),
    ({"PATCH"}, rf"/schools/meetings/overdue-status/{_ID}", {ADVISOR_CALENDARS}),
    ({"POST"}, rf"/schools/users/{_ID}/meetings/(transfer|cancel-future)", {ADVISOR_CALENDARS}),
    ({"POST"}, rf"/schools/meetings/import/commit", {ADVISOR_CALENDARS}),
    ({"POST"}, rf"/schools/{_ID}/meetings/contact-change-decisions", {ADVISOR_CALENDARS}),
    ({"DELETE"}, rf"/schools/{_UUID}", {ADVISOR_CALENDARS}),
    ({"POST"}, rf"/schools/{_UUID}/restore", {ADVISOR_CALENDARS}),
    # Side effects: these can complete a meeting by itself (calls / offline work / contact
    # phones), which updates its Outlook event.
    ({"PUT"}, rf"/schools/{_UUID}", {ADVISOR_CALENDARS}),
    ({"PATCH"}, rf"/schools/update-requests/{_ID}", {ADVISOR_CALENDARS}),
    ({"PUT"}, rf"/clients/{_ID}/contacts", {ADVISOR_CALENDARS}),
    ({"POST"}, rf"/calls/calls/{_ID}/(link-school|unlink-school|save-contact|exclude-from-school)", {ADVISOR_CALENDARS}),
    ({"PATCH"}, rf"/calls/calls/{_ID}/resolve-contact-school", {ADVISOR_CALENDARS}),
    ({"POST"}, rf"/schools/{_ID}/meetings/{_ID}/offline-work", {ADVISOR_CALENDARS}),
    ({"PATCH", "DELETE"}, rf"/schools/{_ID}/meetings/{_ID}/offline-work/{_ID}", {ADVISOR_CALENDARS}),
    ({"PATCH"}, rf"/schools/meetings/{_ID}/call-links/{_ID}/reassign", {ADVISOR_CALENDARS}),
    ({"POST"}, rf"/schools/meetings/call-questions/{_ID}/answer", {ADVISOR_CALENDARS}),
]
_SEND_ROUTES = [(methods, re.compile(f"^{pattern}/?$"), cats) for methods, pattern, cats in SEND_ROUTES]


def route_categories(method: str, path: str) -> set:
    """The outward-send categories an endpoint may trigger (empty = none)."""
    out: set = set()
    for methods, rx, cats in _SEND_ROUTES:
        if method in methods and rx.match(path):
            out |= cats
    return out


def parse_confirmed(value: str | None) -> frozenset:
    return frozenset(c.strip() for c in (value or "").split(",") if c.strip() in CATEGORIES)


# Opening a card that the org never opened creates its copy ("adopt"). A view (?view=true from
# the browsing screens) in support mode must not — it answers 409 with this instead.
VIEW_ONLY_DETAIL = {
    "code": "support_view_only",
    "message": "במצב תמיכה צפייה לא יוצרת כלום אצל הארגון — והכרטיס הזה עוד לא נפתח אצלם. "
               "כדי להוסיף אותו כלקוח, השתמש ב\"+ הוסף בית ספר\".",
}


class SupportSendBlocked(Exception):
    """An outward send in support mode that the superadmin didn't confirm — it was not sent."""


def begin(user_id: str, org_id: str, view: bool = False, confirmed: frozenset = frozenset(),
          visit_id: str | None = None):
    # The dict is shared by reference with every copy of the context (threadpool, BackgroundTasks,
    # copy_context threads), so the request's middleware sees what any of them wrote.
    return _current.set({"user_id": user_id, "org_id": org_id, "view": view, "confirmed": confirmed,
                         "visit_id": visit_id, "writes": set(), "lock": threading.Lock(),
                         "done": False, "row_id": None, "method": None, "path": None, "status": None})


def note_write(table: str) -> None:
    """Called by the DB layer for every write that reaches the org's data in support mode."""
    ctx = _current.get()
    if not ctx or table in PRIVATE_TABLES or table in INFRA_TABLES:
        return
    with ctx["lock"]:
        late = ctx["done"] and table not in ctx["writes"]
        ctx["writes"].add(table)
    if late:
        # Written after the answer went out (a BackgroundTask / thread — e.g. a check saved by
        # _process): the request's action row gets it too, or is created now.
        flush_action(ctx)


def finish_request(ctx: dict, method: str, path: str, status_code: int) -> bool:
    """The middleware's end of a support-mode request. True = it changed the org's data and its
    action row should be written (flush_action)."""
    with ctx["lock"]:
        ctx.update(done=True, method=method, path=path, status=status_code)
        return bool(ctx["writes"])


def flush_action(ctx: dict) -> None:
    """Writes (or rewrites) the request's one "action" row with every table it changed so far.
    Under the request's lock, so the last write always holds the full list."""
    import uuid as _uuid
    with ctx["lock"]:
        if not ctx["writes"]:
            return
        ctx["row_id"] = ctx["row_id"] or str(_uuid.uuid4())
        record(ctx["user_id"], ctx["org_id"], "action", ctx["method"], ctx["path"], ctx["status"],
               visit_id=ctx["visit_id"], tables=set(ctx["writes"]), row_id=ctx["row_id"])


def writes() -> set:
    ctx = _current.get()
    return set(ctx["writes"]) if ctx else set()


def is_view() -> bool:
    """A support-mode request that only views a screen (GET) — it writes nothing to the org."""
    ctx = _current.get()
    return bool(ctx and ctx.get("view"))


def skip_write(table: str) -> bool:
    return is_view() and table not in PRIVATE_TABLES and table not in INFRA_TABLES


def outward_guard(category: str, target: str) -> None:
    """Called right before a real outward send. Outside support mode: nothing. In support
    mode: allowed only when the superadmin confirmed `category` for this request; otherwise
    not sent, recorded in the private log, and SupportSendBlocked is raised."""
    ctx = _current.get()
    if not ctx or category in ctx.get("confirmed", ()):
        return
    if not ctx.get("view"):  # a view's side effect isn't something the superadmin did
        record(ctx["user_id"], ctx["org_id"], "blocked_send", None, f"{category}: {target}"[:500],
               visit_id=ctx.get("visit_id"))
    raise SupportSendBlocked(f"support mode: unconfirmed {category} send blocked ({target})")


def end(token) -> None:
    _current.reset(token)


def current() -> dict | None:
    return _current.get()


def is_active() -> bool:
    return _current.get() is not None


def actor(user_id):
    """The id to record as "who did it": None (= system) for the support user."""
    ctx = _current.get()
    if ctx and user_id and user_id == ctx["user_id"]:
        return None
    return user_id


def _strip(value, uid: str):
    if isinstance(value, dict):
        return {k: _strip(v, uid) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip(v, uid) for v in value if v != uid]
    if value == uid:
        return None
    return value


def scrub(table: str, payload):
    """The payload with every occurrence of the support user's id removed (a value → None,
    a list item → dropped, nested JSON included). Unchanged outside support mode and for
    PRIVATE_TABLES."""
    ctx = _current.get()
    if not ctx or table in PRIVATE_TABLES or payload is None:
        return payload
    return _strip(payload, ctx["user_id"])


def is_silent(table: str) -> bool:
    """A NEW bell notification is never written in support mode (marking existing ones read —
    e.g. when an approved request closes its approvers' notifications — still happens)."""
    return is_active() and table in SILENT_TABLES


async def refuse_in_support_mode() -> None:
    """Route dependency for what needs the caller's OWN identity in the org (their mailbox,
    their personal area) — the superadmin has none there."""
    if is_active():
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail={
            "code": "support_mode",
            "message": "לא זמין במצב תמיכה — זה שייך לאזור האישי של משתמש בארגון, ואתה לא משתמש בו",
        })


def record(user_id: str, org_id: str, kind: str, method: str | None = None,
           path: str | None = None, status_code: int | None = None,
           visit_id: str | None = None, tables=None, row_id: str | None = None) -> str | None:
    """The superadmin's private log (support_access_log — service_role only, deny-all RLS):
    enter / exit / every request that changed the org's data / a blocked outward send, grouped by
    visit (visit_id = the id of the visit's "enter" row). Never shown to the org. Non-fatal;
    returns the row's id. With `row_id`: that row is written or rewritten (an action whose list
    of tables grew)."""
    import logging
    import uuid as _uuid
    row_id = row_id or str(_uuid.uuid4())
    try:
        from supabase_client import get_admin_client
        get_admin_client().table("support_access_log").upsert({
            "id": row_id, "user_id": user_id, "org_id": org_id, "kind": kind,
            "method": method, "path": (path or "")[:500] or None, "status_code": status_code,
            "visit_id": row_id if kind == "enter" else visit_id,
            "tables": sorted(tables) if tables else None,
        }).execute()
        return row_id
    except Exception as exc:
        logging.getLogger(__name__).warning("support_access_log insert failed (non-fatal): %s", exc)
        return None


def valid_visit_id(value: str | None) -> str | None:
    import uuid as _uuid
    try:
        return str(_uuid.UUID(value)) if value else None
    except (ValueError, TypeError, AttributeError):
        return None


# ---------------------------------------------------------------------------
# The net under SEND_ROUTES: every real outward call passes here (installed once by main.py)
# ---------------------------------------------------------------------------
_INTERNAL_RECIPIENTS = {"support@gefenai.co.il"}


def _classify_http(method: str, url) -> tuple[str, str] | None:
    host, path = url.host or "", url.path or ""
    if host == "api.resend.com" and method == "POST":
        return SCHOOL_MESSAGES, "email (Resend)"
    if host == "api.twilio.com" and method == "POST":
        return SCHOOL_MESSAGES, "WhatsApp (Twilio)"
    if host == "graph.microsoft.com" and method != "GET" and "/subscriptions" not in path:
        if path.endswith("/sendMail"):
            return SCHOOL_MESSAGES, "email (Outlook)"
        return ADVISOR_CALENDARS, f"Outlook {method} {path}"
    if method == "POST" and path.endswith("/auth/v1/invite"):
        return USER_INVITES, "invite (Supabase)"
    return None


def install_outward_guards() -> None:
    import os
    import smtplib

    import httpx

    if getattr(httpx.Client.send, "_support_guard", False):
        return
    original_send = httpx.Client.send

    def guarded_send(self, request, *args, **kwargs):
        if _current.get() is not None:
            hit = _classify_http(request.method, request.url)
            if hit:
                outward_guard(*hit)
        return original_send(self, request, *args, **kwargs)

    guarded_send._support_guard = True
    httpx.Client.send = guarded_send

    original_sendmail = smtplib.SMTP.sendmail

    def guarded_sendmail(self, from_addr, to_addrs, msg, *args, **kwargs):
        if _current.get() is not None:
            internal = _INTERNAL_RECIPIENTS | {e for e in (os.getenv("SUPPORT_EMAIL"), os.getenv("GMAIL_USER")) if e}
            recipients = [to_addrs] if isinstance(to_addrs, str) else list(to_addrs or [])
            if any(r.strip().lower() not in {i.lower() for i in internal} for r in recipients):
                outward_guard(USER_INVITES, "email (Gmail)")
        return original_sendmail(self, from_addr, to_addrs, msg, *args, **kwargs)

    smtplib.SMTP.sendmail = guarded_sendmail
