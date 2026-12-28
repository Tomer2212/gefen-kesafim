"""הרשאות ניהול ליועצים — an advisor stays an advisor everywhere, and is granted access to
chosen tabs of ניהול (and actions inside them) one by one.

- Owner and manager always pass: nothing changes for them.
- An advisor passes only with a per-user row in `user_permission_overrides` (`allowed=true`).
  Role defaults (`permission_settings`) are deliberately never read for these keys, so no one
  can open a tab to every advisor at once by mistake.
- The keys are NOT in schools_router.PERMISSION_DEFAULTS, so the generic permission endpoints
  refuse them ("הרשאה לא מוכרת"); they are written only through
  PUT /schools/permissions/admin-access/{user_id}.
- Tabs never granted to an advisor: גבייה, הרשאות, אינטגרציות, חיובים, הגדרות (no key exists).

Every endpoint of a granted tab checks `require_admin_access(db, user, key)` on the server —
hiding a tab in the browser is never the protection.
"""
import logging
import threading
import time

from fastapi import HTTPException

logger = logging.getLogger(__name__)

# Tab keys, in the order the admin page shows its tabs. `tab` = AdminPage tab id.
# `available` = its endpoints already honor the key (a tab not yet converted is never offered,
# or the advisor would see a tab whose every request is refused).
TABS: list[dict] = [
    {"key": "admin_tab_schools",     "tab": "schools",     "label": "בתי ספר (בלי נתונים כספיים)", "available": True},
    {"key": "admin_tab_users",       "tab": "users",       "label": "משתמשים",       "available": True},
    {"key": "admin_tab_tasks",       "tab": "tasks",       "label": "משימות וסבבי פגישות", "available": True},
    {"key": "admin_tab_meetings",    "tab": "meetings",    "label": "פגישות",        "available": True},
    {"key": "admin_tab_calls",       "tab": "calls",       "label": "שיחות",         "available": True},
    {"key": "admin_tab_performance", "tab": "performance", "label": "ביצועים",       "available": True},
    {"key": "admin_tab_connections", "tab": "connections", "label": "חיבורים",       "available": True},
    {"key": "admin_tab_attendance",  "tab": "attendance",  "label": "שעון נוכחות",   "available": True},
]

# Actions inside a tab — granted only together with their tab.
ACTIONS: list[dict] = [
    {"key": "admin_meetings_manage_others", "parent": "admin_tab_meetings",
     "label": "קביעה, עריכה ומחיקה של פגישות של יועצים אחרים"},
    {"key": "admin_tasks_manage", "parent": "admin_tab_tasks",
     "label": "יצירה, שליחה ועריכה של משימות וסבבי פגישות (נשלחים מיילים לבתי ספר בשם הארגון)"},
    {"key": "admin_schools_edit", "parent": "admin_tab_schools",
     "label": "עריכה מלאה — בטבלה (כולל עריכה מרובה ושיוך יועצים מלווים) ובכרטיס בית הספר, בלי נתונים כספיים"},
    {"key": "admin_users_manage", "parent": "admin_tab_users",
     "label": "עריכת פרטי יועצים (שם, טלפון עבודה, תחומי ידע) והזמנת יועצים חדשים"},
    {"key": "admin_connections_manage", "parent": "admin_tab_connections",
     "label": "ניתוק מכשירים וסימון מכשיר קבוע — של יועצים בלבד"},
    {"key": "admin_attendance_manage", "parent": "admin_tab_attendance",
     "label": "עריכת דיווחי נוכחות ונעילת חודש — של יועצים בלבד"},
    {"key": "admin_calls_recordings", "parent": "admin_tab_calls",
     "label": "שמיעת הקלטות, קריאת סיכומים ותמלולים של שיחות של יועצים אחרים"},
]

TAB_KEYS = {t["key"] for t in TABS}
AVAILABLE_TAB_KEYS = {t["key"] for t in TABS if t["available"]}
ACTION_PARENT = {a["key"]: a["parent"] for a in ACTIONS}
ALL_KEYS = TAB_KEYS | set(ACTION_PARENT)
GRANTABLE_KEYS = AVAILABLE_TAB_KEYS | {k for k, p in ACTION_PARENT.items() if p in AVAILABLE_TAB_KEYS}
LABELS = {t["key"]: t["label"] for t in TABS} | {a["key"]: a["label"] for a in ACTIONS}

_MANAGER_ROLES = ("owner", "manager")

# Per-user cache of the advisor's granted keys. Cleared by clear_cache(), which
# schools_router.invalidate_permission_cache() calls — every write path that changes
# permissions already calls that.
_CACHE_TTL = 60  # seconds
_cache: dict = {}  # (user_id, org_id) -> (frozenset, monotonic time)
_cache_gen = 0
_cache_lock = threading.Lock()


def clear_cache() -> None:
    global _cache_gen
    with _cache_lock:
        _cache.clear()
        _cache_gen += 1


def granted_keys(db, user: dict) -> frozenset:
    """The admin keys an advisor holds (owner/manager → every key). A failed lookup is
    fail-closed (no keys) and never cached."""
    if user.get("role") in _MANAGER_ROLES:
        return frozenset(ALL_KEYS)
    if user.get("role") != "advisor":
        return frozenset()
    ck = (user["id"], user.get("org_id"))
    hit = _cache.get(ck)
    if hit and time.monotonic() - hit[1] < _CACHE_TTL:
        return hit[0]
    gen = _cache_gen
    try:
        rows = db.table("user_permission_overrides").select("permission, allowed") \
            .eq("user_id", user["id"]).in_("permission", sorted(ALL_KEYS)).execute().data or []
    except Exception as exc:
        logger.warning("admin_access lookup failed (fail-closed): %s", exc)
        return frozenset()
    keys = {r["permission"] for r in rows if r.get("allowed") is True}
    # An action never counts without its tab (a stray row can't open anything).
    keys = frozenset(k for k in keys if k in TAB_KEYS or ACTION_PARENT.get(k) in keys)
    with _cache_lock:
        if gen == _cache_gen:
            _cache[ck] = (keys, time.monotonic())
    return keys


