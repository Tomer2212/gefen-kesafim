"""Every API endpoint whose code checks the caller's ROLE (owner / manager), and why.

"הרשאות ניהול" (admin_access.py) lets an owner grant an advisor chosen ניהול tabs. A tab's
endpoints must then check the grant (admin_access.require_admin_access / has_admin_access /
_require_tasks_*), never the role alone — otherwise a granted advisor hits a 403 inside the
tab (2026-12-28: צוריה ברויאר, the round setup's working hours and blocked dates).

`tests/security/test_role_gates_registry.py` lists every endpoint that checks the role (in its
own code, or through a `_require_manager` / `_require_owner`-like helper) and fails when one
is missing here, or listed here and no longer checks it. So a new endpoint with a role check
needs a decision written down:
  - it belongs to a grantable ניהול tab → use admin_access instead (and don't list it), or
  - it really is owner/manager only → list it, with the reason.
"""

_NOT_GRANTABLE = "ניהול → {} — לשונית שלא ניתן להעניק ליועץ (admin_access, החלטה 2026-12-24)"
_USERS_RULES = "ניהול → משתמשים: תפקיד / הרשאות / מחיקה / MFA — לעולם לא ליועץ (admin_access, 2026-12-24)"
_BRANCH = "התפקיד קובע מה מוחזר או מותר; ליועץ יש מסלול משלו (גישה לכרטיס / בקשת עדכון / שלו בלבד) — לא חסימה של לשונית"
_ORG_SETTING = "הגדרה ארגונית של בעלים/מנהל — לא חלק מלשונית שניתנת ליועץ"
_MEETINGS_MANAGER = "ניהול → פגישות: ייבוא פגישות / סיכום מנהלים — מנהלים בלבד (CLAUDE.md)"
_QUARTERLY = "הערה רבעונית — בעלים/מנהל בלבד (העמודה מוסתרת מיועץ, ADVISOR_HIDDEN_ADMIN_KEYS); הערות אחרות פתוחות"
_CARD_MANAGER ="כרטיס בית ספר: פעולה של מנהל (חשבונות גפן, שיוך קבוע, חוזה, שחזור) — יועץ דרך בקשת עדכון / עריכה ישירה"