def has_admin_access(db, user: dict, key: str) -> bool:
    return key in granted_keys(db, user)


# Tabs whose rows span every school of the org and link to their cards: holding one opens every
# school's card to the advisor (at the advisor level of editing — decided 2026-12-24).
CARD_OPENING_KEYS = ("admin_tab_meetings", "admin_tab_tasks", "admin_tab_schools")

# ניהול → בתי ספר for an advisor: the year data WITHOUT money, contracts, Gefen program prices or
# collection results — an allowlist, so a column added later stays hidden until listed here.
SCHOOLS_TAB_YEAR_FIELDS = frozenset({
    "id", "school_id", "academic_year", "created_at", "updated_at",
    "service_type", "client_status", "order_method", "order_method_other_text",
    "closure_parents_status", "closure_parents_notes", "closure_authority_status", "closure_authority_notes",
    "meeting_allocation_gefen", "meeting_allocation_current", "meeting_allocation_district",
    "meeting_duration_gefen", "meeting_duration_current", "meeting_duration_district",
    "year_gefen_accounts", "meeting_plan",
    # enrichment added by list_year_admin_data
    "resolved_gefen_accounts", "control_letters", "meeting_participants_effective", "meeting_participants_from_year",
})

# What "עריכה מלאה" (admin_schools_edit) lets an advisor write in a school's year data from
# ניהול → בתי ספר (single cell or bulk) — the same non-financial fields it shows them.
SCHOOLS_EDIT_YEAR_FIELDS = frozenset(SCHOOLS_TAB_YEAR_FIELDS - {
    "id", "school_id", "academic_year", "created_at", "updated_at", "year_gefen_accounts",
    "resolved_gefen_accounts", "control_letters", "meeting_participants_effective", "meeting_participants_from_year",
    # server-maintained summaries of the "סגירת שנה" notes — never written directly
    "closure_parents_notes", "closure_authority_notes",
})


# משימות → ניהול: the card's year fields the tasks screens save — the round setup's "כמה פגישות"
# (work plan) and a task's "meeting length" fix (decided 2026-12-28). Service type, advisors and
# contacts keep needing the card's own edit permissions.
TASKS_EDIT_YEAR_FIELDS = frozenset({
    "meeting_plan", "meeting_duration_gefen", "meeting_duration_current", "meeting_duration_district",
})

def opens_every_school_card(db, user: dict) -> bool:
    have = granted_keys(db, user)
    return any(k in have for k in CARD_OPENING_KEYS)


def require_admin_access(db, user: dict, key: str) -> None:
    if not has_admin_access(db, user, key):
        raise HTTPException(status_code=403, detail=f"אין לך הרשאה לפעולה זו ({LABELS.get(key, 'ניהול')})")


def require_may_act_on(user: dict, target: dict) -> None:
    """An advisor acting through "הרשאות ניהול" on another person's data (their devices, their
    attendance) may touch OTHER advisors only — never a manager's or the owner's, and never
    their own through the admin path (e.g. unlocking their own locked attendance month; their
    own data goes through the regular /my paths and their rules)."""
    if user.get("role") != "advisor":
        return
    if target.get("id") == user.get("id"):
        raise HTTPException(status_code=403, detail="לא ניתן לבצע פעולה זו על עצמך דרך מסך הניהול")
    if target.get("role") != "advisor":
        raise HTTPException(status_code=403, detail="ניתן לבצע פעולה זו על יועצים בלבד")


def require_any_admin_access(db, user: dict, keys: list[str]) -> None:
    """For an endpoint shared by several tabs (e.g. the users list)."""
    have = granted_keys(db, user)
    if not any(k in have for k in keys):
        raise HTTPException(status_code=403, detail="אין לך הרשאה לפעולה זו")


def admin_tabs_for(db, user: dict) -> list[str]:
    """AdminPage tab ids an advisor may open (owner/manager: [] — the page shows them
    everything by role, as before)."""
    if user.get("role") != "advisor":
        return []
    have = granted_keys(db, user)
    return [t["tab"] for t in TABS if t["key"] in have and t["key"] in AVAILABLE_TAB_KEYS]


def admin_actions_for(db, user: dict) -> list[str]:
    if user.get("role") != "advisor":
        return []
    have = granted_keys(db, user)
    return [a["key"] for a in ACTIONS if a["key"] in have]


def clean_requested_keys(keys) -> set[str]:
    """Validates what the "הרשאות ניהול" window sends: only grantable keys, an action only
    with its tab. Raises 400 on anything else (never silently drops a choice)."""
    wanted = set(keys or [])
    unknown = wanted - GRANTABLE_KEYS
    if unknown:
        raise HTTPException(status_code=400, detail="הרשאת ניהול לא מוכרת או שאינה ניתנת ליועץ")
    orphan = [k for k in wanted if k in ACTION_PARENT and ACTION_PARENT[k] not in wanted]
    if orphan:
        raise HTTPException(status_code=400, detail="הרשאה בתוך טאב ניתנת רק יחד עם הטאב עצמו")
    return wanted