ROLE_GATED_ENDPOINTS: dict[str, str] = {
    # ── integrations (never grantable) ──
    "DELETE /calls/calls/{call_id}": _NOT_GRANTABLE.format("שיחות: מחיקת נתוני AI של שיחה"),
    "DELETE /calls/mappings/{mapping_id}": _NOT_GRANTABLE.format("אינטגרציות (שיוך קווים)"),
    "DELETE /calls/settings": _NOT_GRANTABLE.format("אינטגרציות"),
    "GET /calls/known-reps": _NOT_GRANTABLE.format("אינטגרציות (שיוך קווים)"),
    "GET /calls/mappings": _NOT_GRANTABLE.format("אינטגרציות (שיוך קווים)"),
    "GET /calls/settings": _NOT_GRANTABLE.format("אינטגרציות"),
    "POST /calls/mappings": _NOT_GRANTABLE.format("אינטגרציות (שיוך קווים)"),
    "PUT /calls/settings": _NOT_GRANTABLE.format("אינטגרציות"),
    "DELETE /schools/meeting-summary-settings": _NOT_GRANTABLE.format("אינטגרציות"),
    "PUT /schools/meeting-summary-settings": _NOT_GRANTABLE.format("אינטגרציות"),
    "GET /calendar/connect/microsoft/admin-consent-url": _NOT_GRANTABLE.format("אינטגרציות"),
    "GET /tasks/twilio-settings": _NOT_GRANTABLE.format("אינטגרציות"),
    "PUT /tasks/twilio-settings": _NOT_GRANTABLE.format("אינטגרציות"),
    # ── collection / גבייה (never grantable) ──
    "POST /schools/collection/gefen-organized-check": _NOT_GRANTABLE.format("גבייה"),
    "POST /schools/collection/gefen-organized-mismatches-export": _NOT_GRANTABLE.format("גבייה"),
    # ── settings / permissions (never grantable) ──
    "GET /org-settings/attendance-reminder": _NOT_GRANTABLE.format("הגדרות (בעלים בלבד)"),
    "PUT /org-settings/attendance-reminder": _NOT_GRANTABLE.format("הגדרות (בעלים בלבד)"),
    "PUT /org-settings/details": _NOT_GRANTABLE.format("הגדרות"),
    "GET /schools/permissions/admin-access": _NOT_GRANTABLE.format("הרשאות"),
    "GET /schools/permissions/overrides/counts": _NOT_GRANTABLE.format("הרשאות"),
    "GET /schools/permissions/overrides/{user_id}": _NOT_GRANTABLE.format("הרשאות"),
    "PUT /schools/permissions/defaults": _NOT_GRANTABLE.format("הרשאות"),
    "PUT /schools/permissions/overrides/{user_id}": _NOT_GRANTABLE.format("הרשאות"),
    # ── users tab: what admin_users_manage never opens ──
    "DELETE /schools/users/{user_id}": _USERS_RULES,
    "GET /schools/users/{user_id}/future-meetings": _USERS_RULES,
    "GET /schools/users/{user_id}/sole-schools": _USERS_RULES,
    "PATCH /schools/users/{user_id}/role": _USERS_RULES,
    "POST /schools/users/{user_id}/meetings/cancel-future": _USERS_RULES,
    "POST /schools/users/{user_id}/meetings/transfer": _USERS_RULES,
    "POST /schools/users/{user_id}/mfa/reset": _USERS_RULES,
    "POST /schools/users/{user_id}/schools/transfer": _USERS_RULES,
    "PATCH /schools/users/{user_id}": "יועץ עם admin_users_manage עורך שם/טלפון/תחומי ידע; תאריך לידה — לעולם לא (admin_access, 2026-12-24)",
    "POST /schools/users/import/preview": "כמו הזמנת משתמש: מנהל עם can_invite_users; יועץ עם admin_users_manage (admin_access)",
    # ── connections tab ──
    "PUT /sessions/automations": "ניהול → חיבורים: ניתוק אוטומטי ארגוני — מנהלים בלבד (החלטה 2026-12-24)",
    # ── meetings tab ──
    "GET /schools/advisor-finder/settings": "ניהול → פגישות → איתור יועץ: החרגות — מנהלים בלבד (החיפוש עצמו פתוח בהרשאה)",
    "PUT /schools/advisor-finder/settings": "ניהול → פגישות → איתור יועץ: החרגות — מנהלים בלבד (החיפוש עצמו פתוח בהרשאה)",
    "GET /schools/meetings/cancel-review-alerts": "התראות 'בוטלה — טרם נבדקה' — הגדרת בעלים (CLAUDE.md)",
    "PUT /schools/meetings/cancel-review-alerts": "התראות 'בוטלה — טרם נבדקה' — הגדרת בעלים (CLAUDE.md)",
    "GET /schools/meetings/import/unrecognized-values": _MEETINGS_MANAGER,
    "GET /schools/meetings/import/{batch_id}/calendar-sync-status": _MEETINGS_MANAGER,
    "POST /schools/meetings/import/commit": _MEETINGS_MANAGER,
    "POST /schools/meetings/import/historical-schools": _MEETINGS_MANAGER,
    "POST /schools/meetings/import/remap-values": _MEETINGS_MANAGER,
    "POST /schools/meetings/import/validate": _MEETINGS_MANAGER,
    "GET /schools/meetings/overdue-status/by-user": _MEETINGS_MANAGER,
    "PATCH /schools/meetings/overdue-status/{meeting_id}": _BRANCH,
    "GET /schools/advisor-pending": "התראה יומית 'טרם הוגדר' — לבעלים ולמנהלים (CLAUDE.md)",
    # ── school card actions of a manager ──
    "DELETE /schools/{school_id}/accounts/{account_id}": _CARD_MANAGER,
    "PUT /schools/{school_id}/accounts/{account_id}": _CARD_MANAGER,
    "POST /schools/{school_id}/accounts": _CARD_MANAGER,
    "DELETE /schools/{school_id}/advisors/{advisor_id}": _CARD_MANAGER,
    "POST /schools/{school_id}/advisors": _CARD_MANAGER,
    "POST /schools/{school_id}/year-admin-data/contract-file": _CARD_MANAGER,
    "POST /schools/{school_id}/restore": _CARD_MANAGER,
    "POST /schools/{school_id}/notes": _QUARTERLY,
    "PATCH /schools/{school_id}/notes/segments/{segment_id}": _QUARTERLY,
    "DELETE /schools/{school_id}/notes/segments/{segment_id}": _QUARTERLY,
    "PATCH /schools/update-requests/{req_id}": "אישור בקשות עדכון — בעלים/מנהל (CLAUDE.md)",
    "PATCH /schools/profile-update-requests/{req_id}": "אישור בקשות עדכון — בעלים/מנהל (CLAUDE.md)",
    "PATCH /clients/{entity_id}/client-list": "סימון לקוח — בעלים/מנהל; יועץ שולח בקשת עדכון (CLAUDE.md)",
    "POST /directory/client-list/{school_id}": "'החזר למאגר' — מנהל ומעלה; הוספה ב-can_add_school (CLAUDE.md)",
    "GET /directory/client-list/{school_id}/return-impact": "חלון האישור של 'החזר למאגר' — מנהל ומעלה, כמו הפעולה עצמה",
    "POST /directory/org-import": _ORG_SETTING,
    # ── the role only decides what an advisor gets ──
    "GET /schools/": _BRANCH,
    "GET /schools/{school_id}": _BRANCH,
    "PUT /schools/{school_id}": _BRANCH,
    "POST /schools/": _BRANCH,
    "POST /schools/{school_id}/update-requests": _BRANCH,
    "POST /schools/{school_id}/meetings/contact-change-decisions": _BRANCH,
    "POST /schools/{school_id}/meetings/contact-change-preview": _BRANCH,
    "PUT /clients/{entity_id}/contacts": _BRANCH,
    "DELETE /schools/{school_id}/meetings/{meeting_id}/notes/segments/{segment_id}": _BRANCH,
    "DELETE /person-tasks/{task_id}": _BRANCH,
    "PATCH /calls/calls/{call_id}/resolve-contact-school": _BRANCH,
    "POST /calls/calls/{call_id}/dismiss-unknown": _BRANCH,
    "POST /calls/calls/{call_id}/exclude-from-school": _BRANCH,
    "GET /chatbot/usage-today": _BRANCH,
    "POST /agent/ask": _BRANCH,
}
